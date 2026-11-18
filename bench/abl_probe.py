#!/usr/bin/env python3
"""Probe an ABL eMH1 (charge controller EVCC2/3) over Modbus ASCII.

Reads only, unless --icmax or --state is given. Writes are limited to Icmax
(0x0014) and the state register (0x0005) with a few tested values. Register
notes: docs/abl-emh1.md.

Usage:
  abl_probe.py --selftest                 check LRC/framing against the datasheet examples
  abl_probe.py [--port /dev/ttyUSB0] [--id 1] [--baud 38400]     read all known registers
  abl_probe.py --raw REG COUNT            read one block, e.g. --raw 0x000F 5
  abl_probe.py --icmax 6|16|off           write Icmax (6 A, 16 A, or 0x03E8 = no current)
  abl_probe.py --state E0|A1              disable the outlet / back to A1
"""
import argparse
import sys
import time

# --- framing -----------------------------------------------------------------

def lrc(data: bytes) -> int:
    return (-sum(data)) & 0xFF


def build_read(dev: int, reg: int, count: int) -> bytes:
    pdu = bytes([dev, 0x03, reg >> 8, reg & 0xFF, count >> 8, count & 0xFF])
    return b":" + (pdu + bytes([lrc(pdu)])).hex().upper().encode() + b"\r\n"


def parse_answer(line: bytes):
    """Return (dev, func, payload bytes) or raise ValueError."""
    line = line.strip()
    if not line or line[:1] not in (b">", b":"):
        raise ValueError("no start char: %r" % line)
    raw = bytes.fromhex(line[1:].decode())
    if lrc(raw[:-1]) != raw[-1]:
        raise ValueError("LRC mismatch: %r" % line)
    dev, func = raw[0], raw[1]
    if func & 0x80:
        raise ValueError("exception 0x%02X (func 0x%02X)" % (raw[2], func))
    if func == 0x03:
        n = raw[2]
        payload = raw[3:3 + n]
        if len(payload) != n:
            raise ValueError("length mismatch: %r" % line)
        return dev, func, payload
    return dev, func, raw[2:-1]


def selftest():
    ok = True
    cases = [  # requests from the datasheet
        ((1, 0x0001, 2), b":010300010002F9"),
        ((1, 0x002E, 5), b":0103002E0005C9"),
        ((1, 0x0033, 3), b":010300330003C6"),
        ((1, 0x0003, 1), b":010300030001F8"),
        ((1, 0x0014, 5), b":010300140005E3"),
        ((1, 0x0050, 8), b":010300500008A4"),
    ]
    for args, want in cases:
        got = build_read(*args).strip()
        print("%-8s %s %s" % ("OK" if got == want else "FAIL", got.decode(), want.decode()))
        ok &= got == want
    # Two datasheet examples (section 1.3) carry a wrong LRC: their values were
    # edited, the LRC was not (">01030A2EC3810A006400640000" needs AE, not 1F;
    # ">0103063380C30A0A00" needs 6C, not EC). Not checked here.
    answers = [  # responses from the datasheet
        b">01030401011237AD",
        b">0103020327D0", b">010304010F1509CA", b">0103063300A1646464F6",
        b">01030A140002490AFA020001FF8D", b">0103105000325732327879303132333435363722",
    ]
    for a in answers:
        try:
            dev, func, p = parse_answer(a)
            print("OK       %s -> %s" % (a.decode(), p.hex().upper()))
        except ValueError as e:
            print("FAIL     %s: %s" % (a.decode(), e))
            ok = False
    return ok

# --- decoding ----------------------------------------------------------------

STATES = {0xA1: "A1 waiting for EV", 0xB1: "B1 EV asks for charging", 0xB2: "B2 EV may charge",
          0xC2: "C2 charging", 0xC3: "C3 charging, reduced (F16/F17)", 0xC4: "C4 charging, reduced (imbalance)",
          0xE0: "E0 outlet disabled", 0xE1: "E1 production test", 0xE2: "E2 setup mode", 0xE3: "E3 bus idle"}
for i in range(1, 12):
    STATES[0xF0 + i] = "F%d error" % i


def state_name(b):
    return STATES.get(b, "unknown 0x%02X" % b)


