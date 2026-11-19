#include "pages.h"
#include "app_git_version.h"

#ifdef BOARD_DINGTIAN
#include "ethernet_jl1101.h"
#endif

#include <esp_timer.h>
#include <esp_wifi.h>
#include <esp_system.h>
#include <esp_ota_ops.h>
#include "crash_info.h"

#include <cstdarg>
#include <cstdint>
#include <cstdlib>
#include <initializer_list>
#include <vector>

#include "cycle_counter.h"
#include "event_log.h"
#include "time_sync.h"
#include "wifi_native.h"

#define ETAG "\"" __DATE__ "" __TIME__ "\""

static bool s_wifi_scan_requested = false;
static PhaseSwitch *s_phase_switch = nullptr;
static Config *s_config = nullptr;
static AblEmh1 *s_abl = nullptr;  // set in ABL eMH1 mode

void pagesSetAbl(AblEmh1 *abl)
{
  s_abl = abl;
}
static httpd_handle_t s_server = nullptr;
static esp_timer_handle_t s_restart_timer = nullptr;

struct KeyValue {
  std::string key;
  std::string value;
};

static void appendf(std::string &out, const char *fmt, ...)
{
  va_list args;
  va_start(args, fmt);
  char small[256];
  int needed = vsnprintf(small, sizeof(small), fmt, args);
  va_end(args);

  if (needed <= 0) {
    return;
  }
  if (needed < (int)sizeof(small)) {
    out += small;
    return;
  }

  std::vector<char> large((size_t)needed + 1);
  va_start(args, fmt);
  vsnprintf(large.data(), large.size(), fmt, args);
  va_end(args);
  out += large.data();
}

static std::string urlDecode(const std::string &in)
{
  std::string out;
  out.reserve(in.length());
  for (size_t i = 0; i < in.length(); i++) {
    char c = in[i];
    if (c == '+') {
      out += ' ';
    } else if (c == '%' && i + 2 < in.length()) {
      char h1 = in[i + 1];
      char h2 = in[i + 2];
      int v1 = (h1 >= '0' && h1 <= '9') ? h1 - '0' : (h1 >= 'A' && h1 <= 'F') ? h1 - 'A' + 10 : (h1 >= 'a' && h1 <= 'f') ? h1 - 'a' + 10 : -1;
      int v2 = (h2 >= '0' && h2 <= '9') ? h2 - '0' : (h2 >= 'A' && h2 <= 'F') ? h2 - 'A' + 10 : (h2 >= 'a' && h2 <= 'f') ? h2 - 'a' + 10 : -1;
      if (v1 >= 0 && v2 >= 0) {
        out += (char)((v1 << 4) | v2);
        i += 2;
      } else {
        out += c;
      }
    } else {
      out += c;
    }
  }
  return out;
}

static std::vector<KeyValue> parseWwwForm(const std::string &text)
{
  std::vector<KeyValue> out;
  size_t start = 0;
  while (start <= text.length()) {
    size_t amp = text.find('&', start);
    std::string pair = (amp != std::string::npos) ? text.substr(start, amp - start) : text.substr(start);
    if (!pair.empty()) {
      size_t eq = pair.find('=');
      if (eq != std::string::npos) {
        out.push_back({urlDecode(pair.substr(0, eq)), urlDecode(pair.substr(eq + 1))});
      } else {
        out.push_back({urlDecode(pair), std::string()});
      }
    }
    if (amp == std::string::npos) {
      break;
    }
    start = amp + 1;
  }
  return out;
}

static std::string findParam(const std::vector<KeyValue> &params, const char *key, const std::string &defaultValue = std::string())
{
  for (const auto &kv : params) {
    if (kv.key == key) {
      return kv.value;
    }
  }
  return defaultValue;
}

static bool hasParam(const std::vector<KeyValue> &params, const char *key)
{
  for (const auto &kv : params) {
    if (kv.key == key) {
      return true;
    }
  }
  return false;
}

// Our forms are far below this; a bigger body would only exhaust the heap,
// and without exceptions a failed allocation aborts.
static constexpr size_t MAX_FORM_BODY = 4096;
// httpd_req_recv() waits 5 s per call (recv_wait_timeout)
static constexpr int MAX_FORM_RECV_TIMEOUTS = 2;

// Reads a form body. On a body that is too large or does not arrive, it
// answers the request itself and returns false; the handler then returns
// ESP_FAIL, which closes the connection. Otherwise the web server would
// still read and discard the rest of the body. A client still sending a
// large body may see a connection reset instead of the 413 (lwIP resets a
// connection closed with unread data); no real form comes near 4 kB.
static bool readForm(httpd_req_t *req, std::vector<KeyValue> &params)
{
  if (req->content_len > MAX_FORM_BODY) {
    httpd_resp_set_status(req, "413 Payload Too Large");
    httpd_resp_send(req, "Request too large", HTTPD_RESP_USE_STRLEN);
    return false;
  }
  std::string body;
  int remaining = req->content_len;
  body.reserve(remaining);
  char buf[256];
  int timeouts = 0;
  while (remaining > 0) {
    int chunk = remaining < (int)sizeof(buf) ? remaining : (int)sizeof(buf);
    int r = httpd_req_recv(req, buf, chunk);
    if (r == HTTPD_SOCK_ERR_TIMEOUT && ++timeouts <= MAX_FORM_RECV_TIMEOUTS) {
      continue;
    }
    if (r <= 0) {
      httpd_resp_send_err(req, HTTPD_408_REQ_TIMEOUT, "Request body incomplete");
      return false;
    }
    timeouts = 0;
    body.append(buf, (size_t)r);
    remaining -= r;
  }
  params = parseWwwForm(body);
  return true;
}

static std::vector<KeyValue> readQueryParams(httpd_req_t *req)
{
  size_t len = httpd_req_get_url_query_len(req);
  if (len == 0) {
    return {};
  }
  std::vector<char> query(len + 1, '\0');
  if (httpd_req_get_url_query_str(req, query.data(), query.size()) != ESP_OK) {
    return {};
  }
  return parseWwwForm(std::string(query.data()));
}

static void sendResponse(httpd_req_t *req, const char *status, const char *type, const std::string &body)
{
  httpd_resp_set_status(req, status);
  httpd_resp_set_type(req, type);
  httpd_resp_send(req, body.c_str(), body.length());
}

static void sendHtml(httpd_req_t *req, const std::string &body)
{
  sendResponse(req, "200 OK", "text/html", body);
}

static void sendText(httpd_req_t *req, const char *status, const char *body)
{
  sendResponse(req, status, "text/plain", std::string(body));
}

static void redirect(httpd_req_t *req, const char *location)
{
  httpd_resp_set_status(req, "302 Found");
  httpd_resp_set_hdr(req, "Location", location);
  httpd_resp_send(req, nullptr, 0);
}

// Upper bound for the phase switch to stop charging before a forced restart.
static constexpr uint64_t RESTART_FALLBACK_US = 15000000;

static void scheduleRestart(uint64_t delayUs)
{
  if (s_restart_timer == nullptr) {
    esp_timer_create_args_t args = {};
    args.callback = [](void *) {
      if (s_phase_switch == nullptr) {
        eventLogLockForRestart();
        esp_restart();
      }
      // Let the phase switch stop charging and restart; force it if that hangs.
      if (s_abl && !s_abl->started()) {
        // ABL mode with Modbus off or no network yet: nothing to stop
        eventLogLockForRestart();
        esp_restart();
      } else if (s_abl) {
        s_abl->requestRestart();
      } else {
        s_phase_switch->requestRestart();
      }
      esp_timer_create_args_t fallbackArgs = {};
      fallbackArgs.callback = [](void *) { eventLogLockForRestart(); esp_restart(); };
      fallbackArgs.name = "restart_fallback";
      esp_timer_handle_t fallback = nullptr;
      if (esp_timer_create(&fallbackArgs, &fallback) != ESP_OK
          || esp_timer_start_once(fallback, RESTART_FALLBACK_US) != ESP_OK) {
        eventLogLockForRestart();
        esp_restart();
      }
    };
    args.name = "restart";
    esp_timer_create(&args, &s_restart_timer);
  }
  esp_timer_stop(s_restart_timer);
  esp_timer_start_once(s_restart_timer, delayUs);
}

