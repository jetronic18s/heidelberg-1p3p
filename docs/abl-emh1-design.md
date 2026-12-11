# ABL eMH1 support: design

Status: implemented and tested up to the car test with K1 (proposal
2026-11-18, car test 2026-12-11). Measurements and evcc driver details are in
`docs/abl-emh1.md`. Goal: the ESP32 phase switch works with an ABL eMH1 as a
second wallbox type, evcc users keep evcc's stock `abl` driver (plus a small
patch for phase switching, like for the Heidelberg), and the Heidelberg path
of v1.2.0 stays as it is.

## Overview

```
evcc (abl driver, modbus: rs485tcpip)
   │  Modbus ASCII frames over a plain TCP socket (":...LRC\r\n" / ">...LRC\r\n")
   ▼
ESP32  ── ASCII bridge (TCP 502) ── cache / virtual phase register 0x0036
   │
   │  own Modbus ASCII master, 38400 8E1, UART0 + RS485 DE pin
   ▼
ABL eMH1 (device ID 1)
```

## 0. Wiring: L2/L3 contactor (variant B)

Inside the eMH1: supply → RCD (4-pole) → ABL contactor (3-pole, welding
detection ISH01 as auxiliary switch) → current transformers → type 2 socket.
The control electronics run from L1/N.

Two topologies:

- **A) as for the Heidelberg:** a 1p and a 3p contactor in front of the box,
  interlocked; while switching both are off, so the box loses power and
  reboots on every switch. After the reboot it would release a connected car
  with its default Icmax (B1→B2 after power cycle is enabled), unless 0x002C
  is set to "stop in B1 after power cycle".
- **B) L2/L3 contactor (preferred for the eMH1):** a 2-pole contactor with an
  auxiliary contact in a control box next to the wallbox, on L2 and L3 of the
  wallbox supply, in front of the wallbox's RCD (decided 2026-11-18: the
  wallbox stays unchanged, the supply is looped through terminals in the
  control box). Earlier idea: inside the box between RCD and ABL contactor.
  L1/N and the box electronics stay powered, the box does not reboot, and the
  contactor only switches while the ABL contactor is open (no load). The
  table box already runs on L1 only without complaint. Needs one relay and
  one feedback input; the second relay stays free. The contactor must carry
  the full charging current (16 A for 11 kW, 32 A for 22 kW). An ABB 2-pole
  contactor with auxiliary contact is 26 mm wide and fits next to the
  existing devices. Modifying the box is work for a qualified electrician.

The firmware gets a "contactor topology" setting: A (two interlocked
contactors, as today) or B (one L2/L3 contactor). Heidelberg keeps A.

ESP32 and power supply for B: inside the box if there is room (Dingtian
board ~9 × 7 cm plus a 1-module 12 V DIN supply), or in a small enclosure
next to the box with the coil, auxiliary contact and RS485 through a cable
gland. The 12 V on X10 of the ABL board (mentioned by jrv/esphome-abl-emh1)
is not used until its spare capacity is known.

## 1. evcc ↔ ESP32: ASCII over TCP

evcc's `abl` driver always speaks ASCII. With `modbus: rs485tcpip` it uses
`NewASCIIOverTCP`: the same text frames as on RS485, over a plain TCP socket,
no MBAP header. evcc's ASCII client accepts `:` and `>` as start character.

Proposal:
- In ABL mode the TCP server on port 502 speaks **ASCII over TCP** instead of
  Modbus TCP. evcc config: `type: template`, `template: abl`,
  `modbus: rs485tcpip`, `host: <esp>`, `port: 502`, `id: 1`. (Modbus TCP
  clients cannot use the box anyway: it only has ASCII registers.)
- Framing: collect bytes up to `\r\n`, a line must start with `:`, hex pairs,
  LRC must match, otherwise drop silently (like the box). Max line length
  ~ 2 × (7 + 2 × 2 × 8) chars. Idle/stalled client handling and the client
  limit (3) as for Modbus TCP today.
- Answers start with `>` like the box.
- Reads of known blocks are answered **from the cache** (exact block and
  count only, otherwise no answer, like the box): 0x0001/2, 0x0003/1,
  0x0004/1, 0x0006/2, 0x000F/5, 0x0015/5, 0x002E/5, 0x0033/3, 0x0050/8. evcc
  sends every frame twice; both get the cached answer, so the double reads
  cost nothing on RS485.
- Writes (0x0005, 0x0014, and the rest that the box accepts) are forwarded to
  the box and the box's answer is returned; while a phase switch runs they
  are held back (see 3).