def decode(reg, p):
    w = [int.from_bytes(p[i:i + 2], "big") for i in range(0, len(p) - 1, 2)]
    out = []
    if reg == 0x0001 and len(p) >= 4:
        v = int.from_bytes(p[:4], "big")
        hw = {0: "pcba 141215", 1: "pcba 160307", 2: "pcba 170725"}.get((v >> 22) & 3, "?")
        out += ["answer reg 0x%02X" % (v >> 24), "hardware %s" % hw, "device-ID %d" % ((v >> 16) & 0x3F),
                "firmware V%d.%d" % ((v >> 12) & 0xF, (v >> 8) & 0xF),
                "CS coding resistor %s" % bool(v & 0x80), "upstream timeout %s" % bool(v & 0x40),
                "phase current meter %s" % bool(v & 0x20), "RDC-MD %s" % bool(v & 0x10),
                "socket %s" % bool(v & 0x08), "welding detection %s" % bool(v & 0x04),
                "enable input mode %d" % (v & 3)]
    elif reg == 0x0003 and len(p) >= 2:
        v = w[0]
        baud = {5: 9600, 6: 19200, 7: 38400, 8: 57600}.get(v & 0xF, "invalid")
        out += ["answer reg 0x%02X" % (v >> 8), "stop bits %d" % (2 if (v >> 6) & 3 == 3 else 1),
                "parity %s" % {0: "none", 1: "odd", 2: "even"}.get((v >> 4) & 3, "invalid"), "baud %s" % baud]
    elif reg == 0x0006 and len(p) >= 4:
        v = int.from_bytes(p[:4], "big")
        out += ["answer reg 0x%02X" % (v >> 24), "state machine pointer 0x%02X" % ((v >> 16) & 0xFF),
                "upstream timeout -> %s" % ("F4" if v & 0x8000 else "F14"),
                "B1->B2 after power-cycle %s" % ("disabled" if v & 0x4000 else "enabled"),
                "upstream communication %s" % ("LOST" if v & 0x200 else "ok"),
                "load imbalance %s" % bool(v & 0x100), "temp >60C %s" % bool(v & 0x80),
                "phase meter failed %s" % bool(v & 0x40), "E0->A1 %s" % ("disabled" if v & 0x20 else "enabled"),
                "B1->B2 %s" % ("disabled" if v & 0x10 else "enabled"),
                "A1->B1 %s" % ("disabled" if v & 0x08 else "enabled"), "overcurrent bits %d" % (v & 7)]
    elif reg == 0x002E and len(p) >= 10:
        st = p[1]
        v = w[1]
        cur = ["%.1f A" % (x / 10) if x != 0x3E8 else "n/a" for x in w[2:5]]
        out += ["answer reg 0x%02X" % p[0], "state %s" % state_name(st),
                "EV connected (UCP<=10V) %s" % bool(v & 0x8000), "duty reduced %s" % bool(v & 0x4000),
                "EN2 %s" % ("closed" if v & 0x2000 else "open"), "EN1 %s" % ("closed" if v & 0x1000 else "open"),
                "duty cycle Ic %.1f %%" % ((v & 0xFFF) / 10), "Ict1..3 %s" % " / ".join(cur)]
    elif reg == 0x0033 and len(p) >= 6:
        cur = ["%d A" % x if x != 0x64 else "n/a" for x in p[3:6]]
        out += ["answer reg 0x%02X" % p[0], "EV connected %s" % bool(p[1] & 0x80),
                "state %s" % state_name(p[2]), "Ict1..3 %s" % " / ".join(cur)]
    elif reg == 0x0014 and len(p) >= 2:
        out += ["answer reg 0x%02X" % p[0], "words %s" % " ".join("%04X" % x for x in w)]
    elif reg == 0x0004 and len(p) >= 2:
        out += ["answer reg 0x%02X" % p[0], "state %s" % state_name(p[1])]
    elif reg == 0x000F and len(p) >= 10:
        def amps(x):
            return "off (03E8)" if x & 0x0FFF == 0x3E8 else "%.1f A" % ((x & 0x0FFF) * 0.06)
        out += ["answer reg 0x%02X" % p[0], "words %s" % " ".join("%04X" % x for x in w[1:]),
                "Icmax (word 3) %s" % amps(w[3]), "word 4 %s (follows Icmax, not 'off': Ic?)" % amps(w[4])]
    elif reg == 0x0015 and len(p) >= 10:
        out += ["answer reg 0x%02X" % p[0], "state %s" % state_name(p[1]),
                "CP+ %.2f V, CP- %.2f V (4.25 mV units)" % (w[1] * 0.00425, w[2] * 0.00425),
                "PP %d, word 4 %d (temperature-like)" % (w[3], w[4])]
    elif reg == 0x0050:
        out += ["serial %r" % p[2:].decode("ascii", "replace").strip()]
    return out

def build_write(dev: int, reg: int, val: int) -> bytes:
    pdu = bytes([dev, 0x10, reg >> 8, reg & 0xFF, 0, 1, 2, val >> 8, val & 0xFF])
    return b":" + (pdu + bytes([lrc(pdu)])).hex().upper().encode() + b"\r\n"