static bool hasSavedWifiCredentials()
{
  if (wifiNativeHasStoredStaSsid()) {
    return true;
  }
  return s_config ? s_config->getWifiCredsSet() : false;
}

static std::string wifiMacSafe()
{
  if (wifiNativeGetMode() == WIFI_MODE_NULL || !wifiNativeIsStaConnected()) {
    return std::string();
  }
  return wifiNativeStaMacString();
}

static std::string escapeHtml(const std::string &in)
{
  std::string out;
  out.reserve(in.length() + 8);
  for (size_t i = 0; i < in.length(); i++) {
    char c = in[i];
    switch (c) {
      case '&': out += "&amp;"; break;
      case '<': out += "&lt;"; break;
      case '>': out += "&gt;"; break;
      case '"': out += "&quot;"; break;
      case '\'': out += "&#39;"; break;
      default: out += c; break;
    }
  }
  return out;
}

static void sendMinCss(std::string &response)
{
  response += "body{";
  response += "font-family:sans-serif;";
  response += "text-align:center;";
  response += "background:#252525;";
  response += "color:#faffff;";
  response += "}";
  response += "#content{";
  response += "display:inline-block;";
  response += "min-width:340px;";
  response += "}";
  response += "button{";
  response += "width:100%;";
  response += "line-height:2.4rem;";
  response += "background:#1fa3ec;";
  response += "border:0;";
  response += "border-radius:0.3rem;";
  response += "font-size:1.2rem;";
  response += "transition-duration:0.4s;";
  response += "color:#faffff;";
  response += "}";
  response += "button:hover{";
  response += "background:#0e70a4;";
  response += "}";
}

static void sendResponseHeader(std::string &response, const char *title, bool inlineStyle = false)
{
  response += "<!DOCTYPE html><html lang=\"en\"><head><meta charset='utf-8'>";
  response += "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,user-scalable=no\"/>";
  // the model is chosen at boot: the heading names the wallbox in use
  const char *product = s_abl ? "ABL Phase Switch" : "Heidelberg Phase Switch";
  appendf(response, "<title>%s - %s</title>", product, title);
  if (inlineStyle) {
    response += "<style>";
    sendMinCss(response);
    response += "</style>";
  } else {
    response += "<link rel=\"stylesheet\" href=\"style.css\">";
  }
  appendf(response, "</head><body><h2>%s</h2>", product);
  appendf(response, "<h3>%s</h3>", title);
  response += "<div id=\"content\">";
}

static void sendResponseTrailer(std::string &response)
{
  response += "</div></body></html>";
}

static void sendButton(std::string &response, const char *title, const char *action, const char *css = "")
{
  appendf(response,
          "<form method=\"get\" action=\"%s\"><button class=\"%s\">%s</button></form><p></p>",
          action, css, title);
}

static void sendPostButton(std::string &response, const char *title, const char *action)
{
  appendf(response,
          "<form method=\"post\" action=\"%s\"><button type=\"submit\">%s</button></form><p></p>",
          action, title);
}

static void sendTableRow(std::string &response, const char *name, const std::string &value)
{
  appendf(response, "<tr><td>%s:</td><td>%s</td></tr>", name, value.c_str());
}

static void sendTableRow(std::string &response, const char *name, const char *value)
{
  appendf(response, "<tr><td>%s:</td><td>%s</td></tr>", name, value);
}

static void sendTableRow(std::string &response, const char *name, float value)
{
  appendf(response, "<tr><td>%s:</td><td>%.1f</td></tr>", name, value);
}

static void sendTableRow(std::string &response, const char *name, uint32_t value)
{
  appendf(response, "<tr><td>%s:</td><td>%lu</td></tr>", name, (unsigned long)value);
}

static void sendTableRow(std::string &response, const char *name, uint16_t value)
{
  sendTableRow(response, name, (uint32_t)value);
}

// "8962.3 kWh (8962256 Wh)": the rounded value to read, the exact counter to compare
static void sendEnergyRow(std::string &response, const char *name, uint32_t wh)
{
  const uint32_t tenthKwh = (wh + 50) / 100;
  appendf(response, "<tr><td>%s:</td><td>%lu.%lu kWh (%lu Wh)</td></tr>", name,
          (unsigned long)(tenthKwh / 10), (unsigned long)(tenthKwh % 10), (unsigned long)wh);
}

static void sendDebugForm(std::string &response, const std::string &slaveId, const std::string &reg, const std::string &function, const std::string &count)
{
  response += "<form method=\"post\"><table>";
  appendf(response, "<tr><td><label for=\"slave\">Slave ID</label></td><td><input type=\"number\" min=\"0\" max=\"247\" id=\"slave\" name=\"slave\" value=\"%s\"></td></tr>", escapeHtml(slaveId).c_str());
  appendf(response, "<tr><td><label for=\"func\">Function</label></td><td><select id=\"func\" name=\"func\" data-value=\"%s\">", escapeHtml(function).c_str());
  response += "<option value=\"1\">01 Read Coils</option><option value=\"2\">02 Read Discrete Inputs</option><option value=\"3\">03 Read Holding Register</option><option value=\"4\">04 Read Input Register</option></select></td></tr>";
  appendf(response, "<tr><td><label for=\"reg\">Register</label></td><td><input type=\"number\" min=\"0\" max=\"65535\" id=\"reg\" name=\"reg\" value=\"%s\"></td></tr>", escapeHtml(reg).c_str());
  appendf(response, "<tr><td><label for=\"count\">Count</label></td><td><input type=\"number\" min=\"0\" max=\"65535\" id=\"count\" name=\"count\" value=\"%s\"></td></tr>", escapeHtml(count).c_str());
  response += "</table><button class=\"r\">Send</button></form><p></p>";
  response += "<script>(function(){var s=document.querySelectorAll('select[data-value]');for(var i=0;i<s.length;i++){var d=s[i];var o=d.querySelector(\"option[value='\"+d.dataset.value+\"']\");if(o){o.selected=true;}}})();</script>";
}

static esp_err_t handleRootGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /");
  if (wifiNativeGetMode() == WIFI_MODE_AP) {
    redirect(req, "/wifi-setup");
    return ESP_OK;
  }

  std::string body;
  if (s_abl) {
    const std::string state = s_abl->switchText();
    sendResponseHeader(body, state.c_str());
    if (state.find("Running") != std::string::npos) {
      sendPostButton(body, state[0] == '3' ? "Switch to 1P" : "Switch to 3P", state[0] == '3' ? "/1p" : "/3p");
    }
  } else {
  sendResponseHeader(body, s_phase_switch->getState().c_str());
  if (s_phase_switch->canSwitchTo1P()) {
    sendPostButton(body, "Switch to 1P", "/1p");
  }
  if (s_phase_switch->canSwitchTo3P()) {
    sendPostButton(body, "Switch to 3P", "/3p");
  }
  }
  sendButton(body, "Status", "/status");
  sendButton(body, "Config", "/config");
  sendButton(body, "Debug", "/debug");
  sendButton(body, "Firmware update", "/update");
  sendButton(body, "WiFi setup", "/wifi-setup");
  sendButton(body, "WiFi reset", "/wifi", "r");
  sendButton(body, "Reboot", "/reboot", "r");
  sendResponseTrailer(body);
  sendHtml(req, body);
  return ESP_OK;
}

static void sendTableSection(std::string &response, const char *title)
{
  appendf(response, "<tr><td colspan=\"2\"><p></p><b>%s</b></td></tr>", title);
}

// "app0 1280 kB (running), app1 1280 kB": an older partition table has
// smaller slots, which limits the firmware size for OTA
static std::string firmwareSlotsText()
{
  const esp_partition_t *running = esp_ota_get_running_partition();
  const esp_partition_t *next = esp_ota_get_next_update_partition(nullptr);
  std::string text;
  if (running) text += std::string(running->label) + " " + std::to_string(running->size / 1024) + " kB (running)";
  if (next) text += std::string(text.empty() ? "" : ", ") + next->label + " " + std::to_string(next->size / 1024) + " kB";
  return text;
}

