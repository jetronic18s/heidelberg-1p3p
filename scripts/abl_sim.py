#!/usr/bin/env python3
"""Simulate an ABL eMH1 (charge controller EVCC2/3) on a USB-RS485 adapter.

Answers Modbus ASCII requests (38400 8E1, answers start with '>') like the
eMH1 measured on 2026-11-18, see docs/abl-emh1.md:
- Only function 0x03 (read) and 0x10 (write). Every block must be read with
  its exact register count; anything else gets no answer at all, like the
  box. A rejected write answers `>0190046B`.
- After --sleep seconds without a frame the box sleeps and ignores the first
  frame (default 10 s, measured).
- Registers: 0x0001/2 firmware and config, 0x0003/1 Modbus settings, 0x0004/1
  state, 0x0006/2 system flags, 0x000F/5 limits (word 3 = Icmax), 0x0015/5
  CP/PP voltages, 0x002E/5 state and currents (order L3, L2, L1), 0x0033/3
  short form, 0x0050/8 serial number. Writes: 0x0005 state (E0E0, A1A1,
  5A5A reset), 0x0014 Icmax (duty cycle in 0.1 %, 03E8 = no current; below
  50 rejected with `>0190046B`, 50-79 give 5 % PWM, 80-99 give 10 %;
  above the rated current stored as the rated current).
- No upstream timeout (as on the test box): without a master the box keeps
  its last Icmax.

Power and phases, --topology:
  B (default): L1/N always on, the ESP32's 3p feedback switches L2/L3 (one
     contactor between RCD and ABL contactor). The box never reboots on a
     switch. L2/L3 changing while current flows counts as a cut under load.
  A: like the Heidelberg setup, the box is powered while a feedback input of
     the ESP32 is active and reboots after a switch (silent for
     --boot-delay s, Icmax back to the default).
The ESP32's start page is polled for its "1P"/"3P"/"~P" prefix. Without
--esp-url the box runs on 1p.

Car: a connected car charges with min(Icmax, --car-max) on the powered
phases after --car-start-delay s, unless the outlet is E0 or Icmax is 03E8.

Commands on stdin or on the control port (e.g. `echo car on | nc localhost 8502`):
  car on|off        connect or disconnect the car
  silent on|off     stop answering (simulates a dead wallbox)
  reset             the box restarts: silent for --boot-delay, Icmax back to the default
  meter on|off      box with or without phase current meter (0x0001 bit 5, currents 03E8)
  dropicmax <n>     acknowledge the next n Icmax writes without taking them
  stopdelay <s>     the car keeps drawing current <s> seconds after a stop
  phases auto|1|3|0 power from the ESP32 feedback, or force 1p/3p/off
  pv <W> / house <W> set PV power and house load for --grid-file
  status            log the current state
  json              reply with the current state as JSON (for scripts)
  quit              stop the simulator

Every command on the control port is answered with one line ("ok", JSON or
an error).
"""
import argparse
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.request

ICMAX_OFF = 0x03E8
NA_01A = 0x03E8   # "no meter or state A" in 0x002E (0.1 A)
NA_1A = 0x64      # same in 0x0033 (1 A)


def lrc(data):
    return (-sum(data)) & 0xFF


def frame(prefix, pdu):
    return prefix + (pdu + bytes([lrc(pdu)])).hex().upper().encode() + b"\r\n"


def parse_request(line):
    """bytes of a ':...' line without CRLF -> pdu bytes, or None if invalid."""
    if not line.startswith(b":") or len(line) < 9 or len(line) % 2 == 0:
        return None
    try:
        raw = bytes.fromhex(line[1:].decode("ascii"))
    except ValueError:
        return None
    if lrc(raw[:-1]) != raw[-1]:
        return None
    return raw[:-1]


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def duty_to_amps(duty):
    return duty * 0.06


