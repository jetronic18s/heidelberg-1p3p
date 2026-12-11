#!/usr/bin/env python3
"""Passive Modbus ASCII sniffer for the ABL eMH1 bus (38400 8E1).

Connect a USB-RS485 adapter to the bus (A/B in parallel, it only listens)
and run:

    python3 scripts/abl_sniff.py --port /dev/ttyUSB0 --seconds 60

Every frame is printed with a timestamp: REQ for master requests (':'),
ANS for wallbox answers ('>') with the answer time (approximate: the USB
adapter delivers data in chunks of up to ~16 ms). Stop with Ctrl+C or
after --seconds; the summary lists requests, answers, requests without an
answer (per function and register) and lines that are no valid frame.
"""
import argparse
import collections
import sys
import time

import serial


def stamp():
    t = time.time()
    return time.strftime("%H:%M:%S", time.localtime(t)) + ".%03d" % int((t % 1) * 1000)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", default="/dev/ttyUSB0")
    ap.add_argument("--seconds", type=float, default=0, help="stop after this time (0 = until Ctrl+C)")
    ap.add_argument("--quiet", action="store_true", help="only the summary and unexpected lines")
    args = ap.parse_args()

    ser = serial.Serial(args.port, 38400, bytesize=8, parity="E", stopbits=1, timeout=0.002)
    ser.reset_input_buffer()
    end = time.monotonic() + args.seconds if args.seconds > 0 else None
    buf = b""
    pending = None  # (monotonic time of the request's end, frame)
    stats = collections.Counter()
    unanswered = collections.Counter()
    answer_ms = []

    def lose_pending():
        nonlocal pending
        if pending:
            stats["unanswered"] += 1
            # ":" + id (2) + function (2) + register (4): ":0103002E0005E8" -> "01 03 reg 002E"
            frame = pending[1]
            unanswered[frame[1:3] + " " + frame[3:5] + " reg " + frame[5:9]] += 1
            pending = None

    try:
        while end is None or time.monotonic() < end:
            buf += ser.read(256)
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                now = time.monotonic()
                txt = raw.strip(b"\r\x00").decode("ascii", "replace")
                if txt.startswith(":"):
                    lose_pending()
                    pending = (now, txt)
                    stats["requests"] += 1
                    if not args.quiet:
                        print(stamp(), "REQ", txt, flush=True)
                elif txt.startswith(">"):
                    stats["answers"] += 1
                    if pending:
                        ms = (now - pending[0]) * 1000
                        answer_ms.append(ms)
                        note = " (%.0f ms)" % ms
                    else:
                        stats["answers without request"] += 1
                        note = " (no request seen)"
                    if not args.quiet or not pending:
                        print(stamp(), "ANS", txt + note, flush=True)
                    pending = None
                elif txt:
                    stats["invalid lines"] += 1
                    print(stamp(), "???", repr(raw), flush=True)
    except KeyboardInterrupt:
        pass
    lose_pending()

    print("summary:", ", ".join("%s %d" % kv for kv in stats.items()) or "nothing seen")
    if answer_ms:
        answer_ms.sort()
        print("answer time: min %.0f ms, median %.0f ms, max %.0f ms"
              % (answer_ms[0], answer_ms[len(answer_ms) // 2], answer_ms[-1]))
    for key, n in unanswered.most_common(10):
        print("unanswered %dx: %s" % (n, key))
    return 0


if __name__ == "__main__":
    sys.exit(main())