static esp_err_t handleStatusGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /status");
  std::string body;
  sendResponseHeader(body, "Status");
  body += "<table>";

  if (s_abl) {
    sendTableSection(body, "Wallbox model");
    sendTableRow(body, "Model", "ABL eMH1 (experimental, wiring variant B: contactor K1 on L2/L3)");
    sendTableSection(body, "Phase switch");
    sendTableRow(body, "State", s_abl->switchText());
    sendTableRow(body, "Safety Fault", s_abl->faultText());
    sendTableRow(body, "Contactor", s_abl->contactorText());
    sendTableRow(body, "Contactor cycles", cycleCounterText());
    sendTableSection(body, "evcc (Modbus ASCII over TCP, port 502)");
    sendTableRow(body, "evcc", s_abl->bridgeText());
    sendTableRow(body, "evcc watchdog", s_abl->evccWatchdogText());
    sendTableRow(body, "Bridge Messages", s_abl->bridgeMessages());
    sendTableRow(body, "Bridge unanswered", s_abl->bridgeErrors());
    sendTableSection(body, "Wallbox (RS485, Modbus ASCII)");
    sendTableRow(body, "Wallbox", s_abl->statusText());
    sendTableRow(body, "Wallbox info", s_abl->infoText());
    sendTableRow(body, "Messages", s_abl->messages());
    sendTableRow(body, "Errors", s_abl->errors());
    sendTableSection(body, "Wallbox values");
    sendTableRow(body, "State", s_abl->stateText());
    sendTableRow(body, "Currents", s_abl->currentsText());
    sendTableRow(body, "Power", s_abl->powerText());
    sendTableRow(body, "Icmax", s_abl->icmaxText());
    sendTableRow(body, "Control pilot", s_abl->cpText());
    sendTableRow(body, "System flags", s_abl->flagsText());
  } else {
  sendTableSection(body, "Phase switch");
  sendTableRow(body, "State", s_phase_switch->getState());
  if (s_phase_switch->getSafetyFaultCode() == 0) {
    sendTableRow(body, "Safety Fault", "none");
  } else {
    char fault[96];
    snprintf(fault, sizeof(fault), "0x%04X: %s", (unsigned int)s_phase_switch->getSafetyFaultCode(),
             s_phase_switch->getSafetyFaultText().c_str());
    sendTableRow(body, "Safety Fault", fault);
  }
  sendTableRow(body, "Phase switches", s_phase_switch->switchStatusText());
  sendTableRow(body, "Contactors", s_phase_switch->contactorText());
  sendTableRow(body, "Contactor cycles", cycleCounterText());

  sendTableSection(body, "evcc (Modbus TCP)");
  sendTableRow(body, "evcc", s_phase_switch->evccStatusText());
  sendTableRow(body, "evcc client", s_phase_switch->evccClientText());
  sendTableRow(body, "Bridge Messages", s_phase_switch->getBridgeMessageCount());
  sendTableRow(body, "Bridge Errors", s_phase_switch->getBridgeErrorCount());

  sendTableSection(body, "Wallbox (RS485)");
  sendTableRow(body, "Wallbox", s_phase_switch->wallboxStatusText());
  sendTableRow(body, "Wallbox history", s_phase_switch->wallboxHistoryText());
  sendTableRow(body, "Wallbox info", s_phase_switch->wallboxInfoText());
  sendTableRow(body, "RTU Messages", s_phase_switch->getRtuMessageCount());
  sendTableRow(body, "RTU Pending Messages", s_phase_switch->getRtuPendingRequestCount());
  sendTableRow(body, "RTU Errors", s_phase_switch->getRtuErrorCount());

  sendTableSection(body, "Wallbox values");
  sendTableRow(body, "Charging State", ChargingState(s_phase_switch->getInputRegister(5)));
  sendTableRow(body, "L1 - Current (A)", s_phase_switch->getInputRegister(6) * 0.1f);
  sendTableRow(body, "L2 - Current (A)", s_phase_switch->getInputRegister(7) * 0.1f);
  sendTableRow(body, "L3 - Current (A)", s_phase_switch->getInputRegister(8) * 0.1f);
  sendTableRow(body, "Voltage L1 (V)", s_phase_switch->getInputRegister(10));
  sendTableRow(body, "Voltage L2 (V)", s_phase_switch->getInputRegister(11));
  sendTableRow(body, "Voltage L3 (V)", s_phase_switch->getInputRegister(12));
  sendTableRow(body, "Power (VA)", s_phase_switch->getInputRegister(14));
  sendEnergyRow(body, "Energy since PowerOn", (uint32_t)s_phase_switch->getInputRegister(15) << 16 | s_phase_switch->getInputRegister(16));
  sendEnergyRow(body, "Energy since Installation", (uint32_t)s_phase_switch->getInputRegister(17) << 16 | s_phase_switch->getInputRegister(18));
  sendTableRow(body, "PCB-Temperatur (C)", s_phase_switch->getInputRegister(9) * 0.1f);
  sendTableRow(body, "extern lock state", s_phase_switch->getInputRegister(13) == 0 ? "locked" : "unlocked");
  char regLayout[16];
  snprintf(regLayout, sizeof(regLayout), "0x%X", (unsigned int)s_phase_switch->getInputRegister(4));
  sendTableRow(body, "Modbus Register-Layouts Version", regLayout);

  sendTableSection(body, "Wallbox settings");
  sendTableRow(body, "ModBus-Master WatchDog Timeout (ms)", s_phase_switch->getHoldingRegister(257));
  sendTableRow(body, "FailSafe Current configuration (A)", s_phase_switch->getHoldingRegister(262) * 0.1f);
  sendTableRow(body, "Maximal current command (A)", s_phase_switch->getHoldingRegister(261) * 0.1f);
  sendTableRow(body, "Remote lock", s_phase_switch->getHoldingRegister(259) == 0 ? "locked" : "unlocked");
  sendTableRow(body, "Standby Function Control", s_phase_switch->getHoldingRegister(258) == 0 ? "enabled" : "disabled");
  }

  sendTableSection(body, "Network");
#ifdef BOARD_DINGTIAN
  sendTableRow(body, "ETH MAC", ethernetGetMacString());
  sendTableRow(body, "ETH IP", ethernetGetIpString());
#endif
  const bool wifiConnected = (wifiNativeGetMode() != WIFI_MODE_NULL) && wifiNativeIsStaConnected();
  const bool wifiCredsSet = hasSavedWifiCredentials();
  sendTableRow(body, "WiFi Credentials", wifiCredsSet ? "set" : "not set");
  sendTableRow(body, "WiFi SSID", wifiConnected ? escapeHtml(wifiNativeStaConnectedSsid()) : std::string());
  sendTableRow(body, "WiFi RSSI", wifiConnected ? std::to_string(wifiNativeStaRssi()) : std::string());
  sendTableRow(body, "WiFi Quality", wifiConnected ? WiFiQuality(wifiNativeStaRssi()) : std::string(""));
  sendTableRow(body, "WiFi MAC", wifiMacSafe());
  sendTableRow(body, "WiFi IP", wifiConnected ? wifiNativeStaIpString() : std::string());
  sendTableRow(body, "Telnet Debug", (s_config->getModbusEnabled() && s_config->getTelnetEnabled()) ? "enabled (port 23)" : "disabled");

  sendTableSection(body, "System");
  sendTableRow(body, "Time", timeStatusText());
  sendTableRow(body, "Version", APP_VERSION);
  sendTableRow(body, "Build time", __DATE__ " " __TIME__);
  sendTableRow(body, "Uptime", Uptime());
  std::string restart = resetReasonText(esp_reset_reason());
  if (s_phase_switch->bootCacheRestored()) restart += ", register cache restored";
  sendTableRow(body, "Last restart", restart);
  const std::string crash = crashInfoText();
  if (!crash.empty()) sendTableRow(body, "Crashes", crash);
  sendTableRow(body, "Firmware slots", firmwareSlotsText());
  char heap[48];
  snprintf(heap, sizeof(heap), "%u kB free, minimum %u kB",
           (unsigned)(esp_get_free_heap_size() / 1024), (unsigned)(esp_get_minimum_free_heap_size() / 1024));
  sendTableRow(body, "Memory", heap);

  sendTableSection(body, "Events");
  body += eventLogHtml();
  body += "</table><p></p>";
  body += "<form method=\"post\" action=\"/events\" onsubmit=\"return confirm('Clear the event log?')\">"
          "<button class=\"r\">Clear event log</button></form><p></p>";

  if (s_config->getModbusEnabled()) {
    body += "<form method=\"post\"><button>Refresh status</button></form><p></p>";
  } else {
    body += "<p class=\"e\">Modbus disabled in config; register update not available.</p>";
  }

  sendButton(body, "Back", "/");
  sendResponseTrailer(body);
  sendHtml(req, body);
  return ESP_OK;
}

