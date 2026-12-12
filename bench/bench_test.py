#!/usr/bin/env python3
"""Automated tests on the evcc test bench.

Drives the wallbox simulator, the ESP32 bench board and the local evcc
instance, and checks the results. The bench must be running
(bench/start.sh --background). See bench/README.md.

  bench/bench_test.py            run all tests
  bench/bench_test.py 3 6        run tests 3 and 6
  bench/bench_test.py --list     list the tests
  bench/bench_test.py --soak 60  PV curve with many phase switches for 60 minutes
"""
import argparse
import json
import math
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH_DIR = os.environ.get("BENCH_DIR", os.path.join(os.path.dirname(REPO), "evcc_testbench"))

# evcc log lines that may appear on every test
ALLOWED_ALWAYS = [r"Authentication is disabled"]
# expected while the ESP32 restarts: its TCP server is down for a few seconds,
# and after a restart evcc finds the charger disabled (booting at 0 A)
ALLOWED_ON_RESTART = [
    r"i/o timeout", r"dial tcp", r"connection refused", r"connection reset",
    r"broken pipe", r"\bEOF\b", r"exception '11'", r"charger out of sync",
]
# expected while evcc itself starts
ALLOWED_ON_EVCC_START = [r"charger out of sync", r"sponsor", r"version"]
# never acceptable
FORBIDDEN = [r"invalid status", r"exception '4'", r"phases mismatch"]


class TestFailure(Exception):
    pass


class TestSkipped(Exception):
    pass


def known_issue(description):
    """Mark a test that currently fails because of a known, open problem."""
    def mark(test):
        test.known_issue = description
        return test
    return mark


def load_env():
    env = {"RS485": "/dev/ttyUSB0", "EVCC_PORT": "7071", "SIM_PORT": "8502", "POWER_SWITCH": ""}
    path = os.path.join(BENCH_DIR, "bench.env")
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    env[key.strip()] = value.strip()
    env.update({k: v for k, v in os.environ.items() if k in env or k == "ESP_IP"})
    if "ESP_IP" not in env:
        sys.exit(f"ESP_IP unknown: run bench/start.sh --init or set ESP_IP ({path})")
    return env