- Unknown reads: forward once to the box (exact count), cache nothing. This
  keeps diagnostics like `evcc charger --diagnose` working.

Alternative (rejected): evcc speaks Modbus TCP to the ESP32 and the ESP32
translates (aterjung's fork does this). That changes the stock driver's
protocol and every eMH1 user's config. ASCII over TCP also serves other
existing clients: the Home Assistant integration matfroh/abl_emh1_modbus
talks ASCII over serial or plain TCP.

## 2. ESP32 ↔ eMH1: own ASCII master

esp-modbus 2.1.4 has an ASCII mode, but its frame check accepts only `:` as
start character (`lib/esp-modbus/modbus/mb_transports/ascii/ascii_lrc.c:81`),
so every `>` answer of the eMH1 would be dropped. Using it would mean another
local patch on a path we do not otherwise test.

Proposal: a small own master `src/abl_bus.cpp` (~200 lines):
- `uart_driver_install` on UART0, 38400 8E1, `UART_MODE_RS485_HALF_DUPLEX`
  with `PIN_RS485_DE`, like `beginModbus()` does today, but without
  esp-modbus. In ABL mode esp-modbus is not started at all; in Heidelberg
  mode `abl_bus` is not started.
- `esp_err_t ablRead(uint16_t reg, uint16_t count, uint8_t *payload, size_t &len)`
  and `esp_err_t ablWrite(uint16_t reg, uint16_t value)`: build the frame,
  flush RX, send, read until `\r\n` or timeout (200 ms; answers take 11–28
  ms), check start char, device ID, function, LRC, length, echoed register.
- Serialized by the existing `FifoMutex` (`_rtuMutex`), so the main loop, the
  bridge and the web page queue fairly, as today.
- **Sleep:** the main loop polls every 1–2 s, so the box never reaches the
  10 s sleep. As a guard, a request after more than 5 s without traffic is
  preceded by a read of 0x0003. One retry on "no answer" for reads; writes
  are retried once only if the box did not answer at all.
- Icmax writes are verified by reading 0x000F (word 3) back; on a mismatch
  the write is repeated (once seen on the test box: acknowledged, but the old
  value still read back).
- Late answers: an answer that arrives after the timeout is discarded at the
  next request (RX flush), and the echoed register number in the first data
  byte must match the request, which the RTU path cannot check.

## 3. Phase switching with the eMH1

The existing state machine (`State` in `include/switch.h`) stays; only the
wallbox-specific actions differ:

| State | Heidelberg today | eMH1 |
|---|---|---|
| SwitchPhases → WaitingForZero | write max current 0 | write Icmax `03E8` (evcc's own "disable"), remember evcc's last Icmax |
| WaitingForZero → ConfirmedZero | L1–3 current 0 | 0x002E: state not C2/C3/C4 and all currents ≤ 0.5 A for 1 s (order L3/L2/L1, confirmed with a car). `03E8` on all phases means no measurement, not 0 A: then, as for a box without meter (0x0001 bit 5 = 0), a fixed wait of 5 s after the last C state |
| ConfirmedZero → WaitingForOff | lock via remote lock | write state `E0E0` (outlet disabled) as second barrier; the ABL contactor is open |
| WaitingForOff → ConfirmedOff | both contactors off, feedback | B: nothing to switch off (box stays on); A: both off |
| ConfirmedOff → SwitchedOn | contactor for the new phase count on | B: L2/L3 contactor on (3p) or off (1p), check its feedback; A: as today, then wait for the box to answer after its reboot |
| SwitchedOn → Delay | voltages check | contactor feedback only (the eMH1 measures no voltage; CP/PP in 0x0015 do not show phases) |
| Unlocking → Running | release lock, restore current | `A1A1`, then Icmax = evcc's last value (or the value evcc wrote during the switch) |

During a switch the ESP32 answers evcc from the cache with the **last state
before the switch** (C2 or B2, never E0), because evcc's `Status()` writes
`A1A1` when it sees E0 and would release the outlet in the middle of the
switch. evcc's writes to 0x0014 are held and applied at the end, like
`_currentWrittenDuringSwitch`; writes to 0x0005 are dropped while switching.
After the release the box passes A1 before the car is seen again (B1/B2);
for 10 s after a switch that started in B or C the ESP32 still shows the
state before the switch instead of that A1, otherwise evcc logs "car
disconnected", resets the mode and starts a new session (car test
2026-12-11).

Restart (`Restarting`): write Icmax `03E8` and `E0E0` before the restart.
After boot the ESP32 writes `03E8` and keeps it until evcc writes a current;
it does not write `A1A1` itself. The box stays in E0 until evcc's `Status()`
sees E0 and releases it with `A1A1` (seen with the real box and K1,
2026-12-11). Without evcc the box stays locked, which changes nothing since
Icmax is off anyway.
In ABL mode the bus starts right after the GPIO setup, before the network
(LAN link wait, WiFi): after a power failure of box and ESP32 together the
ESP32 must take over before the box's 16 A default reaches the car.

## 4. Phases for evcc: virtual register 0x0036

aterjung's experimental fork (zivillian/heidelberg-1p3p#11, evcc branch
`aterjung/evcc:abl-phaseswitch`) already uses **0x0036** with the plain value
1 or 3. The real eMH1 does not answer 0x0036 (checked, also 0x0040, 0x0041,
0x0044, 0x0048, 0x0060), so the ESP32 can own it. Same address and value
format keep both evcc patches interchangeable:

