#include "abl_emh1.h"

#include <cstdio>
#include <cstring>
#include <driver/uart.h>
#include <esp_log.h>
#include <esp_timer.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <new>
#include <cerrno>
#include "lwip/sockets.h"
#include "lwip/inet.h"

#include "config.h"
#include "cycle_counter.h"
#include "debug.h"
#include "event_log.h"
#include <driver/gpio.h>
#include <esp_system.h>

static const char *TAG = "AblEmh1";

static constexpr uart_port_t ABL_UART = UART_NUM_0;
static constexpr int ABL_BAUD = 38400;
// Answers take 11-28 ms on the test box (up to 43 characters at 38400 Bd).
static constexpr uint32_t ANSWER_TIMEOUT_MS = 200;
// The box ignores the first frame after about 10 s without traffic.
static constexpr uint32_t WAKE_AFTER_IDLE_MS = 5000;
static constexpr uint32_t POLL_INTERVAL_MS = 1000;
// No valid answer for this long counts as an outage.
static constexpr uint32_t OUTAGE_MS = 10000;
static constexpr size_t MAX_LINE = 64;
static constexpr uint16_t BRIDGE_PORT = 502;
static constexpr uint32_t MAX_BRIDGE_CLIENTS = 3;
// evcc keeps its connection open between cycles; close it after this long
// without a request so a dead client frees its slot.
static constexpr uint32_t CLIENT_IDLE_MS = 120000;
// Cached blocks are only used while fresh: status is polled every second,
// the others every 5 s (firmware, settings and serial number every 60 s).
static constexpr uint32_t CACHE_MAX_AGE_MS = 3000;
// bridge: reads the cache does not know go to the box at most this often
static constexpr uint32_t FORWARD_INTERVAL_MS = 500;  // a box timeout costs 200 ms: at most 40 % of the bus
static constexpr uint32_t CACHE_MAX_AGE_SLOW_MS = 15000;
static constexpr uint32_t CACHE_MAX_AGE_STATIC_MS = 180000;

static uint32_t nowMs()
{
  return (uint32_t)(esp_timer_get_time() / 1000ULL);
}

static uint8_t lrc(const uint8_t *data, size_t length)
{
  uint8_t sum = 0;
  for (size_t i = 0; i < length; i++) sum += data[i];
  return (uint8_t)(-sum);
}

static int hexValue(char c)
{
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  return -1;
}

static uint16_t word(const uint8_t *p)
{
  return (uint16_t)(p[0] << 8 | p[1]);
}

static const char *stateName(uint8_t state)
{
  switch (state) {
    case 0xA1: return "A1 waiting for EV";
    case 0xB1: return "B1 EV asks for charging";
    case 0xB2: return "B2 EV may charge";
    case 0xC2: return "C2 charging";
    case 0xC3: return "C3 charging, reduced current (F16/F17)";
    case 0xC4: return "C4 charging, reduced current (imbalance)";
    case 0xE0: return "E0 outlet disabled";
    case 0xE1: return "E1 production test";
    case 0xE2: return "E2 setup mode";
    case 0xE3: return "E3 bus idle";
    case 0xF1: return "F1 welding detected";
    case 0xF2: return "F2 internal error";
    case 0xF3: return "F3 DC residual current";
    case 0xF4: return "F4 upstream communication timeout";
    case 0xF5: return "F5 socket lock failed";
    case 0xF6: return "F6 CS out of range";
    case 0xF7: return "F7 state D requested by EV";
    case 0xF8: return "F8 CP out of range";
    case 0xF9: return "F9 overcurrent";
    case 0xFA: return "F10 temperature outside limits";
    case 0xFB: return "F11 unintended opened contact";
    default: return nullptr;
  }
}

void AblEmh1::begin(uint8_t deviceId, uint32_t switchDelayMs)
{
  _deviceId = deviceId;
  _switchDelayMs = switchDelayMs;
  // PhaseSwitch::begin() switched both relays off: K1 is off, 1p
  setContactor(false);
  _phases = 1;
  _target = 1;
  _bootMs = nowMs();
  ESP_LOGI(TAG, "ABL eMH1 mode: Modbus ASCII on UART0, 38400 8E1, device ID %u. Console logging will be disabled.",
           (unsigned)deviceId);
  vTaskDelay(pdMS_TO_TICKS(100));
  debugDisableConsoleLog();

  if (uart_is_driver_installed(ABL_UART)) uart_driver_delete(ABL_UART);
  uart_config_t cfg = {};
  cfg.baud_rate = ABL_BAUD;
  cfg.data_bits = UART_DATA_8_BITS;
  cfg.parity = UART_PARITY_EVEN;
  cfg.stop_bits = UART_STOP_BITS_1;
  cfg.flow_ctrl = UART_HW_FLOWCTRL_DISABLE;
  cfg.source_clk = UART_SCLK_DEFAULT;
  if (uart_driver_install(ABL_UART, 512, 0, 0, nullptr, 0) != ESP_OK
      || uart_param_config(ABL_UART, &cfg) != ESP_OK
      || uart_set_pin(ABL_UART, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE, PIN_RS485_DE, UART_PIN_NO_CHANGE) != ESP_OK
      || uart_set_mode(ABL_UART, UART_MODE_RS485_HALF_DUPLEX) != ESP_OK) {
    ESP_LOGE(TAG, "UART setup failed");
    return;
  }
  _started = true;
  // the poll task above the bridge: evcc's clients must not starve the
  // status polling that the switch and the Icmax supervision rely on
  if (xTaskCreate(taskEntry, "abl_emh1", 4096, this, 6, nullptr) != pdPASS) {
    _started = false;
    ESP_LOGE(TAG, "task creation failed");
    return;
  }
  if (xTaskCreate([](void *arg) { static_cast<AblEmh1 *>(arg)->bridgeTask(); }, "abl_bridge", 4096, this, 5,
                  nullptr) != pdPASS) {
    ESP_LOGE(TAG, "bridge task creation failed");
  }
}

void AblEmh1::taskEntry(void *arg)
{
  static_cast<AblEmh1 *>(arg)->task();
}

void AblEmh1::task()
{
  uint32_t lastStatus = 0;
  // Blocks never read yet are asked at every chance: at boot the ESP32's
  // boot messages go out on UART0, i.e. on the RS485 bus, and the first
  // requests can get lost in them.
  auto due = [this](BlockIndex index, uint32_t every) {
    std::lock_guard<std::mutex> lock(_dataMutex);
    return _blocks[index].atMs == 0 || nowMs() - _blocks[index].atMs >= every;
  };
  for (;;) {
    const Sw sw = _sw;
    const bool switching = sw != Sw::Running && sw != Sw::Fault;
    // while switching the state is needed more often
    if (nowMs() - lastStatus >= (switching ? 250 : POLL_INTERVAL_MS)) {
      lastStatus = nowMs();
      poll(B_STATUS);
      poll(B_LIMITS);  // every second: Icmax supervision (checkIcmax)
      if (due(B_CP, 5000)) poll(B_CP);
      if (due(B_FLAGS, 5000)) poll(B_FLAGS);
      if (due(B_FIRMWARE, 60000)) poll(B_FIRMWARE);
      if (due(B_MODBUS, 60000)) poll(B_MODBUS);
      if (due(B_SERIAL, 60000)) poll(B_SERIAL);
    }
    if (!_bootStopDone) bootStop();
    switchStep();
    checkEvccWatchdog();
    checkIcmax();
    vTaskDelay(pdMS_TO_TICKS(50));
  }
}