static esp_err_t handleStatusPost(httpd_req_t *req)
{
  s_phase_switch->refreshCachedRegisters();
  redirect(req, "/status");
  return ESP_OK;
}

static esp_err_t handleEventsPost(httpd_req_t *req)
{
  dbgln("[webserver] POST /events");
  eventLogClear();
  redirect(req, "/status");
  return ESP_OK;
}

static esp_err_t handleRebootGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /reboot");
  std::string body;
  sendResponseHeader(body, "Really?");
  sendButton(body, "Back", "/");
  body += "<form method=\"post\"><button class=\"r\">Yes, do it!</button></form>";
  sendResponseTrailer(body);
  sendHtml(req, body);
  return ESP_OK;
}

static esp_err_t handleRebootPost(httpd_req_t *req)
{
  dbgln("[webserver] POST /reboot");
  std::string body;
  sendResponseHeader(body, "Reboot");
  body += "<p>Rebooting...</p>";
  sendResponseTrailer(body);
  sendHtml(req, body);
  eventLog(EventType::RestartRequested, (uint8_t)RestartSource::WebPage);
  scheduleRestart(250000);
  return ESP_OK;
}

static esp_err_t handleConfigGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /config");
  auto query = readQueryParams(req);
  const std::string err = findParam(query, "err");
  bool hostnameInvalid = err == "hostname";
  bool ipInvalid = err == "ip";
  bool ntpInvalid = err == "ntp";
  bool sdInvalid = err == "sd";
  bool saveFailed = err == "save";

  std::string body;
  sendResponseHeader(body, "Config");
  if (saveFailed) {
    body += "<p class=\"e\">Nicht alle Einstellungen konnten gespeichert werden, es gelten die angezeigten Werte (siehe Ereignisprotokoll).</p>";
  }
  if (ipInvalid) {
    body += "<p class=\"e\">Ungueltige statische IP-Konfiguration (IP, Gateway, Netmask und optional DNS muessen gueltige IPv4-Adressen sein).</p>";
  }
  if (err == "model") {
    body += "<p class=\"e\">Ungueltiges Wallbox-Modell oder ABL-Geraete-ID (1-16).</p>";
  }
  body += "<form method=\"post\"><table>";
  {
    const uint32_t model = s_config->getWallboxModel();
    appendf(body, "<tr><td><label for=\"wbmodel\">Wallbox model</label></td><td><select id=\"wbmodel\" name=\"wbmodel\">"
                  "<option value=\"heidelberg\"%s>Heidelberg Energy Control</option>"
                  "<option value=\"abl\"%s>ABL eMH1 (experimental)</option></select>",
            model == Config::WALLBOX_HEIDELBERG ? " selected" : "", model == Config::WALLBOX_ABL_EMH1 ? " selected" : "");
    const bool active = (s_abl != nullptr) == (model == Config::WALLBOX_ABL_EMH1);
    body += active ? "<span style=\"margin-left:0.6em;font-size:0.9em;opacity:0.8;\">wirkt nach einem Neustart</span>"
                   : "<span class=\"e\" style=\"margin-left:0.6em;\">noch nicht aktiv: Neustart noetig</span>";
    body += "</td></tr>";
    appendf(body, "<tr><td><label for=\"ablid\">ABL device ID</label></td><td><input type=\"number\" min=\"1\" max=\"16\" id=\"ablid\" name=\"ablid\" value=\"%lu\"></td></tr>",
            (unsigned long)s_config->getAblDeviceId());
  }
  appendf(body, "<tr><td><label for=\"sd\">Phase switch delay (ms)</label></td><td><input type=\"number\" min=\"%lu\" max=\"%lu\" id=\"sd\" name=\"sd\" value=\"%lu\">", (unsigned long)Config::MIN_SWITCH_DELAY_MS, (unsigned long)Config::MAX_SWITCH_DELAY_MS, (unsigned long)s_config->getSwitchDelay());
  if (sdInvalid) {
    body += "<span class=\"e\" style=\"margin-left:0.6em;\">Ungueltige Verzoegerung (1000-600000 ms)</span>";
  }
  body += "</td></tr>";

  appendf(body, "<tr><td><label for=\"hostname\">Hostname</label></td><td><input type=\"text\" id=\"hostname\" name=\"hostname\" value=\"%s\">", escapeHtml(s_config->getHostname()).c_str());
  if (hostnameInvalid) {
    body += "<span class=\"e\" style=\"margin-left:0.6em;\">Ungueltiger Hostname (1-32 Zeichen, A-Z, 0-9, '-'; kein '-' am Anfang/Ende)</span>";
  }
  body += "</td></tr>";

  appendf(body, "<tr><td><label for=\"ntp\">NTP server</label></td><td><input type=\"text\" id=\"ntp\" name=\"ntp\" value=\"%s\" placeholder=\"pool.ntp.org\">", escapeHtml(s_config->getNtpServer()).c_str());
  if (ntpInvalid) {
    body += "<span class=\"e\" style=\"margin-left:0.6em;\">Ungueltiger NTP-Server (Hostname oder IPv4-Adresse, leer = pool.ntp.org)</span>";
  }
  body += "</td></tr>";

  appendf(body, "<tr><td><label>WiFi mode</label></td><td><label><input type=\"radio\" name=\"wifimode\" value=\"dhcp\" %s> DHCP</label><label><input type=\"radio\" name=\"wifimode\" value=\"static\" %s> Static</label></td></tr>",
          s_config->getWifiDhcp() ? "checked" : "", s_config->getWifiDhcp() ? "" : "checked");
  appendf(body, "<tr class=\"wifi-static\"><td><label for=\"wifiip\">WiFi IP</label></td><td><input type=\"text\" id=\"wifiip\" name=\"wifiip\" value=\"%s\"></td></tr>", escapeHtml(s_config->getWifiIp()).c_str());
  appendf(body, "<tr class=\"wifi-static\"><td><label for=\"wifigw\">WiFi Gateway</label></td><td><input type=\"text\" id=\"wifigw\" name=\"wifigw\" value=\"%s\"></td></tr>", escapeHtml(s_config->getWifiGw()).c_str());
  appendf(body, "<tr class=\"wifi-static\"><td><label for=\"wifimask\">WiFi Netmask</label></td><td><input type=\"text\" id=\"wifimask\" name=\"wifimask\" value=\"%s\"></td></tr>", escapeHtml(s_config->getWifiMask()).c_str());
  appendf(body, "<tr class=\"wifi-static\"><td><label for=\"wifidns1\">WiFi DNS 1</label></td><td><input type=\"text\" id=\"wifidns1\" name=\"wifidns1\" value=\"%s\"></td></tr>", escapeHtml(s_config->getWifiDns1()).c_str());
  appendf(body, "<tr class=\"wifi-static\"><td><label for=\"wifidns2\">WiFi DNS 2</label></td><td><input type=\"text\" id=\"wifidns2\" name=\"wifidns2\" value=\"%s\"></td></tr>", escapeHtml(s_config->getWifiDns2()).c_str());

#ifdef BOARD_DINGTIAN
  appendf(body, "<tr><td><label>Ethernet mode</label></td><td><label><input type=\"radio\" name=\"ethmode\" value=\"dhcp\" %s> DHCP</label><label><input type=\"radio\" name=\"ethmode\" value=\"static\" %s> Static</label></td></tr>",
          s_config->getEthDhcp() ? "checked" : "", s_config->getEthDhcp() ? "" : "checked");
  appendf(body, "<tr class=\"eth-static\"><td><label for=\"ethip\">Ethernet IP</label></td><td><input type=\"text\" id=\"ethip\" name=\"ethip\" value=\"%s\"></td></tr>", escapeHtml(s_config->getEthIp()).c_str());
  appendf(body, "<tr class=\"eth-static\"><td><label for=\"ethgw\">Ethernet Gateway</label></td><td><input type=\"text\" id=\"ethgw\" name=\"ethgw\" value=\"%s\"></td></tr>", escapeHtml(s_config->getEthGw()).c_str());
  appendf(body, "<tr class=\"eth-static\"><td><label for=\"ethmask\">Ethernet Netmask</label></td><td><input type=\"text\" id=\"ethmask\" name=\"ethmask\" value=\"%s\"></td></tr>", escapeHtml(s_config->getEthMask()).c_str());
  appendf(body, "<tr class=\"eth-static\"><td><label for=\"ethdns1\">Ethernet DNS 1</label></td><td><input type=\"text\" id=\"ethdns1\" name=\"ethdns1\" value=\"%s\"></td></tr>", escapeHtml(s_config->getEthDns1()).c_str());
  appendf(body, "<tr class=\"eth-static\"><td><label for=\"ethdns2\">Ethernet DNS 2</label></td><td><input type=\"text\" id=\"ethdns2\" name=\"ethdns2\" value=\"%s\"></td></tr>", escapeHtml(s_config->getEthDns2()).c_str());
