# Draws docs/bench-wiring.pdf: wiring of the Dingtian test board for the test
# bench (Heidelberg and ABL eMH1), see bench/README.md.
# Usage: python3 scripts/bench_wiring_pdf.py docs/bench-wiring.pdf  (needs reportlab)
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from schematic_common import *  # noqa: E402,F401,F403
from schematic_common import colors, canvas  # noqa: E402

OUT = sys.argv[1]
SOURCE = "heidelberg-1p3p · Testbench, siehe bench/README.md · erzeugt mit scripts/bench_wiring_pdf.py"
STATUS = "Aufbau wie auf dem Testplatz · Stand 2026-11-23"
LAN = colors.HexColor("#1f5fbf")


def rbox(c, x0, y0, x1, y1, dashed=False, color=BLACK):
    c.setStrokeColor(color)
    c.setLineWidth(1.0)
    if dashed:
        c.setDash(4, 3)
    c.rect(x0, y0, x1 - x0, y1 - y0)
    c.setDash()
    c.setStrokeColor(BLACK)


def pin(c, x, y):
    c.setFillColor(colors.white)
    c.circle(x, y, 2.2, fill=1)
    c.setFillColor(BLACK)


c = canvas.Canvas(OUT, pagesize=(W, H))
c.setTitle("Testbench Verdrahtung")
frame(c, 1, 1, "Testbench: Verdrahtung des Testboards", SOURCE, STATUS)

# ---- 230 V: socket -> Tasmota plug -> 12 V supply
SX = 95
rbox(c, SX - 30, 452, SX + 30, 478)
txt(c, SX, 467, "Steckdose", 7.5, True, align="c")
txt(c, SX, 457, "230 V", 7, color=GREY, align="c")
rbox(c, SX - 30, 392, SX + 30, 428)
txt(c, SX, 416, "-Q0", 8.5, True, align="c")
txt(c, SX, 406, "Tasmota-Steckdose", 6.8, align="c")
txt(c, SX, 397, "z. B. Sonoff S60", 6.5, color=GREY, align="c")
rbox(c, SX - 30, 312, SX + 30, 360)
txt(c, SX, 348, "-Q1", 8.5, True, align="c")
txt(c, SX, 338, "Netzteil", 6.8, align="c")
txt(c, SX, 329, "230 V~ / 12 V DC", 6.3, align="c")
txt(c, SX, 318, "Stecker- o. Hutschiene", 5.6, color=GREY, align="c")
ln(c, [(SX, 452), (SX, 428)], VIOLET, 1.6)
ln(c, [(SX, 392), (SX, 360)], VIOLET, 1.6)
txt(c, SX + 4, 437, "230 V", 6.5, color=VIOLET)
txt(c, SX + 4, 373, "230 V geschaltet", 6.5, color=VIOLET)
txt(c, SX - 14, 304, "+", 7, color=GREY)
txt(c, SX + 10, 304, "−", 7, color=GREY)

# ---- Dingtian -Q2
DX0, DX1, DY0, DY1 = 215, 445, 205, 330
rbox(c, DX0, DY0, DX1, DY1)
txt(c, (DX0 + DX1) / 2, 275, "Dingtian DT-R002 (Testboard)", 8.5, True, align="c")
txt(c, (DX0 + DX1) / 2, 264, "Firmware heidelberg-1p3p, Modell Heidelberg oder ABL eMH1", 6.2, color=GREY, align="c")
txt(c, (DX0 + DX1) / 2, 254, "z. B. 192.168.178.51 (ESP_IP in bench.env)", 6.2, color=GREY, align="c")
txt(c, DX0 - 6, DY1 - 4, "-Q2", 8.5, True, align="r")
top = {"NC1": 240, "COM1": 262, "NO1": 284, "NC2": 340, "COM2": 362, "NO2": 384}
bot = {"V-": 230, "V+": 252, "GND": 276, "I2": 298, "I1": 320, "B/L": 375, "A/H": 400}
for n, x in top.items():
    pin(c, x, DY1)
    txt(c, x, DY1 - 10, n[:-1], 6, color=GREY if n.startswith("NO") else BLACK, align="c")
