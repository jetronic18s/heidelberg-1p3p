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
"""
import argparse
import json
import math
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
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
    def plug_on(self):
        text = urllib.request.urlopen(f"{self.plug}/?m=1", timeout=5).read().decode("utf-8", "replace")
        return text.rstrip().endswith("ON") or ">ON<" in text

    def plug_set(self, on):
        if self.plug_on() != on:
            urllib.request.urlopen(f"{self.plug}/?m=1&o=1", timeout=5).read()
        self.wait(lambda: self.plug_on() == on, 10, "plug " + ("on" if on else "off"))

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
        b.wait(lambda: b.esp_switch_state() == f"{target}P Running", 30, f"{target}P Running")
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
        if b.esp_switch_state() == "3P Running" and b.charging_on(3):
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
    b.evcc_post("phases/1")
    b.sim("pv 6000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1), 120, "charging on 1p")
    before = b.sim_state()["icmax_duty"]
    b.check(before < 0x03E8, f"Icmax before: {before}")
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


def test_bridge_flood(b):
    """Clients flood the bridge with reads the box ignores: polling and a switch go on"""
    import threading
    stop = threading.Event()
    answered = [0, 0]  # answered, sent

    def flood():
        while not stop.is_set():
            try:
                with socket.create_connection((b.esp, 502), timeout=3) as s:
                    s.settimeout(0.2)
                    while not stop.is_set():
                        # five frames in one packet; count 1: the box does not answer
                        s.sendall(ascii_frame("010300010001") * 5)
                        answered[1] += 5
                        try:
                            if s.recv(100):
                                answered[0] += 1
                        except socket.timeout:
                            pass
            except OSError:
                time.sleep(0.5)

    b.evcc_post("phases/1")
    b.sim("pv 9000")
    b.sim("car on")
    b.wait(lambda: b.charging_on(1), 120, "charging on 1p")
    threads = [threading.Thread(target=flood, daemon=True) for _ in range(2)]  # evcc keeps the third slot
    for t in threads:
        t.start()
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
        stop.set()
        for t in threads:
            t.join(5)
    b.note(f"flood: {answered[1]} requests, {answered[0]} answered")
    b.check(answered[0] == 0, "the bridge answered a read the box ignores")


def test_phases_in_fault(b):
    """In a fault 0x0036 shows the real phases and a switch request gets no answer"""
    b.sim("car off")
    b.wait(lambda: b.esp_switch_state() == "1P Running" or b.esp_switch_state() == "3P Running", 30, "idle")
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


TESTS = [test_bridge, test_pv_charging, test_switch_up, test_switch_down, test_web_switch,
         test_no_e0_for_evcc, test_restart_charging, test_evcc_watchdog, test_wallbox_silent, test_box_reset,
         test_no_meter_switch, test_icmax_lost_at_switch, test_box_reset_in_delay,
         test_icmax_above_box_limit, test_ota_charging, test_board_power_loss,
         test_bridge_flood, test_phases_in_fault]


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


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tests", nargs="*", type=int)
    parser.add_argument("--esp", default="192.168.178.51")
    parser.add_argument("--evcc", default="http://127.0.0.1:7071")
    parser.add_argument("--sim-port", type=int, default=8502)
    parser.add_argument("--plug", default="http://192.168.178.169", help="Tasmota plug feeding the board (test 16)")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--soak", type=int, metavar="MINUTES", help="run the soak test instead")
    args = parser.parse_args()
    if args.list:
        for i, t in enumerate(TESTS, 1):
            print(f"{i:2}  {t.__doc__}")
        return 0
    b = Bench(args.esp, args.evcc, args.sim_port, args.plug)
    if args.soak:
        try:
            prepare(b)
            soak(b, args.soak)
            print("PASS")
            return 0
        except (TestFailure, OSError) as err:
            print(f"FAIL: {err}")
            return 1
        finally:
            b.sim("car off")
            b.sim("pv 0")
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