class Bench:
    def __init__(self, env, verbose):
        self.esp_ip = env["ESP_IP"]
        self.esp = f"http://{self.esp_ip}"
        self.evcc = f"http://127.0.0.1:{env['EVCC_PORT']}/api"
        self.sim_port = int(env["SIM_PORT"])
        self.evcc_log = os.path.join(BENCH_DIR, "evcc.log")
        self.sim_log = os.path.join(BENCH_DIR, "sim.log")
        self.power_switch = env["POWER_SWITCH"].rstrip("/")
        self.verbose = verbose
        self.log_mark = 0
        self.sim_log_mark = 0

    def note(self, msg):
        print(f"    {time.strftime('%H:%M:%S')} {msg}", flush=True)

    # simulator

    def sim(self, command):
        with socket.create_connection(("127.0.0.1", self.sim_port), timeout=5) as conn:
            conn.sendall((command + "\n").encode())
            reply = conn.makefile("r").readline().strip()
        if reply.startswith("error"):
            raise TestFailure(f"simulator: {command}: {reply}")
        return reply

    def sim_state(self):
        return json.loads(self.sim("json"))

    # ESP32

    def esp_page(self):
        try:
            with urllib.request.urlopen(self.esp + "/", timeout=3) as resp:
                text = re.sub(r"<[^>]*>", " ", resp.read().decode("utf-8", "replace"))
        except OSError:
            return None
        match = re.search(r"([13~])P (\w+)(?: \[(0x[0-9A-F]+)\])?", text)
        return match.groups() if match else None

    def esp_text(self):
        try:
            with urllib.request.urlopen(self.esp + "/", timeout=3) as resp:
                return re.sub(r"<[^>]*>", " ", resp.read().decode("utf-8", "replace"))
        except OSError:
            return None

    def esp_status_page(self):
        """Status page as "name = value" lines."""
        try:
            with urllib.request.urlopen(self.esp + "/status", timeout=3) as resp:
                html = resp.read().decode("utf-8", "replace")
        except OSError:
            return ""
        return re.sub(r"<[^>]*>", "\n", html.replace("</td><td>", " = "))

    def esp_events(self):
        """Event log rows "time | text", newest first."""
        try:
            with urllib.request.urlopen(self.esp + "/status", timeout=3) as resp:
                html = resp.read().decode("utf-8", "replace")
        except OSError:
            return []
        html = html[html.find("<b>Events</b>"):]
        return [" | ".join(re.sub(r"<[^>]*>", "", cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", row))
                for row in re.findall(r"<tr>(.*?)</tr>", html)]

    def mark_events(self):
        events = self.esp_events()
        self.events_mark = events[0] if events else None

    def events_since_mark(self):
        events = self.esp_events()
        if self.events_mark in events:
            return events[:events.index(self.events_mark)]
        return events  # cleared by a power loss

    def expect_events(self, *patterns):
        """Each pattern must match an event logged since mark_events()."""
        events = self.events_since_mark()
        self.note("events: " + "; ".join(e.split(" | ", 1)[-1] for e in reversed(events)))
        for pattern in patterns:
            if not any(re.search(pattern, e) for e in events):
                raise TestFailure(f"no event /{pattern}/ in the event log")

    def esp_cycles(self):
        """Contactor cycles: (1p on, 3p on, phase switches)"""
        m = re.search(r"Contactor cycles: = 1p (\d+)x on, 3p (\d+)x on, (\d+) phase switches",
                      self.esp_status_page())
        return tuple(int(v) for v in m.groups()) if m else None

    def esp_crashes(self):
        """Crashes since power-on (status page row "Crashes"), 0 without the row."""
        match = re.search(r"\nCrashes:? = (\d+) since power-on", self.esp_status_page())
        return int(match.group(1)) if match else 0

    def esp_version(self):
        """(version, running firmware slot) from the status page."""
        page = self.esp_status_page()
        version = re.search(r"\nVersion:? = ([^\n]*)", page)
        slot = re.search(r"\nFirmware slots:? = (\w+) [^\n]*?\(running\)", page)
        return (version.group(1).strip() if version else None, slot.group(1) if slot else None)

    def esp_state(self):
        page = self.esp_page()
        return page[1] if page else None

    def esp_fault(self):
        page = self.esp_page()
        return page[2] if page else None

    def esp_reboot(self):
        req = urllib.request.Request(self.esp + "/reboot", method="POST")
        urllib.request.urlopen(req, timeout=5).read()
        self.note("ESP32 reboot requested")
        self.wait_esp_down()

    def wait_esp_down(self):
        self.wait(lambda: self.esp_state() not in ("Running", "Restarting"), 30,
                  "ESP32 going down for the restart")

    def wait_esp_running(self, timeout=120):
        self.wait(lambda: self.esp_state() == "Running", timeout, "ESP32 in Running")

    def esp_write(self, register, value):
        """Write a holding register over the Modbus TCP bridge, like evcc does."""
        pdu = struct.pack(">BHH", 6, register, value)
        frame = struct.pack(">HHHB", 1, 0, len(pdu) + 1, 1) + pdu
        with socket.create_connection((self.esp_ip, 502), timeout=5) as conn:
            conn.sendall(frame)
            reply = conn.recv(256)
        if len(reply) < 9 or reply[7] & 0x80:
            raise TestFailure(f"Modbus write {register}={value} failed: {reply.hex()}")
        self.note(f"Modbus write register {register} = {value}")

    def esp_ota(self, path):
        with open(path, "rb") as f:
            data = f.read()
        req = urllib.request.Request(self.esp + "/update?name=" + os.path.basename(path),
                                     data=data, method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
        self.note(f"OTA upload started ({len(data)} bytes)")
        try:
            reply = urllib.request.urlopen(req, timeout=180).read().decode(errors="replace")
        except OSError as err:
            raise TestFailure(f"OTA upload aborted: {err}")
        self.note(f"OTA upload: {reply.strip()}")
        if "successful" not in reply:
            raise TestFailure(f"OTA upload failed: {reply}")
        self.wait_esp_down()

    # board power (Tasmota plug in front of the board's power supply)

    def power_state(self):
        with urllib.request.urlopen(self.power_switch + "/?m=1", timeout=5) as resp:
            text = re.sub(r"<[^>]*>", " ", resp.read().decode("utf-8", "replace"))
        match = re.search(r"\b(ON|OFF)\s*$", text.strip())
        if not match:
            raise TestFailure(f"cannot read the power switch state: {text[-80:]!r}")
        return match.group(1) == "ON"

    def power_set(self, on):
        """Switch the board's power. Uses the Tasmota web UI toggle, which
        works without enabling the command API."""
        if not self.power_switch:
            raise TestSkipped("no POWER_SWITCH in bench.env")
        if self.power_state() != on:
            urllib.request.urlopen(self.power_switch + "/?m=1&o=1", timeout=5).read()
        self.wait(lambda: self.power_state() == on, 10, f"power switch {'on' if on else 'off'}")
        self.note(f"board power {'on' if on else 'off'}")

    def power_cycle(self, off_seconds=15):
        """Cut the board's power. The simulator learns about the wallbox power
        from the board's web page, which is gone while the board is off, so
        the simulated wallbox is switched off explicitly."""
        self.power_set(False)
        self.sim("phases 0")
        try:
            time.sleep(off_seconds)
        finally:
            self.power_set(True)
            self.sim("phases auto")

    # evcc

    def lp(self):
        try:
            with urllib.request.urlopen(self.evcc + "/state", timeout=5) as resp:
                return json.load(resp)["loadpoints"][0]
        except (OSError, ValueError, KeyError, IndexError):
            return None

    def evcc_post(self, path):
        req = urllib.request.Request(f"{self.evcc}/loadpoints/1/{path}", method="POST")
        try:
            urllib.request.urlopen(req, timeout=5).read()
        except urllib.error.HTTPError as err:
            raise TestFailure(f"evcc POST {path}: HTTP {err.code}")
        self.note(f"evcc: {path}")

    def evcc_stop(self):
        pid_file = os.path.join(BENCH_DIR, "evcc.pid")
        with open(pid_file) as f:
            pid = int(f.read())
        os.kill(pid, 15)
        self.wait(lambda: self.lp() is None, 30, "evcc stopped")
        self.note("evcc stopped")

    def evcc_start(self):
        log = open(self.evcc_log, "a")
        proc = subprocess.Popen(
            [os.path.join(BENCH_DIR, "evcc"), "--config", os.path.join(BENCH_DIR, "evcc.yaml"),
             "--database", os.path.join(BENCH_DIR, "evcc.db"),
             "--disable-auth", "--disable-onboarding"],
            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=True)
        with open(os.path.join(BENCH_DIR, "evcc.pid"), "w") as f:
            f.write(str(proc.pid))
        # the API answers before the loadpoint and its charger are ready
        self.wait(lambda: self.lp()["chargerPhases1p3p"], 90, "evcc charger initialized")
        self.settle(5)
        self.note("evcc started")

    def charging(self, phases=None):
        """evcc charges, and with phases: the board finished switching and
        current flows on exactly that many phases."""
        lp = self.lp()
        if not lp or not lp.get("charging"):
            return False
        st = self.sim_state()
        # evcc's flag can lag behind (e.g. while the board is unreachable)
        if not any(c > 0 for c in st["currents"]):
            return False
        if phases is None:
            return True
        return (st["powered_phases"] == phases
                and sum(1 for c in st["currents"] if c > 0) == phases
                and self.esp_state() == "Running")

    # logs

    def mark_log(self):
        self.log_mark = os.path.getsize(self.evcc_log)
        self.sim_log_mark = os.path.getsize(self.sim_log)

    def log_since_mark(self):
        with open(self.evcc_log, errors="replace") as f:
            f.seek(self.log_mark)
            return f.read().splitlines()

    def sim_log_since_mark(self):
        with open(self.sim_log, errors="replace") as f:
            f.seek(self.sim_log_mark)
            return [line for line in f.read().splitlines() if " rx " not in line]

    def check_log(self, allowed=(), forbidden=()):
        """Fail on unexpected evcc log lines. Patterns in allowed may also
        lift a FORBIDDEN one for the lines they match, for tests that provoke
        it on purpose. Patterns in forbidden always win."""
        problems = []
        for line in self.log_since_mark():
            is_allowed = any(re.search(p, line) for p in ALLOWED_ALWAYS + list(allowed))
            if any(re.search(p, line) for p in forbidden):
                problems.append(line)
            elif any(re.search(p, line) for p in FORBIDDEN) and not is_allowed:
                problems.append(line)
            elif re.search(r"\b(ERROR|WARN|FATAL)\b", line) and not is_allowed:
                problems.append(line)
        if problems:
            raise TestFailure("unexpected evcc log lines:\n      " + "\n      ".join(problems[:10]))

    # helpers

    def wait(self, condition, timeout, description):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                if condition():
                    if self.verbose:
                        self.note(f"ok: {description}")
                    return
            except (OSError, ValueError, KeyError, TypeError):
                pass
            time.sleep(1)
        raise TestFailure(f"timeout after {timeout} s: {description}")

    def settle(self, seconds):
        time.sleep(seconds)

    def start_charging(self, pv=6000, phases=None):
        self.sim("car on")
        self.sim(f"pv {pv}")
        self.wait(lambda: self.charging(phases), 240,
                  f"evcc charging{f' on {phases}p' if phases else ''}")


# tests ---------------------------------------------------------------------
# Every test starts from prepare(): car unplugged, no PV, PV mode, auto phases.

def test_boot(b):
    """Boot: ESP32 reaches Running, evcc sees a 1p3p charger"""
    b.esp_reboot()
    b.wait_esp_running()
    b.wait(lambda: b.lp() and b.lp()["chargerPhases1p3p"], 60, "evcc charger with phase switching")
    b.settle(20)
    b.check_log(allowed=ALLOWED_ON_RESTART)


def test_pv_charging(b):
    """PV charging: car + 6 kW PV, evcc charges 3p at about 8 A"""
    b.mark_events()
    b.sim("car on")
    b.sim("pv 6000")
    b.wait(lambda: b.lp()["connected"], 30, "evcc: car connected")
    b.wait(lambda: b.charging(3), 240, "evcc charging on 3p")
    b.settle(30)
    b.expect_events(r"car connected", r"charging started")
    st = b.sim_state()
    b.note(f"currents {st['currents']} A, grid {st['grid_w']} W")
    if not all(6.5 <= c <= 10 for c in st["currents"]):
        raise TestFailure(f"expected about 8 A on all phases, got {st['currents']}")
    if abs(st["grid_w"]) > 600:
        raise TestFailure(f"expected grid close to 0 W, got {st['grid_w']} W")
    b.check_log()


def test_auto_1p(b):
    """Automatic 3p -> 1p: 3 kW PV, evcc switches to 1p at about 11 A"""
    b.start_charging(phases=3)
    b.mark_log()
    b.sim("pv 3000")
    b.wait(lambda: b.charging(1), 240, "evcc charging on 1p")
    b.settle(30)
    st = b.sim_state()
    b.note(f"currents {st['currents']} A, grid {st['grid_w']} W")
    if not 9 <= st["currents"][0] <= 13:
        raise TestFailure(f"expected about 11 A on L1, got {st['currents']}")
    b.check_log()


def test_auto_3p(b):
    """Automatic 1p -> 3p: 7 kW PV, evcc switches back to 3p"""
    b.start_charging(pv=3000, phases=1)
    b.mark_log()
    b.sim("pv 7000")
    b.wait(lambda: b.charging(3), 240, "evcc charging on 3p")
    b.check_log()


def test_manual_switch(b):
    """Manual switch via evcc: phases 1 and 3 switch at once"""
    b.start_charging(pv=7000)
    b.mark_log()
    b.mark_events()
    before = b.esp_cycles()
    try:
        b.evcc_post("phases/1")
        b.wait(lambda: b.charging(1), 120, "charging on 1p after manual switch")
        b.evcc_post("phases/3")
        b.wait(lambda: b.charging(3), 120, "charging on 3p after manual switch")
    finally:
        b.evcc_post("phases/0")
    b.expect_events(r"phase switch 3p to 1p \(evcc\), took", r"phase switch 1p to 3p \(evcc\), took")
    after = b.esp_cycles()
    b.note(f"contactor cycles {before} -> {after}")
    if not before or not after or (after[0] - before[0], after[1] - before[1], after[2] - before[2]) != (1, 1, 2):
        raise TestFailure(f"expected one cycle per contactor and two switches, got {before} -> {after}")
    b.check_log()


def test_current_after_switch(b):
    """Current after 3p -> 1p: the box keeps evcc's 16 A, not 6 A (fix b1ff5b1)"""
    b.start_charging(pv=5000, phases=3)
    b.mark_log()
    try:
        b.evcc_post("phases/1")
        # "Refresh status" on the web page during the switch must not
        # overwrite the current evcc writes into the cache meanwhile
        b.wait(lambda: b.esp_state() not in (None, "Running"), 30, "switch started")
        presses = 0
        while b.esp_state() != "Running" and presses < 120:
            req = urllib.request.Request(b.esp + "/status", data=b"", method="POST")
            urllib.request.urlopen(req, timeout=5).read()
            presses += 1
            time.sleep(1)
        b.note(f"Refresh status pressed {presses} times during the switch")
        b.wait(lambda: b.charging(1), 120, "charging on 1p")
        b.settle(40)  # several evcc cycles: a stuck 6 A would stay
        st = b.sim_state()
        b.note(f"max current {st['max_current']} A, currents {st['currents']} A")
        if st["max_current"] < 14:
            raise TestFailure(f"expected about 16 A after the switch, got {st['max_current']} A")
    finally:
        b.evcc_post("phases/0")
    b.check_log()


def test_switch_without_evcc(b):
    """Switch without evcc writing a current: restart at 6 A, not at the old 16 A"""
    # The car charges at its maximum: evcc stays at 16 A and writes no new
    # current while the switch runs (in PV mode it follows every change of
    # the surplus, and the board would rightly restart with that current).
    b.start_charging(pv=20000, phases=3)
    b.wait(lambda: b.sim_state()["max_current"] == 16, 120, "charging at 16 A first")
    b.settle(15)
    b.mark_log()
    b.esp_write(4, 1)  # like a switch from the ESP32 web UI: evcc does not know
    b.wait(lambda: b.sim_state()["powered_phases"] == 1 and b.esp_state() == "Running",
           120, "board on 1p and Running")
    # the first current after the power cut; the 0 A before it stops charging
    lines = b.sim_log_since_mark()
    power_on = max((i for i, line in enumerate(lines) if "power on" in line), default=None)
    if power_on is None:
        raise TestFailure("the wallbox was not switched off and on")
    restart = [line for line in lines[power_on:] if "max current" in line]
    b.note(f"restart current: {restart[:1]}")
    if not restart:
        raise TestFailure("the board wrote no restart current")
    value = float(re.search(r"max current ([\d.]+) A", restart[0]).group(1))
    if value != 6:
        raise TestFailure(f"expected a restart current of 6 A, got {value} A")
    b.check_log()


def test_switch_while_disabled(b):
    """Switch while charging is off: the box stays at 0 A until evcc enables"""
    b.start_charging(pv=7000)
    b.mark_log()
    try:
        b.evcc_post("mode/off")
        # evcc's "charging" flag can lag behind; the current is what counts
        b.wait(lambda: b.sim_state()["currents"] == [0, 0, 0], 30, "charging stopped")
        b.esp_write(4, 1)
        b.wait(lambda: b.sim_state()["powered_phases"] == 1 and b.esp_state() == "Running",
               120, "board on 1p and Running")
        b.settle(20)
        if b.sim_state()["max_current"] != 0:
            raise TestFailure(f"expected 0 A while off, got {b.sim_state()['max_current']} A")
    finally:
        b.evcc_post("mode/pv")
    b.wait(lambda: b.charging(), 180, "charging again after mode pv")
    b.check_log()


def test_restart_charging(b):
    """Restart while charging: no evcc errors, energy kept, charging resumes"""
    b.start_charging()
    b.mark_log()
    b.mark_events()
    b.esp_reboot()
    b.wait_esp_running()
    b.settle(15)
    if any("car disconnected" in line for line in b.log_since_mark()):
        raise TestFailure("evcc saw the car disconnect during the restart")
    b.wait(lambda: b.charging(), 180, "evcc charging again")
    b.expect_events(r"restart requested on the web page", r"start: software")
    b.check_log(allowed=ALLOWED_ON_RESTART)


def firmware_image():
    return os.environ.get("FIRMWARE_BIN", os.path.join(REPO, "build", "heidelberg-1p3p.bin"))


def image_version(path):
    """Version string of a firmware image (esp_app_desc_t behind the image
    and segment headers), None if it is not an app image."""
    with open(path, "rb") as f:
        head = f.read(80)
    if len(head) < 80 or struct.unpack("<I", head[32:36])[0] != 0xABCD5432:
        return None
    return head[48:80].split(b"\0", 1)[0].decode(errors="replace")


def test_ota_charging(b):
    """OTA update while charging: same as a restart, energy kept, the new image runs"""
    firmware = firmware_image()
    if not os.path.exists(firmware):
        raise TestFailure(f"firmware image missing: {firmware} (set FIRMWARE_BIN)")
    expected = image_version(firmware)
    if not expected:
        raise TestFailure(f"not a firmware image: {firmware}")
    b.start_charging()
    b.mark_log()
    b.mark_events()
    version_before, slot_before = b.esp_version()
    b.esp_ota(firmware)
    b.wait_esp_running()
    # "Update successful" only says the image was written: the board must
    # also have started it, from the other slot, with a software restart
    version, slot = b.esp_version()
    b.note(f"firmware {version_before} in {slot_before} -> {version} in {slot}")
    if version != expected:
        raise TestFailure(f"the board runs {version}, the image is {expected}")
    if not slot or slot == slot_before:
        raise TestFailure(f"the board still runs from slot {slot}")
    b.wait(lambda: b.charging(), 180, "evcc charging again")
    b.expect_events(r"restart after a firmware update", r"start: software")
    b.check_log(allowed=ALLOWED_ON_RESTART)


def test_restart_no_car(b):
    """Restart without car: no phantom car connect in evcc"""
    b.sim("car off")
    b.wait(lambda: not b.lp()["connected"], 30, "evcc: car disconnected")
    b.mark_log()
    b.esp_reboot()
    b.wait_esp_running()
    b.settle(30)
    if any("car connected" in line for line in b.log_since_mark()):
        raise TestFailure("phantom car connect in evcc during the restart")
    b.check_log(allowed=ALLOWED_ON_RESTART)


def test_restart_on_3p(b):
    """Restart while charging on 3p: board and evcc agree on the phases"""
    b.start_charging(pv=7000, phases=3)
    b.mark_log()
    b.esp_reboot()
    b.wait_esp_running()
    b.wait(lambda: b.charging(), 240, "evcc charging again")
    # evcc syncs the phases with the charger when the car connects
    b.sim("car off")
    b.wait(lambda: not b.lp()["connected"], 30, "evcc: car disconnected")
    b.sim("car on")
    b.wait(lambda: b.lp()["connected"], 30, "evcc: car connected")
    b.settle(20)
    lp, st = b.lp(), b.sim_state()
    b.note(f"evcc phasesActive {lp['phasesActive']}, board {st['powered_phases']}p")
    b.wait(lambda: b.esp_state() == "Running" and b.sim_state()["powered_phases"] in (1, 3)
           and b.lp()["phasesActive"] == b.sim_state()["powered_phases"], 120,
           "evcc and the board on the same phases")
    b.check_log(allowed=ALLOWED_ON_RESTART)


def test_unplug(b):
    """Unplug while charging: evcc sees the car leave, current drops to 0"""
    b.start_charging()
    b.mark_log()
    b.mark_events()
    b.sim("car off")
    b.wait(lambda: not b.lp()["connected"], 30, "evcc: car disconnected")
    b.wait(lambda: b.sim_state()["currents"] == [0, 0, 0], 15, "no current")
    b.settle(5)
    b.expect_events(r"charging stopped, [\d.]+ kWh", r"car disconnected")
    b.check_log()


def test_unplug_during_restart(b):
    """Unplug during a restart: evcc sees the car leave afterwards"""
    b.start_charging()
    b.mark_log()
    b.esp_reboot()
    b.sim("car off")
    b.wait_esp_running()
    b.wait(lambda: not b.lp()["connected"], 60, "evcc: car disconnected")
    b.check_log(allowed=ALLOWED_ON_RESTART)


def test_plug_during_switch(b):
    """Plug in during a phase switch: evcc sees the car afterwards and charges"""
    b.sim("pv 7000")
    b.mark_log()
    other = 1 if b.sim_state()["powered_phases"] == 3 else 3
    b.esp_write(4, other)
    b.wait(lambda: b.esp_state() not in ("Running", None), 10, "switch started")
    b.sim("car on")
    b.wait_esp_running()
    b.wait(lambda: b.lp()["connected"], 60, "evcc: car connected")
    b.wait(lambda: b.charging(), 180, "evcc charging")
    # The switch happened behind evcc's back: evcc notices on the car connect,
    # warns and takes over the board's phases.
    b.check_log(allowed=[r"phases mismatch"])


def test_double_switch(b):
    """Two switch requests in a row: board and evcc end up consistent"""
    b.start_charging(pv=7000)
    b.mark_log()
    b.esp_write(4, 1)
    time.sleep(1)
    b.esp_write(4, 3)  # kept while the first switch runs, run afterwards
    b.wait_esp_running()
    b.wait(lambda: b.charging(), 240, "evcc charging again")
    b.settle(60)  # evcc syncs the phases it reads back
    if b.esp_fault():
        raise TestFailure(f"safety fault {b.esp_fault()}")
    b.check_log()


def test_house_spike(b):
    """House load spike: evcc lowers the current and raises it again"""
    b.start_charging(pv=7000, phases=3)
    b.settle(30)
    before = b.sim_state()["max_current"]
    b.mark_log()
    b.sim("house 2000")
    b.wait(lambda: b.sim_state()["max_current"] < before - 1, 60, "current lowered")
    b.sim("house 500")
    b.wait(lambda: b.sim_state()["max_current"] >= before - 0.5, 60, "current raised again")
    b.check_log()


def test_mode_off(b):
    """Mode off: evcc stops charging, wallbox max current 0"""
    b.start_charging()
    b.mark_log()
    try:
        b.evcc_post("mode/off")
        b.wait(lambda: not b.lp()["charging"], 30, "evcc stopped charging")
        b.wait(lambda: b.sim_state()["max_current"] == 0, 30, "wallbox max current 0")
    finally:
        b.evcc_post("mode/pv")
    b.check_log()


def test_evcc_restart(b):
    """evcc restart while charging: evcc takes over without errors"""
    b.start_charging()
    b.mark_log()
    b.evcc_stop()
    b.evcc_start()
    b.wait(lambda: b.charging(), 180, "evcc charging again")
    b.check_log(allowed=ALLOWED_ON_EVCC_START)


def test_evcc_down(b):
    """evcc gone while charging: the board applies the failsafe current"""
    b.start_charging()
    b.mark_events()
    b.evcc_stop()
    try:
        # Register 257 is 15 s by default; the board checks with the loop.
        b.wait(lambda: b.sim_state()["currents"] == [0, 0, 0], 30,
               "charging stopped (failsafe current 0 A)")
        if "evcc timeout" not in (b.esp_text() or ""):
            raise TestFailure("the board does not show the evcc timeout")
    finally:
        b.evcc_start()
    b.wait(lambda: b.charging(), 180, "evcc charging again")
    b.expect_events(r"evcc timeout, failsafe current", r"evcc back after")


def test_wallbox_dies(b):
    """Wallbox stops answering while charging: reported, charging resumes after"""
    b.start_charging()
    b.mark_events()
    b.sim("silent on")
    try:
        # The wallbox's own watchdog stops charging after 15 s without requests.
        b.wait(lambda: b.sim_state()["currents"] == [0, 0, 0], 30,
               "charging stopped by the wallbox watchdog")
        b.wait(lambda: "wallbox not responding" in (b.esp_text() or ""), 90,
               "board reports the wallbox as not responding")
        if b.esp_fault():
            raise TestFailure(f"unexpected safety fault {b.esp_fault()}")
    finally:
        b.sim("silent off")
    b.wait(lambda: "wallbox not responding" not in (b.esp_text() or "x"), 30,
           "board reports the wallbox back")
    history = re.search(r"Wallbox history: = ([^\n]*)", b.esp_status_page())
    b.note(f"status page: {history.group(1) if history else '?'}")
    if not history or "not responding since power-on, last" not in history.group(1):
        raise TestFailure("the status page does not list the outage")
    # silent for at least the 60 s detection, at most until the 90 s wait ran out
    took = re.search(r"ago for ([\d.]+) (s|min)", history.group(1))
    seconds = float(took[1]) * (60 if took[2] == "min" else 1) if took else None
    if seconds is None or not 60 <= seconds <= 180:
        raise TestFailure(f"implausible outage duration: {history.group(1)}")
    b.wait(lambda: b.charging(), 180, "evcc charging again")
    b.expect_events(r"wallbox not responding", r"wallbox answers again after")
    # Before the board gives up (60 s) evcc gets exception 4, afterwards 11.
    b.check_log(allowed=[r"exception '4'", r"exception '11'", r"i/o timeout",
                         r"charger out of sync"])


# The board runs on for a moment on its capacitors after the plug is off,
# while the simulated wallbox stops at once: evcc may see one passthrough
# error (exception 4) before the board goes silent.
ALLOWED_ON_POWER_LOSS = ALLOWED_ON_RESTART + [r"exception '4'"]


def test_power_loss_charging(b):
    """Power loss while charging on 3p: cold start, evcc charges again"""
    if not b.power_switch:
        raise TestSkipped("no POWER_SWITCH in bench.env")
    b.start_charging(pv=7000, phases=3)
    b.mark_log()
    before = b.esp_cycles()
    b.power_cycle()
    b.wait_esp_running(150)
    # the event log starts over, the contactor counters are kept
    events = b.esp_events()
    b.note(f"oldest event after the power loss: {events[-1] if events else None}")
    if not events or "start: power-on" not in events[-1]:
        raise TestFailure("the event log was not cleared by the power loss")
    after = b.esp_cycles()
    b.note(f"contactor cycles {before} -> {after}")
    # the cold start switches a contactor on, and evcc may already have
    # switched back to 3p: the counters only must not go down
    if (not before or not after or any(a < b for a, b in zip(after, before))
            or after[0] + after[1] <= before[0] + before[1]):
        raise TestFailure(f"contactor counters lost in the power loss: {before} -> {after}")
    restart = re.search(r"Last restart: = ([^\n]*)", b.esp_status_page())
    b.note(f"last restart: {restart.group(1) if restart else '?'}")
    if not restart or not restart.group(1).startswith("power-on"):
        raise TestFailure("the board does not report a power-on restart")
    b.wait(lambda: b.charging(), 240, "evcc charging again")
    # Without the RTC cache the board boots on 1p while evcc expected 3p:
    # evcc warns once and takes over the phases.
    # The wallbox answers about 5 s after the board. In between evcc's
    # status reads fail and it keeps status C from before the power loss;
    # when the first good read is the current (0 A) and not the status,
    # evcc warns "disabled but charging" once. Only evcc state: the
    # wallbox reports B and 0 A from its power-on.
    b.check_log(allowed=ALLOWED_ON_POWER_LOSS + [r"phases mismatch",
                                                 r"charger logic error: disabled but charging"])


def test_power_loss_no_car(b):
    """Power loss without car: cold start without a phantom car connect"""
    if not b.power_switch:
        raise TestSkipped("no POWER_SWITCH in bench.env")
    b.sim("car off")
    b.mark_log()
    b.power_cycle()
    b.wait_esp_running(150)
    b.settle(30)
    if any("car connected" in line for line in b.log_since_mark()):
        raise TestFailure("phantom car connect in evcc after the power loss")
    b.check_log(allowed=ALLOWED_ON_POWER_LOSS)


def test_disable_after_switch(b):
    """Disable right after a switch: the current stays at 0 A"""
    b.start_charging(pv=5000, phases=3)
    try:
        b.evcc_post("phases/1")
        b.wait(lambda: b.sim_state()["powered_phases"] == 1 and b.esp_state() == "Running",
               120, "board on 1p and Running")
        b.mark_log()
        b.evcc_post("mode/off")
        b.settle(90)  # nothing on the board may raise the current again
        written = [line for line in b.sim_log_since_mark() if "max current" in line]
        b.note(f"currents written after mode off: {written}")
        if any(float(re.search(r"max current ([\d.]+) A", line).group(1)) > 0 for line in written):
            raise TestFailure("the current went up after evcc disabled charging")
    finally:
        b.evcc_post("phases/0")
    # evcc 0.319 keeps its status C for 60 s after a switch (ignored charge
    # interruption). When that 60 s ends inside a cycle, the status check
    # still ignores the B the wallbox reports while syncCharger() already
    # counts the switch as done and sees "disabled but status C". Only evcc
    # state: the wallbox reports B and 0 A, the check above covers the
    # current.
    b.check_log(allowed=[r"charger logic error: disabled but charging"])


def test_dead_wallbox(b):
    """Dead wallbox: silent wallbox after power-on leads to safety fault 0xE104"""
    b.sim("car off")
    b.sim("silent on")
    b.mark_events()
    b.mark_log()
    try:
        b.esp_reboot()
        b.wait(lambda: b.esp_fault() == "0xE104", 150, "safety fault 0xE104")
        b.expect_events(r"safety fault 0xE104")
        # evcc sees the fault as charger status 11 (error)
        b.wait(lambda: any("invalid status: 11" in line for line in b.log_since_mark()), 60,
               "evcc reports invalid status 11")
    finally:
        b.sim("silent off")
    b.esp_reboot()
    b.wait_esp_running()
    b.wait(lambda: b.lp() and b.lp()["chargerPhases1p3p"], 60, "evcc charger back")


def test_busy_bridge(b):
    """Busy Modbus TCP: many requests while charging, no false evcc timeout"""
    b.start_charging(phases=3)  # on 1p evcc would switch to 3p during the test
    before = b.esp_status_page()
    b.mark_log()
    # Register 4 is answered by the board itself, so the requests come fast and
    # often land while the main loop checks the evcc watchdog.
    end, requests = time.monotonic() + 300, 0
    with socket.create_connection((b.esp_ip, 502), timeout=5) as conn:
        while time.monotonic() < end:
            tid = requests % 0x10000
            conn.sendall(struct.pack(">HHHBBHH", tid, 0, 6, 1, 3, 4, 1))
            reply = conn.recv(256)
            if len(reply) < 9 or reply[7] & 0x80:
                raise TestFailure(f"read of register 4 failed: {reply.hex()}")
            requests += 1
    after = b.esp_status_page()
    b.note(f"{requests} requests in 300 s")
    count = lambda page, pattern: int((re.search(pattern, page) or [0, 0])[1])
    timeouts = [count(p, r"(\d+) timeouts since power-on") for p in (before, after)]
    outages = [count(p, r"(\d+)x not responding") for p in (before, after)]
    if timeouts[1] != timeouts[0]:
        raise TestFailure(f"false evcc timeouts: {timeouts[0]} -> {timeouts[1]}")
    if outages[1] != outages[0]:
        raise TestFailure(f"false wallbox outages: {outages[0]} -> {outages[1]}")
    if any("max current 0.0" in line for line in b.sim_log_since_mark()):
        raise TestFailure("the current dropped to 0 A while charging")
    if not b.charging():
        raise TestFailure("charging stopped")
    b.check_log()


def test_parallel_requests(b):
    """Parallel requests: evcc and the web page switch at once, then switch and restart at once"""
    def web_post(path):
        req = urllib.request.Request(b.esp + path, method="POST")
        urllib.request.urlopen(req, timeout=5).read()

    def at_once(*actions):
        barrier = threading.Barrier(len(actions))
        errors = []
        def run(action):
            barrier.wait()
            try:
                action()
            except Exception as e:  # reported below
                errors.append(e)
        threads = [threading.Thread(target=run, args=(a,)) for a in actions]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            raise TestFailure(f"request failed: {errors[0]}")

    def switch_count():
        match = re.search(r"Phase switches:? = (\d+) since power-on", b.esp_status_page())
        return int(match[1]) if match else None

    start = b.sim_state()["powered_phases"]
    other = 3 if start == 1 else 1
    before = switch_count()
    at_once(lambda: b.esp_write(4, other), lambda: web_post(f"/{other}p"))
    b.wait(lambda: b.sim_state()["powered_phases"] == other and b.esp_state() == "Running",
           120, f"board on {other}p")
    b.settle(10)
    after = switch_count()
    b.note(f"switches {before} -> {after}")
    if after != before + 1:
        raise TestFailure(f"expected exactly one switch, counter {before} -> {after}")

    at_once(lambda: b.esp_write(4, start), lambda: web_post("/reboot"))
    b.wait(lambda: re.search(r"Uptime:? = 00:0[0-2]:", b.esp_status_page()), 60, "ESP32 restarted")
    b.wait_esp_running()
    b.wait(lambda: b.sim_state()["powered_phases"] == start and b.esp_state() == "Running",
           120, f"board back on {start}p")
    # the test switches past evcc, so evcc warns once when its phases differ
    b.check_log(allowed=ALLOWED_ON_RESTART + [r"phases mismatch"])


def test_write_multiple_phases(b):
    """Write Multiple Registers on register 4: invalid values rejected, valid ones switch"""
    def write_multiple(addr, values):
        payload = b"".join(struct.pack(">H", v) for v in values)
        pdu = struct.pack(">BHHB", 16, addr, len(values), len(payload)) + payload
        frame = struct.pack(">HHHB", 1, 0, len(pdu) + 1, 1) + pdu
        with socket.create_connection((b.esp_ip, 502), timeout=5) as conn:
            conn.sendall(frame)
            return conn.recv(256)

    # Invalid value 2 on register 4 must return exception 3 (Illegal Data Value)
    reply = write_multiple(4, [2])
    if len(reply) < 9 or reply[7] != (16 | 0x80) or reply[8] != 3:
        raise TestFailure(f"expected exception 3 for value 2, got {reply.hex()}")

    # Overlapping range across register 4 must return exception 2 (Illegal Data Address)
    reply = write_multiple(4, [1, 0])
    if len(reply) < 9 or reply[7] != (16 | 0x80) or reply[8] != 2:
        raise TestFailure(f"expected exception 2 for a range across register 4, got {reply.hex()}")

    # a valid value switches the phases
    start = b.sim_state()["powered_phases"]
    other = 3 if start == 1 else 1
    reply = write_multiple(4, [other])
    if len(reply) < 12 or reply[7] & 0x80:
        raise TestFailure(f"write to register 4 failed: {reply.hex()}")
    b.wait(lambda: b.sim_state()["powered_phases"] == other and b.esp_state() == "Running",
           120, f"board on {other}p after the write")

    reply = write_multiple(4, [start])
    if len(reply) < 12 or reply[7] & 0x80:
        raise TestFailure(f"write back to {start}p failed: {reply.hex()}")
    b.wait(lambda: b.sim_state()["powered_phases"] == start and b.esp_state() == "Running",
           120, f"board back on {start}p")
    b.check_log(allowed=[r"phases mismatch"])


def test_concurrent_rtu_and_status(b):
    """Concurrent RTU & web status: parallel Modbus TCP, POST /status and connection cap"""
    b.start_charging(phases=3)
    before = b.esp_status_page()
    b.mark_log()
    b.mark_events()

    stop_time = time.monotonic() + 30
    errors = []

    def modbus_worker(worker_id):
        tid = worker_id * 1000
        step = "connect"
        started = time.monotonic()
        requests = 0
        try:
            with socket.create_connection((b.esp_ip, 502), timeout=5) as conn:
                conn.settimeout(5)
                while time.monotonic() < stop_time:
                    tid = (tid + 1) & 0xFFFF
                    # Alternate between input reg 5 (RTU), holding reg 261 (RTU) and reg 4 (virtual)
                    for fc, reg, cnt in ((4, 5, 4), (3, 261, 1), (3, 4, 1)):
                        step = f"read fc {fc} reg {reg}"
                        started = time.monotonic()
                        conn.sendall(struct.pack(">HHHBBHH", tid, 0, 6, 1, fc, reg, cnt))
                        reply = conn.recv(256)
                        requests += 1
                        if len(reply) < 9 or reply[7] & 0x80:
                            raise TestFailure(f"worker {worker_id} read ({fc},{reg}) failed: {reply.hex()}")
        except Exception as e:
            errors.append(f"modbus worker {worker_id}, {step}, after {requests} requests, "
                          f"{time.strftime('%H:%M:%S')}, waited {time.monotonic() - started:.1f} s: {e}")

    def status_worker():
        step = "POST /status"
        started = time.monotonic()
        try:
            while time.monotonic() < stop_time:
                step = "POST /status"
                started = time.monotonic()
                req = urllib.request.Request(b.esp + "/status", method="POST")
                urllib.request.urlopen(req, timeout=5).read()
                step = "GET status page"
                started = time.monotonic()
                if "Memory" not in b.esp_status_page():
                    raise TestFailure("incomplete /status page during concurrent access")
        except Exception as e:
            errors.append(f"status worker, {step}, {time.strftime('%H:%M:%S')}, "
                          f"waited {time.monotonic() - started:.1f} s: {e}")

    # the cap leaves two connections besides evcc's
    threads = [threading.Thread(target=modbus_worker, args=(i,)) for i in range(2)]
    threads.append(threading.Thread(target=status_worker))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        for error in errors:
            b.note(error)
        raise TestFailure(f"concurrent worker failed: {errors[0]}")

    # The client cap (MAX_MODBUS_TCP_CLIENTS = 3) includes evcc's own connection.
    time.sleep(2)  # the worker connections are closed, their tasks end
    conns = []
    try:
        for _ in range(5):
            try:
                s = socket.create_connection((b.esp_ip, 502), timeout=2)
                s.settimeout(1)
                conns.append(s)
            except OSError:
                pass
        alive = 0
        for s in conns:
            try:
                s.sendall(struct.pack(">HHHBBHH", 1, 0, 6, 1, 3, 4, 1))
                if len(s.recv(256)) >= 9:
                    alive += 1
            except OSError:
                pass
        b.note(f"connection cap check: {alive}/5 sockets answered")
        if alive != 2:
            raise TestFailure(f"expected 2 answering sockets besides evcc, got {alive}")
        b.expect_events(r"connections? refused \(client limit reached\)")
        # the cap keeps sockets free for the web server
        if "Memory" not in b.esp_status_page():
            raise TestFailure("status page not reachable while the Modbus clients are at the cap")
    finally:
        for s in conns:
            s.close()

    b.settle(20)  # evcc keeps polling over its own connection
    after = b.esp_status_page()
    count = lambda page, pattern: int((re.search(pattern, page) or [0, 0])[1])
    if count(after, r"(\d+)x not responding") != count(before, r"(\d+)x not responding"):
        raise TestFailure("false wallbox outage during concurrent access")
    if count(after, r"(\d+) timeouts since power-on") != count(before, r"(\d+) timeouts since power-on"):
        raise TestFailure("false evcc timeout during concurrent access")
    if any("max current 0.0" in line for line in b.sim_log_since_mark()):
        raise TestFailure("the current dropped to 0 A during concurrent access")
    if not b.charging(3):
        raise TestFailure("charging stopped during concurrent access")
    b.check_log()



def test_clear_event_log(b):
    """Clear event log: only by POST, survives a restart, counters untouched"""
    cycles = b.esp_cycles()
    if len(b.esp_events()) < 2:
        b.esp_reboot()  # make sure there is something to clear
        b.wait_esp_running()
    before = len(b.esp_events())
    try:
        urllib.request.urlopen(b.esp + "/events", timeout=5).read()
    except urllib.error.HTTPError:
        pass
    if len(b.esp_events()) < before:
        raise TestFailure("GET /events cleared the event log")
    req = urllib.request.Request(b.esp + "/events", data=b"", method="POST")
    urllib.request.urlopen(req, timeout=5).read()
    events = b.esp_events()
    b.note(f"{before} events, after clearing: {events}")
    if len(events) != 1 or "event log cleared on the web page" not in events[0]:
        raise TestFailure(f"the event log was not cleared: {events}")
    if b.esp_cycles() != cycles:
        raise TestFailure(f"clearing changed the contactor counters: {cycles} -> {b.esp_cycles()}")
    b.mark_log()
    b.esp_reboot()
    b.wait_esp_running()
    b.settle(10)
    events = b.esp_events()
    b.note("events after the restart: " + "; ".join(e.split(" | ", 1)[-1] for e in reversed(events)))
    if "event log cleared on the web page" not in events[-1]:
        raise TestFailure("the cleared event log did not survive the restart")
    for pattern in ("restart requested on the web page", "start: software"):
        if not any(pattern in e for e in events):
            raise TestFailure(f"no event /{pattern}/ after the restart")
    # the restart switches a relay on again, which counts
    after = b.esp_cycles()
    if not after or after[2] != cycles[2] or after[0] < cycles[0] or after[1] < cycles[1]:
        raise TestFailure(f"contactor counters lost in the restart: {cycles} -> {after}")
    b.check_log(allowed=ALLOWED_ON_RESTART)


def test_charge_pause(b):
    """Charge pause: the car waits in C1 without PV, the log shows pause, resume and the total"""
    b.sim("wait on")
    try:
        b.start_charging(pv=7000)
        # the board polls the wallbox every 2 s: let it log the start first
        b.wait(lambda: any("charging started" in e for e in b.esp_events()[:3]), 15,
               "event: charging started")
        b.mark_log()
        b.mark_events()
        b.sim("pv 0")
        b.wait(lambda: any("charging paused" in e for e in b.events_since_mark()), 300,
               "event: charging paused")
        if b.sim_state()["status"] != 6:
            raise TestFailure(f"the simulated car is not in C1: status {b.sim_state()['status']}")
        b.sim("pv 7000")
        b.wait(lambda: b.charging(), 240, "evcc charging again")
        b.wait(lambda: any("charging resumed" in e for e in b.events_since_mark()), 30,
               "event: charging resumed")
        b.sim("car off")
        b.wait(lambda: not b.lp()["connected"], 30, "evcc: car disconnected")
        b.settle(5)
        b.expect_events(r"charging stopped, [\d.]+ kWh", r"car disconnected")
        if any("charging started" in e for e in b.events_since_mark()):
            raise TestFailure("the pause ended the charge: a new charge was started")
        # evcc maps C1 to "charging" and warns while it has paused the charge;
        # a real car waiting in C1 does the same, it is no fault of the board
        b.check_log(allowed=[r"charger logic error: disabled but charging"])
    finally:
        b.sim("wait off")


def test_restart_during_switch(b):
    """Restart during a phase switch: charging stops before the contactors open"""
    b.sim("stopdelay 3")  # the car keeps drawing current for 3 s after a stop
    try:
        b.start_charging(pv=7000, phases=3)
        cuts = b.sim_state()["cuts_under_load"]
        b.mark_log()
        for path in ("/1p", "/reboot"):  # the restart lands in WaitingForZero
            req = urllib.request.Request(b.esp + path, method="POST")
            urllib.request.urlopen(req, timeout=5).read()
            time.sleep(0.3)
        b.note("switch to 1p requested on the web page, reboot 0.3 s later")
        b.wait(lambda: re.search(r"Uptime:? = 00:0[0-2]:", b.esp_status_page()), 60, "ESP32 restarted")
        b.wait_esp_running()
        after = b.sim_state()["cuts_under_load"]
        if after != cuts:
            raise TestFailure("the contactors opened while current flowed")
        b.wait(lambda: b.charging(), 240, "evcc charging again")
        # the switch went past evcc, so evcc warns once when its phases differ
        b.check_log(allowed=ALLOWED_ON_RESTART + [r"phases mismatch"])
    finally:
        b.sim("stopdelay 0")


def raw_http(b, request, wait):
    """Send raw bytes to the web server, return the response head ('' if none within wait s)."""
    host = b.esp.split("//", 1)[1].rstrip("/")
    data = b""
    with socket.create_connection((host, 80), timeout=wait) as s:
        s.sendall(request)
        try:
            while b"\r\n\r\n" not in data:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        except socket.timeout:
            pass
    return data.decode("latin-1").split("\r\n\r\n", 1)[0]


def test_web_robustness(b):
    """Web robustness: oversized and stalled requests refused, a stalled OTA upload aborted"""
    b.mark_events()
    sd_before = re.search(r'name="sd" value="(\d+)"', urllib.request.urlopen(b.esp + "/config", timeout=5).read().decode())
    # the web server calls the handler once the body starts
    head = raw_http(b, b"POST /config HTTP/1.1\r\nHost: x\r\nContent-Length: 2000000\r\n\r\nsd=1", 15)
    b.note(f"2 MB form body: {head.splitlines()[0] if head else 'no answer'}")
    if " 413 " not in head:
        raise TestFailure(f"an oversized form body was not refused with 413: {head!r}")
    t0 = time.monotonic()
    head = raw_http(b, b"POST /config HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\nsd=1", 30)
    b.note(f"stalled form body: {head.splitlines()[0] if head else 'no answer'} after {time.monotonic() - t0:.0f} s")
    if " 408 " not in head:
        raise TestFailure(f"a stalled form body was not given up with 408: {head!r}")
    with open(firmware_image(), "rb") as f:
        start = f.read(4096)  # a valid image start, then nothing more
    # During the upload evcc's writes only reach the cache; after the failed
    # upload the board must send them to the wallbox. The car charges at the
    # maximum current, so evcc neither writes a new current (in PV mode it
    # follows every small change) nor undoes ours: it only checks that
    # charging is enabled.
    b.start_charging(pv=20000)
    b.settle(15)
    # a value the wallbox does not have yet (register in 0.1 A, sim in A)
    before = b.sim_state()["max_current"]
    current = 70 if before == 6.0 else 60
    def read_holding(register):
        pdu = struct.pack(">BHH", 3, register, 1)
        frame = struct.pack(">HHHB", 1, 0, len(pdu) + 1, 1) + pdu
        with socket.create_connection((b.esp_ip, 502), timeout=5) as conn:
            conn.sendall(frame)
            reply = conn.recv(256)
        if len(reply) < 11 or reply[7] & 0x80:
            raise TestFailure(f"Modbus read of {register} failed: {reply.hex()}")
        return struct.unpack(">H", reply[9:11])[0]
    result = {}
    def upload():
        result["head"] = raw_http(b, b"POST /update?name=heidelberg-1p3p.bin HTTP/1.1\r\nHost: x\r\n"
                                  b"Content-Type: application/octet-stream\r\nContent-Length: 500000\r\n\r\n"
                                  + start, 60)
    t0 = time.monotonic()
    thread = threading.Thread(target=upload)
    thread.start()
    time.sleep(10)  # past the erase, the upload is stalled now
    b.esp_write(261, current)
    b.esp_write(259, 0)  # lock: only reaches the cache during the upload
    if b.sim_state()["max_current"] != before or b.sim_state()["lock"] != 1:
        raise TestFailure("a write during the upload reached the wallbox at once")
    if read_holding(259) != 1:
        raise TestFailure("the cache does not report the wallbox as unlocked")
    thread.join()
    head = result.get("head", "")
    b.note(f"stalled OTA upload: {head.splitlines()[0] if head else 'no answer'} after {time.monotonic() - t0:.0f} s")
    if " 408 " not in head:
        raise TestFailure(f"a stalled OTA upload was not aborted: {head!r}")
    b.wait(lambda: b.sim_state()["max_current"] == current / 10 and b.sim_state()["lock"] == 0, 5,
           f"the current ({current / 10} A) and the lock written during the upload reach the wallbox")
    b.esp_write(259, 1)  # unlock again, evcc would do it on the next status 10
    for value in ("abc", "-1", "500", "700000"):
        resp = urllib.request.urlopen(urllib.request.Request(
            b.esp + "/config", data=f"sd={value}".encode(), method="POST"), timeout=5)
        if "err=sd" not in resp.geturl():
            raise TestFailure(f"switch delay {value!r} was accepted")
    # a valid delay with an invalid address: nothing may be saved
    resp = urllib.request.urlopen(urllib.request.Request(
        b.esp + "/config", data=b"sd=5000&wifimode=static&wifiip=999.1.1.1", method="POST"), timeout=5)
    if "err=ip" not in resp.geturl():
        raise TestFailure(f"an invalid WiFi address was accepted: {resp.geturl()}")
    # An address field far beyond an address, padded with blanks: the board
    # saves the fields as they come, also with DHCP, and NVS refuses 4000
    # bytes and more (the board restarted). modbus/telnet: should the form
    # be accepted after all, it must not switch Modbus off.
    # A leading blank: the check accepted it, the network setup at the next
    # start did not, and the static address was silently not used.
    for field, value in (("wifiip", "1.2.3.4" + " " * 4010), ("wifidns2", "1.2.3.4" + " " * 4010),
                         ("wifiip", " 192.168.178.50")):
        try:
            resp = urllib.request.urlopen(urllib.request.Request(
                b.esp + "/config", data=f"modbus=1&telnet=1&{field}={value}".encode(),
                method="POST"), timeout=10)
        except OSError as err:
            raise TestFailure(f"{field} with {len(value)} characters was not answered: {err}")
        if "err=ip" not in resp.geturl():
            raise TestFailure(f"{field}={value[:20]!r} ({len(value)} characters) was accepted: {resp.geturl()}")
    sd_after = re.search(r'name="sd" value="(\d+)"', urllib.request.urlopen(b.esp + "/config", timeout=5).read().decode())
    if not sd_before or not sd_after or sd_before[1] != sd_after[1]:
        raise TestFailure(f"switch delay changed: {sd_before and sd_before[1]} -> {sd_after and sd_after[1]}")
    b.wait_esp_running(30)
    if any("start:" in e for e in b.events_since_mark()):
        raise TestFailure("the board restarted")
    # evcc did not write that current itself and sets its own again; if it
    # reads the lock before the test unlocks, it unlocks and reports status 10
    b.check_log(allowed=[r"charger out of sync", r"invalid status: 10"])


def test_silent_during_switch(b):
    """Wallbox silent before a phase switch: the switch is given up, no fault, contactors untouched"""
    b.start_charging(pv=7000, phases=3)
    cuts = b.sim_state()["cuts_under_load"]
    def switch_status():
        match = re.search(r"Phase switches:? = (\d+) since power-on(, last \dp to \dp)?", b.esp_status_page())
        if not match:
            raise TestFailure("no phase switch count on the status page")
        return match.group(1), match.group(2)
    switches = switch_status()
    b.mark_events()
    b.mark_log()
    b.sim("silent on")
    try:
        urllib.request.urlopen(urllib.request.Request(b.esp + "/1p", method="POST"), timeout=5).read()
        b.note("switch to 1p requested on the web page while the wallbox is silent")
        b.wait(lambda: any("given up" in e for e in b.events_since_mark()), 120,
               "event: phase switch given up")
        if b.esp_fault():
            raise TestFailure(f"unexpected safety fault {b.esp_fault()}")
        if b.sim_state()["powered_phases"] != 3:
            raise TestFailure("the contactors were switched although the wallbox did not answer")
        if switch_status() != switches:
            raise TestFailure(f"the given up switch counts as a switch: {switches} -> {switch_status()}")
    finally:
        b.sim("silent off")
    b.wait(lambda: "wallbox not responding" not in (b.esp_text() or "x"), 30,
           "board reports the wallbox back")
    b.wait(lambda: b.charging(3), 180, "evcc charging again on 3p")
    if b.sim_state()["cuts_under_load"] != cuts:
        raise TestFailure("the contactors opened while current flowed")
    b.expect_events(r"wallbox not responding", r"phase switch 3p to 1p \(web page\) given up",
                    r"wallbox answers again after")
    # the web page switched past evcc: while the switch ran, register 4
    # reported 1p, so evcc warns about the phases like in test 27
    b.check_log(allowed=[r"exception '4'", r"exception '11'", r"i/o timeout",
                         r"charger out of sync", r"phases mismatch"])


def test_late_answers(b):
    """Late wallbox answers (after the 500 ms timeout): no wrong values, no crash"""
    b.start_charging(pv=7000, phases=3)
    crashes_before = b.esp_crashes()
    current = b.sim_state()["max_current"]
    late_before = b.sim_state()["late_sent"]
    count = 60
    # LATE="<ms> <jitter>" tries other delays, e.g. "375 75" or "700 100"
    delay, jitter = (int(v) for v in os.environ.get("LATE", "500 15").split())
    b.mark_events()
    b.mark_log()
    b.sim(f"late {delay} {count} {jitter}")
    try:
        b.note(f"the next {count} answers come {delay - jitter}-{delay + jitter} ms late")
        b.wait(lambda: b.sim_state()["late_sent"] - late_before >= count, 240,
               f"{count} late answers sent")
    finally:
        b.sim("late 0 0")
    b.settle(10)
    restarts = [e for e in b.events_since_mark() if "start:" in e]
    if restarts:
        raise TestFailure(f"the board restarted: {restarts}")
    if b.esp_crashes() != crashes_before:
        raise TestFailure(f"crash recorded: {crashes_before} -> {b.esp_crashes()}")
    b.wait(lambda: b.charging(3), 120, "evcc charging on 3p")
    state = b.sim_state()
    if state["lock"] != 1 or state["max_current"] < 6:
        raise TestFailure(f"wallbox left in a wrong state: lock {state['lock']}, "
                          f"max current {state['max_current']} A (before {current} A)")
    # single answers time out: evcc may see exception 4 or a timeout, but
    # never a value that belongs to another request (e.g. status 7 read as
    # 7 W charge power). Covered up to 700 ms after the request (respond
    # timeout + pause), RTU cannot tell later answers apart.
    allowed = [r"exception '4'", r"i/o timeout"]
    # A write whose answer came too late failed for evcc, but the wallbox
    # took it: evcc then measures the new current while it still expects the
    # old one, and warns once. No wrong value: RTU cannot tell a lost answer
    # from a lost request.
    if any(re.search(r"set charge current limit .*exception '4'", line) for line in b.log_since_mark()):
        allowed.append(r"charger logic error: current mismatch")
    b.check_log(allowed=allowed,
                forbidden=[r"invalid status", r"implausible", r"exception '2'", r"exception '3'",
                           r"charge power: [1-9]\d?W"])


def test_config_survives_restart(b):
    """Config save: a valid switch delay is saved without error and survives a restart"""
    def config_page():
        return urllib.request.urlopen(b.esp + "/config", timeout=5).read().decode()
    def save(delay):
        # modbus/telnet: a form without them would switch Modbus off
        resp = urllib.request.urlopen(urllib.request.Request(
            b.esp + "/config", data=f"sd={delay}&modbus=1&telnet=1".encode(), method="POST"), timeout=5)
        if "err=" in resp.geturl():
            raise TestFailure(f"saving switch delay {delay} failed: {resp.geturl()}")
    m = re.search(r'name="sd" value="(\d+)"', config_page())
    if not m:
        raise TestFailure("no switch delay on the config page")
    before = int(m[1])
    delay = before + 1000 if before + 1000 <= 600000 else before - 1000
    b.mark_events()
    save(delay)
    try:
        # The setter writes first and only then takes the value: what the
        # page shows must be what NVS holds after a restart.
        b.esp_reboot()
        b.wait_esp_running()
        m = re.search(r'name="sd" value="(\d+)"', config_page())
        b.note(f"switch delay {before} -> {delay} ms, after the restart {m and m[1]} ms")
        if not m or int(m[1]) != delay:
            raise TestFailure(f"switch delay after the restart: {m and m[1]}, saved {delay}")
    finally:
        save(before)
    if any("could not be saved" in e for e in b.events_since_mark()):
        raise TestFailure("the event log reports a failed save")
    b.check_log(allowed=ALLOWED_ON_RESTART)


def post_cycle_base(esp, values):
    """POST /cycles with (1p, 3p, switches) as text; the redirect target"""
    data = urllib.parse.urlencode({"c1p": values[0], "c3p": values[1], "csw": values[2]}).encode()
    req = urllib.request.Request(esp + "/cycles", data=data, method="POST")
    return urllib.request.urlopen(req, timeout=5).geturl()


def test_cycle_start_values(b):
    """Contactor cycle start values: added to the counters, logged, checked, kept over a restart"""
    # the heading follows the wallbox model
    for path in ("/", "/status", "/config"):
        page = urllib.request.urlopen(b.esp + path, timeout=5).read().decode("utf-8", "replace")
        if "<h2>Heidelberg Phase Switch</h2>" not in page or "<title>Heidelberg Phase Switch" not in page:
            raise TestFailure(f"{path}: heading is not 'Heidelberg Phase Switch'")
    before = b.esp_cycles()
    if not before:
        raise TestFailure("no contactor cycles on the status page")
    try:
        post_cycle_base(b.esp, (100, 2000, 30000))
        got = b.esp_cycles()
        b.note(f"counters {before}, with start values {got}")
        if got != (before[0] + 100, before[1] + 2000, before[2] + 30000):
            raise TestFailure(f"start values not added: {before} -> {got}")
        if "(incl. start values)" not in b.esp_status_page():
            raise TestFailure("no '(incl. start values)' on the status page")
        events = [e for e in b.esp_events()[:3] if "start value set on the web page" in e]
        if len(events) != 3:
            raise TestFailure(f"expected 3 start value events: {b.esp_events()[:3]}")
        for bad in (("10000001", "0", "0"), ("-1", "0", "0"), ("abc", "0", "0"), ("", "0", "0"), ("1 ", "0", "0")):
            if "err=cycles" not in post_cycle_base(b.esp, bad):
                raise TestFailure(f"invalid start value accepted: {bad}")
        if b.esp_cycles() != got:
            raise TestFailure(f"an invalid start value changed the counters: {b.esp_cycles()}")
        b.esp_reboot()
        b.wait_esp_running()
        after = b.esp_cycles()
        # the restart switches a relay on again, which counts
        if not after or after[2] != got[2] or after[0] < got[0] or after[1] < got[1]:
            raise TestFailure(f"start values lost in the restart: {got} -> {after}")
    finally:
        post_cycle_base(b.esp, (0, 0, 0))
    final = b.esp_cycles()
    if final[2] != before[2] or "(since v1.2.0)" not in b.esp_status_page():
        raise TestFailure(f"start values 0 do not give the counters back: {before} -> {final}")


TESTS = [
    test_boot, test_pv_charging, test_auto_1p, test_auto_3p, test_manual_switch,
    test_current_after_switch, test_switch_without_evcc, test_switch_while_disabled,
    test_restart_charging, test_ota_charging, test_restart_no_car, test_restart_on_3p,
    test_unplug, test_unplug_during_restart, test_plug_during_switch, test_double_switch,
    test_house_spike, test_mode_off, test_evcc_restart, test_evcc_down, test_wallbox_dies,
    test_dead_wallbox, test_power_loss_charging, test_power_loss_no_car,
    test_disable_after_switch, test_busy_bridge, test_parallel_requests,
    test_write_multiple_phases, test_concurrent_rtu_and_status, test_clear_event_log,
    test_charge_pause, test_restart_during_switch, test_web_robustness,
    test_silent_during_switch, test_late_answers, test_config_survives_restart,
    test_cycle_start_values,
]

# tests that end in a safety fault on purpose
EXPECTS_FAULT = {test_dead_wallbox}
# a wallbox that does not answer cannot be locked before the power goes off
# and a power loss of the board cuts the wallbox without locking it first
EXPECTS_ENERGY_LOSS = {test_dead_wallbox, test_power_loss_charging, test_power_loss_no_car}
# cutting the board's power drops the contactors while the car charges, and
# the sagging supply voltage may be reported as a brownout
EXPECTS_POWER_LOSS = {test_power_loss_charging, test_power_loss_no_car}
# a start no test asks for: the tests restart by software or cut the power
ABNORMAL_START = r"start: (?!software|power-on)"


def prepare(b):
    """Common start state: car unplugged, no PV, evcc in PV mode, short delays."""
    b.sim("silent off")
    b.sim("wait off")
    b.sim("stopdelay 0")
    b.sim("phases auto")
    b.sim("car off")
    b.sim("pv 0")
    b.sim("house 500")
    if b.lp() is None:
        b.evcc_start()
    if b.esp_fault():
        b.note(f"ESP32 in fault {b.esp_fault()}, rebooting")
        b.esp_reboot()
    b.wait_esp_running()
    b.evcc_post("mode/pv")
    b.evcc_post("phases/0")
    b.evcc_post("enable/delay/30")
    b.evcc_post("disable/delay/30")
    b.wait(lambda: not b.lp()["connected"], 30, "evcc: no car")
    # A switch behind evcc's back (by hand, or a previous run) leaves evcc
    # expecting other phases; evcc would log a phases mismatch on the next
    # car connect. Bring the board to the phases evcc expects.
    expected = b.lp()["phasesActive"]
    if expected in (1, 3) and b.sim_state()["powered_phases"] != expected:
        b.note(f"board on {b.sim_state()['powered_phases']}p, evcc expects {expected}p: switching")
        b.esp_write(4, expected)
        b.wait(lambda: b.sim_state()["powered_phases"] == expected and b.esp_state() == "Running",
               120, f"board on {expected}p")


def snapshot(b):
    """State before a test that check_invariants() compares with afterwards."""
    st = b.sim_state()
    events = b.esp_events()
    return {"lost": st["energy_lost_wh"], "cuts": st["cuts_under_load"],
            "crashes": b.esp_crashes(), "event": events[0] if events else None}


def check_invariants(b, test, before):
    """Checks after every test: no energy lost, no unexpected safety fault,
    the contactors never opened under load, no crash, no unexpected restart."""
    st = b.sim_state()
    lost = st["energy_lost_wh"] - before["lost"]
    if lost > 0 and test not in EXPECTS_ENERGY_LOSS:
        raise TestFailure(f"the wallbox lost {lost:.1f} Wh of its energy counter")
    if test not in EXPECTS_FAULT and b.esp_fault():
        raise TestFailure(f"unexpected safety fault {b.esp_fault()}")
    if st["cuts_under_load"] != before["cuts"] and test not in EXPECTS_POWER_LOSS:
        raise TestFailure("the contactors opened while current flowed")
    # the crash counter starts over with a power loss
    crashes = b.esp_crashes()
    if crashes > before["crashes"]:
        raise TestFailure(f"the board crashed: {before['crashes']} -> {crashes} crashes on the status page")
    events = b.esp_events()
    if before["event"] in events:
        events = events[:events.index(before["event"])]
    abnormal = [e for e in events if re.search(ABNORMAL_START, e)]
    if abnormal and test not in EXPECTS_POWER_LOSS:
        raise TestFailure(f"unexpected restart: {abnormal}")


def cleanup(b):
    b.sim("car off")
    b.sim("pv 0")
    b.sim("silent off")
    if b.lp() is None:
        b.evcc_start()
    b.evcc_post("enable/delay/60")
    b.evcc_post("disable/delay/60")


def soak(b, minutes):
    """PV following a sine curve between 1 and 8 kW (10 min period)."""
    b.sim("car on")
    before = snapshot(b)
    b.mark_log()
    end = time.monotonic() + minutes * 60
    switches, last_phases = 0, None
    while time.monotonic() < end:
        t = time.monotonic() % 600 / 600
        pv = int(4500 + 3500 * math.sin(2 * math.pi * t))
        b.sim(f"pv {pv}")
        st = b.sim_state()
        if last_phases and st["powered_phases"] and st["powered_phases"] != last_phases:
            switches += 1
            b.note(f"switch to {st['powered_phases']}p (#{switches}), pv {pv} W")
        last_phases = st["powered_phases"] or last_phases
        if b.esp_fault():
            raise TestFailure(f"safety fault {b.esp_fault()}")
        time.sleep(10)
    b.note(f"{switches} phase switches")
    check_invariants(b, None, before)
    b.check_log()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tests", nargs="*", type=int, help="test numbers (default: all)")
    parser.add_argument("--list", action="store_true", help="list the tests")
    parser.add_argument("--verbose", action="store_true", help="log every passed wait")
    parser.add_argument("--soak", type=int, metavar="MINUTES", help="run the soak test instead")
    args = parser.parse_args()

    if args.list:
        for i, test in enumerate(TESTS, 1):
            known = " (known issue)" if hasattr(test, "known_issue") else ""
            print(f"{i:2}  {test.__doc__}{known}")
        return 0

    b = Bench(load_env(), args.verbose)
    try:
        b.sim("json")
    except OSError:
        sys.exit(f"simulator not reachable on port {b.sim_port}: start the bench first, "
                 "bench/start.sh (see bench/README.md)")
    # Starting evcc here would race with bench/start.sh, which starts it once
    # the simulated wallbox answers; tests that stop evcc start it themselves.
    deadline = time.monotonic() + 90
    while b.lp() is None:
        if time.monotonic() > deadline:
            sys.exit("evcc not reachable: start the bench with bench/start.sh and wait "
                     "until it prints \"evcc UI: ...\"")
        time.sleep(2)
    if args.soak:
        prepare(b)
        try:
            soak(b, args.soak)
            print("PASS")
            return 0
        except TestFailure as err:
            print(f"FAIL: {err}")
            return 1
        finally:
            cleanup(b)

    selected = args.tests or list(range(1, len(TESTS) + 1))
    results = []
    started = time.monotonic()
    try:
        print("preparing the bench...")
        prepare(b)
        for number in selected:
            test = TESTS[number - 1]
            known = getattr(test, "known_issue", None)
            print(f"\n[{number}] {test.__doc__}", flush=True)
            t0 = time.monotonic()
            try:
                prepare(b)
                before = snapshot(b)
            except TestFailure as err:
                results.append((number, test.__doc__, "FAIL", time.monotonic() - t0, f"setup: {err}"))
                print(f"    FAIL in setup: {err}")
                continue
            try:
                b.mark_log()
                test(b)
                check_invariants(b, test, before)
                result = "FIXED?" if known else "PASS"
                detail = "passes although marked as known issue: " + known if known else ""
            except TestSkipped as err:
                result, detail = "SKIP", str(err)
            except TestFailure as err:
                result, detail = ("KNOWN", known) if known else ("FAIL", str(err))
                if known:
                    print(f"    (failure: {err})")
            results.append((number, test.__doc__, result, time.monotonic() - t0, detail))
            print(f"    {result}{': ' + detail if detail else ''}")
    except KeyboardInterrupt:
        print("\ninterrupted")
    finally:
        try:
            cleanup(b)
        except (OSError, TestFailure) as err:
            print(f"cleanup failed: {err}")

    print(f"\n{'#':>2}  {'result':6} {'time':>6}  test")
    for number, doc, result, duration, _ in results:
        print(f"{number:2}  {result:6} {duration:5.0f}s  {doc}")
    counts = {r: sum(1 for x in results if x[2] == r) for r in ("PASS", "FAIL", "KNOWN", "FIXED?", "SKIP")}
    print(f"\n{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped, {counts['KNOWN']} known issues, "
          f"{counts['FIXED?']} known issues passing, {(time.monotonic() - started) / 60:.1f} min")
    return 1 if counts["FAIL"] or len(results) < len(selected) else 0


if __name__ == "__main__":
    sys.exit(main())
