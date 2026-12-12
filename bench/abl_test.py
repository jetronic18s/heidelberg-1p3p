#!/usr/bin/env python3
"""ABL eMH1 bench tests: evcc (abl driver) -> ESP32 bridge -> scripts/abl_sim.py.

Setup (see docs/abl-emh1-design.md): the bench board runs in ABL eMH1 mode,
RS485 goes to the USB adapter with scripts/abl_sim.py (topology B, with
--esp-url so it follows K1), and an evcc with the abl patch talks to the
board with 'modbus: rs485tcpip' (../evcc_testbench/abl/evcc.yaml, binary
evcc-abl-0.319.0, own database). Wiring of the board as for bench_test.py:
relay 2 COM to GND, NC to input 2 (the relay plays K1, its NC contact the
auxiliary contact).

Usage: bench/abl_test.py [--esp 192.168.178.51] [test numbers]
       bench/abl_test.py --soak MINUTES
       bench/abl_test.py --random MINUTES [--seed N]
"""
import argparse
import json
import math
import os
import random
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BENCH_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "evcc_testbench")


class TestFailure(Exception):
    pass


def lrc(data):
    return (-sum(data)) & 0xFF


def ascii_frame(hexpdu):
    raw = bytes.fromhex(hexpdu)
    return (":" + hexpdu.upper() + "%02X" % lrc(raw) + "\r\n").encode()


