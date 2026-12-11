# v2.0.0 – draft release notes

Draft for the GitHub release text. The car test with K1 is done
(2026-12-11). Before publishing: put in the link to the evcc patch and
remove this paragraph.

Suggested tag message:

> v2.0.0: ABL eMH1 support (experimental, contactor K1 on L2/L3), contactor
> cycle start values, start page state line with countdown for both models,
> debug page removed, WiFi reset moved to WiFi setup

---

## Highlights

**ABL eMH1 (experimental).** Besides the Heidelberg Energy Control the board
can now drive an ABL eMH1 (EVCC2/EVCC3 controller, firmware 4.1). The box
stays unchanged; a 2-pole contactor K1 next to it switches L2/L3 (variant B,
wiring plan in `docs/abl-emh1-wiring.pdf`). Before every switch the board
stops charging, locks the box (E0) and switches K1 only without current;
afterwards the box resumes without replugging. evcc talks Modbus ASCII over
TCP on port 502 with the normal `abl` charger; for 1p/3p switching evcc
needs the patch from jetronic18s/evcc (link). Select the model under
*Config → Wallbox model*; without a selection everything stays Heidelberg.

**For Heidelberg users nothing changes in operation.** Update from v1.2.0 by
OTA as usual; settings, counters and the event log are kept.

## New
- ABL eMH1 support: own Modbus ASCII master, ASCII-over-TCP bridge for evcc,
  phase switching with K1 (feedback on I2), evcc watchdog (charging current
  off after 60 s without evcc), charging stopped before a restart or OTA.
- ABL status page: wallbox state, currents, estimated charging power,
  control pilot, box info, bus statistics; start page state line with the
  switch delay countdown, fault code and warnings.
- Contactor cycle start values under *Config*: boxes that switched before
  v1.2.0 can add their earlier cycles; every change goes to the event log.
- Page heading follows the model ("Heidelberg Phase Switch" / "ABL Phase
  Switch").

## Changed
- The debug page is gone (it only reported that direct RTU requests are
  disabled). Registers are on the status page, Telnet shows the flow,
  single registers can be read on port 502.
- *WiFi reset* moved from the start page to the bottom of *WiFi setup* as
  *Delete WiFi credentials*; it deletes only SSID and password.

## Tested
- Heidelberg: full bench suite 37/37 on this version.
- ABL: 20 bench tests with a simulator, 2 h random test (box silent or
  restarting, lost writes, evcc and board restarts, power loss, bridge
  flood), switching on a real box (web page, without contactor), car test
  1p directly at the box.
- ABL with K1, three-phase supply and a car (2026-12-11): 1p ↔ 3p under
  load by evcc (about 35 s per switch, no replugging) and by web page, PV
  control down to charging off, restart of the board while charging 3p
  (charging stopped and box locked before K1 drops), the box's RCD tripped
  while charging, and a power failure of box and board together (charging
  current off 180 ms after the box answers, before the car charges).
  Without a car: 57 switches plus restarts in 3p, contactor faults
  (feedback wire off, K1 pressed by hand, coil supply off), 2 h soak.

## Known limits (ABL)
- After a restart of the board with a car plugged in, evcc may log "car
  disconnected" once and start a new session.
- After its RCD tripped the box loses its phase current measurement until
  it is fully powered off once; evcc then sees 0 W.
- Switching by web page only makes sense with evcc's phases fixed to 1 or
  3; on "auto" evcc switches back.

## Update
- OTA: web interface → *Firmware update* → `heidelberg-1p3p-v2.0.0.bin`.
- An ABL setup additionally needs the K1 wiring, *Config → Wallbox model =
  ABL eMH1* and the patched evcc.