txt(c, 262, DY1 - 19, "Relais 1 (1p, GPIO16)", 6.2, align="c")
txt(c, 362, DY1 - 19, "Relais 2 (3p, GPIO2)", 6.2, align="c")
for n, x in bot.items():
    pin(c, x, DY0)
    txt(c, x, DY0 + 6, n, 6, align="c")
txt(c, (DX0 + DX1) / 2, DY0 + 16, "Klemmen wie auf der Platine bedruckt", 5.8, color=GREY, align="c")
# Ethernet
rbox(c, DX1 - 2, 286, DX1 + 14, 302)
txt(c, DX1 + 18, 298, "ETH", 6.5, True)

# ---- 12 V DC from Q1 to V+ / V-
ln(c, [(SX - 10, 312), (SX - 10, 150), (bot["V+"], 150), (bot["V+"], DY0 - 2.2)], DARK, 1.2)
ln(c, [(SX + 10, 312), (SX + 10, 158), (bot["V-"], 158), (bot["V-"], DY0 - 2.2)], DARK, 1.2)

# ---- bench jumpers: relay COM -> GND, relay NC -> input
J = ORANGE
ln(c, [(top["COM1"], DY1 + 2.2), (top["COM1"], 352), (top["COM2"], 352), (top["COM2"], DY1 + 2.2)], J, 1.2)
dot(c, top["COM1"], 352, J)
ln(c, [(top["COM1"], 352), (180, 352), (180, 182), (bot["GND"], 182), (bot["GND"], DY0 - 2.2)], J, 1.2)
ln(c, [(top["NC1"], DY1 + 2.2), (top["NC1"], 364), (172, 364), (172, 174), (bot["I1"], 174), (bot["I1"], DY0 - 2.2)], J, 1.2)
ln(c, [(top["NC2"], DY1 + 2.2), (top["NC2"], 376), (164, 376), (164, 166), (bot["I2"], 166), (bot["I2"], DY0 - 2.2)], J, 1.2)
txt(c, top["COM1"] + 3, 355, "COM1 + COM2 → GND", 6.2, color=J)
txt(c, top["NC1"] + 3, 367, "NC1 → I1", 6.2, color=J)
txt(c, top["NC2"] + 3, 379, "NC2 → I2", 6.2, color=J)

# ---- RS485 to the USB adapter
AX0, AX1, AY0, AY1 = 345, 445, 92, 128
rbox(c, AX0, AY0, AX1, AY1)
txt(c, (AX0 + AX1) / 2, 106, "-A1  USB-RS485-Adapter", 7.2, True, align="c")
txt(c, (AX0 + AX1) / 2, 97, "z. B. FTDI, /dev/ttyUSB0", 6.5, color=GREY, align="c")
for n, x in (("GND", 360), ("B", 383), ("A", 405)):
    pin(c, x, AY1)
    txt(c, x, AY1 - 9, n, 6, align="c")
ln(c, [(bot["A/H"], DY0 - 2.2), (bot["A/H"], 140), (405, 140), (405, AY1 + 2.2)], RS485, 1.2)
ln(c, [(bot["B/L"], DY0 - 2.2), (bot["B/L"], 144), (383, 144), (383, AY1 + 2.2)], RS485, 1.2)
dot(c, bot["GND"], 182, J)
ln(c, [(bot["GND"], 182), (bot["GND"], 134), (360, 134), (360, AY1 + 2.2)], RS485, 1.0, dash=(3, 2))
txt(c, bot["GND"] + 3, 124, "GND optional", 6, color=GREY)