class Bench:
    def __init__(self, esp, evcc, sim_port, plug=None):
        self.plug = plug
        self.esp = esp
        self.evcc = evcc
        self.sim_port = sim_port

    def note(self, msg):
        print(f"    {time.strftime('%H:%M:%S')} {msg}", flush=True)

    # simulator
    def sim(self, command):
        with socket.create_connection(("127.0.0.1", self.sim_port), timeout=3) as c:
            c.sendall((command + "\n").encode())
            return c.makefile().readline().strip()

    def sim_state(self):
        return json.loads(self.sim("json"))

    # ESP32
    def esp_get(self, path, timeout=5):
        return urllib.request.urlopen(f"http://{self.esp}{path}", timeout=timeout).read().decode("utf-8", "replace")

    def esp_post(self, path):
        req = urllib.request.Request(f"http://{self.esp}{path}", data=b"", method="POST")
        urllib.request.urlopen(req, timeout=5).read()

    def esp_switch_state(self):
        try:
            m = re.search(r"<h3>([^<]*)", self.esp_get("/", timeout=3))
            return m.group(1) if m else ""
        except OSError:
            return ""

    def esp_status(self):
        rows = re.findall(r"<td>([^<:]+):</td><td>([^<]*)", self.esp_get("/status"))
        out = {}
        for k, v in rows:
            out.setdefault(k, v)  # first "State" is the phase switch
        return out

    def esp_events(self):
        text = re.sub(r"<[^>]*>", "\n", self.esp_get("/status"))
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        if "Events" not in lines:
            return []
        lines = lines[lines.index("Events") + 1:]
        return [f"{lines[i]} {lines[i + 1]}" for i in range(0, len(lines) - 1, 2) if lines[i][:2].isdigit()]

    def ascii(self, hexpdu, timeout=1.0):
        """One request over the bridge; the answer line or None."""
        with socket.create_connection((self.esp, 502), timeout=3) as s:
            s.settimeout(timeout)
            s.sendall(ascii_frame(hexpdu))
            try:
                return s.recv(200).decode().strip() or None
            except socket.timeout:
                return None

    # Tasmota plug that feeds the board (its /cm API is off: the web toggle is used)
    def plug_get(self, path):
        # the plug is on WLAN and sometimes slow: several tries
        for attempt in range(5):
            try:
                return urllib.request.urlopen(f"{self.plug}{path}", timeout=10).read().decode("utf-8", "replace")
            except OSError:
                if attempt == 4:
                    raise
                time.sleep(2)

    def plug_on(self):
        text = self.plug_get("/?m=1")
        return text.rstrip().endswith("ON") or ">ON<" in text

    def plug_set(self, on):
        # the web toggle: toggle only while the state is wrong, and check again
        deadline = time.monotonic() + 60
        while self.plug_on() != on:
            if time.monotonic() > deadline:
                raise TestFailure("plug " + ("on" if on else "off") + " failed")
            self.plug_get("/?m=1&o=1")
            time.sleep(2)

    # evcc
    def lp(self):
        try:
            d = json.load(urllib.request.urlopen(f"{self.evcc}/api/state", timeout=5))
        except (OSError, ValueError):
            return None
        d = d.get("result", d)
        return d["loadpoints"][0]

    def evcc_post(self, path):
        req = urllib.request.Request(f"{self.evcc}/api/loadpoints/1/{path}", method="POST")
        try:
            urllib.request.urlopen(req, timeout=5).read()
        except urllib.error.HTTPError as err:
            raise TestFailure(f"evcc POST {path}: HTTP {err.code}")

    def evcc_pids(self):
        out = subprocess.run(["ps", "-eo", "pid,comm"], capture_output=True, text=True).stdout.split("\n")
        return [int(l.split()[0]) for l in out if len(l.split()) > 1 and l.split()[1].startswith("evcc-abl")]

    def evcc_stop(self):
        for pid in self.evcc_pids():
            os.kill(pid, signal.SIGTERM)
        self.wait(lambda: not self.evcc_pids(), 20, "evcc stopped")

    def evcc_start(self):
        subprocess.Popen(["./evcc-abl-0.319.0", "--config", "abl/evcc.yaml", "--database", "abl/evcc.db",
                          "--disable-auth", "--disable-onboarding"], cwd=BENCH_DIR,
                         stdout=open(os.path.join(BENCH_DIR, "abl", "evcc.log"), "a"), stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
        self.wait(lambda: self.lp() is not None, 60, "evcc running")
        # the state answers before the loadpoint API: a POST right after the
        # start got HTTP 404 (2026-12-12), so wait until one is accepted
        self.wait(self.evcc_api_ready, 30, "evcc loadpoint API ready")

    def evcc_api_ready(self):
        mode = (self.lp() or {}).get("mode")
        if not mode:
            return False
        try:
            self.evcc_post(f"mode/{mode}")
            return True
        except (TestFailure, OSError):
            return False

    def wait(self, condition, timeout, description):
        deadline = time.monotonic() + timeout
        while True:
            try:
                if condition():
                    return
            except (OSError, ValueError, KeyError):
                pass
            if time.monotonic() > deadline:
                raise TestFailure(f"timeout ({timeout} s) waiting for: {description}")
            time.sleep(0.5)

    def check(self, condition, description):
        if not condition:
            raise TestFailure(description)

    def charging_on(self, phases):
        s = self.sim_state()
        return (s["state"] == "C2" and s["powered_phases"] == phases
                and sum(1 for c in s["currents"] if c >= 1) == phases)


def prepare(b):
    b.sim("phases auto")
    b.sim("meter on")
    b.sim("dropicmax 0")
    b.sim("silent off")
    b.sim("car off")
    b.sim("pv 0")
    b.evcc_post("mode/pv")
    b.evcc_post("phases/0")
    b.evcc_post("maxcurrent/16")
    if "Fault" in b.esp_switch_state():
        raise TestFailure("the board is in a safety fault: restart it first")
    b.wait(lambda: "Running" in b.esp_switch_state(), 60, "phase switch idle")


# ---------------------------------------------------------------- tests

def test_bridge(b):
    """Bridge: cache answers, 0x0036, invalid frames like the box"""
    a = b.ascii("010300040001")
    b.check(a and a.startswith(">01030204"), f"0x0004: {a}")
    a = b.ascii("0103000F0005")
    b.check(a and a.startswith(">01030A0F3F"), f"0x000F: {a}")
    a = b.ascii("010300500008")
    b.check(a and a.startswith(">0103105000"), f"0x0050: {a}")
    a = b.ascii("010300360001")
    b.check(a in (">0103020001F9", ">0103020003F7"), f"0x0036: {a}")
    b.check(b.ascii("010300010001") is None, "0x0001 with count 1 must stay unanswered")
    b.check(b.ascii("020300040001") is None, "device ID 2 must stay unanswered")
    with socket.create_connection((b.esp, 502), timeout=3) as s:
        s.settimeout(1.0)
        s.sendall(b":01030004000100\r\n")
        try:
            got = s.recv(100)
        except socket.timeout:
            got = b""
        b.check(not got, f"bad LRC answered: {got!r}")
    a = b.ascii("011000140001020010")
    b.check(a == ">0190046B", f"Icmax 0x0010 must give the box's exception: {a}")


def test_pv_charging(b):
    """PV charging on 1p, evcc detects 1p"""
    b.evcc_post("phases/1")
    b.sim("pv 6000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1), 90, "charging on 1p")
    b.wait(lambda: b.lp()["charging"] and b.lp()["phasesActive"] == 1, 60, "evcc: charging on 1p")


def switch_while_charging(b, start, target):
    cuts = b.sim_state()["cuts_under_load"]
    b.evcc_post(f"phases/{start}")
    b.sim("pv 9000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(start), 120, f"charging on {start}p")
    b.note(f"charging on {start}p: {b.sim_state()['currents']}")
    b.evcc_post(f"phases/{target}")
    b.wait(lambda: b.charging_on(target), 120, f"charging on {target}p after the switch")
    b.check(b.sim_state()["cuts_under_load"] == cuts, "K1 switched under load")
    events = b.esp_events()
    b.check(any(f"phase switch {start}p to {target}p (evcc)" in e for e in events[:3]),
            f"no switch event: {events[:3]}")
    b.note(events[0])


def test_switch_up(b):
    """Switch 1p -> 3p while charging, no cut under load"""
    switch_while_charging(b, 1, 3)


def test_switch_down(b):
    """Switch 3p -> 1p while charging, no cut under load"""
    switch_while_charging(b, 3, 1)


def test_web_switch(b):
    """Web page switch without a car"""
    for target in (3, 1):
        b.esp_post(f"/{target}p")
        b.wait(lambda: b.esp_switch_state().startswith(f"{target}P Running"), 30, f"{target}P Running")
        b.wait(lambda: b.sim_state()["powered_phases"] == target, 10, f"simulator on {target}p")
        st = b.esp_status()
        b.check("none" in st.get("Safety Fault", ""), f"fault: {st.get('Safety Fault')}")


def test_no_e0_for_evcc(b):
    """While switching evcc never sees E0 or Icmax off"""
    b.evcc_post("phases/1")
    b.sim("pv 9000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1), 120, "charging on 1p")
    b.evcc_post("phases/3")
    seen = set()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        st = b.ascii("010300040001")
        lim = b.ascii("0103000F0005")
        if st:
            seen.add(st[9:11])
        if lim:
            b.check(lim[19:23] != "03E8", f"evcc would see Icmax off while switching: {lim}")
        if b.esp_switch_state().startswith("3P Running") and b.charging_on(3):
            break
        time.sleep(0.2)
    b.check("E0" not in seen, f"evcc saw E0: states {sorted(seen)}")
    b.note(f"states seen over the bridge: {sorted(seen)}")


def test_restart_charging(b):
    """Restart while charging on 3p: stop first, no cut, charging resumes"""
    cuts = b.sim_state()["cuts_under_load"]
    b.evcc_post("phases/3")
    b.sim("pv 9000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(3), 120, "charging on 3p")
    b.esp_post("/reboot")
    b.wait(lambda: b.esp_switch_state() == "", 20, "board restarting")
    b.wait(lambda: "Running" in b.esp_switch_state(), 60, "board back")
    b.wait(lambda: b.sim_state()["state"] == "C2", 120, "charging again")
    b.check(b.sim_state()["cuts_under_load"] == cuts, "K1 opened under load at the restart")


def test_evcc_watchdog(b):
    """evcc watchdog: Icmax off 60 s after evcc stops, charging resumes"""
    b.evcc_post("phases/1")
    b.sim("pv 6000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1), 120, "charging on 1p")
    b.evcc_stop()
    t0 = time.monotonic()
    b.wait(lambda: b.sim_state()["state"] != "C2", 90, "charging stopped by the watchdog")
    took = time.monotonic() - t0
    b.note(f"stopped {took:.0f} s after evcc")
    b.check(took > 45, f"stopped too early ({took:.0f} s)")
    b.check("ACTIVE" in b.esp_status().get("evcc watchdog", ""), "watchdog not shown as active")
    b.evcc_start()
    b.wait(lambda: b.sim_state()["state"] == "C2", 120, "charging again with evcc")
    events = b.esp_events()
    b.check(any("evcc back" in e for e in events[:4]) and any("evcc timeout" in e for e in events[:5]),
            f"events: {events[:5]}")


def test_wallbox_silent(b):
    """Wallbox silent while charging: outage shown, bridge silent, back again"""
    b.evcc_post("phases/1")
    b.sim("pv 6000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1), 120, "charging on 1p")
    b.sim("silent on")
    try:
        b.wait(lambda: "NOT ANSWERING" in b.esp_status().get("Wallbox", ""), 30, "outage on the status page")
        b.check(b.ascii("010300040001") is None, "the bridge answered from a stale cache")
    finally:
        b.sim("silent off")
    b.wait(lambda: b.esp_status().get("Wallbox", "").startswith("ok"), 30, "wallbox answering again")
    b.wait(lambda: b.sim_state()["state"] == "C2", 120, "charging again")


def test_box_reset(b):
    """Box restarts while charging: the board restores Icmax at once"""
    # evcc in "now" with a 10 A limit writes a fixed Icmax: the PV control
    # would change it while the box restarts (the car draws the box default)
    b.evcc_post("phases/1")
    b.evcc_post("maxcurrent/10")
    b.evcc_post("mode/now")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1) and 0x00A0 <= b.sim_state()["icmax_duty"] <= 0x00A8, 120,
           "charging on 1p with 10 A")
    before = b.sim_state()["icmax_duty"]
    b.sim("reset")
    b.wait(lambda: not b.sim_state()["answering"], 5, "box restarting")
    b.wait(lambda: b.sim_state()["answering"], 20, "box answering again")
    t0 = time.monotonic()
    b.wait(lambda: b.sim_state()["icmax_duty"] == before, 10, f"Icmax restored to {before:#06x}")
    took = time.monotonic() - t0
    b.note(f"Icmax restored {took:.1f} s after the box answered again")
    b.check(took < 5, f"Icmax restored too late ({took:.1f} s): the car charged at the default")


def test_no_meter_switch(b):
    """Box without current meter: switch while charging, no E0 under load"""
    b.sim("meter off")
    try:
        switch_while_charging(b, 1, 3)
    finally:
        b.sim("meter on")


def test_icmax_lost_at_switch(b):
    """03E8 lost at the switch start: written again, switch completes, no fault"""
    b.evcc_post("phases/1")
    b.sim("pv 9000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1), 120, "charging on 1p")
    b.sim("dropicmax 1")
    b.evcc_post("phases/3")
    b.wait(lambda: b.charging_on(3), 120, "charging on 3p after the switch")
    st = b.esp_status()
    b.check("none" in st.get("Safety Fault", ""), f"fault: {st.get('Safety Fault')}")


def test_box_reset_in_delay(b):
    """Box restarts in the switch delay: stays off and in E0, no default current"""
    b.evcc_post("phases/1")
    b.sim("pv 9000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1), 120, "charging on 1p")
    b.evcc_post("phases/3")
    b.wait(lambda: "Delay" in b.esp_switch_state(), 60, "switch delay")
    b.check(re.search(r"Delay \(delayed for \d+ms\)", b.esp_switch_state()),
            f"no countdown in the switch delay: {b.esp_switch_state()!r}")
    b.sim("reset")
    default = None
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        s = b.sim_state()
        if default is None:
            default = s["icmax_duty"]  # just after the reset: the box's default
        if "Running" in b.esp_switch_state() and s["state"] == "C2" and s["powered_phases"] == 3:
            break
        b.check(not (s["state"] == "C2" and s["icmax_duty"] == default and "Running" not in b.esp_switch_state()),
                "the car charged with the box's default current during the switch")
        time.sleep(0.2)
    b.wait(lambda: b.charging_on(3), 60, "charging on 3p after the switch")
    st = b.esp_status()
    b.check("none" in st.get("Safety Fault", ""), f"fault: {st.get('Safety Fault')}")


def test_icmax_above_box_limit(b):
    """Icmax above the box limit: the box shows its limit, no endless re-writes"""
    b.sim("car off")
    b.evcc_stop()  # evcc's own writes would replace the value under test
    a = b.ascii("01100014000102014D")  # 20 A, the simulated box has 16 A
    try:
        b.check(a == ">011000140001DA", f"Icmax 20 A write: {a}")
        time.sleep(2)
        before = b.sim_state()["writes"]["icmax"]
        time.sleep(4)
        writes = b.sim_state()["writes"]["icmax"] - before
        b.check(writes <= 2, f"{writes} Icmax writes in 4 s (box limit taken for a difference)")
        b.check(b.sim_state()["icmax_duty"] == 0x010B, f"box Icmax: 0x{b.sim_state()['icmax_duty']:04X}")
    finally:
        b.ascii("0110001400010203E8")
        b.evcc_start()


def charging_3p(b):
    b.evcc_post("phases/3")
    b.sim("pv 9000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(3), 120, "charging on 3p")


def test_ota_charging(b):
    """OTA while charging on 3p: stop first, no cut, same firmware back, charging resumes"""
    image = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "build", "heidelberg-1p3p.bin")
    b.check(os.path.exists(image), f"no firmware image: {image}")
    version = re.search(r"v\d+\.\d+\.\d+[-0-9a-z]*", b.esp_get("/status")).group(0)
    charging_3p(b)
    cuts = b.sim_state()["cuts_under_load"]
    with open(image, "rb") as f:
        req = urllib.request.Request(f"http://{b.esp}/update", data=f.read(), method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
    answer = urllib.request.urlopen(req, timeout=180).read().decode("utf-8", "replace")
    b.check("successful" in answer, f"update: {answer[:200]}")
    b.wait(lambda: b.esp_switch_state() == "", 30, "board restarting")
    b.wait(lambda: "Running" in b.esp_switch_state(), 60, "board back")
    b.check(version in b.esp_get("/status"), f"firmware changed, expected {version}")
    b.check(b.sim_state()["cuts_under_load"] == cuts, "K1 opened under load at the OTA restart")
    b.wait(lambda: b.charging_on(3), 180, "charging on 3p again")


def test_board_power_loss(b):
    """Board loses power while charging on 3p: boots in 1p with Icmax off, switches back safely"""
    b.check(b.plug, "no --plug")
    b.check(b.plug_on(), "the plug feeding the board is off")
    charging_3p(b)
    cuts = b.sim_state()["cuts_under_load"]
    b.plug_set(False)
    try:
        deadline = time.monotonic() + 15
        while b.esp_switch_state() and time.monotonic() < deadline:
            time.sleep(0.5)
        b.check(not b.esp_switch_state(), "the board still answers: the plug does not feed it")
        # the simulator follows K1 from the board's page, which is gone now: K1 drops
        b.sim("phases 1")
        b.note(f"K1 dropped, cuts under load {b.sim_state()['cuts_under_load'] - cuts} (expected with power loss)")
        time.sleep(5)
    finally:
        b.plug_set(True)
    cuts = b.sim_state()["cuts_under_load"]
    try:
        b.wait(lambda: b.esp_switch_state().startswith("1P"), 60, "board back in 1P")
    finally:
        time.sleep(2)  # the simulator reads the board's page once a second
        b.sim("phases auto")
    b.wait(lambda: "Running" in b.esp_switch_state(), 60, "board running")
    # the start event is logged once the clock is set (NTP), a few seconds after the boot
    b.wait(lambda: any("start: power" in e for e in b.esp_events()[:3]), 30, "power-on start event")
    # before evcc asks for 3p again: K1 must not come back under load
    b.wait(lambda: b.charging_on(3), 180, "charging on 3p again")
    b.check(b.sim_state()["cuts_under_load"] == cuts, "K1 switched under load after the power-on")
    st = b.esp_status()
    b.check("none" in st.get("Safety Fault", ""), f"fault: {st.get('Safety Fault')}")


class BridgeFlood:
    """Clients that flood the bridge with reads the box ignores (count 1 at 0x0001)"""

    def __init__(self, esp, clients=2):  # evcc keeps the third slot
        self.esp = esp
        self.stop_event = threading.Event()
        self.answered = 0
        self.sent = 0
        self.threads = [threading.Thread(target=self._run, daemon=True) for _ in range(clients)]
        for t in self.threads:
            t.start()

    def _run(self):
        while not self.stop_event.is_set():
            try:
                with socket.create_connection((self.esp, 502), timeout=3) as s:
                    s.settimeout(0.2)
                    while not self.stop_event.is_set():
                        # five frames in one packet; count 1: the box does not answer
                        s.sendall(ascii_frame("010300010001") * 5)
                        self.sent += 5
                        try:
                            if s.recv(100):
                                self.answered += 1
                        except socket.timeout:
                            pass
            except OSError:
                time.sleep(0.5)

    def stop(self):
        self.stop_event.set()
        for t in self.threads:
            t.join(5)


def test_bridge_flood(b):
    """Clients flood the bridge with reads the box ignores: polling and a switch go on"""
    b.evcc_post("phases/1")
    b.sim("pv 9000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1), 120, "charging on 1p")
    flood = BridgeFlood(b.esp)
    try:
        time.sleep(5)
        st = b.esp_status()
        b.check(st.get("Wallbox", "").startswith("ok"), f"wallbox while flooded: {st.get('Wallbox')}")
        b.evcc_post("phases/3")
        b.wait(lambda: b.charging_on(3), 120, "charging on 3p after the switch while flooded")
        st = b.esp_status()
        b.check("none" in st.get("Safety Fault", ""), f"fault: {st.get('Safety Fault')}")
        b.check(st.get("Wallbox", "").startswith("ok"), f"wallbox while flooded: {st.get('Wallbox')}")
    finally:
        flood.stop()
    b.note(f"flood: {flood.sent} requests, {flood.answered} answered")
    b.check(flood.answered == 0, "the bridge answered a read the box ignores")


def test_phases_in_fault(b):
    """In a fault 0x0036 shows the real phases and a switch request gets no answer"""
    b.sim("car off")
    b.wait(lambda: b.esp_switch_state().startswith("1P Running") or b.esp_switch_state().startswith("3P Running"), 30, "idle")
    phases = int(b.esp_switch_state()[0])
    target = 3 if phases == 1 else 1
    try:
        b.esp_post(f"/{target}p")
        b.sim("silent on")  # the switch cannot stop the box: fault after the stop timeout
        b.wait(lambda: "Fault" in b.esp_switch_state(), 60, "safety fault")
        a = b.ascii("010300360001")
        b.check(a is not None and a.startswith(f">01030200{phases:02X}"), f"0x0036 in a fault: {a} (expected {phases}p)")
        b.check(b.ascii(f"01100036000102000{target}") is None, "a 0x0036 write was answered in a fault")
    finally:
        b.sim("silent off")
        b.esp_post("/reboot")
        b.wait(lambda: b.esp_switch_state() == "", 20, "board restarting")
        b.wait(lambda: "Running" in b.esp_switch_state(), 60, "board back")


def test_box_reset_at_switch_start(b):
    """Box restarts right at the switch start: the switch waits for it, no fault"""
    b.sim("car off")
    b.wait(lambda: b.esp_switch_state() in ("1P Running", "3P Running"), 30, "idle")
    target = 3 if b.esp_switch_state()[0] == "1" else 1
    b.sim("reset")  # silent for the boot delay (5.4 s)
    b.esp_post(f"/{target}p")
    b.check(not b.sim_state()["answering"], "the box answered already: the switch did not start while it restarted")
    b.wait(lambda: b.esp_switch_state().startswith(f"{target}P Running") or "Fault" in b.esp_switch_state(), 60,
           f"{target}P Running")
    st = b.esp_status()
    b.check("none" in st.get("Safety Fault", ""), f"fault: {st.get('Safety Fault')}")
    b.check(b.sim_state()["powered_phases"] == target, f"simulator not on {target}p")
    b.sim("pv 9000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(3), 180, "charging on 3p afterwards")


def abl_cycles(b):
    m = re.search(r"1p (\d+)x on, 3p (\d+)x on, (\d+) phase switches", b.esp_status().get("Contactor cycles", ""))
    return tuple(int(v) for v in m.groups()) if m else None


def post_cycle_base(b, values):
    data = urllib.parse.urlencode({"c1p": values[0], "c3p": values[1], "csw": values[2]}).encode()
    req = urllib.request.Request(f"http://{b.esp}/cycles", data=data, method="POST")
    return urllib.request.urlopen(req, timeout=5).geturl()


def test_cycle_start_values(b):
    """Contactor cycle start values: added to the counters, logged, invalid values refused"""
    # the heading follows the wallbox model
    for path in ("/", "/status", "/config"):
        page = b.esp_get(path)
        b.check("<h2>ABL Phase Switch</h2>" in page and "<title>ABL Phase Switch" in page,
                f"{path}: heading is not 'ABL Phase Switch'")
    before = abl_cycles(b)
    b.check(before is not None, "no contactor cycles on the status page")
    try:
        post_cycle_base(b, (100, 2000, 30000))
        got = abl_cycles(b)
        b.note(f"counters {before}, with start values {got}")
        b.check(got == (before[0] + 100, before[1] + 2000, before[2] + 30000), f"start values not added: {got}")
        b.check("(incl. start values)" in b.esp_status().get("Contactor cycles", ""), "no '(incl. start values)'")
        b.check(sum("start value set on the web page" in e for e in b.esp_events()[:3]) == 3,
                f"expected 3 start value events: {b.esp_events()[:3]}")
        for bad in (("10000001", "0", "0"), ("-1", "0", "0"), ("abc", "0", "0"), ("", "0", "0")):
            b.check("err=cycles" in post_cycle_base(b, bad), f"invalid start value accepted: {bad}")
        b.check(abl_cycles(b) == got, f"an invalid start value changed the counters: {abl_cycles(b)}")
    finally:
        post_cycle_base(b, (0, 0, 0))
    b.check(abl_cycles(b) == before, f"start values 0 do not give the counters back: {abl_cycles(b)}")
    b.check("(since v1.2.0)" in b.esp_status().get("Contactor cycles", ""), "no '(since v1.2.0)' after reset")


TESTS = [test_bridge, test_pv_charging, test_switch_up, test_switch_down, test_web_switch,
         test_no_e0_for_evcc, test_restart_charging, test_evcc_watchdog, test_wallbox_silent, test_box_reset,
         test_no_meter_switch, test_icmax_lost_at_switch, test_box_reset_in_delay,
         test_icmax_above_box_limit, test_ota_charging, test_board_power_loss,
         test_bridge_flood, test_phases_in_fault, test_box_reset_at_switch_start,
         test_cycle_start_values]


def uptime_s(st):
    h, m, sec = st["Uptime"].split()[-1].split(":")
    days = int(st["Uptime"].split("d")[0]) if "d" in st["Uptime"] else 0
    return days * 86400 + int(h) * 3600 + int(m) * 60 + int(sec)


def soak(b, minutes):
    """PV on a sine curve between 1 and 8 kW (10 min period): many switches, no fault, no reboot"""
    evcc_log = os.path.join(BENCH_DIR, "abl", "evcc.log")
    log_start = os.path.getsize(evcc_log)
    sim0 = b.sim_state()
    st0 = b.esp_status()
    b.note(f"start: {st0['Memory']}, wallbox {st0['Wallbox']}")
    b.sim("car on")
    end = time.monotonic() + minutes * 60
    switches, last_phases, last_uptime, next_report = 0, None, uptime_s(st0), time.monotonic() + 600
    while time.monotonic() < end:
        t = time.monotonic() % 600 / 600
        pv = int(4500 + 3500 * math.sin(2 * math.pi * t))
        b.sim(f"pv {pv}")
        sim = b.sim_state()
        if last_phases and sim["powered_phases"] != last_phases:
            switches += 1
            b.note(f"switch to {sim['powered_phases']}p (#{switches}), pv {pv} W")
        last_phases = sim["powered_phases"]
        st = b.esp_status()
        b.check("none" in st.get("Safety Fault", ""), f"safety fault: {st.get('Safety Fault')}")
        up = uptime_s(st)
        b.check(up >= last_uptime, f"the board restarted (uptime {st['Uptime']}, {st.get('Last restart')})")
        last_uptime = up
        b.check(sim["cuts_under_load"] == sim0["cuts_under_load"], "K1 switched under load")
        b.check(sim["e0_under_load"] == sim0["e0_under_load"], "E0 while current flowed")
        if time.monotonic() > next_report:
            next_report += 600
            b.note(f"{switches} switches, {st['Memory']}, wallbox {st['Wallbox']}")
        time.sleep(10)
    st = b.esp_status()
    b.note(f"{switches} phase switches, end: {st['Memory']}")
    b.note(f"wallbox {st['Wallbox']}; bridge unanswered {st.get('Bridge unanswered')}; {st['evcc watchdog']}")
    with open(evcc_log, errors="replace") as f:
        f.seek(log_start)
        errors = [l.rstrip() for l in f if " ERROR " in l or "[error]" in l.lower() or " FATAL " in l]
    for line in errors[:10]:
        b.note("evcc: " + line[:160])
    b.check(switches >= minutes // 10, f"only {switches} phase switches")
    timeouts = lambda status: int(re.search(r"(\d+) timeouts", status["evcc watchdog"]).group(1))
    b.check(timeouts(st) == timeouts(st0), f"evcc watchdog during the soak: {st['evcc watchdog']}")
    b.check(not errors, f"{len(errors)} evcc error lines")


def memory_min_kb(st):
    m = re.search(r"minimum (\d+) kB", st.get("Memory", ""))
    return int(m.group(1)) if m else None


class RandomRun:
    """Random events (PV, car, box silent or restarting, lost writes, meter, web and evcc switches,
    evcc restarts, bridge floods, board restarts and power losses), invariants checked all the time
    and, every 8-15 events, a settle check: with the disturbances gone the system must find back
    to charging on the expected phases."""

    EVENTS = {"pv": 6, "house": 2, "car": 2, "stopdelay": 1, "silent": 2, "reset": 1, "dropicmax": 1,
              "meter": 1, "web": 2, "evcc_phases": 2, "evcc_mode": 2, "evcc_restart": 1, "flood": 1,
              "reboot": 0.5, "power": 0.5}
    MIN_HEAP_KB = 100
    POWER_LOSS_INTERVAL_S = 20 * 60
    FAULT_WINDOW_S = 120  # after the box was silent or restarted a safety fault is a valid outcome

    def __init__(self, b, seed):
        self.b = b
        self.seed = seed
        self.rng = random.Random(seed)
        self.history = []
        self.counts = {}
        self.undo = []  # [due, description, action]
        self.flood = None
        self.evcc_down = False
        self.car_off = False
        self.meter_off = False
        self.silent = False
        self.disturbed_until = 0.0
        self.unreachable_ok_until = 0.0
        self.unreachable_since = None
        self.expect_restart = False
        self.last_power_loss = time.monotonic()
        self.faults = []
        self.e0_in_fault = 0
        self.settles = []
        self.switches = 0
        self.last_phases = None
        s = b.sim_state()
        self.cuts, self.e0 = s["cuts_under_load"], s["e0_under_load"]
        st = b.esp_status()
        self.last_uptime = uptime_s(st)
        self.mem_start = st["Memory"]

    def log(self, text):
        self.history.append(f"{time.strftime('%H:%M:%S')} {text}")
        self.b.note(text)

    def later(self, delay, description, action):
        self.undo.append([time.monotonic() + delay, description, action])

    def run_due(self, everything=False):
        now = time.monotonic()
        for item in sorted(self.undo, key=lambda u: u[0]):
            if everything or item[0] <= now:
                self.undo.remove(item)
                self.log(f"  {item[1]}")
                item[2]()

    def restart_expected(self, seconds=90):
        self.expect_restart = True
        self.unreachable_ok_until = time.monotonic() + seconds

    # ---------------------------------------------------------- invariants
    def tick(self):
        b, now = self.b, time.monotonic()
        s = b.sim_state()
        if s["cuts_under_load"] != self.cuts:
            raise TestFailure(f"K1 switched under load ({s['cuts_under_load'] - self.cuts}x)")
        if s["e0_under_load"] != self.e0:
            if now < self.disturbed_until:
                self.e0_in_fault += s["e0_under_load"] - self.e0
                self.log(f"E0 under load while the box was disturbed (fault handling), noted")
                self.e0 = s["e0_under_load"]
            else:
                raise TestFailure(f"E0 while current flowed ({s['e0_under_load'] - self.e0}x)")
        if self.last_phases and s["powered_phases"] != self.last_phases:
            self.switches += 1
        self.last_phases = s["powered_phases"]
        if self.expect_restart and now > self.unreachable_ok_until + 60:
            self.expect_restart = False  # the restart did not happen (request lost): watch again
            self.log("expected restart did not happen")
        try:
            st = b.esp_status()
        except OSError:
            if now < self.unreachable_ok_until:
                return
            self.unreachable_since = self.unreachable_since or now
            if now - self.unreachable_since > 20:
                raise TestFailure("the board does not answer for 20 s")
            return
        self.unreachable_since = None
        up = uptime_s(st)
        if up < self.last_uptime:
            if not self.expect_restart:
                raise TestFailure(f"the board restarted (uptime {st['Uptime']}, {st.get('Last restart')})")
            self.expect_restart = False
            self.log(f"board back after the restart ({st.get('Last restart')})")
        self.last_uptime = up
        heap = memory_min_kb(st)
        if heap is not None and heap < self.MIN_HEAP_KB:
            raise TestFailure(f"memory low: {st['Memory']}")
        fault = st.get("Safety Fault", "")
        if "none" not in fault and not self.expect_restart:
            if now >= self.disturbed_until:
                raise TestFailure(f"safety fault without a disturbed box: {fault}")
            self.faults.append(fault)
            self.log(f"safety fault after a disturbed box (valid): {fault}; restarting the board")
            b.esp_post("/reboot")
            self.restart_expected()

    def pause(self, seconds):
        end = time.monotonic() + seconds
        while True:
            self.run_due()
            self.tick()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(2.0, left))

    # ---------------------------------------------------------- events
    def event(self):
        names = list(self.EVENTS)
        name = self.rng.choices(names, weights=[self.EVENTS[n] for n in names])[0]
        b, r, now = self.b, self.rng, time.monotonic()
        if name.startswith("evcc_") and self.evcc_down:
            name = "pv"
        if name == "power" and (not b.plug or now - self.last_power_loss < self.POWER_LOSS_INTERVAL_S):
            name = "pv"
        if name in ("car", "silent", "meter", "flood") and getattr(self, {"car": "car_off", "silent": "silent",
                                                                          "meter": "meter_off", "flood": "flood"}[name]):
            name = "pv"
        self.counts[name] = self.counts.get(name, 0) + 1
        if name == "pv":
            w = r.randrange(0, 10001, 100)
            self.log(f"pv {w} W")
            b.sim(f"pv {w}")
        elif name == "house":
            w = r.randrange(0, 3001, 100)
            self.log(f"house {w} W")
            b.sim(f"house {w}")
        elif name == "car":
            back = r.uniform(5, 90)
            self.log(f"car unplugged for {back:.0f} s")
            b.sim("car off")
            self.car_off = True
            self.later(back, "car plugged in", self._car_on)
        elif name == "stopdelay":
            d = round(r.uniform(0, 5), 1)
            self.log(f"car stops {d} s after a stop")
            b.sim(f"stopdelay {d}")
        elif name == "silent":
            d = r.uniform(2, 20)
            self.log(f"box silent for {d:.0f} s")
            b.sim("silent on")
            self.silent = True
            self.disturbed_until = max(self.disturbed_until, now + d + self.FAULT_WINDOW_S)
            self.later(d, "box answers again", self._silent_off)
        elif name == "reset":
            self.log("box restarts")
            b.sim("reset")
            self.disturbed_until = max(self.disturbed_until, now + self.FAULT_WINDOW_S)
        elif name == "dropicmax":
            n = r.randint(1, 3)
            self.log(f"the next {n} Icmax writes get lost")
            b.sim(f"dropicmax {n}")
        elif name == "meter":
            back = r.uniform(30, 300)
            self.log(f"phase current meter off for {back:.0f} s")
            b.sim("meter off")
            self.meter_off = True
            self.later(back, "phase current meter on", self._meter_on)
        elif name == "web":
            p = r.choice((1, 3))
            self.log(f"web page switch to {p}p")
            self._try(lambda: b.esp_post(f"/{p}p"))
        elif name == "evcc_phases":
            p = r.choices((0, 1, 3), weights=(2, 1, 1))[0]
            self.log(f"evcc phases {p or 'auto'}")
            self._try(lambda: b.evcc_post(f"phases/{p}"))
        elif name == "evcc_mode":
            m = r.choices(("pv", "minpv", "now", "off"), weights=(3, 1, 1, 1))[0]
            self.log(f"evcc mode {m}")
            self._try(lambda: b.evcc_post(f"mode/{m}"))
        elif name == "evcc_restart":
            back = r.uniform(5, 90)
            self.log(f"evcc stopped for {back:.0f} s" + (" (watchdog)" if back > 60 else ""))
            b.evcc_stop()
            self.evcc_down = True
            self.later(back, "evcc started", self._evcc_start)
        elif name == "flood":
            d = r.uniform(5, 30)
            self.log(f"bridge flood for {d:.0f} s")
            self.flood = BridgeFlood(b.esp)
            self.later(d, "bridge flood stopped", self._flood_stop)
        elif name == "reboot":
            self.log("board restart from the web page")
            self._try(lambda: b.esp_post("/reboot"))
            self.restart_expected()
        elif name == "power":
            self.power_loss()

    def _try(self, action):
        try:
            action()
        except (OSError, TestFailure) as err:
            self.log(f"  (request failed: {err})")

    def _car_on(self):
        self.b.sim("car on")
        self.car_off = False

    def _silent_off(self):
        self.b.sim("silent off")
        self.silent = False

    def _meter_on(self):
        self.b.sim("meter on")
        self.meter_off = False

    def _evcc_start(self):
        self.b.evcc_start()
        self.evcc_down = False

    def _flood_stop(self):
        flood, self.flood = self.flood, None
        flood.stop()
        self.log(f"  flood: {flood.sent} requests, {flood.answered} answered")
        if flood.answered:
            raise TestFailure("the bridge answered a read the box ignores")

    def power_loss(self):
        b = self.b
        off = self.rng.uniform(2, 10)
        self.log(f"board without power for {off:.0f} s")
        self.last_power_loss = time.monotonic()
        self.restart_expected(120)
        b.plug_set(False)
        try:
            deadline = time.monotonic() + 15
            while b.esp_switch_state() and time.monotonic() < deadline:
                time.sleep(0.5)
            b.sim("phases 1")  # K1 drops without power: a cut under load is expected here
            time.sleep(off)
        finally:
            b.plug_set(True)
        try:
            b.wait(lambda: b.esp_switch_state().startswith("1P"), 60, "board back in 1P")
        finally:
            time.sleep(2)  # the simulator reads the board's page once a second
            b.sim("phases auto")
            self.cuts = b.sim_state()["cuts_under_load"]

    # ---------------------------------------------------------- settle
    def settle(self):
        b = self.b
        self.run_due(everything=True)
        target = self.rng.choice((1, 3))
        self.log(f"settle: disturbances off, pv {'2500' if target == 1 else '9000'} W, expect charging on {target}p")
        for c in ("dropicmax 0", "stopdelay 3", "house 0", "phases auto", "car on",
                  "pv 2500" if target == 1 else "pv 9000"):
            b.sim(c)
        b.evcc_post("mode/pv")
        b.evcc_post("phases/0")
        t0 = time.monotonic()
        deadline = t0 + 480
        while True:
            self.tick()
            try:
                lp = b.lp() or {}
                ok = (b.esp_switch_state().startswith(f"{target}P Running")
                      and b.esp_status().get("Wallbox", "").startswith("ok")
                      and b.charging_on(target)
                      and lp.get("charging") and lp.get("phasesActive") == target)
            except OSError:
                ok = False
            if ok:
                break
            if time.monotonic() > deadline:
                s = b.sim_state()
                raise TestFailure(f"not settled on {target}p after 480 s: board {b.esp_switch_state()!r}, "
                                  f"box {s['state']} {s['powered_phases']}p {s['currents']}, "
                                  f"evcc charging {lp.get('charging')} {lp.get('phasesActive')}p")
            time.sleep(2)
        took = time.monotonic() - t0
        self.settles.append(took)
        self.log(f"settled on {target}p in {took:.0f} s")

    # ---------------------------------------------------------- run
    def run(self, minutes):
        b = self.b
        evcc_log = os.path.join(BENCH_DIR, "abl", "evcc.log")
        log_start = os.path.getsize(evcc_log)
        self.log(f"seed {self.seed}, {minutes} min, start: {self.mem_start}")
        b.sim("car on")
        end = time.monotonic() + minutes * 60
        events, next_settle = 0, self.rng.randint(8, 15)
        try:
            while time.monotonic() < end:
                self.event()
                events += 1
                self.pause(self.rng.uniform(5, 60))
                if events >= next_settle:
                    self.settle()
                    events, next_settle = 0, self.rng.randint(8, 15)
            self.settle()
        except Exception:
            print(f"\n    seed {self.seed}; the last events:")
            for line in self.history[-25:]:
                print("      " + line)
            raise
        finally:
            for item in list(self.undo):
                try:
                    item[2]()
                except Exception as err:  # cleanup must go on
                    b.note(f"cleanup {item[1]}: {err}")
            self.undo.clear()
        st = b.esp_status()
        with open(evcc_log, errors="replace") as f:
            f.seek(log_start)
            errors = [l for l in f if " ERROR " in l or "[error]" in l.lower() or " FATAL " in l]
        b.note("events: " + ", ".join(f"{k} {v}" for k, v in sorted(self.counts.items(), key=lambda kv: -kv[1])))
        b.note(f"{self.switches} phase switches, {len(self.settles)} settle checks "
               f"(max {max(self.settles):.0f} s), {len(self.faults)} valid faults, "
               f"{self.e0_in_fault} E0 under load in fault handling")
        b.note(f"end: {st['Memory']}, wallbox {st['Wallbox']}")
        b.note(f"evcc: {len(errors)} error lines (expected while the box was silent or the board restarted)")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tests", nargs="*", type=int)
    parser.add_argument("--esp", default="192.168.178.51")
    parser.add_argument("--evcc", default="http://127.0.0.1:7071")
    parser.add_argument("--sim-port", type=int, default=8502)
    parser.add_argument("--plug", default="http://192.168.178.169", help="Tasmota plug feeding the board (test 16)")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--soak", type=int, metavar="MINUTES", help="run the soak test instead")
    parser.add_argument("--random", type=int, metavar="MINUTES", help="run the random test instead")
    parser.add_argument("--seed", type=int, help="seed of the random test (default: from the clock)")
    args = parser.parse_args()
    if args.list:
        for i, t in enumerate(TESTS, 1):
            print(f"{i:2}  {t.__doc__}")
        return 0
    b = Bench(args.esp, args.evcc, args.sim_port, args.plug)
    if args.soak or args.random:
        try:
            prepare(b)
            if args.soak:
                soak(b, args.soak)
            else:
                RandomRun(b, args.seed if args.seed is not None else int(time.time()) % 100000).run(args.random)
            print("PASS")
            return 0
        except (TestFailure, OSError) as err:
            print(f"FAIL: {err}")
            return 1
        finally:
            try:
                if b.plug:
                    b.plug_set(True)
                for c in ("silent off", "meter on", "dropicmax 0", "stopdelay 3", "house 0", "phases auto",
                          "car off", "pv 0"):
                    b.sim(c)
                if b.lp() is None:
                    b.evcc_start()
                b.evcc_post("mode/pv")
                b.evcc_post("phases/0")
            except (OSError, TestFailure) as err:
                print(f"    cleanup: {err}")
    results = []
    for n in args.tests or range(1, len(TESTS) + 1):
        test = TESTS[n - 1]
        print(f"\n[{n}] {test.__doc__}", flush=True)
        t0 = time.monotonic()
        try:
            prepare(b)
            e0_before = b.sim_state().get("e0_under_load", 0)
            test(b)
            e0_after = b.sim_state().get("e0_under_load", 0)
            if e0_after != e0_before:
                raise TestFailure(f"E0 while current flowed ({e0_after - e0_before}x): the box cut the load")
            results.append((n, test.__doc__, "PASS", time.monotonic() - t0, ""))
            print(f"    PASS ({time.monotonic() - t0:.0f} s)")
        except (TestFailure, OSError) as err:
            results.append((n, test.__doc__, "FAIL", time.monotonic() - t0, str(err)))
            print(f"    FAIL: {err}")
        finally:
            try:
                if test is test_board_power_loss:
                    b.plug_set(True)  # never leave the board without power
                b.sim("silent off")
                b.sim("car off")
                b.sim("pv 0")
                if b.lp() is None:
                    b.evcc_start()
            except (OSError, TestFailure) as err:
                print(f"    cleanup: {err}")
    print("\nsummary:")
    for n, doc, res, dt, err in results:
        print(f"  {n:2} {res} {dt:5.0f} s  {doc}" + (f"  ({err})" if err else ""))
    return 0 if all(r[2] == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