void AblEmh1::poll(BlockIndex index)
{
  uint8_t payload[16];
  size_t length = 0;
  const uint16_t reg = _blocks[index].reg;
  const uint16_t count = _blocks[index].count;
  uint32_t sentMs = nowMs();
  esp_err_t err = read(reg, count, payload, sizeof(payload), length);
  if (err != ESP_OK) {
    sentMs = nowMs();
    err = read(reg, count, payload, sizeof(payload), length);  // one retry
  }
  if (err != ESP_OK) return;
  std::lock_guard<std::mutex> lock(_dataMutex);
  // the bridge and the poll task may read the same block at the same time:
  // keep the answer to the newer request, stamped with its sending time
  if (_blocks[index].atMs != 0 && (int32_t)(sentMs - _blocks[index].atMs) < 0) return;
  memcpy(_blocks[index].data, payload, length);
  _blocks[index].length = length;
  _blocks[index].atMs = sentMs;
  if (index == B_STATUS && (payload[1] & 0xF0) == 0xC0) _lastCMs = sentMs;
}

esp_err_t AblEmh1::read(uint16_t reg, uint16_t count, uint8_t *payload, size_t capacity, size_t &length)
{
  length = 0;
  if (!_started) return ESP_ERR_INVALID_STATE;
  const uint8_t pdu[6] = {_deviceId, 0x03, (uint8_t)(reg >> 8), (uint8_t)reg, (uint8_t)(count >> 8), (uint8_t)count};
  uint8_t answer[MAX_LINE / 2];
  size_t answerLength = 0;
  esp_err_t err = exchange(pdu, sizeof(pdu), answer, sizeof(answer), answerLength);
  // answer: id, 0x03, byte count, data...; the first data byte echoes the register
  if (err == ESP_OK) {
    const size_t n = answerLength >= 3 ? answer[2] : 0;
    if (answerLength < 3 || answer[0] != _deviceId || answer[1] != 0x03 || n != 2u * count
        || answerLength != 3 + n || answer[3] != (uint8_t)reg || n > capacity) {
      err = ESP_ERR_INVALID_RESPONSE;
    } else {
      memcpy(payload, answer + 3, n);
      length = n;
    }
  }
  return err;
}

// One frame on the bus with the wake-up rule; counts the result.
esp_err_t AblEmh1::exchange(const uint8_t *pdu, size_t pduLength, uint8_t *answer, size_t capacity, size_t &length,
                            bool countResult)
{
  esp_err_t err;
  {
    std::lock_guard<std::mutex> lock(_busMutex);
    if (_lastTrafficMs == 0 || nowMs() - _lastTrafficMs > WAKE_AFTER_IDLE_MS) {
      // wake the box: it ignores the first frame after a pause
      const uint8_t wake[6] = {_deviceId, 0x03, 0x00, 0x03, 0x00, 0x01};
      uint8_t ignoredAnswer[MAX_LINE / 2];
      size_t ignored = 0;
      transact(wake, sizeof(wake), ignoredAnswer, sizeof(ignoredAnswer), ignored);
    }
    err = transact(pdu, pduLength, answer, capacity, length);
  }
  // an exception answer is an answer: the box is there
  const bool answered = err == ESP_OK || err == ESP_ERR_NOT_SUPPORTED;
  if (countResult || answered) noteResult(answered);
  return err;
}

// Sends one frame and reads the answer line. Bus mutex held by the caller.
esp_err_t AblEmh1::transact(const uint8_t *pdu, size_t pduLength, uint8_t *answer, size_t capacity, size_t &length)
{
  length = 0;
  char frame[2 * MAX_LINE + 8];  // a forwarded bridge PDU can be up to 31 bytes
  size_t pos = 0;
  frame[pos++] = ':';
  for (size_t i = 0; i < pduLength; i++) pos += snprintf(frame + pos, sizeof(frame) - pos, "%02X", pdu[i]);
  pos += snprintf(frame + pos, sizeof(frame) - pos, "%02X\r\n", lrc(pdu, pduLength));

  uart_flush_input(ABL_UART);  // a late answer to an earlier request must not count
  uart_write_bytes(ABL_UART, frame, pos);
  uart_wait_tx_done(ABL_UART, pdMS_TO_TICKS(50));
  _lastTrafficMs = nowMs();
  _messages++;

  char line[MAX_LINE];
  size_t lineLength = 0;
  const uint32_t deadline = nowMs() + ANSWER_TIMEOUT_MS;
  while ((int32_t)(deadline - nowMs()) > 0) {
    uint8_t c;
    if (uart_read_bytes(ABL_UART, &c, 1, pdMS_TO_TICKS(10)) != 1) continue;
    if (c == '>' || c == ':') {
      lineLength = 0;  // start of a frame: drop anything before it
    }
    if (c == '\n') {
      line[lineLength] = '\0';
      if (lineLength > 0 && line[lineLength - 1] == '\r') line[--lineLength] = '\0';
      // an echo of our own frame (some transceivers) is skipped
      if (lineLength + 2 == pos && memcmp(line, frame, lineLength) == 0) {
        lineLength = 0;
        continue;
      }
      if (lineLength < 3 || (line[0] != '>' && line[0] != ':') || (lineLength - 1) % 2 != 0) {
        lineLength = 0;
        continue;
      }
      const size_t bytes = (lineLength - 1) / 2;
      if (bytes < 3 || bytes - 1 > capacity) return ESP_ERR_INVALID_SIZE;
      uint8_t raw[MAX_LINE / 2];
      for (size_t i = 0; i < bytes; i++) {
        const int hi = hexValue(line[1 + 2 * i]);
        const int lo = hexValue(line[2 + 2 * i]);
        if (hi < 0 || lo < 0) return ESP_ERR_INVALID_RESPONSE;
        raw[i] = (uint8_t)(hi << 4 | lo);
      }
      if (lrc(raw, bytes - 1) != raw[bytes - 1]) return ESP_ERR_INVALID_CRC;
      memcpy(answer, raw, bytes - 1);
      length = bytes - 1;
      _lastTrafficMs = nowMs();
      return (answer[1] & 0x80) ? ESP_ERR_NOT_SUPPORTED : ESP_OK;
    }
    if (lineLength < sizeof(line) - 1) line[lineLength++] = (char)c;
  }
  return ESP_ERR_TIMEOUT;
}

void AblEmh1::noteResult(bool ok)
{
  std::lock_guard<std::mutex> lock(_dataMutex);
  const uint32_t now = nowMs();
  const uint32_t second = now / 1000;
  if (second != _windowSecond) {
    for (uint32_t s = _windowSecond + 1; s <= second && s - _windowSecond <= 60; s++) {
      _errorsWindow[s % 60] = 0;
      _requestsWindow[s % 60] = 0;
    }
    if (second - _windowSecond > 60) {
      memset(_errorsWindow, 0, sizeof(_errorsWindow));
      memset(_requestsWindow, 0, sizeof(_requestsWindow));
    }
    _windowSecond = second;
  }
  _requestsWindow[second % 60]++;
  if (ok) {
    if (_silent && _lastAnswerMs != 0) ESP_LOGI(TAG, "wallbox answers again");
    _silent = false;
    _lastAnswerMs = now;
  } else {
    _errors++;
    _errorsWindow[second % 60]++;
    if (!_silent && now - _lastAnswerMs > OUTAGE_MS) {
      _silent = true;
      _outages++;
      ESP_LOGW(TAG, "wallbox not answering for %u s", (unsigned)(OUTAGE_MS / 1000));
    }
  }
}

