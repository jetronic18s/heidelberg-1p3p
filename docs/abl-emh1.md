# ABL eMH1: Modbus ASCII interface

Notes for supporting the ABL eMH1 (charge controller "EVCC2/3") next to the
Heidelberg Energy Control. Sources: the ABL document "EVCC2/3 API subset for
external applications" (05 0015 20 Rev. B), evcc's driver `charger/abl.go`
(evcc 0.319.0), and tests on a real box (2026-11-18, see below).

## Bus settings

| Setting | Value |
|---|---|
| Interface | RS485, 38400 Bd, 8E1 (reg 0x0003 confirms it) |
| Protocol | **Modbus ASCII**, not RTU: `:` + hex + LRC + CRLF; answers start with `>` |
| Functions | 0x03 read, 0x10 write. Nothing else. |
| Device ID | 1 (default), 0 = broadcast for some writes |
| Answer time | 11–28 ms measured |

On an error the box mostly gives **no answer at all** (wrong LRC or parity,
unknown function, unreadable register, wrong register count). Only a failed
write answers with exception `>0190046B`.

### Register count must match exactly

Every register block has a fixed size. Reading it with another count gets no
answer: 0x0001 works with 2 registers, not with 1; 0x000F only with 5.

### The box falls asleep after about 10 s

After 10 s or more without traffic the box ignores the first request; the
next one is answered at once (measured: always answered up to 9 s idle, never
at 11 s, 10 s mixed). This is probably state E3 "bus idle". evcc therefore
sends every read and every write twice. A master that polls at least every
few seconds never sees it; before a write after a pause, send one read first.

## Registers

| Reg | Count | R/W | Content |
|---|---|---|---|
| 0x0001 | 2 | R | answer reg, hardware, device ID, firmware major/minor, config bits (CS resistor, upstream timeout, phase current meter, RDC-MD, socket, welding detection, enable input) |
| 0x0003 | 1 | R | Modbus settings: baud, parity, stop bits |
| 0x0004 | 1 | R | **not in the datasheet**: `04` + state byte (e.g. `04A1`). evcc reads the state here. |
| 0x0005 | 1 | W | modify state: `E0E0` outlet disabled, `A1A1` back to A1 (from E0 or E2), `E2E2` setup mode, `5A5A` reset, `F1F1`, `3838` |
| 0x0006 | 2 | R | system flags: state machine pointer, upstream timeout F4/F14, B1→B2 / A1→B1 / E0→A1 disabled, upstream communication lost, imbalance, temperature, meter failed, overcurrent level |
| 0x000F | 5 | R | **not in the datasheet**: `0F3F`, then 4 duty-cycle words: box limit, configured limit, **Icmax** as written to 0x0014, effective Ic (naming from [1]). Measured: at 6 A words 3 and 4 are `0064`; after a disable word 3 is `03E8` and word 4 shows the **default** (`010B`), not the last current. 0x002E then also shows the default duty (26.7 %), at least in A1. evcc's `Enabled()` reads word 3. |
| 0x0014 | 1 | W | Icmax as PWM duty cycle in 0.1 % (`0x0050`…`0x03E8`); `0x03E8` (100 %) = no current allowed. **Not readable** on firmware 4.1, although the datasheet shows a read. |
| 0x0015 | 5 | R | **not in the datasheet**: `15` + state, CP+ voltage, CP− voltage, PP value, a temperature-like value [1]. CP in units of 4.25 mV: `0ADA` = 11.8 V in state A (test box: `15A1 0ADA 0000 0000 08D3`). |
| 0x002C | 1 | W | device ID, upstream timeout on/off, B1→B2 after power cycle; only in state E2 |
| 0x002E | 5 | R | answer reg, state, EV connected (UCP ≤ 10 V), duty reduced, EN1/EN2, duty cycle Ic (0.1 %), then three currents in 0.1 A (`03E8` = no meter or state A; `0001` seen for an unused phase). **Order L3, L2, L1** according to [1] and [2]; evcc reverses them too. |
| 0x0033 | 3 | R | short form: EV connected, state, Ict1..3 in 1 A (`64` = n/a) |
| 0x0050 | 8 | R | `5000` + serial number as ASCII |

Not readable on the test box: 0x0002 (alone), 0x0014, 0x0015 with 1 or 3 registers, 0x0009 and 0x000D (1 or 3; [1] lists them with 3).