class Box:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.car = args.car
        self.silent = False
        self.stop_delay = args.stop_delay  # measured: 0 A 2-4 s after Icmax 03E8
        self.forced_phases = None if args.esp_url else 1
        self.esp_phases = 1 if args.topology == "B" else 0
        self.powered = False      # electronics powered (L1)
        self.phases = 0           # phases at the outlet
        self.boot_until = 0.0
        self.default_duty = round(args.rated / 0.06)
        self.icmax = self.default_duty
        self.state = 0xA1
        self.disabled = False     # E0
        self.charge_allowed_at = None
        self.last_currents = [0, 0, 0]   # L1, L2, L3 in 0.1 A
        self.ramp_until = None
        self.stop_from = [0, 0, 0]
        self.cuts_under_load = 0
        self.e0_under_load = 0     # E0E0 while current flowed (the box cuts with its contactor)
        self.resume_until = 0.0    # after A1A1 from E0 the car takes a while (B1, B2)
        self.charge_since = None   # C2 since, for the current ramp-up
        self.last_frame = time.monotonic()
        self.last_state = None
        self.last_tick = time.monotonic()
        self.pv_w = float(args.pv)
        self.house_w = float(args.house)
        self.power_w = 0.0
        self.energy_wh = 0.0
        self.writes = {"icmax": 0, "state": 0}
        self.drop_icmax = 0  # acknowledge the next n Icmax writes without taking them (seen once)

    # power and state

    def target_phases(self):
        p = self.forced_phases if self.forced_phases is not None else self.esp_phases
        if self.args.topology == "B" and self.forced_phases is None:
            # L1 stays on: "~P" during a switch still means L1 only
            return 3 if p == 3 else 1
        return p

    def update(self):
        now = time.monotonic()
        dt = now - self.last_tick
        self.last_tick = now
        phases = self.target_phases()
        if phases != self.phases:
            if any(self.currents(now)):
                self.cuts_under_load += 1
                log(f"phases {self.phases}p -> {phases}p while current flowed: cut under load")
            if self.phases and not phases:
                log("power off")
                self.powered = False
            elif not self.phases and phases:
                log(f"power on ({phases}p), answering in {self.args.boot_delay:.0f} s")
                self.powered = True
                self.boot_until = now + self.args.boot_delay
                self.icmax = self.default_duty
                self.disabled = False
                self.charge_allowed_at = None
                self.last_frame = now
            else:
                log(f"phases changed to {phases}p")
            self.phases = phases
        currents = self.currents(now)
        self.power_w = sum(c * 230 for c in currents) / 10
        self.energy_wh += self.power_w * dt / 3600
        st = self.ev_state(now)
        if st != self.last_state:
            log(f"state {self.last_state and '%02X' % self.last_state} -> {st:02X}")
            self.last_state = st

    def effective_duty(self, duty):
        """PWM duty the box outputs for a stored Icmax (measured on firmware 4.1):
        50-79 give 5 % (no charging), 80-99 are raised to 10 %."""
        if duty == ICMAX_OFF:
            return duty
        if duty < 80:
            return 50
        return max(duty, 100)

    def charging(self, now):
        if (not self.car or self.disabled or not self.powered
                or self.icmax == ICMAX_OFF or self.effective_duty(self.icmax) < 100):
            self.charge_allowed_at = None
            return False
        if now < self.resume_until or now < self.boot_until:
            return False  # a booting box gives no PWM yet
        if self.charge_allowed_at is None:
            self.charge_allowed_at = now
        return now - self.charge_allowed_at >= self.args.car_start_delay

    def ev_state(self, now):
        if self.disabled:
            return 0xE0
        if not self.car:
            return 0xA1
        if self.charging(now):
            return 0xC2
        if now < self.resume_until - self.args.resume_b2:
            return 0xB1  # measured: B1 for ~3 s after A1A1, then B2
        return 0xB2 if self.charge_allowed_at is not None or self.icmax == ICMAX_OFF else 0xB1

    def currents(self, now):
        """L1, L2, L3 in 0.1 A."""
        if self.phases and self.charging(now):
            if self.charge_since is None:
                self.charge_since = now
            amps = min(duty_to_amps(self.effective_duty(self.icmax)), self.args.car_max)
            c = max(int(amps * 10) - 2, 0)
            # measured: the car needs ~4 s from C2 to the full current
            if self.args.ramp_up > 0:
                c = int(c * min(1.0, (now - self.charge_since) / self.args.ramp_up))
            self.last_currents = [c] * self.phases + [0] * (3 - self.phases)
            self.stop_from = list(self.last_currents)
            self.ramp_until = None
            return self.last_currents
        self.charge_since = None
        if not self.car:
            self.last_currents = [0, 0, 0]  # unplugged: no current at once
            self.ramp_until = None
            return [0, 0, 0]
        if self.phases and self.stop_delay and any(self.last_currents):
            if self.ramp_until is None:
                self.ramp_until = now + self.stop_delay
            if now < self.ramp_until:
                # falls linearly to 0, as measured after Icmax 03E8
                left = (self.ramp_until - now) / self.stop_delay
                return [int(c * left) for c in self.stop_from]
        self.last_currents = [0, 0, 0]
        self.ramp_until = None
        return [0, 0, 0]

    def answering(self, now):
        return self.powered and not self.silent and now >= self.boot_until

    # registers

    def read_block(self, reg, count):
        """Payload bytes for a read, or None (no answer)."""
        now = time.monotonic()
        st = self.ev_state(now)
        cur = self.currents(now)
        connected = st in (0xB1, 0xB2, 0xC2, 0xC3, 0xC4)
        if (reg, count) == (0x0001, 2):
            cfg = 0x80 | 0x10 | 0x08 | 0x04 | 0x02 | (0 if self.args.no_meter else 0x20)
            return bytes([0x01, 0x40 | self.args.slave, 0x41, cfg])
        if (reg, count) == (0x0003, 1):
            return bytes([0x03, 0x27])
        if (reg, count) == (0x0004, 1):
            return bytes([0x04, st])
        if (reg, count) == (0x0006, 2):
            return bytes([0x06, 0x02, 0x00, 0x00])
        if (reg, count) == (0x000F, 5):
            # measured in A1: with Icmax 03E8 word 4 shows the default, not the last current
            eff = self.effective_duty(self.icmax) if self.icmax != ICMAX_OFF else self.default_duty
            words = [0x0F3F, self.default_duty, self.default_duty, self.icmax, eff]
            return b"".join(w.to_bytes(2, "big") for w in words)
        if (reg, count) == (0x0015, 5):
            cp = {0xA1: 0x0ADA, 0xB1: 0x0845, 0xB2: 0x0845, 0xC2: 0x0583}.get(st, 0x0ADA)
            cpn = 0 if st in (0xA1, 0xE0) else 0x0ADA
            words = [0x1500 | st, cp, cpn, 0, 0x08D1]
            return b"".join(w.to_bytes(2, "big") for w in words)
        if (reg, count) == (0x002E, 5):
            duty = self.effective_duty(self.icmax) if self.icmax != ICMAX_OFF else self.default_duty
            flags = (0x8000 if connected else 0) | 0x1000 | (duty & 0x0FFF)
            if self.args.no_meter or st == 0xA1:
                l3, l2, l1 = NA_01A, NA_01A, NA_01A
            else:
                l1, l2, l3 = cur
            words = [0x2E00 | st, flags, l3, l2, l1]
            return b"".join(w.to_bytes(2, "big") for w in words)
        if (reg, count) == (0x0033, 3):
            if self.args.no_meter or st == 0xA1:
                a = [NA_1A] * 3
            else:
                a = [round(cur[2] / 10), round(cur[1] / 10), round(cur[0] / 10)]
            return bytes([0x33, 0x80 if connected else 0x00, st] + a)
        if self.args.virtual_phases and (reg, count) == (0x0036, 1):
            return self.phases.to_bytes(2, "big")
        if (reg, count) == (0x0050, 8):
            return bytes([0x50, 0x00]) + self.args.serial.encode().ljust(14)[:14]
        return None

    def write_reg(self, reg, value):
        """True if accepted, False for an exception answer, None for no answer."""
        if reg == 0x0014:
            if value < 50 or value > ICMAX_OFF:
                return False
            if self.drop_icmax > 0:
                self.drop_icmax -= 1
                log(f"Icmax write 0x{value:04X} acknowledged but not taken (dropicmax)")
                return True
            # stored as written (0x000F word 3); the PWM uses effective_duty().
            # Above the box's own limit it is acknowledged but stored as the
            # limit (measured: 20 A written, 010B = 16 A shown)
            if value != ICMAX_OFF and value > self.default_duty:
                log(f"Icmax 0x{value:04X} above the box limit: stored as 0x{self.default_duty:04X}")
                value = self.default_duty
            if value != self.icmax:
                log("Icmax " + ("off (03E8)" if value == ICMAX_OFF else f"{duty_to_amps(value):.1f} A ({value / 10:.1f} %)"))
            self.icmax = value
            self.writes["icmax"] += 1
            return True
        if reg == 0x0036 and self.args.virtual_phases:
            # test aid for the evcc patch: switch at once, like an ESP32 without safety steps
            if value not in (1, 3):
                return None
            if self.forced_phases != value:
                log(f"virtual phase register: switch to {value}p")
            self.forced_phases = value
            return True
        if reg == 0x0005:
            if value == 0xE0E0:
                if not self.disabled:
                    if any(c >= 10 for c in self.currents(time.monotonic())):
                        self.e0_under_load += 1
                        log("E0 while current flowed: the box cut the load with its contactor")
                    log("state E0 (outlet disabled)")
                self.disabled = True
                self.last_currents = [0, 0, 0]  # the contactor opened
                self.ramp_until = None
            elif value == 0xA1A1:
                # measured: also accepted (no change) when the outlet is not E0
                if self.disabled:
                    log("state A1 (outlet enabled)")
                    self.disabled = False
                    self.charge_allowed_at = None
                    if self.car:
                        self.resume_until = time.monotonic() + self.args.resume_delay
            elif value == 0x5A5A:
                log("reset")
                self.boot_until = time.monotonic() + self.args.boot_delay
                self.icmax = self.default_duty
                self.disabled = False
            else:
                return None
            self.writes["state"] += 1
            return True
        return None

    def handle(self, line):
        """Answer line (bytes) for a request line, or None to stay silent."""
        pdu = parse_request(line)
        if pdu is None or len(pdu) < 2:
            return None
        if pdu[0] != self.args.slave and pdu[0] != 0:
            return None
        with self.lock:
            now = time.monotonic()
            self.update()
            if not self.answering(now):
                return None
            idle = now - self.last_frame
            self.last_frame = now
            if idle >= self.args.sleep:
                log(f"woke up after {idle:.0f} s idle, first frame ignored")
                return None
            fc = pdu[1]
            if fc == 0x03 and len(pdu) == 6:
                reg = int.from_bytes(pdu[2:4], "big")
                count = int.from_bytes(pdu[4:6], "big")
                data = self.read_block(reg, count)
                if data is None or pdu[0] == 0:
                    return None
                return frame(b">", bytes([pdu[0], 0x03, len(data)]) + data)
            if fc == 0x10 and len(pdu) == 9 and pdu[4:7] == b"\x00\x01\x02":
                reg = int.from_bytes(pdu[2:4], "big")
                value = int.from_bytes(pdu[7:9], "big")
                ok = self.write_reg(reg, value)
                if ok is None or pdu[0] == 0:
                    return None
                if ok is False:
                    return frame(b">", bytes([pdu[0], 0x90, 0x04]))
                return frame(b">", pdu[:6])
            return None

    # control

    def grid_w(self):
        return self.house_w + self.power_w - self.pv_w

    def state_dict(self):
        self.update()
        now = time.monotonic()
        cur = self.currents(now)
        return {
            "powered": self.powered,
            "powered_phases": self.phases,
            "answering": bool(self.answering(now)),
            "car": self.car,
            "silent": self.silent,
            "state": "%02X" % self.ev_state(now),
            "disabled": self.disabled,
            "icmax_duty": self.icmax,
            "max_current": 0 if self.icmax == ICMAX_OFF else round(duty_to_amps(self.icmax), 1),
            "currents": [c / 10 for c in cur],
            "power_w": round(self.power_w),
            "energy_wh": round(self.energy_wh, 1),
            "cuts_under_load": self.cuts_under_load,
            "e0_under_load": self.e0_under_load,
            "seconds_since_request": round(now - self.last_frame, 1),
            "writes": dict(self.writes),
            "pv_w": self.pv_w,
            "house_w": self.house_w,
            "grid_w": round(self.grid_w()),
        }

    def command(self, line):
        words = line.split()
        with self.lock:
            if words[:1] == ["car"] and words[1:] in (["on"], ["off"]):
                self.car = words[1] == "on"
                log(f"car {'connected' if self.car else 'disconnected'}")
            elif words[:1] == ["silent"] and words[1:] in (["on"], ["off"]):
                self.silent = words[1] == "on"
                log(f"silent {words[1]}")
            elif words[:1] == ["stopdelay"] and len(words) == 2 and words[1].replace(".", "", 1).isdigit():
                self.stop_delay = float(words[1])
                log(f"car stops drawing current {self.stop_delay:.1f} s after a stop")
            elif words[:1] == ["phases"] and words[1:] in (["auto"], ["0"], ["1"], ["3"]):
                self.forced_phases = None if words[1] == "auto" else int(words[1])
                log(f"phases {words[1]}")
            elif words[:1] in (["pv"], ["house"]) and len(words) == 2 and words[1].lstrip("-").isdigit():
                setattr(self, f"{words[0]}_w", float(words[1]))
                log(f"{words[0]} {words[1]} W")
            elif words[:1] == ["meter"] and words[1:] in (["on"], ["off"]):
                self.args.no_meter = words[1] == "off"
                log(f"phase current meter {words[1]}")
            elif words[:1] == ["dropicmax"] and len(words) == 2 and words[1].isdigit():
                self.drop_icmax = int(words[1])
                log(f"the next {self.drop_icmax} Icmax writes are acknowledged but not taken")
            elif words == ["reset"]:
                # the box restarts (e.g. a short power cut): silent for the
                # boot delay, then Icmax back on its default
                now = time.monotonic()
                log(f"reset: silent for {self.args.boot_delay:.1f} s, Icmax back to the default")
                self.boot_until = now + self.args.boot_delay
                self.icmax = self.default_duty
                self.disabled = False
                self.charge_allowed_at = None
                self.last_frame = now
            elif words == ["status"]:
                log(json.dumps(self.state_dict()))
            elif words == ["json"]:
                return json.dumps(self.state_dict())
            elif words == ["quit"]:
                return None
            elif words:
                log(f"unknown command: {line.strip()}")
                return "error: unknown command"
        return "ok"