bool AblEmh1::block(BlockIndex index, Block &out)
{
  std::lock_guard<std::mutex> lock(_dataMutex);
  out = _blocks[index];
  return out.atMs != 0;
}

std::string AblEmh1::statusText()
{
  if (!_started) return "not started";
  std::lock_guard<std::mutex> lock(_dataMutex);
  uint32_t errors = 0, requests = 0;
  for (int i = 0; i < 60; i++) {
    errors += _errorsWindow[i];
    requests += _requestsWindow[i];
  }
  char text[128];
  if (_lastAnswerMs == 0) {
    snprintf(text, sizeof(text), "no answer yet, %u/%u errors (last minute)", (unsigned)errors, (unsigned)requests);
  } else {
    snprintf(text, sizeof(text), "%s, last answer %.1f s ago, %u/%u errors (last minute), %u outages, Icmax restored %u times",
             _silent ? "NOT ANSWERING" : "ok", (nowMs() - _lastAnswerMs) / 1000.0f, (unsigned)errors,
             (unsigned)requests, (unsigned)_outages, (unsigned)_icmaxRestores.load());
  }
  return text;
}

std::string AblEmh1::infoText()
{
  Block fw, ser;
  if (!block(B_FIRMWARE, fw)) return "unknown";
  const uint32_t v = (uint32_t)fw.data[0] << 24 | (uint32_t)fw.data[1] << 16 | (uint32_t)fw.data[2] << 8 | fw.data[3];
  static const char *hw[] = {"pcba 141215", "pcba 160307", "pcba 170725", "pcba ?"};
  char text[192];
  int n = snprintf(text, sizeof(text), "%s, firmware %u.%u, ID %u, %s, %s, upstream timeout %s",
                   hw[(v >> 22) & 3], (unsigned)((v >> 12) & 0xF), (unsigned)((v >> 8) & 0xF),
                   (unsigned)((v >> 16) & 0x3F), (v & 0x08) ? "socket" : "cable",
                   (v & 0x20) ? "phase current meter" : "no current meter", (v & 0x40) ? "on" : "off");
  if (block(B_SERIAL, ser) && ser.length == 16) {
    char serial[15] = {};
    memcpy(serial, ser.data + 2, 14);
    for (int i = 13; i >= 0 && serial[i] == ' '; i--) serial[i] = '\0';
    for (char &c : serial) if (c && (c < 0x20 || c > 0x7E)) c = '?';
    snprintf(text + n, sizeof(text) - n, ", serial %s", serial);
  }
  return text;
}

std::string AblEmh1::stateText()
{
  Block st;
  if (!block(B_STATUS, st)) return "unknown";
  const char *name = stateName(st.data[1]);
  char text[96];
  const bool connected = (word(st.data + 2) & 0x8000) != 0;
  snprintf(text, sizeof(text), "%s%s", name ? name : "unknown", connected ? ", EV connected" : "");
  if (!name) snprintf(text, sizeof(text), "unknown 0x%02X", st.data[1]);
  return text;
}

std::string AblEmh1::currentsText()
{
  Block st;
  if (!block(B_STATUS, st)) return "unknown";
  // the box sends L3, L2, L1
  const uint16_t l3 = word(st.data + 4), l2 = word(st.data + 6), l1 = word(st.data + 8);
  auto amps = [](uint16_t v) -> std::string {
    if (v == 0x03E8) return "n/a";
    char t[16];
    snprintf(t, sizeof(t), "%.1f", v / 10.0f);
    return t;
  };
  return "L1 " + amps(l1) + " A, L2 " + amps(l2) + " A, L3 " + amps(l3) + " A";
}

// The eMH1 measures currents only, no voltages and no energy: the power is
// estimated with 230 V per phase.
std::string AblEmh1::powerText()
{
  Block st;
  if (!block(B_STATUS, st)) return "unknown";
  float amps = 0;
  int known = 0;
  for (int i = 4; i <= 8; i += 2) {
    const uint16_t v = word(st.data + i);
    if (v == 0x03E8) continue;  // no phase current meter
    amps += v / 10.0f;
    known++;
  }
  if (known == 0) return "n/a (no phase current meter)";
  char text[64];
  snprintf(text, sizeof(text), "approx. %.2f kW (currents x 230 V)", amps * 230.0f / 1000.0f);
  return text;
}

std::string AblEmh1::icmaxText()
{
  Block lim, st;
  if (!block(B_LIMITS, lim)) return "unknown";
  const uint16_t icmax = word(lim.data + 6), ic = word(lim.data + 8);
  char text[128];
  if ((icmax & 0x0FFF) == 0x03E8) {
    snprintf(text, sizeof(text), "off (03E8)");
  } else {
    snprintf(text, sizeof(text), "%.1f A (%.1f %%)", (icmax & 0x0FFF) * 0.06f, (icmax & 0x0FFF) / 10.0f);
  }
  std::string out = text;
  snprintf(text, sizeof(text), ", Ic %.1f A, box limit %.1f A", (ic & 0x0FFF) * 0.06f, (word(lim.data + 2) & 0x0FFF) * 0.06f);
  out += text;
  if (block(B_STATUS, st)) {
    snprintf(text, sizeof(text), ", PWM %.1f %%", (word(st.data + 2) & 0x0FFF) / 10.0f);
    out += text;
  }
  return out;
}

std::string AblEmh1::cpText()
{
  Block cp;
  if (!block(B_CP, cp)) return "unknown";
  char text[64];
  snprintf(text, sizeof(text), "CP+ %.2f V, CP- %.2f V", word(cp.data + 2) * 0.00425f, word(cp.data + 4) * 0.00425f);
  return text;
}

std::string AblEmh1::flagsText()
{
  Block fl;
  if (!block(B_FLAGS, fl)) return "unknown";
  const uint16_t v = word(fl.data + 2);
  char text[160];
  snprintf(text, sizeof(text), "%04X%s%s%s%s", v, (v & 0x0200) ? ", upstream communication lost" : "",
           (v & 0x0010) ? ", B1->B2 disabled" : "", (v & 0x4000) ? ", B1->B2 disabled after power cycle" : "",
           (v & 0x0080) ? ", temperature > 60 C" : "");
  return text;
}

// ---------------------------------------------------------------- bridge

static std::string frameText(const uint8_t *pdu, size_t length)
{
  std::string out = ">";
  char hex[3];
  for (size_t i = 0; i < length; i++) {
    snprintf(hex, sizeof(hex), "%02X", pdu[i]);
    out += hex;
  }
  snprintf(hex, sizeof(hex), "%02X", lrc(pdu, length));
  out += hex;
  out += "\r\n";
  return out;
}