Current ↔ duty cycle (IEC 61851, 6–51 A): duty = I / 0.6 A per %, so the
register value is `I / 0.06`: 6 A = `0x0064` (10.0 %), 16 A = `0x010A`/`0x010B`
(26.6/26.7 %). Special values of 0x0014 reported in [1]: 0–49 error, 50–79
give 5 % PWM (stopped the charge of an e-up), 80–99 are raised to 100,
`03E8` (1000) pauses charging until a new value is written. Checked on the
test box: `0010` → exception `>0190046B`; `0040` accepted, 0x000F word 3
shows `0040`, PWM in 0x002E 5.0 %; `0055` accepted, word 3 `0055`, PWM
10.0 %. So 0x000F shows the value as written, 0x002E the PWM actually used.
Above the box limit (2026-11-18, 20 A = `014D` written to the 16 A test box)
the write is acknowledged, but word 3 shows the limit `010B`: values above
the limit are stored as the limit (word 1).
`A1A1` is also accepted (OK, no change) when the outlet is already in A1.

States: A1 waiting for EV, B1 EV asks for charging, B2 EV may charge, C2
charging, C3/C4 charging with reduced current, E0 outlet disabled, E1
production test, E2 setup mode, E3 bus idle, F1…F11 errors (see datasheet
3.4; evcc maps F10 = `0xFA`, F11 = `0xFB`).

### Datasheet errata

Two answer examples in section 1.3 have a wrong LRC (values edited, LRC not):
`>01030A2EC3810A006400640000` needs `AE` (not `1F`), `>0103063380C30A0A00`
needs `6C` (not `EC`). All other examples check out.

## Other projects

- [1] raibisch/ESP32_ABL, `doc/knowhow.txt`: notes collected in the
  GoingElectric forum (thread f=34&t=38749). Also: idle LED blinks every 5 s,
  after the first command every 2–3 s; the interface falls asleep "after some
  tens of seconds"; firmware 5.0 answers 0x0001 with `014150BE`. RJ45 of the
  ABL data cable: pins 1/2 RS485 A/B "control", 3 ground; pins 7/8 A/B
  "meter", 5 ground. 120 Ω termination at both ends. The app sends every
  command twice and polls every 10 s (more than 60 s lets the box sleep).
  eMH1 11 kW built after Q2/2021 has **no phase current sensor** (0x0001
  bit 5 = 0).
- [2] jrv/esphome-abl-emh1: ESPHome component. Reads 0x002E and 0x000F
  (word 3 compared with `03E8` for "charging allowed"), sets 0x0014 with
  `floor(I / 0.06)`, enables/disables with `A1A1`/`E0E0`. Ground of the ESP
  connected to X10 GND on the eMH1 board to reduce noise.

Neither project switches phases.

## How evcc drives the eMH1 (`charger/abl.go`, 0.319.0)

- Template `abl`: `modbus: rs485`, 38400 8E1, ID 1, **sponsorship required**.
  The box must be set to "Standalone eMH" with the ABL Configuration
  Software, otherwise it waits in B for a group master.
- Connection: always **Modbus ASCII**. With a serial device it talks ASCII on
  RS485; with a `uri` (`modbus: rs485tcpip`) it sends **ASCII frames over a
  plain TCP socket** (`NewASCIIOverTCP`), not Modbus TCP.
- Every read and write is sent twice (wake-up, see above); the first result
  is ignored.
- Start: reads 0x0001 (2); bit 5 of the last byte (phase current meter)
  enables power and phase currents. Reads 0x0006 (2) and warns if B1→B2 is
  disabled.
- `Status()`: reads 0x0004 (1). High nibble of the state byte gives A/B/C.
  **If the state is E0, evcc writes `A1A1` and reports B**, to re-enable the
  outlet after a wake-up. Other E/F states are an error (`invalid status`).
- `Enabled()`: reads 0x000F (5), takes the word at byte 6 (`& 0x0FFF`);
  enabled unless it is `0x03E8`.
- `Enable(false)`: writes 0x0014 = `0x03E8`. `Enable(true)`: writes the last
  current again. evcc never uses E0 to stop charging.
- `MaxCurrent(I)`: I ≥ 6 A, writes 0x0014 = `I / 0.06` (16 A → `0x010A`).
- Currents: reads 0x002E (5), words 2..4 in 0.1 A, `03E8` or `1` → 0; evcc
  returns them **in reverse order** (Ict3 as L1).
- `WakeUp()`: `E0E0`, 3 s, `A1A1` (to wake a sleeping car).
- No phase switching support: `abl.go` has no `Phases1p3p`.

## Consequences for the ESP32 firmware

- evcc users with an eMH1 already run the stock `abl` driver. The most
  compatible bridge is **ASCII over TCP**: the ESP32 listens on a TCP port,
  takes the ASCII frames from evcc and forwards them to RS485 (or answers
  from its cache), so evcc can use `modbus: rs485tcpip` with `host`/`port`.