#endif

  body += "</table><p></p>";
  body += "<label><input type=\"checkbox\" name=\"modbus\" value=\"1\" ";
  body += s_config->getModbusEnabled() ? "checked" : "";
  body += "> Modbus/RS485 aktiv</label>";
  body += "<br><label><input type=\"checkbox\" id=\"telnet\" name=\"telnet\" value=\"1\" ";
  if (s_config->getModbusEnabled() && s_config->getTelnetEnabled()) {
    body += "checked ";
  }
  body += "> Telnet-Debug aktiv (Port 23)</label>";
  body += "<p style=\"font-size:0.9em;opacity:0.8;\">Hinweis: Statische IP-Einstellungen werden nach einem Reboot aktiv.</p>";
  body += "<script>function toggleRows(g,s){var r=document.getElementsByClassName(g+'-static');for(var i=0;i<r.length;i++){r[i].style.display=s?'table-row':'none';}}";
  body += "function updateDebugOptions(){var m=document.querySelector('input[name=\\\"modbus\\\"]');var t=document.getElementById('telnet');var on=!!(m&&m.checked);if(t){t.disabled=!on;if(!on){t.checked=false;}}}";
  body += "function updateNetMode(){var w=document.querySelector('input[name=\\\"wifimode\\\"]:checked');var e=document.querySelector('input[name=\\\"ethmode\\\"]:checked');toggleRows('wifi',w&&w.value==='static');if(e){toggleRows('eth',e.value==='static');}}";
  body += "var radios=document.querySelectorAll('input[name=\\\"wifimode\\\"],input[name=\\\"ethmode\\\"]');for(var i=0;i<radios.length;i++){radios[i].addEventListener('change',updateNetMode);}var m=document.querySelector('input[name=\\\"modbus\\\"]');if(m){m.addEventListener('change',updateDebugOptions);}updateNetMode();updateDebugOptions();</script>";
  body += "<button class=\"r\">Save</button></form><p></p>";

  // own form: the start values are not part of the settings above
  {
    const CycleBase base = cycleCounterBase();
    body += "<form method=\"post\" action=\"/cycles\"><p><b>Contactor cycles: start values</b></p>";
    body += "<p style=\"font-size:0.9em;opacity:0.8;\">Schaltspiele vor dem Zaehlbeginn (v1.2.0), z. B. geschaetzt. "
            "Sie werden auf der Statusseite zu den gezaehlten addiert; die Zaehler selbst bleiben unveraendert.</p>";
    if (err == "cycles") {
      appendf(body, "<p class=\"e\">Ungueltiger Startwert (0-%lu).</p>", (unsigned long)CYCLE_BASE_MAX);
    }
    body += "<table>";
    const struct { const char *id; const char *label; uint32_t value; } rows[] = {
      {"c1p", "1p contactor on", base.on1p},
      {"c3p", "3p contactor on", base.on3p},
      {"csw", "Phase switches", base.switches},
    };
    for (const auto &row : rows) {
      appendf(body, "<tr><td><label for=\"%s\">%s</label></td><td><input type=\"number\" min=\"0\" max=\"%lu\" "
                    "id=\"%s\" name=\"%s\" value=\"%lu\"></td></tr>",
              row.id, row.label, (unsigned long)CYCLE_BASE_MAX, row.id, row.id, (unsigned long)row.value);
    }
    appendf(body, "</table><p style=\"font-size:0.9em;opacity:0.8;\">Gezaehlt bisher inkl. Startwerten: %s</p>",
            cycleCounterText().c_str());
    body += "<button class=\"r\">Save start values</button></form><p></p>";
  }
  sendButton(body, "Back", "/");
  sendResponseTrailer(body);
  sendHtml(req, body);
  return ESP_OK;
}

static bool parseCycleBase(const std::vector<KeyValue> &params, const char *key, uint32_t &out)
{
  if (!hasParam(params, key)) return false;
  const std::string text = findParam(params, key);
  char *end = nullptr;
  const unsigned long value = strtoul(text.c_str(), &end, 10);
  if (text.empty() || text.size() > 8 || text[0] < '0' || text[0] > '9' || *end != '\0' || value > CYCLE_BASE_MAX) {
    return false;
  }
  out = (uint32_t)value;
  return true;
}

static esp_err_t handleCyclesPost(httpd_req_t *req)
{
  dbgln("[webserver] POST /cycles");
  std::vector<KeyValue> params;
  if (!readForm(req, params)) return ESP_FAIL; // closes the connection
  CycleBase base;
  if (!parseCycleBase(params, "c1p", base.on1p) || !parseCycleBase(params, "c3p", base.on3p)
      || !parseCycleBase(params, "csw", base.switches)) {
    redirect(req, "/config?err=cycles");
    return ESP_OK;
  }
  const CycleBase before = cycleCounterBase();
  const bool ok = cycleCounterSetBase(base);
  const CycleBase now = cycleCounterBase();
  if (now.on1p != before.on1p) eventLog(EventType::CycleBaseSet, 1, 0, 0, now.on1p);
  if (now.on3p != before.on3p) eventLog(EventType::CycleBaseSet, 3, 0, 0, now.on3p);
  if (now.switches != before.switches) eventLog(EventType::CycleBaseSet, 0, 0, 0, now.switches);
  redirect(req, ok ? "/config" : "/config?err=save");
  return ESP_OK;
}