bool AblEmh1::cachedRead(uint16_t reg, uint16_t count, uint8_t *data, size_t &length)
{
  if (!cachedReadRaw(reg, count, data, length)) return false;
  // While switching evcc must not see E0 (its Status() would release the
  // outlet with A1A1) nor the 03E8 the switch wrote (Enabled() would read
  // false). In a fault it gets an error state.
  const Sw sw = _sw;
  uint8_t state = 0;
  if (sw == Sw::Running) {
    // right after a switch the box passes A1 before it sees the car again:
    // evcc would take that for "car disconnected" (new session, mode reset)
    if (!settling(nowMs())) return true;
    std::lock_guard<std::mutex> lock(_dataMutex);
    if (_blocks[B_STATUS].data[1] != 0xA1) return true;
    state = _stateBeforeSwitch;
  } else if (sw == Sw::Fault) {
    state = 0xF2;
  } else if (sw != Sw::Restarting) {
    state = _stateBeforeSwitch;
  }
  if (state != 0) {
    if (reg == 0x0004 && length >= 2) data[1] = state;
    if (reg == 0x002E && length >= 2) data[1] = state;
    if (reg == 0x0033 && length >= 3) data[2] = state;
    if (reg == 0x0015 && length >= 2) data[1] = state;
  }
  if (reg == 0x000F && length >= 10 && sw != Sw::Fault && sw != Sw::Restarting && _evccIcmaxKnown) {
    const uint16_t v = _evccIcmax;
    data[6] = (uint8_t)(v >> 8);
    data[7] = (uint8_t)v;
  }
  return true;
}

bool AblEmh1::cachedReadRaw(uint16_t reg, uint16_t count, uint8_t *data, size_t &length)
{
  std::lock_guard<std::mutex> lock(_dataMutex);
  if (_silent) return false;
  const uint32_t now = nowMs();
  const Block &st = _blocks[B_STATUS];
  const bool statusFresh = st.atMs != 0 && now - st.atMs <= CACHE_MAX_AGE_MS;
  // derived from 0x002E: state, and the short form with currents in A
  if (reg == 0x0004 && count == 1) {
    if (!statusFresh) return false;
    data[0] = 0x04;
    data[1] = st.data[1];
    length = 2;
    return true;
  }
  if (reg == 0x0033 && count == 3) {
    if (!statusFresh) return false;
    data[0] = 0x33;
    data[1] = (st.data[2] & 0x80) ? 0x80 : 0x00;
    data[2] = st.data[1];
    for (int i = 0; i < 3; i++) {
      const uint16_t v = word(st.data + 4 + 2 * i);
      data[3 + i] = v == 0x03E8 ? 0x64 : (uint8_t)((v + 5) / 10);
    }
    length = 6;
    return true;
  }
  for (int i = 0; i < B_COUNT; i++) {
    const Block &b = _blocks[i];
    if (b.reg != reg || b.count != count || b.atMs == 0) continue;
    const uint32_t maxAge = i == B_STATUS ? CACHE_MAX_AGE_MS
      : (i == B_FIRMWARE || i == B_MODBUS || i == B_SERIAL) ? CACHE_MAX_AGE_STATIC_MS : CACHE_MAX_AGE_SLOW_MS;
    if (now - b.atMs > maxAge) return false;
    memcpy(data, b.data, b.length);
    length = b.length;
    return true;
  }
  return false;
}

// A forwarded answer must belong to the request: same device and function
// (or its exception), a read with the requested number of bytes, a write
// echoing register and count. Anything else is e.g. a late answer to an
// earlier request.
bool AblEmh1::answerMatches(const uint8_t *request, size_t requestLength, const uint8_t *answer, size_t length)
{
  if (length < 3 || answer[0] != request[0] || (answer[1] & 0x7F) != request[1]) return false;
  if (answer[1] & 0x80) return length == 3;  // exception: id, fc | 0x80, code
  if (request[1] == 0x03) {
    return requestLength == 6 && answer[2] == 2 * word(request + 4) && length == 3u + answer[2];
  }
  if (request[1] == 0x10) return length == 6 && requestLength >= 6 && memcmp(answer, request, 6) == 0;
  return false;
}

std::string AblEmh1::handleLine(const char *line, size_t length, bool &valid)
{
  valid = false;
  // ":" id fc ... lrc, all hex
  if (length < 9 || line[0] != ':' || (length - 1) % 2 != 0 || (length - 1) / 2 > MAX_LINE / 2) return "";
  uint8_t raw[MAX_LINE / 2];
  const size_t bytes = (length - 1) / 2;
  for (size_t i = 0; i < bytes; i++) {
    const int hi = hexValue(line[1 + 2 * i]);
    const int lo = hexValue(line[2 + 2 * i]);
    if (hi < 0 || lo < 0) return "";
    raw[i] = (uint8_t)(hi << 4 | lo);
  }
  if (lrc(raw, bytes - 1) != raw[bytes - 1]) return "";
  const size_t pduLength = bytes - 1;
  if (raw[0] != _deviceId) return "";  // other devices (and broadcasts) are not ours
  valid = true;
  const uint8_t fc = raw[1];

  if (fc == 0x03 && pduLength == 6 && word(raw + 2) == 0x0036 && word(raw + 4) == 1) {
    // virtual register: the phases the switch works towards; in a fault no
    // switch happens, so the phases as they are
    const uint8_t phases = _sw == Sw::Fault ? _phases.load() : _target.load();
    const uint8_t pdu[5] = {_deviceId, 0x03, 2, 0, phases};
    return frameText(pdu, sizeof(pdu));
  }
  if (fc == 0x10 && pduLength == 9 && raw[4] == 0 && raw[5] == 1 && raw[6] == 2) {
    const uint16_t reg = word(raw + 2), value = word(raw + 7);
    const bool running = _sw == Sw::Running;
    if (reg == 0x0036) {
      if (value != 1 && value != 3) return "";
      if (_sw == Sw::Fault) return "";  // no switch in a fault: evcc gets an error, not a silent no-op
      requestPhases((uint8_t)value, (uint8_t)SwitchSource::Evcc);
      return frameText(raw, 6);
    }
    if (reg == 0x0014 && value >= 50 && value <= 0x03E8) {
      _evccIcmaxAtMs = nowMs();
      _evccIcmax = value;
      _evccIcmaxKnown = true;
      // held while switching or in a fault, applied at the end of a switch
      if (!running) return frameText(raw, 6);
    }
    if (reg == 0x0005 && !running) return frameText(raw, 6);  // dropped
  }
  if (fc == 0x10 && pduLength >= 7 && _sw != Sw::Running) {
    // any other write touching the state or Icmax (other values, several
    // registers, other clients) must not reach the box while switching, in
    // a fault or before a restart: no answer, like a refused frame
    const uint32_t reg = word(raw + 2), count = word(raw + 4);
    const auto touches = [&](uint32_t r) { return reg <= r && r < reg + count; };
    if (touches(0x0005) || touches(0x0014)) return "";
  }
  if (fc == 0x03 && pduLength == 6) {
    const uint16_t reg = word(raw + 2), count = word(raw + 4);
    uint8_t data[16];
    size_t n = 0;
    if (cachedRead(reg, count, data, n)) {
      uint8_t pdu[3 + 16] = {_deviceId, 0x03, (uint8_t)n};
      memcpy(pdu + 3, data, n);
      return frameText(pdu, 3 + n);
    }
    // while switching, in a fault or before a restart the box's real state
    // (E0, 03E8) must not reach evcc: no answer without a fresh cache
    if (_sw != Sw::Running) return "";
    // in the settle window after a switch a stale cache must not let the
    // box's passing A1 through: no answer for the state registers
    if (settling(nowMs()) && (reg == 0x0004 || reg == 0x002E || reg == 0x0033 || reg == 0x0015)) return "";
    // other registers go to the box, but at most one read per
    // FORWARD_INTERVAL_MS for all clients together: the bus belongs to the
    // status polling first
    {
      std::lock_guard<std::mutex> lock(_dataMutex);
      const uint32_t now = nowMs();
      if (_lastForwardMs != 0 && now - _lastForwardMs < FORWARD_INTERVAL_MS) return "";
      _lastForwardMs = now;
    }
  } else if (fc != 0x10) {
    return "";  // the box knows only 0x03 and 0x10
  }

  // anything else goes to the box as it is
  uint8_t answer[MAX_LINE / 2];
  size_t answerLength = 0;
  // a read the cache does not know (e.g. evcc probing 0x0036) may stay
  // unanswered by design; writes must be answered
  const esp_err_t err = exchange(raw, pduLength, answer, sizeof(answer), answerLength, fc == 0x10);
  if (err != ESP_OK && err != ESP_ERR_NOT_SUPPORTED) return "";
  if (!answerMatches(raw, pduLength, answer, answerLength)) {
    ESP_LOGW(TAG, "bridge: answer does not match the request, dropped");
    return "";
  }
  if (fc == 0x10 && err == ESP_OK) {
    // evcc reads the result right away (0x000F after Icmax, 0x0004 after a
    // state change): refresh the cache before answering
    const uint16_t reg = word(raw + 2);
    if (reg == 0x0014 || reg == 0x0005) {
      poll(B_LIMITS);
      poll(B_STATUS);
    }
    if (reg == 0x0014) _evccIcmaxAtMs = nowMs();
  }
  return frameText(answer, answerLength);
}