# ---- optional real ABL box on the same bus
BX0, BX1, BY0, BY1 = 480, 600, 92, 140
rbox(c, BX0, BY0, BX1, BY1, dashed=True, color=GREY)
txt(c, (BX0 + BX1) / 2, 128, "ABL eMH1 (optional)", 7.2, True, GREY, align="c")
txt(c, (BX0 + BX1) / 2, 118, "RJ45 links: 1 = A, 2 = B, 3 = GND", 6.2, color=GREY, align="c")
txt(c, (BX0 + BX1) / 2, 109, "nur für Tests mit echter Box:", 6.2, color=GREY, align="c")
txt(c, (BX0 + BX1) / 2, 100, "Simulator aus, Adapter = Sniffer", 6.2, color=GREY, align="c")
ln(c, [(405, 140), (462, 140), (462, 130), (BX0, 130)], GREY, 0.9, dash=(3, 2))
ln(c, [(383, 144), (468, 144), (468, 122), (BX0, 122)], GREY, 0.9, dash=(3, 2))
dot(c, 405, 140, RS485)
dot(c, 383, 144, RS485)
txt(c, 418, 150, "A, B parallel zur ABL", 6, color=GREY)

# ---- PC
PX0, PX1, PY0, PY1 = 560, 790, 215, 330
rbox(c, PX0, PY0, PX1, PY1)
txt(c, PX0 + 8, PY1 - 14, "PC (Testplatz)", 8.5, True)
for i, s_ in enumerate([
    "evcc mit Patch, Port 7071, eigene Datenbank",
    "Simulator auf /dev/ttyUSB0:",
    "  scripts/heidelberg_sim.py  (Heidelberg)",
    "  scripts/abl_sim.py         (ABL eMH1)",
    "Tests: bench/bench_test.py, bench/abl_test.py",
    "Sniffer: scripts/abl_sniff.py",
]):
    txt(c, PX0 + 8, PY1 - 28 - i * 10, s_, 6.8)
# USB from the adapter to the PC
ln(c, [((AX0 + AX1) / 2, AY0), ((AX0 + AX1) / 2, 80), (620, 80), (620, PY0)], DARK, 1.2)
txt(c, 624, 190, "USB", 6.5, True)
# LAN: board, PC and plug on the network
SWX = 520
rbox(c, SWX - 28, 380, SWX + 28, 404)
txt(c, SWX, 389, "LAN / Router", 7, True, align="c")
ln(c, [(DX1 + 14, 294), (SWX, 294), (SWX, 380)], LAN, 1.4)
ln(c, [(SWX + 28, 392), (590, 392), (590, PY1)], LAN, 1.4)
ln(c, [(SWX - 28, 392), (300, 392), (300, 410), (SX + 30, 410)], LAN, 1.0, dash=(3, 2))
txt(c, 140, 413, "WLAN (POWER_SWITCH)", 6.2, color=LAN)
txt(c, DX1 + 18, 286, "Ethernet empfohlen", 6.2, color=LAN)

# ---- notes and table
nx, ny = 612, 470
for i, s_ in enumerate([
    "Brücken auf dem Testboard",
    "Relais spielt das Schütz, sein Öffner den Hilfskontakt:",
    "Relais aus → NC zu → Eingang = GND (Schütz aus)",
    "Relais ein → NC offen (Schütz ein)",
    "Heidelberg: beide Relais; ABL: nur Relais 2 / I2",
    "(Brücke an Relais 1 darf bleiben).",
    "I1/I2 vertauscht → Fehler 0xE102: NC tauschen.",
]):
    txt(c, nx, ny - i * 10, s_, 6.8 if i else 8, i == 0)
ny2 = 380
for i, s_ in enumerate([
    "Hinweise",
    "• USB-Flasher während der Tests abziehen:",
    "  RS485 teilt sich UART0 mit ihm.",
    "• Simulator antwortet nie: A und B tauschen.",
    "• Kein Abschluss nötig (kurze Leitung).",
]):
    txt(c, 780 - 168, ny2 - i * 10, s_, 6.8 if i else 8, i == 0)

# legend
lx, ly = 470, 262
txt(c, lx, ly, "Leitungen", 8, True)
for i, (colr, s_, dash) in enumerate([
    (VIOLET, "230 V", None), (DARK, "12 V DC / USB", None), (ORANGE, "Brücken", None),
    (RS485, "RS485", None), (LAN, "LAN / WLAN", None), (GREY, "optional", (3, 2))]):
    yy = ly - 12 - i * 10
    ln(c, [(lx, yy + 2.5), (lx + 16, yy + 2.5)], colr, 1.3, dash)
    txt(c, lx + 20, yy, s_, 6.8)

c.showPage()
c.save()
