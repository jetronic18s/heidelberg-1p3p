#!/usr/bin/env python3
"""ABL eMH1 with a car, directly on a USB-RS485 adapter (no ESP32 on the bus).

Logs the box every second (state, currents L1-L3, PWM, Icmax, CP voltage)
together with a Tasmota plug that measures the box's supply (voltage,
current, power), and takes commands on a control port while it runs:

  icmax <A>   set Icmax to 6..MAX A (whole amperes; MAX = --max, at most 10)
  off         Icmax 03E8 (no current allowed, evcc's "disable")
  e0 / a1     outlet disabled (E0E0) / back to A1 (A1A1)
  pwm5        Icmax 0x0040 (5 % PWM)
  wakeup      E0E0, 3 s, A1A1 (evcc's WakeUp)
  mark <text> write a marker line into the log
  status      reply with the last sample as JSON
  quit        set Icmax off and stop

  e.g. echo "icmax 6" | nc -q1 localhost 8503

The plug is only read (Tasmota page /?m=1), never switched. Output: a CSV
and a log next to --out.
"""
import argparse
import json
import re
import socket
import sys
import threading
import time
import urllib.request

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import abl_probe as a  # noqa: E402

HARD_MAX_A = 10


class Car:
    def __init__(self, args):
        self.args = args
        import serial
        self.ser = serial.Serial(args.port, 38400, bytesize=8, parity="E", stopbits=1, timeout=0.05)
        self.lock = threading.Lock()
        self.last = {}
        self.stop = threading.Event()
        self.desired = 0x03E8  # Icmax the script last set; re-written if the box loses it
        self.log = open(args.out + ".log", "a", buffering=1)
        self.csv = open(args.out + ".csv", "a", buffering=1)
        if self.csv.tell() == 0:
            self.csv.write("time,state,connected,i_l1,i_l2,i_l3,pwm_pct,icmax_word,ic_word,cp_pos_v,cp_neg_v,"
                           "plug_v,plug_a,plug_w,plug_va,event\n")

    def say(self, text):
        line = "%s %s" % (time.strftime("%H:%M:%S"), text)
        print(line, flush=True)
        self.log.write(line + "\n")

    def read(self, reg, count):
        ans, _, _ = a.request(self.ser, 1, reg, count)
        if not ans:
            ans, _, _ = a.request(self.ser, 1, reg, count)
        return a.parse_answer(ans)[2] if ans else None

    def write(self, reg, value, label):
        if reg == 0x0014:
            self.desired = value
        frame, ans, ms = a.write(self.ser, 1, reg, value)
        self.say("CMD %s: sent %s, got %s (%.0f ms)" % (label, frame.decode(), ans.decode() if ans else "NO ANSWER", ms * 1000))
        self.csv.write("%s,,,,,,,,,,,,,,,%s\n" % (time.strftime("%H:%M:%S"), label))
        return ans is not None

    def plug(self):
        if not self.args.plug:
            return {}
        try:
            text = urllib.request.urlopen(self.args.plug + "/?m=1", timeout=2).read().decode("utf-8", "replace")
        except OSError:
            return {}
        text = re.sub(r"<[^>]*>|\{[a-z]\}|&nbsp;", " ", text)  # Tasmota uses {s}{m}{e} placeholders
        out = {}
        for key, name in (("v", "Voltage"), ("a", "Current"), ("w", "Active Power"), ("va", "Apparent Power")):
            m = re.search(name + r"\s+([0-9.]+)", text)
            if m:
                out[key] = float(m.group(1))
        return out

    def sample(self):
        with self.lock:
            st = self.read(0x002E, 5)
            lim = self.read(0x000F, 5)
            cp = self.read(0x0015, 5)
        if st is None:
            self.say("box: NO ANSWER")
            return
        if lim and int.from_bytes(lim[6:8], "big") != self.desired:
            # e.g. after a power cycle the box is back on its 16 A default
            with self.lock:
                self.write(0x0014, self.desired, "Icmax restored to %04X (box had %s)" % (self.desired, lim[6:8].hex().upper()))
        w = [int.from_bytes(st[i:i + 2], "big") for i in range(0, 10, 2)]
        cur = [w[4], w[3], w[2]]  # the box sends L3, L2, L1
        amps = [None if c == 0x03E8 else c / 10 for c in cur]
        s = {
            "state": a.state_name(st[1]).split()[0],
            "connected": bool(w[1] & 0x8000),
            "currents": amps,
            "pwm": (w[1] & 0x0FFF) / 10,
            "icmax": "%04X" % int.from_bytes(lim[6:8], "big") if lim else "",
            "ic": "%04X" % int.from_bytes(lim[8:10], "big") if lim else "",
            "cp": (int.from_bytes(cp[2:4], "big") * 0.00425, int.from_bytes(cp[4:6], "big") * 0.00425) if cp else (None, None),
        }
        s["plug"] = self.plug()
        self.last = s
        p = s["plug"]
        fmt = lambda v: "n/a" if v is None else "%.1f" % v
        self.say("%-3s %s I=%s/%s/%s A PWM %.1f%% Icmax %s Ic %s CP %s/%s V | plug %s V %s A %s W" % (
            s["state"], "EV" if s["connected"] else "--", fmt(amps[0]), fmt(amps[1]), fmt(amps[2]), s["pwm"],
            s["icmax"], s["ic"], fmt(s["cp"][0]), fmt(s["cp"][1]), p.get("v", "-"), p.get("a", "-"), p.get("w", "-")))
        self.csv.write("%s,%s,%d,%s,%s,%s,%.1f,%s,%s,%s,%s,%s,%s,%s,%s,\n" % (
            time.strftime("%H:%M:%S"), s["state"], s["connected"],
            *["" if x is None else "%.1f" % x for x in amps], s["pwm"], s["icmax"], s["ic"],
            *["" if x is None else "%.2f" % x for x in s["cp"]],
            p.get("v", ""), p.get("a", ""), p.get("w", ""), p.get("va", "")))

    def command(self, line):
        words = line.split()
        if not words:
            return "ok"
        cmd = words[0]
        with self.lock:
            if cmd == "icmax" and len(words) == 2 and words[1].isdigit():
                amps = int(words[1])
                if not 6 <= amps <= min(self.args.max, HARD_MAX_A):
                    return "error: allowed 6..%d A" % min(self.args.max, HARD_MAX_A)
                self.write(0x0014, int(amps / 0.06), "icmax %d A" % amps)
            elif cmd == "off":
                self.write(0x0014, 0x03E8, "icmax off")
            elif cmd == "pwm5":
                self.write(0x0014, 0x0040, "icmax 0x0040 (5 % PWM)")
            elif cmd == "e0":
                self.write(0x0005, 0xE0E0, "state E0")
            elif cmd == "a1":
                self.write(0x0005, 0xA1A1, "state A1")
            elif cmd == "wakeup":
                self.write(0x0005, 0xE0E0, "wakeup E0")
                time.sleep(3)
                self.write(0x0005, 0xA1A1, "wakeup A1")
            elif cmd == "mark":
                self.say("MARK " + " ".join(words[1:]))
                self.csv.write("%s,,,,,,,,,,,,,,,mark %s\n" % (time.strftime("%H:%M:%S"), " ".join(words[1:])))
            elif cmd == "status":
                return json.dumps(self.last)
            elif cmd == "quit":
                self.write(0x0014, 0x03E8, "icmax off (quit)")
                self.stop.set()
            else:
                return "error: unknown command"
        return "ok"


def serve(car, port):
    server = socket.create_server(("127.0.0.1", port))
    while not car.stop.is_set():
        conn, _ = server.accept()
        with conn, conn.makefile("rw") as stream:
            for line in stream:
                stream.write(car.command(line) + "\n")
                stream.flush()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", default="/dev/ttyUSB0")
    ap.add_argument("--plug", default="http://192.168.178.169", help="Tasmota plug of the box's supply ('' = none)")
    ap.add_argument("--max", type=int, default=HARD_MAX_A, help="maximum current in A (at most 10)")
    ap.add_argument("--control-port", type=int, default=8503)
    ap.add_argument("--out", default="abl_car_test", help="output prefix (.csv, .log)")
    args = ap.parse_args()
    car = Car(args)
    car.say("start: max %d A, plug %s" % (min(args.max, HARD_MAX_A), args.plug or "none"))
    with car.lock:
        car.write(0x0014, 0x03E8, "icmax off (start)")
    threading.Thread(target=serve, args=(car, args.control_port), daemon=True).start()
    while not car.stop.is_set():
        t0 = time.monotonic()
        car.sample()
        time.sleep(max(0.05, 1.0 - (time.monotonic() - t0)))
    car.say("stopped")


if __name__ == "__main__":
    main()