void AblEmh1::bridgeTask()
{
  int listenFd = -1;
  for (;;) {
    if (listenFd < 0) {
      listenFd = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
      if (listenFd >= 0) {
        int yes = 1;
        setsockopt(listenFd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
        sockaddr_in addr = {};
        addr.sin_family = AF_INET;
        addr.sin_addr.s_addr = htonl(INADDR_ANY);
        addr.sin_port = htons(BRIDGE_PORT);
        if (bind(listenFd, (sockaddr *)&addr, sizeof(addr)) != 0 || listen(listenFd, 5) != 0) {
          ESP_LOGE(TAG, "bridge: bind/listen on %u failed: errno=%d", BRIDGE_PORT, errno);
          close(listenFd);
          listenFd = -1;
        } else {
          ESP_LOGI(TAG, "ASCII over TCP bridge listening on port %u", BRIDGE_PORT);
        }
      }
      if (listenFd < 0) {
        vTaskDelay(pdMS_TO_TICKS(5000));
        continue;
      }
    }
    sockaddr_in remote = {};
    socklen_t remoteLength = sizeof(remote);
    const int fd = accept(listenFd, (sockaddr *)&remote, &remoteLength);
    if (fd < 0) {
      if (errno == EBADF || errno == EINVAL) {
        close(listenFd);
        listenFd = -1;
      }
      vTaskDelay(pdMS_TO_TICKS(100));
      continue;
    }
    if (_bridgeClients >= MAX_BRIDGE_CLIENTS) {
      ESP_LOGW(TAG, "bridge: client refused, %u clients connected", (unsigned)MAX_BRIDGE_CLIENTS);
      close(fd);
      continue;
    }
    struct Ctx { AblEmh1 *self; int fd; uint32_t addr; };
    auto *ctx = new (std::nothrow) Ctx{this, fd, remote.sin_addr.s_addr};
    if (!ctx) {
      close(fd);
      continue;
    }
    _bridgeClients++;
    if (xTaskCreate(
            [](void *arg) {
              auto *c = static_cast<Ctx *>(arg);
              c->self->handleClient(c->fd, c->addr);
              close(c->fd);
              c->self->_bridgeClients--;
              delete c;
              vTaskDelete(nullptr);
            },
            "abl_client", 4096, ctx, 5, nullptr) != pdPASS) {
      _bridgeClients--;
      close(fd);
      delete ctx;
    }
  }
}

void AblEmh1::handleClient(int fd, uint32_t addr)
{
  timeval tv = {};
  tv.tv_sec = 5;
  setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
  // a client that stops reading must not block its task (and its slot) forever
  setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
  char line[MAX_LINE + 1];
  size_t length = 0;
  bool overlong = false;
  uint32_t lastRequestMs = nowMs();
  for (;;) {
    char buffer[64];
    const int n = recv(fd, buffer, sizeof(buffer), 0);
    if (n == 0) return;  // closed by the client
    if (n < 0) {
      if ((errno == EAGAIN || errno == EWOULDBLOCK) && nowMs() - lastRequestMs < CLIENT_IDLE_MS) continue;
      return;
    }
    for (int i = 0; i < n; i++) {
      const char c = buffer[i];
      if (c == ':') {  // start of a frame: drop anything before it
        length = 0;
        overlong = false;
      }
      if (c == '\n') {
        if (length > 0 && line[length - 1] == '\r') length--;
        if (!overlong && length > 0) {
          lastRequestMs = nowMs();
          _bridgeMessages++;
          bool valid = false;
          const std::string answer = handleLine(line, length, valid);
          if (valid) {
            // only well-formed frames for our device feed the evcc watchdog
            _lastRequestMs = lastRequestMs;
            _lastClientAddr = addr;
          }
          if (answer.empty()) {
            _bridgeErrors++;
          } else if (send(fd, answer.data(), answer.size(), 0) < 0) {
            return;
          }
        }
        length = 0;
        overlong = false;
        continue;
      }
      if (length < MAX_LINE) {
        line[length++] = c;
      } else {
        overlong = true;
      }
    }
  }
}

std::string AblEmh1::bridgeText()
{
  const uint32_t last = _lastRequestMs;
  if (last == 0) return "no request yet";
  char ip[16];
  in_addr a = {};
  a.s_addr = _lastClientAddr;
  inet_ntoa_r(a, ip, sizeof(ip));
  char text[96];
  snprintf(text, sizeof(text), "last request %.1f s ago from %s, %u connected", (nowMs() - last) / 1000.0f, ip,
           (unsigned)_bridgeClients.load());
  return text;
}

// ---------------------------------------------------------------- phase switch

static constexpr uint32_t ZERO_CONFIRM_MS = 1000;
static constexpr uint32_t STOP_TIMEOUT_MS = 30000;
static constexpr uint32_t LOCK_TIMEOUT_MS = 10000;
static constexpr uint32_t FEEDBACK_DEBOUNCE_MS = 100;
static constexpr uint32_t FEEDBACK_TIMEOUT_MS = 5000;
static constexpr uint32_t MISMATCH_FAULT_MS = 3000;
static constexpr uint32_t RELEASE_TIMEOUT_MS = 10000;
static constexpr uint32_t RESTART_STOP_TIMEOUT_MS = 10000;
// measured with a car: the current is 0 2-4 s after Icmax 03E8
static constexpr uint32_t FAULT_STOP_WAIT_MS = 5000;
// box without phase current meter: time after the last C state that still counts as charging
static constexpr uint32_t NO_METER_STOP_WAIT_MS = 5000;
// after E0 is confirmed, before K1 switches: the box's contactor has opened
static constexpr uint32_t E0_SETTLE_MS = 1000;
// after a switch with a car: how long a passing A1 is hidden from evcc (the
// car was seen again 1-4 s after A1A1 in the car test 2026-12-11)
static constexpr uint32_t SETTLE_MS = 10000;
static constexpr uint32_t FIX_INTERVAL_MS = 1000;
// the box takes E0 a moment after acknowledging it (a status read right after
// the write still shows A1, measured): no "E0 lost" correction before this
static constexpr uint32_t E0_RESTORE_DELAY_MS = 3000;
// after evcc wrote Icmax: the bridge forwards it and reads 0x000F again,
// meanwhile the cache still shows the old value - no correction before this
static constexpr uint32_t EVCC_WRITE_GRACE_MS = 2000;

void AblEmh1::requestPhases(uint8_t phases, uint8_t source)
{
  if (phases != 1 && phases != 3) return;
  if (_target != phases) ESP_LOGI(TAG, "switch to %up requested", (unsigned)phases);
  _targetSource = source;
  _target = phases;
}

bool AblEmh1::feedbackOn()
{
  return gpio_get_level((gpio_num_t)PIN_3P_IN) == 1;
}

void AblEmh1::setContactor(bool on)
{
  gpio_set_level((gpio_num_t)PIN_3P_OUT, on ? RELAY_ON : RELAY_OFF);
}

bool AblEmh1::writeReg(uint16_t reg, uint16_t value)
{
  const uint8_t pdu[9] = {_deviceId, 0x10, (uint8_t)(reg >> 8), (uint8_t)reg, 0, 1, 2, (uint8_t)(value >> 8),
                          (uint8_t)value};
  for (int attempt = 0; attempt < 3; attempt++) {
    uint8_t answer[MAX_LINE / 2];
    size_t length = 0;
    if (exchange(pdu, sizeof(pdu), answer, sizeof(answer), length) == ESP_OK && length == 6
        && memcmp(answer, pdu, 6) == 0) {
      return true;
    }
  }
  ESP_LOGW(TAG, "write 0x%04X = 0x%04X failed", reg, value);
  return false;
}

// E0E0 for a switch, fault or restart; the supervision keeps it from then on
bool AblEmh1::writeE0(uint32_t now)
{
  if (!writeReg(0x0005, 0xE0E0)) return false;
  _e0Wanted = true;
  _e0WrittenMs = now;
  return true;
}

uint8_t AblEmh1::outletState()
{
  std::lock_guard<std::mutex> lock(_dataMutex);
  const Block &st = _blocks[B_STATUS];
  if (st.atMs == 0 || nowMs() - st.atMs > CACHE_MAX_AGE_MS) return 0;
  return st.data[1];
}

// Charging, or not known: a stale status counts as charging.
bool AblEmh1::chargingNow()
{
  std::lock_guard<std::mutex> lock(_dataMutex);
  const Block &st = _blocks[B_STATUS];
  if (st.atMs == 0 || nowMs() - st.atMs > CACHE_MAX_AGE_MS) return true;
  const uint8_t state = st.data[1];
  if (state == 0xC2 || state == 0xC3 || state == 0xC4) return true;
  // Without a phase current meter (0x0001 bit 5 = 0, or not known yet) the
  // currents read 03E8 and only the state is left; but B2 comes before the
  // current is 0 (measured: 6.2 A still flowing), so wait a fixed time after
  // the last C state.
  const Block &fw = _blocks[B_FIRMWARE];
  // A box with a meter may still read 03E8 on all phases: after its RCD
  // tripped the meter was gone (state C3, flags 0040) while the car drew
  // 4 kW (car test 2026-12-11). 03E8 means "no measurement", not 0 A.
  bool meterReads = false;
  for (int i = 0; i < 3; i++) {
    if (word(st.data + 4 + 2 * i) != 0x03E8) meterReads = true;
  }
  const bool hasMeter = fw.atMs != 0 && (fw.data[3] & 0x20) != 0 && meterReads;
  const uint32_t lastC = _lastCMs;
  if (!hasMeter && lastC != 0 && nowMs() - lastC < NO_METER_STOP_WAIT_MS) return true;
  for (int i = 0; i < 3; i++) {
    const uint16_t v = word(st.data + 4 + 2 * i);
    // measured: after a stop the box shows 0.1 A, also on unused phases, so
    // "no current" is up to 0.5 A
    if (v != 0x03E8 && v > 5) return true;
  }
  return false;
}

int AblEmh1::icmaxShown()
{
  std::lock_guard<std::mutex> lock(_dataMutex);
  const Block &lim = _blocks[B_LIMITS];
  if (lim.atMs == 0 || nowMs() - lim.atMs > CACHE_MAX_AGE_MS) return -1;
  return word(lim.data + 6);
}

// True once the box shows Icmax 03E8; until then it is written again once a
// second (the first write may have failed, been overtaken by evcc, or been
// acknowledged without effect).
bool AblEmh1::fixIcmaxOff(uint32_t now)
{
  const int shown = icmaxShown();
  if (shown == 0x03E8) return true;
  if (now - _lastFixMs >= FIX_INTERVAL_MS) {
    _lastFixMs = now;
    if (writeReg(0x0014, 0x03E8)) poll(B_LIMITS);
  }
  return icmaxShown() == 0x03E8;
}

bool AblEmh1::isCharging()
{
  std::lock_guard<std::mutex> lock(_dataMutex);
  const Block &st = _blocks[B_STATUS];
  if (st.atMs == 0 || nowMs() - st.atMs > CACHE_MAX_AGE_MS) return false;
  return (st.data[1] & 0xF0) == 0xC0;
}

void AblEmh1::enterFault(uint16_t code, const char *text)
{
  ESP_LOGE(TAG, "safety fault 0x%04X: %s", code, text);
  snprintf(_faultText, sizeof(_faultText), "%s", text);
  _faultCode = code;
  _sw = Sw::Fault;
  _stepSinceMs = nowMs();
  _stopE0Written = false;
  _lastFixMs = 0;
  // E0 under load would break the current with the box's contactor (measured
  // with a car): stop with 03E8 first (repeated in the Fault step until the
  // box shows it), E0 follows in the Fault step
  writeReg(0x0014, 0x03E8);
  eventLog(EventType::SafetyFault, 0, 0, 0, code);
}

void AblEmh1::startSwitch()
{
  const uint32_t now = nowMs();
  _swFrom = _phases;
  _swTo = _target;
  _swSource = _targetSource;
  _swStartMs = now;
  {
    std::lock_guard<std::mutex> lock(_dataMutex);
    const uint8_t state = _blocks[B_STATUS].data[1];
    // evcc keeps seeing the state from before; an E0 then would make it
    // release the outlet. Right after another switch the box may still pass
    // A1 (car not seen again yet): keep what evcc saw during that switch.
    if (!(state == 0xA1 && settling(now))) {
      _stateBeforeSwitch = (state == 0xE0 || _blocks[B_STATUS].atMs == 0) ? 0xA1 : state;
    }
  }
  _settleUntilMs = 0;
  ESP_LOGI(TAG, "phase switch %up -> %up started", (unsigned)_swFrom, (unsigned)_swTo);
  _sw = Sw::Stopping;
  _stepSinceMs = now;
  _zeroSinceMs = 0;
  _lastFixMs = now;
  // Nothing is switched yet: if the box does not answer (e.g. it restarts,
  // silent for ~5 s), the Stopping step writes 03E8 again until the box shows
  // it, and gives up after STOP_TIMEOUT_MS.
  if (!writeReg(0x0014, 0x03E8)) ESP_LOGW(TAG, "wallbox not answering at the switch start, retrying");
}

void AblEmh1::switchStep()
{
  const uint32_t now = nowMs();
  const Sw sw = _sw;
  if (_restartRequested && sw != Sw::Restarting) {
    // also from a fault: the car may still draw current there (03E8 lost, or
    // E0 not written yet) and K1 must not drop under load
    ESP_LOGI(TAG, "restart requested: stopping charging first");
    _sw = Sw::Restarting;
    _stepSinceMs = now;
    _stopE0Written = false;
    _lastFixMs = now;
    writeReg(0x0014, 0x03E8);  // E0 only once the current is 0, see Restarting
    return;
  }
  switch (sw) {
    case Sw::Running: {
      if (_settleUntilMs != 0 && !settling(now)) _settleUntilMs = 0;
      const bool expected = _phases == 3;
      if (feedbackOn() != expected) {
        if (_mismatchSinceMs == 0) _mismatchSinceMs = now;
        if (now - _mismatchSinceMs > MISMATCH_FAULT_MS) {
          enterFault(0xE204, expected ? "contactor K1 dropped out" : "contactor K1 on while it should be off");
        }
        return;
      }
      _mismatchSinceMs = 0;
      if (_target != _phases) startSwitch();
      return;
    }
    case Sw::Stopping:
      // evcc's write may have overtaken our 03E8, or the box acknowledged
      // without taking it (seen once): write it again until it shows
      if (!fixIcmaxOff(now)) {
        _zeroSinceMs = 0;
      } else if (!chargingNow()) {
        if (_zeroSinceMs == 0) _zeroSinceMs = now;
        if (now - _zeroSinceMs >= ZERO_CONFIRM_MS && writeE0(now)) {
          poll(B_STATUS);
          _sw = Sw::Locking;
          _stepSinceMs = now;
          _e0SinceMs = 0;
        }
      } else {
        _zeroSinceMs = 0;
      }
      if (_sw == Sw::Stopping && now - _stepSinceMs > STOP_TIMEOUT_MS) {
        if (_silent) {
          enterFault(0xE205, "wallbox not answering at the switch start");
        } else {
          enterFault(0xE201, "current did not drop to 0 before the switch");
        }
      }
      return;
    case Sw::Locking:
      if (outletState() == 0xE0) {
        // give the box's contactor time to open, and still no current
        if (_e0SinceMs == 0) _e0SinceMs = now;
        if (now - _e0SinceMs >= E0_SETTLE_MS && !chargingNow()) {
          setContactor(_swTo == 3);
          _sw = Sw::Switching;
          _stepSinceMs = now;
          _feedbackSinceMs = 0;
        } else if (now - _stepSinceMs > LOCK_TIMEOUT_MS) {
          // E0 shown, but the current (or a fresh status) never confirmed
          // 0: a fault rather than waiting for ever without one
          enterFault(0xE201, "current did not drop to 0 before the switch");
        }
      } else if (now - _stepSinceMs > LOCK_TIMEOUT_MS) {
        enterFault(0xE202, "outlet did not go to E0 before the switch");
      }
      return;
    case Sw::Switching:
      if (feedbackOn() == (_swTo == 3)) {
        if (_feedbackSinceMs == 0) _feedbackSinceMs = now;
        if (now - _feedbackSinceMs >= FEEDBACK_DEBOUNCE_MS) {
          _phases = _swTo;
          if (_swTo == 3) cycleCounterContactorOn(3);
          cycleCounterPhaseSwitch();
          _delayEndMs = now + _switchDelayMs;
          _sw = Sw::Delay;
          _stepSinceMs = now;
        }
      } else {
        _feedbackSinceMs = 0;
        if (now - _stepSinceMs > FEEDBACK_TIMEOUT_MS) {
          setContactor(false);
          enterFault(0xE203, "no contactor feedback after switching");
        }
      }
      return;
    case Sw::Delay:
      if (now - _stepSinceMs >= _switchDelayMs) {
        if (writeReg(0x0005, 0xA1A1)) {
          _e0Wanted = false;
          _delayWriteFailSinceMs = 0;
          _sw = Sw::Releasing;
          _stepSinceMs = now;
        } else {
          if (_delayWriteFailSinceMs == 0) _delayWriteFailSinceMs = now;
          if (now - _delayWriteFailSinceMs > RELEASE_TIMEOUT_MS) {
            enterFault(0xE205, "wallbox not answering after the switch");
          }
        }
      }
      return;
    case Sw::Releasing: {
      // the watchdog does not run while switching: if evcc fell silent
      // during the switch, do not bring its old current back
      const uint32_t lastRequest = _lastRequestMs;
      const bool evccSilent = now - (lastRequest != 0 ? lastRequest : _bootMs) > _evccTimeoutMs;
      const uint16_t icmax = _evccIcmaxKnown && !evccSilent ? _evccIcmax.load() : 0x03E8;
      if (writeReg(0x0014, icmax)) {
        poll(B_LIMITS);
        poll(B_STATUS);
        const uint32_t duration = now - _swStartMs;
        _lastSwitchMs = duration;
        _lastSwitchAtMs = now;
        // with a car the box passes A1 for about 1 s after A1A1 (measured
        // 2026-12-11); without a car it stays in A1, nothing to hide then
        if (_stateBeforeSwitch != 0xA1) _settleUntilMs = (now + SETTLE_MS) | 1;  // never 0
        _switchCount++;
        eventLog(EventType::PhaseSwitch, _swFrom, _swTo, _swSource, duration);
        ESP_LOGI(TAG, "phase switch %up -> %up done in %u ms", (unsigned)_swFrom, (unsigned)_swTo,
                 (unsigned)duration);
        _sw = Sw::Running;
      } else if (now - _stepSinceMs > RELEASE_TIMEOUT_MS) {
        enterFault(0xE205, "wallbox not answering after the switch");
      }
      return;
    }
    case Sw::Fault:
      // 03E8 until the box shows it (a write may fail while it is silent),
      // then up to 5 s for the car to stop, then E0
      if (fixIcmaxOff(now) && !_stopE0Written
          && (!chargingNow() || now - _stepSinceMs > FAULT_STOP_WAIT_MS)) {
        _stopE0Written = writeE0(now);
      }
      return;
    case Sw::Restarting: {
      const bool off = fixIcmaxOff(now);
      if (off && !_stopE0Written && !chargingNow()) {
        _stopE0Written = writeE0(now);
        if (_stopE0Written) poll(B_STATUS);
      }
      if (_stopE0Written && outletState() == 0xE0) {
        ESP_LOGI(TAG, "restarting");
        eventLogLockForRestart();
        esp_restart();
      }
      if (now - _stepSinceMs > RESTART_STOP_TIMEOUT_MS) {
        // the car did not stop in time: rather break the current with the
        // box's contactor (E0) than with K1 (the relay drops at the restart)
        if (!_stopE0Written && (_phases == 3 || chargingNow())) {
          ESP_LOGW(TAG, "restart: car still charging, E0 before the restart");
          _stopE0Written = writeE0(now);
          if (_stopE0Written) {
            poll(B_STATUS);
            return;  // next step restarts once E0 shows, or after 2 s
          }
        }
        if (now - _stepSinceMs > RESTART_STOP_TIMEOUT_MS + 2000 || !_stopE0Written) {
          ESP_LOGI(TAG, "restarting after the stop timeout");
          eventLogLockForRestart();
          esp_restart();
        }
      }
      return;
    }
  }
}

std::string AblEmh1::switchText()
{
  // same form as PhaseSwitch::getState() ("1P Running"): the prefix comes
  // from K1's feedback, the bench simulator reads it
  std::string out = feedbackOn() ? "3P " : "1P ";
  switch (_sw.load()) {
    case Sw::Running: out += "Running"; break;
    case Sw::Stopping: out += "SwitchStopping"; break;
    case Sw::Locking: out += "SwitchLocking"; break;
    case Sw::Switching: out += "Switching"; break;
    case Sw::Delay: out += "Delay"; break;
    case Sw::Releasing: out += "Unlocking"; break;
    case Sw::Fault: out += "Fault"; break;
    case Sw::Restarting: out += "Restarting"; break;
  }
  // the same additions as PhaseSwitch::getState() of the Heidelberg
  char extra[48];
  if (_sw == Sw::Fault && _faultCode != 0) {
    snprintf(extra, sizeof(extra), " [0x%04X]", (unsigned)_faultCode.load());
    out += extra;
  }
  if (_started && _silent) out += " [wallbox not responding]";
  if (_evccTimedOut) out += " [evcc timeout]";
  if (_sw == Sw::Delay) {
    const int32_t left = (int32_t)(_delayEndMs.load() - nowMs());
    snprintf(extra, sizeof(extra), " (delayed for %ldms)", (long)(left > 0 ? left : 0));
    out += extra;
  }
  return out;
}

std::string AblEmh1::contactorText()
{
  char text[96];
  snprintf(text, sizeof(text), "K1 (L2/L3) relay %s / feedback %s, %u switches since power-on",
           gpio_get_level((gpio_num_t)PIN_3P_OUT) == RELAY_ON ? "on" : "off", feedbackOn() ? "on" : "off",
           (unsigned)_switchCount.load());
  std::string out = text;
  if (_lastSwitchAtMs != 0) {
    snprintf(text, sizeof(text), ", last took %.1f s", _lastSwitchMs / 1000.0f);
    out += text;
  }
  return out;
}

std::string AblEmh1::faultText()
{
  if (_faultCode == 0) return "none";
  char text[96];
  snprintf(text, sizeof(text), "0x%04X: %s", (unsigned)_faultCode.load(), _faultText);
  return text;
}

// ---------------------------------------------------------------- evcc watchdog

// The box's own upstream timeout is off (test box): without a master it
// keeps the last current. So the ESP32 sets Icmax 03E8 when evcc stops
// asking, also after a boot before evcc's first request (the box may be on
// its 16 A default after a power cut). evcc sets the current again itself.
void AblEmh1::checkEvccWatchdog()
{
  const uint32_t now = nowMs();
  const uint32_t last = _lastRequestMs;
  const uint32_t since = last != 0 ? last : _bootMs;
  const bool silent = now - since > _evccTimeoutMs;
  if (silent && !_evccTimedOut) {
    if (_sw != Sw::Running) return;  // a switch or fault already holds 03E8
    if (!writeReg(0x0014, 0x03E8)) return;  // try again in the next step
    _evccTimedOut = true;
    _evccTimedOutAtMs = now;
    // evcc decides the current again when it is back: forget the old one, so
    // that checkIcmax() does not bring it back on its own
    _evccIcmaxKnown = false;
    _evccTimeouts++;
    ESP_LOGW(TAG, "evcc silent for %u s: Icmax off", (unsigned)(_evccTimeoutMs / 1000));
    eventLog(EventType::EvccTimeout, 0, 0, 0, 0);
    poll(B_LIMITS);
  } else if (!silent && _evccTimedOut) {
    _evccTimedOut = false;
    const uint32_t duration = now - _evccTimedOutAtMs + _evccTimeoutMs;
    ESP_LOGI(TAG, "evcc back after %u s", (unsigned)(duration / 1000));
    eventLog(EventType::EvccBack, 0, 0, 0, duration);
  }
}

std::string AblEmh1::evccWatchdogText()
{
  char text[96];
  snprintf(text, sizeof(text), "Icmax off after %u s without a request, %u timeouts since power-on%s",
           (unsigned)(_evccTimeoutMs / 1000), (unsigned)_evccTimeouts.load(), _evccTimedOut ? ", ACTIVE" : "");
  return text;
}

// ---------------------------------------------------------------- Icmax supervision

// After a restart of its own (e.g. a short power cut) the box is back on its
// default Icmax (16 A on the test box) and a connected car charges with it
// at once (measured). So the Icmax the box shows is compared every second
// with what it should be, and written again on a difference.
void AblEmh1::checkIcmax()
{
  const Sw sw = _sw;
  if (sw == Sw::Releasing) return;  // writes evcc's Icmax itself
  const uint32_t now = nowMs();
  if (sw != Sw::Running) {
    // while switching, in a fault or before a restart the box must stay at
    // 03E8 and, once E0 was set, in E0 - also after a restart of its own,
    // which brings it back to its 16 A default and A1
    if (!fixIcmaxOff(now)) return;
    const uint8_t state = outletState();
    if (_e0Wanted && state != 0 && state != 0xE0 && !chargingNow() && now - _lastFixMs >= FIX_INTERVAL_MS
        && now - _e0WrittenMs >= E0_RESTORE_DELAY_MS) {
      _lastFixMs = now;
      ESP_LOGW(TAG, "wallbox left E0 (restarted?): E0 again");
      if (writeE0(now)) poll(B_STATUS);
    }
    return;
  }
  if (now - _evccIcmaxAtMs.load() < EVCC_WRITE_GRACE_MS) return;
  // the cache first, then evcc's value: if evcc writes in between, the
  // value compared (and maybe written) is evcc's newest, never an older one
  uint16_t shown, limit;
  {
    std::lock_guard<std::mutex> lock(_dataMutex);
    const Block &lim = _blocks[B_LIMITS];
    if (lim.atMs == 0 || nowMs() - lim.atMs > CACHE_MAX_AGE_MS) return;
    shown = word(lim.data + 6);
    limit = word(lim.data + 2) & 0x0FFF;
  }
  uint16_t expected;
  if (_evccTimedOut) {
    expected = 0x03E8;
  } else if (_evccIcmaxKnown) {
    expected = _evccIcmax;
  } else {
    return;  // evcc has not set a current since the boot yet; the watchdog covers it
  }
  // above its own limit the box takes the write but shows its limit
  // (measured: 20 A written, 010B = 16 A shown), so compare with that
  if (expected != 0x03E8 && limit >= 50 && limit != 0x03E8 && (expected & 0x0FFF) > limit) expected = limit;
  if (shown == expected) return;
  if (now - _lastFixMs < FIX_INTERVAL_MS) return;
  _lastFixMs = now;
  ESP_LOGW(TAG, "wallbox shows Icmax 0x%04X instead of 0x%04X (restarted?): writing it again", shown, expected);
  if (writeReg(0x0014, expected)) {
    _icmaxRestores++;
    poll(B_LIMITS);
    poll(B_STATUS);
  }
}

// After the ESP32 boots it does not know evcc's current yet, and after a
// power cut of the whole control box the wallbox is back on its 16 A default.
// So Icmax 03E8 (no current) is set as soon as the box answers, unless evcc
// has written a current already; evcc sets its current within one cycle.
void AblEmh1::bootStop()
{
  if (_evccIcmaxKnown) {
    _bootStopDone = true;
    return;
  }
  {
    std::lock_guard<std::mutex> lock(_dataMutex);
    if (_blocks[B_STATUS].atMs == 0) return;  // the box has not answered yet
  }
  if (writeReg(0x0014, 0x03E8)) {
    ESP_LOGI(TAG, "boot: Icmax off until evcc sets a current");
    _bootStopDone = true;
    poll(B_LIMITS);
  }
}