def serve_serial(box, port):
    import serial
    ser = serial.Serial(port, 38400, bytesize=8, parity=serial.PARITY_EVEN,
                        stopbits=1, timeout=0.01)
    buf = b""
    last_tx = b""
    while True:
        chunk = ser.read(256)
        if chunk:
            buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if last_tx and line == last_tx.strip():
                last_tx = b""  # echo of our own answer
                continue
            if b":" in line:
                line = line[line.rindex(b":"):]  # resync on garbage before ':'
            answer = box.handle(line)
            if box.args.verbose:
                log(f"rx {line.decode(errors='replace')} -> {answer.strip().decode() if answer else 'no answer'}")
            if answer:
                last_tx = answer
                ser.write(answer)
                ser.flush()
        if not chunk:
            with box.lock:
                box.update()


def poll_esp(box, url):
    pattern = re.compile(r"([13~])P (?:Running|Switch|Waiting|Confirmed|Delay|Unlocking|Fault|Restarting)")
    while True:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                match = pattern.search(resp.read().decode("utf-8", "replace"))
            phases = {"1": 1, "3": 3, "~": 0}[match.group(1)] if match else None
        except OSError:
            phases = None
        if phases is not None:
            with box.lock:
                box.esp_phases = phases
                box.update()
        time.sleep(1)