static esp_err_t handleConfigPost(httpd_req_t *req)
{
  dbgln("[webserver] POST /config");
  std::vector<KeyValue> params;
  if (!readForm(req, params)) return ESP_FAIL; // closes the connection

  // Check everything first: an error must not leave half the form saved.
  const bool hasDelay = hasParam(params, "sd");
  uint32_t delay = 0;
  if (hasDelay) {
    const std::string text = findParam(params, "sd");
    char *end = nullptr;
    const unsigned long value = strtoul(text.c_str(), &end, 10);
    if (text.empty() || text[0] == '-' || *end != '\0' || value > UINT32_MAX
        || !Config::isSwitchDelayValid((uint32_t)value)) {
      redirect(req, "/config?err=sd");
      return ESP_OK;
    }
    delay = (uint32_t)value;
  }

  const bool hasModel = hasParam(params, "wbmodel");
  const std::string modelText = findParam(params, "wbmodel");
  uint32_t model = Config::WALLBOX_HEIDELBERG;
  if (hasModel) {
    if (modelText == "heidelberg") {
      model = Config::WALLBOX_HEIDELBERG;
    } else if (modelText == "abl") {
      model = Config::WALLBOX_ABL_EMH1;
    } else {
      redirect(req, "/config?err=model");
      return ESP_OK;
    }
  }
  const bool hasAblId = hasParam(params, "ablid");
  uint32_t ablId = 1;
  if (hasAblId) {
    const std::string text = findParam(params, "ablid");
    char *end = nullptr;
    const unsigned long value = strtoul(text.c_str(), &end, 10);
    if (text.empty() || text.size() > 2 || text[0] == '-' || *end != '\0' || !Config::isAblDeviceIdValid((uint32_t)value)) {
      redirect(req, "/config?err=model");
      return ESP_OK;
    }
    ablId = (uint32_t)value;
  }

  const bool hasHostname = hasParam(params, "hostname");
  const std::string hostname = findParam(params, "hostname");
  if (hasHostname && !Config::isHostnameValid(hostname)) {
    redirect(req, "/config?err=hostname");
    return ESP_OK;
  }

  const bool hasNtp = hasParam(params, "ntp");
  const std::string ntp = findParam(params, "ntp");
  if (hasNtp && !Config::isNtpServerValid(ntp)) {
    redirect(req, "/config?err=ntp");
    return ESP_OK;
  }

  // With DHCP the address fields are saved as well, so they must be empty
  // or an address there too: arbitrary text would end up in the NVS, and a
  // value NVS refuses (4000 bytes and more) restarts the board.
  auto addressesOk = [&params](std::initializer_list<const char *> keys) {
    for (const char *key : keys) {
      if (!Config::isIpv4Valid(findParam(params, key), true)) return false;
    }
    return true;
  };
  if (!addressesOk({"wifiip", "wifigw", "wifimask", "wifidns1", "wifidns2"})
#ifdef BOARD_DINGTIAN
      || !addressesOk({"ethip", "ethgw", "ethmask", "ethdns1", "ethdns2"})
#endif
      ) {
    redirect(req, "/config?err=ip");
    return ESP_OK;
  }
  const bool wifiDhcp = hasParam(params, "wifimode") ? (findParam(params, "wifimode") == "dhcp") : s_config->getWifiDhcp();
  if (!wifiDhcp) {
    if (!Config::isIpv4Valid(findParam(params, "wifiip", s_config->getWifiIp()))
        || !Config::isIpv4Valid(findParam(params, "wifigw", s_config->getWifiGw()))
        || !Config::isIpv4Valid(findParam(params, "wifimask", s_config->getWifiMask()))
        || !Config::isIpv4Valid(findParam(params, "wifidns1", s_config->getWifiDns1()), true)
        || !Config::isIpv4Valid(findParam(params, "wifidns2", s_config->getWifiDns2()), true)) {
      redirect(req, "/config?err=ip");
      return ESP_OK;
    }
  }
#ifdef BOARD_DINGTIAN
  const bool ethDhcp = hasParam(params, "ethmode") ? (findParam(params, "ethmode") == "dhcp") : s_config->getEthDhcp();
  if (!ethDhcp) {
    if (!Config::isIpv4Valid(findParam(params, "ethip", s_config->getEthIp()))
        || !Config::isIpv4Valid(findParam(params, "ethgw", s_config->getEthGw()))
        || !Config::isIpv4Valid(findParam(params, "ethmask", s_config->getEthMask()))
        || !Config::isIpv4Valid(findParam(params, "ethdns1", s_config->getEthDns1()), true)
        || !Config::isIpv4Valid(findParam(params, "ethdns2", s_config->getEthDns2()), true)) {
      redirect(req, "/config?err=ip");
      return ESP_OK;
    }
  }
#endif

  // all checks passed: apply; a failed save keeps the old value
  bool saved = true;
  if (hasModel) saved &= s_config->setWallboxModel(model);
  if (hasAblId) saved &= s_config->setAblDeviceId(ablId);
  if (hasDelay) {
    saved &= s_config->setSwitchDelay(delay);
    s_phase_switch->setSwitchDelay(s_config->getSwitchDelay());
    if (s_abl) s_abl->setSwitchDelay(s_config->getSwitchDelay());
    dbgln("[webserver] saved switch delay");
  }
  if (hasHostname) {
    saved &= s_config->setHostname(hostname);
    if (s_config->getHostname().length() > 0) {
      wifiNativeSetHostname(s_config->getHostname().c_str());
#ifdef BOARD_DINGTIAN
      ethernetSetHostname(s_config->getHostname().c_str());
#endif
    }
  }
  if (hasNtp) {
    saved &= s_config->setNtpServer(ntp);
    timeSyncSetServer(s_config->getNtpServer());
  }

  if (hasParam(params, "wifimode")) {
    saved &= s_config->setWifiDhcp(wifiDhcp);
  }
  if (hasParam(params, "wifiip")) saved &= s_config->setWifiIp(std::string(findParam(params, "wifiip").c_str()));
  if (hasParam(params, "wifigw")) saved &= s_config->setWifiGw(std::string(findParam(params, "wifigw").c_str()));
  if (hasParam(params, "wifimask")) saved &= s_config->setWifiMask(std::string(findParam(params, "wifimask").c_str()));
  if (hasParam(params, "wifidns1")) saved &= s_config->setWifiDns1(std::string(findParam(params, "wifidns1").c_str()));
  if (hasParam(params, "wifidns2")) saved &= s_config->setWifiDns2(std::string(findParam(params, "wifidns2").c_str()));

#ifdef BOARD_DINGTIAN
  if (hasParam(params, "ethmode")) {
    saved &= s_config->setEthDhcp(ethDhcp);
  }
  if (hasParam(params, "ethip")) saved &= s_config->setEthIp(std::string(findParam(params, "ethip").c_str()));
  if (hasParam(params, "ethgw")) saved &= s_config->setEthGw(std::string(findParam(params, "ethgw").c_str()));
  if (hasParam(params, "ethmask")) saved &= s_config->setEthMask(std::string(findParam(params, "ethmask").c_str()));
  if (hasParam(params, "ethdns1")) saved &= s_config->setEthDns1(std::string(findParam(params, "ethdns1").c_str()));
  if (hasParam(params, "ethdns2")) saved &= s_config->setEthDns2(std::string(findParam(params, "ethdns2").c_str()));

  if (s_config->getEthDhcp()) {
    ethernetConfigureDhcp();
  } else {
    ethernetConfigureStatic(s_config->getEthIp().c_str(),
                            s_config->getEthGw().c_str(),
                            s_config->getEthMask().c_str(),
                            s_config->getEthDns1().c_str(),
                            s_config->getEthDns2().c_str());
  }
#endif

  const bool modbusEnabled = hasParam(params, "modbus");
  saved &= s_config->setModbusEnabled(modbusEnabled);
  saved &= s_config->setTelnetEnabled(modbusEnabled && hasParam(params, "telnet"));
  redirect(req, saved ? "/" : "/config?err=save");
  return ESP_OK;
}

static esp_err_t handle1pPost(httpd_req_t *req)
{
  dbgln("[webserver] POST /1p");
  if (s_abl) {
    s_abl->requestPhases(1, (uint8_t)SwitchSource::WebPage);
  } else {
    s_phase_switch->switchTo1P();
  }
  redirect(req, "/");
  return ESP_OK;
}

static esp_err_t handle3pPost(httpd_req_t *req)
{
  dbgln("[webserver] POST /3p");
  if (s_abl) {
    s_abl->requestPhases(3, (uint8_t)SwitchSource::WebPage);
  } else {
    s_phase_switch->switchTo3P();
  }
  redirect(req, "/");
  return ESP_OK;
}

static esp_err_t handleDebugGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /debug");
  std::string body;
  sendResponseHeader(body, "Debug");
  sendDebugForm(body, "1", "1", "3", "1");
  sendButton(body, "Back", "/");
  sendResponseTrailer(body);
  sendHtml(req, body);
  return ESP_OK;
}

static esp_err_t handleDebugPost(httpd_req_t *req)
{
  dbgln("[webserver] POST /debug");
  std::vector<KeyValue> params;
  if (!readForm(req, params)) return ESP_FAIL; // closes the connection
  std::string slaveId = findParam(params, "slave", "1");
  std::string reg = findParam(params, "reg", "1");
  std::string func = findParam(params, "func", "3");
  std::string count = findParam(params, "count", "1");

  std::string body;
  sendResponseHeader(body, "Debug");
  body += "<pre>Direct RTU requests via Web UI are currently disabled in the native version.</pre>";

  sendDebugForm(body, slaveId, reg, func, count);
  sendButton(body, "Back", "/");
  sendResponseTrailer(body);
  sendHtml(req, body);
  return ESP_OK;
}

static esp_err_t handleUpdateGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /update");
  std::string body;
  sendResponseHeader(body, "Firmware Update");
  // status C2 or derating: the car is charging, the update interrupts it
  const uint16_t status = s_phase_switch ? s_phase_switch->getInputRegister(5) : 0;
  const bool charging = s_abl ? s_abl->isCharging() : (status == 7 || status == 8);
  if (charging) body += "<p class=\"e\">The car is charging: the update restarts the board and interrupts charging briefly.</p>";
  body += "<form id=\"ota\"><input type=\"file\" id=\"file\" required/><p></p><button class=\"r\" type=\"submit\">Upload</button></form><p id=\"msg\"></p>";
  body += std::string("<script>var charging=") + (charging ? "true" : "false") + ";";
  body += "document.getElementById('ota').addEventListener('submit',async function(e){e.preventDefault();var f=document.getElementById('file').files[0];if(!f)return;if(charging&&!confirm('The car is charging. Update anyway?'))return;document.getElementById('msg').textContent='Uploading...';var r=await fetch('/update?name='+encodeURIComponent(f.name),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:f});document.getElementById('msg').textContent=await r.text();});</script>";
  sendButton(body, "Back", "/");
  sendResponseTrailer(body);
  sendHtml(req, body);
  return ESP_OK;
}