- Phase switching needs evcc to know about the switch, like the Heidelberg
  patch does. To be designed: a virtual register for phases in the ASCII
  path, or a separate Modbus TCP port for the switch.
- During a phase switch the ESP32 locks the box (`E0E0` or Icmax `03E8`).
  evcc resets E0 to A1 on its next status read, so while switching the
  ESP32 must answer evcc's reads of 0x0004/0x000F/0x002E from its cache and
  hold back evcc's writes, as it does for the Heidelberg.
- Upstream timeout is **off** on the test box (0x0001 bit 6 = 0): if evcc or
  the ESP32 stops, the box keeps the last current. The ESP32 has to apply a
  failsafe itself (Icmax `03E8` after the evcc timeout), or the timeout is
  enabled via 0x002C (needs state E2; to be decided).
- The ESP32 polls more often than every 10 s, so the box never sleeps; an
  extra read before a write after a pause costs ~15 ms.

## Test log (real box, 2026-11-18, bench FTDI adapter, no EV)

Box: type 1W1121 "Stand alone", 230/400 V 16 A (11 kW), made 2022-04-06,
pcba 160307, firmware 4.1, socket with CS resistor, phase current meter
(despite [1]'s note that 11 kW boxes after Q2/2021 have none), RDC-MD,
welding detection, upstream timeout off, serial 10191156 (rating plate and
register 0x0050 agree).

| Test | Frame | Answer | Result |
|---|---|---|---|
| Icmax 6 A | `:01100014000102006474` | `>011000140001DA` | duty 26.7 % → 10.0 % |
| Icmax 16 A | `:01100014000102010BCC` | `>011000140001DA` | back to 26.7 % |
| E0 | `:01100005000102E0E027` | `>011000050001E9` | A1 → E0 at once |
| A1 | `:01100005000102A1A1A5` | `>011000050001E9` | E0 → A1 at once |
| Icmax off | 0x0014 = `03E8` | OK | 0x000F word 3 = `03E8`; duty in A1 unchanged |

Power cycle (2026-11-18, box on a switchable plug, 15 s off, twice): the
box answers again **5.4 s** after power-on. Icmax set to 6 A before is lost:
0x000F shows `010B` (the 16 A default) after the start. 0x0006 reads
`06 80 00 00` for the first seconds, then `06 02 00 00` again.

Once, 0x000F still showed the old Icmax right after a write the box had
acknowledged; in the repeat it showed the new value after 0.2 s. A master
should read 0x000F back after writing Icmax and write again on a mismatch.

### With a car (2026-11-18, 1-phase supply via a Tasmota plug as reference meter)

`bench/abl_car_test.py` directly on the USB adapter, no ESP32; log and CSV in
`../evcc_testbench/abl/car-2026-11-18.*`.

| Test | Result |
|---|---|
| power cycle of the box before the test | Icmax back to 16 A: the car charged at 16 A as soon as it was plugged in (a master must re-write Icmax after the box restarts) |
| Icmax 03E8 while charging 6 A | state B2 within 1 s while 6.2 A still flow; current 0.3 A after ~2 s, 0.1 A after ~4 s |
| Icmax 6 A again | C2 after 1 s, 6.1 A after ~5 s |
| Icmax 10 A | box 9.9-10.0 A, plug 9.6-9.7 A, clamp meter 9.8-10 A |
| E0E0 while charging 10 A | E0 at once, current gone within ~1 s (the box opens its contactor under load) |
| A1A1 after E0 | B1 after 1 s, B2 after 4 s, C2 after 5 s, 9.7 A after 9 s, no replugging needed |
| Icmax 0x0040 (5 % PWM) | like 03E8: B2 and 0.1 A after 2-3 s; 10 A again after ~5 s |
| car on its own | dropped to 0.5 A in C2 for ~30 s (probably the car being unlocked) and ignored an 8 A step, then followed a 10 A step at once |

Consequences: a switch must stop with 03E8 and wait for the current, not
only for the state (B2 comes before the current is 0); E0 under load would
break the load with the box's contactor; after E0/A1 the car resumes by
itself. Phase currents on unused phases read 0.1 A (noise, below the 0.5 A
threshold of the firmware).

3-phase charging and K1 switching L2/L3 with a car: tested 2026-12-11, see
"Answered by the car test of 2026-12-11" in `docs/abl-emh1-design.md`
(order of the currents L3/L2/L1 confirmed).

Tool: `bench/abl_probe.py` (read-only by default, see `--help`).