```
read : :010300360001C5          → >0103020003F7       (value = phases, 1 or 3)
write: :011000360001020003B3     → >011000360001B8     (value 1 or 3; anything else: no answer)
```

Minimal evcc patch in `charger/abl.go` (same pattern as the Heidelberg patch):
- In `NewABLeMH`: `b, err := wb.get(0x36, 1)`; if `err == nil` and the value
  is 1 or 3, add `implement.PhaseSwitcher(wb.phases1p3p)` and
  `implement.PhaseGetter(wb.getPhases)`. On a box without the ESP32 both
  reads time out once at startup (2 × timeout) and nothing changes. (aterjung's
  patch only adds the switcher when the box has a current sensor; that should
  not depend on it.)
- `phases1p3p(p)`: `wb.set(0x36, uint16(p))`. evcc sends it twice; the ESP32
  treats a second request for the same phases as a no-op.
- `getPhases()`: `wb.get(0x36, 1)`.
- Unlike aterjung's fork, the connection stays ASCII (stock behaviour); no
  switch to Modbus TCP.

## 5. Failsafe

The test box has its upstream timeout disabled (0x0001 bit 6 = 0): without a
master it keeps the last current. Proposal: the ESP32 watchdog
(`checkEvccWatchdog()`) writes Icmax `03E8` (or the configured failsafe
current, if ≥ 6 A) when evcc is silent for the configured time, and logs it,
as for the Heidelberg. evcc's next write restores the current.

Enabling the box's own timeout via 0x002C needs state E2 and changes the
box's stored setup; leave it out of the first version. Known limit: if the
ESP32 itself hangs, the box keeps the last current. The task watchdog does
not restart it (`CONFIG_ESP_TASK_WDT_PANIC` is off and the ABL task is not
subscribed); only a crash or power cycle does, and then the board sets
`03E8` as soon as the box answers. Enabling the box's upstream timeout would
cover this; to be decided.

## 6. Config, status page, events

- Config: model selection "Heidelberg Energy Control" (default) / "ABL eMH1",
  ABL device ID (1–16). Changing the model needs a restart; the status page
  and the bridge follow the model.
- Status page in ABL mode: state (text), EV connected, Icmax/Ic in A, Ict
  L1–L3 (fixed order), CP voltage, firmware, hardware, serial, current meter
  yes/no, upstream timeout on/off, RS485 errors and outages as today.
- Event log, cycle counters, crash info: unchanged, shared.
- Heidelberg path: wallbox-specific code moves behind a small interface
  (`poll()`, `stopCharging()`, `isZero()`, `lockOutlet()`, `release()`,
  `restoreCurrent()`, `bridge`) with the Heidelberg implementation moved
  verbatim; the full bench suite (36 tests) must pass unchanged before any
  ABL code lands on top.

## 7. Bench

There is no EV simulator, so charging can only be tested with the bench
simulator (or a car on the real box).

- Simulator: an `abl` mode next to the Heidelberg one: Modbus ASCII 38400
  8E1, `>` answers, exact block counts, no answer on errors, 10 s sleep,
  registers from `docs/abl-emh1.md`, states A1/B1/B2/C2/E0 with simulated
  car (connect, charge with current = min(Icmax, car max), currents in
  L3/L2/L1 order), Icmax `03E8` stops charging after a delay, `E0E0`/`A1A1`.
- evcc on the bench with `template: abl`, `modbus: rs485tcpip` against the
  ESP32 (the bench build has the sponsor check disabled).
- Reuse: tests for switching, restart, OTA, power loss, evcc timeout,
  watchdog, cache during a switch. New: ASCII bridge framing (bad LRC,
  partial lines, double frames, unknown registers), register 0x0036 read and
  write, E0 never visible to evcc during a switch, held Icmax write, sleep
  guard, box without meter.