static esp_err_t handleUpdatePost(httpd_req_t *req)
{
  dbgln("[webserver] POST /update");
  auto query = readQueryParams(req);
  std::string filename = findParam(query, "name", "firmware.bin");
  if (filename == "filesystem") {
    sendText(req, "400 Bad Request", "Filesystem OTA not supported");
    return ESP_OK;
  }

  const esp_partition_t *updatePartition = esp_ota_get_next_update_partition(nullptr);
  if (updatePartition == nullptr) {
    sendText(req, "400 Bad Request", "OTA could not begin");
    return ESP_OK;
  }
  // Boards with an older partition table have smaller slots; refuse before
  // erasing anything.
  if (req->content_len > updatePartition->size) {
    char text[96];
    snprintf(text, sizeof(text), "OTA image too large: %u kB, update slot %s has %u kB",
             (unsigned)(req->content_len / 1024), updatePartition->label, (unsigned)(updatePartition->size / 1024));
    sendText(req, "400 Bad Request", text);
    return ESP_OK;
  }
  // Erasing the partition in esp_ota_begin() already stalls Modbus RTU.
  // The upload either ends in a restart or fails; on failure evcc is served
  // by the wallbox again.
  if (s_phase_switch) s_phase_switch->setUpdateInProgress(true);
  struct UpdateGuard {
    bool done = false;
    ~UpdateGuard() { if (!done && s_phase_switch) s_phase_switch->setUpdateInProgress(false); }
  } guard;
  // From here evcc is served from the cache, but a request already on its
  // way to the wallbox would time out while the erase stalls the RTU master
  // (evcc sees exception 4): let it finish first, at most 1.5 s.
  // A bridge task that decided for the wallbox just before the flag was set
  // has not counted its request yet: wait once before looking.
  for (int i = 0; i < 30 && s_phase_switch; i++) {
    vTaskDelay(pdMS_TO_TICKS(50));
    if (s_phase_switch->getRtuPendingRequestCount() == 0) break;
  }
  esp_ota_handle_t otaHandle = 0;
  if (esp_ota_begin(updatePartition, OTA_SIZE_UNKNOWN, &otaHandle) != ESP_OK) {
    sendText(req, "400 Bad Request", "OTA could not begin");
    return ESP_OK;
  }

  int remaining = req->content_len;
  uint8_t buf[1024];
  // A client that vanishes without closing the connection (WiFi gone,
  // laptop asleep) must not block the web server and evcc's writes
  // forever: give up after 30 s without data (6 x recv_wait_timeout).
  int timeouts = 0;
  while (remaining > 0) {
    int readLen = remaining < (int)sizeof(buf) ? remaining : (int)sizeof(buf);
    int r = httpd_req_recv(req, (char *)buf, readLen);
    if (r == HTTPD_SOCK_ERR_TIMEOUT) {
      if (++timeouts <= 6) continue;
      esp_ota_abort(otaHandle);
      httpd_resp_send_err(req, HTTPD_408_REQ_TIMEOUT, "OTA upload stalled, aborted");
      return ESP_FAIL; // close the connection instead of draining the rest
    }
    timeouts = 0;
    if (r <= 0) {
      esp_ota_abort(otaHandle);
      sendText(req, "400 Bad Request", "OTA read failed");
      return ESP_OK;
    }
    const esp_err_t err = esp_ota_write(otaHandle, buf, (size_t)r);
    if (err != ESP_OK) {
      esp_ota_abort(otaHandle);
      std::string text = std::string("OTA could not write data: ") + esp_err_to_name(err);
      sendText(req, "400 Bad Request", text.c_str());
      return ESP_OK;
    }
    remaining -= r;
  }

  if (esp_ota_end(otaHandle) != ESP_OK) {
    sendText(req, "400 Bad Request", "Could not end OTA");
    return ESP_OK;
  }
  if (esp_ota_set_boot_partition(updatePartition) != ESP_OK) {
    sendText(req, "400 Bad Request", "Could not end OTA");
    return ESP_OK;
  }

  guard.done = true;
  sendText(req, "200 OK", "Update successful. Rebooting...");
  eventLog(EventType::RestartRequested, (uint8_t)RestartSource::FirmwareUpdate);
  scheduleRestart(500000);
  return ESP_OK;
}

static esp_err_t handleWifiGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /wifi");
  std::string body;
  sendResponseHeader(body, "WiFi reset");
  body += "<p class=\"e\">This will delete the stored WiFi config<br/>and restart the ESP in AP mode.<br/> Are you sure?</p>";
  sendButton(body, "Back", "/");
  body += "<p></p><form method=\"post\"><button class=\"r\">Yes, do it!</button></form>";
  sendResponseTrailer(body);
  sendHtml(req, body);
  return ESP_OK;
}

static esp_err_t handleWifiPost(httpd_req_t *req)
{
  dbgln("[webserver] POST /wifi");
  if (!s_config->setWifiResetPending(true)) {
    sendText(req, "500 Internal Server Error", "Could not save the WiFi reset, nothing changed (see event log)");
    return ESP_OK;
  }
  s_config->setWifiCredsSet(false); // the boot clears it as well
  dbgln("[webserver] scheduled wifi config erase on next boot");

  std::string body;
  sendResponseHeader(body, "WiFi reset");
  body += "<p>WiFi config will be erased after reboot. Rebooting...</p>";
  sendResponseTrailer(body);
  sendHtml(req, body);
  eventLog(EventType::RestartRequested, (uint8_t)RestartSource::WifiSettings);
  scheduleRestart(300000);
  return ESP_OK;
}

static esp_err_t handleWifiSetupGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /wifi-setup");
  auto query = readQueryParams(req);
  bool doScan = s_wifi_scan_requested || hasParam(query, "scan");
  s_wifi_scan_requested = false;

  std::vector<WifiScanEntry> scanResults;
  int found = -1;
  if (doScan) {
    found = wifiNativeScan(&scanResults);
  }

  std::string body;
  sendResponseHeader(body, "WiFi setup");

#ifdef BOARD_DINGTIAN
  bool ethActive = ethernetHasLink() || ethernetHasIp();
#else
  bool ethActive = false;
#endif

  if (ethActive) {
    body += "<p style=\"color: #d9534f; font-weight: bold; margin: 10px 0;\">WLAN ist deaktiviert, da eine aktive LAN-Verbindung besteht.<br>(WiFi is disabled because an active LAN link is present.)</p>";
  }

  body += "<form method=\"post\"><table>";
  body += "<tr><td><label for=\"ssid_pick\">Gefundene WLANs</label></td><td><select id=\"ssid_pick\" onchange=\"if(this.value){document.getElementById('ssid').value=this.value;}\"";
  if (ethActive) body += " disabled";
  body += ">";
  body += "<option value=\"\">-- WLAN auswaehlen --</option>";

  if (!doScan) {
    body += "<option value=\"\">Noch nicht gescannt</option>";
  } else if (found > 0) {
    for (int i = 0; i < found; i++) {
      std::string ssid = scanResults[i].ssid;
      if (ssid.empty()) {
        continue;
      }
      std::string safe = escapeHtml(ssid);
      appendf(body, "<option value=\"%s\">%s (%d dBm)</option>", safe.c_str(), safe.c_str(), (int)scanResults[i].rssi);
    }
  } else if (found == 0) {
    body += "<option value=\"\">Keine WLANs gefunden</option>";
  } else {
    body += "<option value=\"\">Scan fehlgeschlagen</option>";
  }

  body += "</select></td></tr>";
  body += "<tr><td><label for=\"ssid\">WiFi SSID</label></td><td><input type=\"text\" id=\"ssid\" name=\"ssid\" required";
  if (ethActive) body += " disabled";
  body += "></td></tr>";
  body += "<tr><td><label for=\"pass\">WiFi Password</label></td><td><input type=\"password\" id=\"pass\" name=\"pass\"";
  if (ethActive) body += " disabled";
  body += "></td></tr>";
  body += "</table><p></p><button class=\"r\"";
  if (ethActive) body += " disabled style=\"opacity: 0.5; cursor: not-allowed;\"";
  body += ">Save</button></form><p></p>";

  if (ethActive) {
    appendf(body, "<form method=\"get\" action=\"/wifi-scan\"><button class=\"\" disabled style=\"opacity: 0.5; cursor: not-allowed;\">%s</button></form><p></p>", "WLAN scannen");
  } else {
    sendButton(body, "WLAN scannen", "/wifi-scan");
  }
  sendButton(body, "Back", "/");
  sendResponseTrailer(body);
  sendHtml(req, body);
  return ESP_OK;
}