# Only these writes were tried on a real box (docs/abl-emh1.md).
ICMAX = {"6": 0x0064, "16": 0x010B, "off": 0x03E8}
STATE = {"E0": 0xE0E0, "A1": 0xA1A1}

# --- serial ------------------------------------------------------------------

def request(ser, dev, reg, count, timeout=0.5):
    frame = build_read(dev, reg, count)
    ser.reset_input_buffer()
    t0 = time.monotonic()
    ser.write(frame)
    ser.flush()
    buf = b""
    while time.monotonic() - t0 < timeout:
        chunk = ser.read(ser.in_waiting or 1)
        if chunk:
            buf += chunk
            # the adapter may echo our own frame on a 2-wire bus: skip lines starting with ':'
            lines = buf.split(b"\n")
            for ln in lines[:-1]:
                ln = ln.strip()
                if ln.startswith(b">") or (ln.startswith(b":") and ln != frame.strip()):
                    return ln, time.monotonic() - t0, buf
    return None, time.monotonic() - t0, buf


PROBES = [  # (register, count, label)
    (0x0001, 2, "device-ID / firmware"),
    (0x0003, 1, "Modbus settings"),
    (0x0006, 2, "system flags"),
    (0x002E, 5, "state + currents (0.1 A)"),
    (0x0033, 3, "state + currents (1 A)"),
    (0x0050, 8, "serial number"),
    (0x0004, 1, "state (not in datasheet, used by evcc)"),
    (0x0015, 5, "CP/PP voltages (not in datasheet)"),
    (0x000F, 5, "Icmax readback in word 3 (not in datasheet, used by evcc)"),
]


def write(ser, dev, reg, val, timeout=0.5):
    request(ser, dev, 0x0003, 1)  # wake the box up: it ignores the first frame after ~10 s idle
    frame = build_write(dev, reg, val)
    ser.reset_input_buffer()
    t0 = time.monotonic()
    ser.write(frame)
    ser.flush()
    buf = b""
    while time.monotonic() - t0 < timeout:
        buf += ser.read(ser.in_waiting or 1)
        for ln in buf.split(b"\n")[:-1]:
            if ln.strip().startswith(b">"):
                return frame.strip(), ln.strip(), time.monotonic() - t0
    return frame.strip(), None, time.monotonic() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/ttyUSB0")
    ap.add_argument("--baud", type=int, default=38400)
    ap.add_argument("--id", type=int, default=1)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--raw", nargs=2, metavar=("REG", "COUNT"))
    ap.add_argument("--icmax", choices=sorted(ICMAX))
    ap.add_argument("--state", choices=sorted(STATE))
    a = ap.parse_args()
    if a.selftest:
        sys.exit(0 if selftest() else 1)
    import serial
    ser = serial.Serial(a.port, a.baud, bytesize=8, parity="E", stopbits=1, timeout=0.05)
    if a.icmax or a.state:
        reg, val = (0x0014, ICMAX[a.icmax]) if a.icmax else (0x0005, STATE[a.state])
        frame, ans, dt = write(ser, a.id, reg, val)
        print("sent %s  got %s  (%.0f ms)" % (frame.decode(), ans.decode() if ans else "NO ANSWER", dt * 1000))
        time.sleep(0.3)
        ans, _, _ = request(ser, a.id, 0x002E, 5)
        if ans:
            print("   " + " | ".join(decode(0x002E, parse_answer(ans)[2])[1:7]))
        ans, _, _ = request(ser, a.id, 0x000F, 5)
        if ans:
            print("   0x000F: " + " | ".join(decode(0x000F, parse_answer(ans)[2])[1:]))
        return
    probes = [(int(a.raw[0], 0), int(a.raw[1], 0), "raw")] if a.raw else PROBES
    request(ser, a.id, 0x0003, 1)  # wake-up: the box ignores the first frame after ~10 s idle
    for reg, cnt, label in probes:
        ans, dt, buf = request(ser, a.id, reg, cnt)
        print("== 0x%04X x%d  %s" % (reg, cnt, label))
        print("   sent %s" % build_read(a.id, reg, cnt).strip().decode())
        if ans is None:
            print("   no answer after %.0f ms (raw bytes: %r)" % (dt * 1000, buf[:80]))
        else:
            print("   got  %s  (%.0f ms)" % (ans.decode(errors="replace"), dt * 1000))
            try:
                _, _, p = parse_answer(ans)
                for line in decode(reg, p):
                    print("        " + line)
            except ValueError as e:
                print("   ! %s" % e)
        time.sleep(0.1)


if __name__ == "__main__":
    main()