## 8. Plan (small commits, risky parts first)

All steps done (step 7: car test with K1 on 2026-12-11).

1. `abl_bus`: ASCII master + wallbox type config + polling + status page
   (read-only). Test against the real box on the table.
2. ASCII bridge on 502 in ABL mode, forwarding + cache. Test: bench evcc with
   the stock `abl` driver (`rs485tcpip`) against the real box: status A1,
   enable/disable, Icmax.
3. Simulator `abl` mode + bench tests for 1 and 2.
4. Refactor: Heidelberg-specific steps behind the interface; full bench suite
   unchanged.
5. eMH1 implementation of the switch steps + virtual register 0x0036 + evcc
   patch; bench tests with the simulator; then the real box without a car
   (contactors switch, E0/A1, Icmax restored).
6. Failsafe, restart path, events; bench tests.
7. Real box with a car (needs a proper installation).

## Open questions (real box or car)

Answered by the car test of 2026-11-18 (`docs/abl-emh1.md`):

- Stop with Icmax `03E8`: state B2 within 1 s, the current is 0.1 A after
  2-4 s (never exactly 0; "no current" = at most 0.5 A).
- `E0E0` while charging: E0 at once and the current gone within 1 s, i.e.
  the box breaks the load with its contactor. So E0 only after the current
  is at most 0.5 A: switch, restart and fault all do 03E8 first.
- `A1A1` after E0 with a car: B1, B2 after 4 s, C2 after 5 s, full current
  after about 9 s, no replugging. A switch while charging takes about
  3 s stop + 1 s + switch delay (20 s recommended, as for the Heidelberg) +
  9 s.
- After a restart of its own the box is back on its 16 A default and a car
  charges with it at once: the board restores Icmax within 1 s of the box's
  return and sets 03E8 after its own boot until evcc sets a current.

Answered 2026-12-11 (K1 in the control box, three-phase supply, no car):
the eMH1 accepts L2/L3 coming and going while powered. 57 switches plus a
restart in 3P, the box always back in A1 with system flags 0000, no F
state, no bus error.

Still open:

- The box's own contactor has an auxiliary contact (NC: open while the
  contactor is on), but the box's controller uses it already (checked
  2026-11-19), so it must not be shared. Only a second auxiliary contact
  clipped onto that contactor (if its type allows one) could tell the
  ESP32 on I1 that the box's contactor is really open before K1 switches.
  Until then the ESP32 relies on the E0 state the box reports plus zero
  current.

Answered by the car test of 2026-12-11 (K1, three-phase, car charging):

- Switch under load via evcc: 1P to 3P in 33 s, 3P to 1P in 35 s
  (current 0 about 2 s after 03E8, E0, K1 1 s later, 20 s delay, `A1A1`,
  current again about 8 s later), no replugging: the car takes E0 → A1
  with a phase change like without one. A 1P charge flows on L1, the
  third current in 0x002E (order L3/L2/L1 confirmed); evcc detects 1p
  and 3p from the currents.
- Board restart while charging 3 x 6 A: 03E8, current 0.3 A after 1.8 s,
  E0, then the restart drops K1 without current. Back in 1P, evcc
  released the box and later switched back to 3P.
- Only the box off (its RCD tripped while charging): the box first reports
  F11 "unintended opened contact" and answers on for about 10 s, then goes
  silent. When it is back (16 A, A1) the ESP32 writes evcc's 6 A 65 ms
  after the first answer, before the car is seen (B1 1.6 s later).
  After the RCD trip the box lost its phase current meter: state C3,
  system flags 0040, currents 03E8, while the car drew 4 kW, so evcc saw
  0 W. Only a full power cycle of the box brought the meter back. Since
  then currents 03E8 on all phases count as "no measurement", not 0 A
  (the fixed wait after the last C state applies before E0).
- Box and ESP32 off together (supply off for 30 s): with the bus started
  after the network (5 s LAN link wait plus WiFi) the ESP32 came about 17 s
  after the box, and the car charged with 9.9 A on the box's 16 A default
  before 03E8. Since then the ABL bus starts right after the GPIO setup,
  before the network: the ESP32 polls before the box is back, and wrote
  03E8 180 ms after the box's first answer, before the car was seen; no
  current flowed.

Known limit: after a restart of the ESP32 (reboot, OTA, power failure) with
a car plugged in, evcc may log "car disconnected" once (the box passes E0 →
A1 and the ESP32 does not know a car was there); evcc then resets the
mode to its default and starts a new session. Persisting "car present"
like the register cache could hide it; not done.