static esp_err_t handleWifiScanGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /wifi-scan");
  s_wifi_scan_requested = true;
  redirect(req, "/wifi-setup");
  return ESP_OK;
}

static esp_err_t handleWifiSetupPost(httpd_req_t *req)
{
  dbgln("[webserver] POST /wifi-setup");
  std::vector<KeyValue> params;
  if (!readForm(req, params)) return ESP_FAIL; // closes the connection
  std::string ssid = findParam(params, "ssid");
  std::string pass = findParam(params, "pass");
  auto first = ssid.find_first_not_of(" \t\r\n");
  auto last = ssid.find_last_not_of(" \t\r\n");
  if (first == std::string::npos) {
    redirect(req, "/wifi-setup");
    return ESP_OK;
  }
  ssid = ssid.substr(first, last - first + 1);

  s_config->setWifiCredsSet(true);
  wifiNativeEnsureStaMode();
  if (s_config->getHostname().length() > 0) {
    wifiNativeSetHostname(s_config->getHostname().c_str());
  }

  if (!wifiNativeSetStaCredentials(ssid, pass)) {
    sendText(req, "500 Internal Server Error", "Failed to save WiFi credentials");
    return ESP_OK;
  }

  if (s_config->getWifiDhcp()) {
    if (!wifiNativeSetStaDhcp()) {
      sendText(req, "500 Internal Server Error", "Failed to apply DHCP config");
      return ESP_OK;
    }
  } else {
    if (!wifiNativeSetStaStatic(std::string(s_config->getWifiIp().c_str()),
                                std::string(s_config->getWifiGw().c_str()),
                                std::string(s_config->getWifiMask().c_str()),
                                std::string(s_config->getWifiDns1().c_str()),
                                std::string(s_config->getWifiDns2().c_str()))) {
      sendText(req, "400 Bad Request", "Invalid static IP config");
      return ESP_OK;
    }
  }

  std::string body;
  sendResponseHeader(body, "WiFi setup");
  body += "<p>Saved. Rebooting...</p>";
  sendResponseTrailer(body);
  sendHtml(req, body);
  eventLog(EventType::RestartRequested, (uint8_t)RestartSource::WifiSettings);
  scheduleRestart(300000);
  return ESP_OK;
}

static esp_err_t handleFaviconGet(httpd_req_t *req)
{
  dbgln("[webserver] GET /favicon.ico");
  httpd_resp_set_status(req, "204 No Content");
  httpd_resp_send(req, nullptr, 0);
  return ESP_OK;
}

static esp_err_t handleStyleGet(httpd_req_t *req)
{
  char etag[64] = {0};
  if (httpd_req_get_hdr_value_str(req, "If-None-Match", etag, sizeof(etag)) == ESP_OK) {
    if (std::string(etag) == std::string(ETAG)) {
      httpd_resp_set_status(req, "304 Not Modified");
      httpd_resp_send(req, nullptr, 0);
      return ESP_OK;
    }
  }

  dbgln("[webserver] GET /style.css");
  std::string body;
  sendMinCss(body);
  body += "button.r{background:#d43535;}";
  body += "button.r:hover{background:#931f1f;}";
  body += "table{text-align:left;width:100%;}";
  body += "input{width:100%;}";
  body += ".e{color:red;}";
  body += "pre{text-align:left;}";

  httpd_resp_set_status(req, "200 OK");
  httpd_resp_set_type(req, "text/css");
  httpd_resp_set_hdr(req, "ETag", ETAG);
  httpd_resp_send(req, body.c_str(), body.length());
  return ESP_OK;
}

static esp_err_t handle404(httpd_req_t *req, httpd_err_code_t)
{
  dbg("[webserver] request to ");
  dbg(req->uri);
  dbgln(" not found");
  sendText(req, "404 Not Found", "404");
  return ESP_OK;
}

void setupPages(PhaseSwitch *phaseSwitch, Config *config)
{
  s_phase_switch = phaseSwitch;
  s_config = config;

  if (s_server != nullptr) {
    httpd_stop(s_server);
    s_server = nullptr;
  }

  httpd_config_t serverConfig = HTTPD_DEFAULT_CONFIG();
  serverConfig.server_port = 80;
  serverConfig.max_uri_handlers = 24;
  serverConfig.stack_size = 12288;
  // Idle keep-alive connections from open browser tabs must not lock out
  // new ones: when all sockets are taken, the oldest one is closed.
  serverConfig.lru_purge_enable = true;

  if (httpd_start(&s_server, &serverConfig) != ESP_OK) {
    dbgln("[webserver] httpd_start failed");
    return;
  }

  auto registerUri = [](const char *uri, httpd_method_t method, esp_err_t (*handler)(httpd_req_t *)) {
    httpd_uri_t route = {};
    route.uri = uri;
    route.method = method;
    route.handler = handler;
    route.user_ctx = nullptr;
    return httpd_register_uri_handler(s_server, &route);
  };

  registerUri("/", HTTP_GET, handleRootGet);
  registerUri("/status", HTTP_GET, handleStatusGet);
  registerUri("/status", HTTP_POST, handleStatusPost);
  registerUri("/events", HTTP_POST, handleEventsPost);
  registerUri("/reboot", HTTP_GET, handleRebootGet);
  registerUri("/reboot", HTTP_POST, handleRebootPost);
  registerUri("/config", HTTP_GET, handleConfigGet);
  registerUri("/config", HTTP_POST, handleConfigPost);
  registerUri("/cycles", HTTP_POST, handleCyclesPost);
  registerUri("/1p", HTTP_POST, handle1pPost);
  registerUri("/3p", HTTP_POST, handle3pPost);
  registerUri("/debug", HTTP_GET, handleDebugGet);
  registerUri("/debug", HTTP_POST, handleDebugPost);
  registerUri("/update", HTTP_GET, handleUpdateGet);
  registerUri("/update", HTTP_POST, handleUpdatePost);
  registerUri("/wifi", HTTP_GET, handleWifiGet);
  registerUri("/wifi", HTTP_POST, handleWifiPost);
  registerUri("/wifi-setup", HTTP_GET, handleWifiSetupGet);
  registerUri("/wifi-setup", HTTP_POST, handleWifiSetupPost);
  registerUri("/wifi-scan", HTTP_GET, handleWifiScanGet);
  registerUri("/favicon.ico", HTTP_GET, handleFaviconGet);
  registerUri("/style.css", HTTP_GET, handleStyleGet);

  httpd_register_err_handler(s_server, HTTPD_404_NOT_FOUND, handle404);
}

std::string WiFiQuality(int rssiValue)
{
  switch (rssiValue)
  {
      case -30 ... 0: return "Amazing";
      case -67 ... -31: return "Very Good";
      case -70 ... -68: return "Okay";
      case -80 ... -71: return "Not Good";
      default: return "Unusable";
  }
}

std::string ChargingState(uint16_t state){
  switch(state){
    case 2: return "A1";
    case 3: return "A2";
    case 4: return "B1";
    case 5: return "B2";
    case 6: return "C1";
    case 7: return "C2";
    case 8: return "derating";
    case 9: return "E";
    case 10: return "F";
    case 11: return "ERR";
      default: return std::to_string(state);
  }
}

std::string Uptime(){
  char buffer[9];
  snprintf(buffer, sizeof(buffer), "%02lu:%02lu:%02lu", uptime::getHours(), uptime::getMinutes(), uptime::getSeconds());
  auto result = std::string(buffer);
  if (uptime::getDays() > 0){
    result = std::to_string(uptime::getDays()) + "." + result;
  }
  return result;
}