def write_grid(box, path):
    while True:
        with box.lock:
            box.update()
            grid = box.grid_w()
        with open(path + ".tmp", "w") as f:
            f.write(f"{grid:.0f}\n")
        os.replace(path + ".tmp", path)
        time.sleep(1)


def serve_control(box, port, stop):
    server = socket.create_server(("127.0.0.1", port))
    while True:
        conn, _ = server.accept()
        with conn, conn.makefile("rw") as stream:
            for line in stream:
                reply = box.command(line)
                if reply is None:
                    stop.set()
                    break
                stream.write(reply + "\n")
                stream.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", default="/dev/ttyUSB0", help="RS485 adapter")
    parser.add_argument("--esp-url", help="ESP32 start page, e.g. http://192.168.178.51/")
    parser.add_argument("--topology", choices=("A", "B"), default="B", help="contactor wiring, see above")
    parser.add_argument("--slave", type=int, default=1)
    parser.add_argument("--sleep", type=float, default=10, help="seconds idle until the first frame is ignored")
    parser.add_argument("--boot-delay", type=float, default=5.4, help="seconds silent after power-on (topology A; real box 5.4 s)")
    parser.add_argument("--car-start-delay", type=float, default=1, help="seconds from B2 to C2 (measured ~1 s)")
    parser.add_argument("--ramp-up", type=float, default=4, help="seconds from C2 to the full current (measured ~4 s)")
    parser.add_argument("--stop-delay", type=float, default=3, help="seconds until 0 A after a stop (measured 2-4 s)")
    parser.add_argument("--resume-delay", type=float, default=4, help="seconds after A1A1 until the car asks again (measured: B2 after 4 s)")
    parser.add_argument("--resume-b2", type=float, default=1, help="last seconds of the resume delay shown as B2 instead of B1")
    parser.add_argument("--car-max", type=float, default=16, help="maximum car current in A")
    parser.add_argument("--rated", type=float, default=16, help="rated current of the box in A (default Icmax)")
    parser.add_argument("--no-meter", action="store_true", help="box without phase current sensor")
    parser.add_argument("--serial", default="10191156", help="serial number")
    parser.add_argument("--car", action="store_true", help="start with a connected car")
    parser.add_argument("--virtual-phases", action="store_true",
                        help="test aid: answer the ESP32's virtual phase register 0x0036 (read 1/3, write 1/3 switches at once)")
    parser.add_argument("--control-port", type=int, default=8502)
    parser.add_argument("--verbose", action="store_true", help="log every frame")
    parser.add_argument("--grid-file", help="write the grid power (W) to this file for evcc")
    parser.add_argument("--pv", type=int, default=0, help="initial PV power in W")
    parser.add_argument("--house", type=int, default=500, help="initial house load in W")
    args = parser.parse_args()

    box = Box(args)
    with box.lock:
        box.update()
        box.boot_until = 0.0  # the box was already running when the simulator starts
    stop = threading.Event()
    threading.Thread(target=serve_serial, args=(box, args.port), daemon=True).start()
    threading.Thread(target=serve_control, args=(box, args.control_port, stop), daemon=True).start()
    if args.grid_file:
        threading.Thread(target=write_grid, args=(box, args.grid_file), daemon=True).start()
    if args.esp_url:
        threading.Thread(target=poll_esp, args=(box, args.esp_url), daemon=True).start()

    def read_stdin():
        for line in sys.stdin:
            if box.command(line) is None:
                break
        stop.set()

    if sys.stdin.isatty():
        threading.Thread(target=read_stdin, daemon=True).start()
    log(f"simulating ABL eMH1 (topology {args.topology}) on {args.port}, control port {args.control_port}")
    try:
        stop.wait()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
