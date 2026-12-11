# Draws docs/abl-emh1-wiring.pdf (variant B wiring of the ABL eMH1).
# Usage: python3 scripts/abl_wiring_pdf.py docs/abl-emh1-wiring.pdf  (needs reportlab)
import sys
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.pdfgen import canvas

OUT = sys.argv[1]
W, H = A4
NEW = colors.HexColor("#c0392b")      # new parts
GREY = colors.HexColor("#555555")
LIGHT = colors.HexColor("#f2f2f2")
NEWBG = colors.HexColor("#fdecea")


def title(c, text, sub):
    c.setFont("Helvetica-Bold", 15)
    c.drawString(18 * mm, H - 20 * mm, text)
    c.setFont("Helvetica", 9)
    c.setFillColor(GREY)
    c.drawString(18 * mm, H - 26 * mm, sub)
    c.setFillColor(colors.black)


def footer(c, n):
    c.setFont("Helvetica", 7.5)
    c.setFillColor(GREY)
    c.drawString(18 * mm, 10 * mm, "heidelberg-1p3p · docs/abl-emh1-wiring.md · aufgebaut und mit Auto getestet 2026-12-11")
    c.drawRightString(W - 18 * mm, 10 * mm, "Seite %d" % n)
    c.setFillColor(colors.black)


def disclaimer(c, y):
    c.setStrokeColor(NEW); c.setFillColor(NEWBG); c.setLineWidth(1)
    c.rect(18 * mm, y, W - 36 * mm, 13 * mm, fill=1)
    c.setFillColor(NEW)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(21 * mm, y + 8.5 * mm, "Haftungsausschluss")
    c.setFont("Helvetica", 7.6)
    c.drawString(21 * mm, y + 4.8 * mm, "Arbeiten an der elektrischen Anlage und im Gerät dürfen nur autorisierte Elektrofachkräfte ausführen. Umbauten verändern")
    c.drawString(21 * mm, y + 1.6 * mm, "ein geprüftes Gerät. Nutzung dieses Plans auf eigene Gefahr; der Autor übernimmt keinerlei Verantwortung oder Haftung.")
    c.setFillColor(colors.black); c.setStrokeColor(colors.black)


def box(c, x, y, w, h, label, sub=None, new=False):
    c.setStrokeColor(NEW if new else colors.black)
    c.setFillColor(NEWBG if new else LIGHT)
    c.setLineWidth(1.4 if new else 1)
    c.rect(x, y, w, h, fill=1)
    c.setFillColor(NEW if new else colors.black)
    c.setFont("Helvetica-Bold", 9)
    c.drawCentredString(x + w / 2, y + h / 2 + (2 if sub else -3), label)
    if sub:
        c.setFont("Helvetica", 7)
        c.drawCentredString(x + w / 2, y + h / 2 - 8, sub)
    c.setFillColor(colors.black)
    c.setStrokeColor(colors.black)
    c.setLineWidth(1)


def line(c, x1, y1, x2, y2, color=colors.black, width=1.2, dash=None):
    c.setStrokeColor(color)
    c.setLineWidth(width)
    if dash:
        c.setDash(*dash)
    c.line(x1, y1, x2, y2)
    c.setDash()
    c.setStrokeColor(colors.black)


def dot(c, x, y):
    c.circle(x, y, 1.6, fill=1)


def text(c, x, y, s, size=8, bold=False, color=colors.black, align="l"):
    c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
    c.setFillColor(color)
    {"l": c.drawString, "c": c.drawCentredString, "r": c.drawRightString}[align](x, y, s)
    c.setFillColor(colors.black)


def para(c, x, y, lines, size=8.5, lead=11.5):
    for i, s in enumerate(lines):
        bold = s.startswith("**")
        text(c, x, y - i * lead, s.strip("*"), size=size, bold=bold)
    return y - len(lines) * lead


# ---------------------------------------------------------------- overview
c = canvas.Canvas(OUT, pagesize=A4)
c.setTitle("ABL eMH1 Variante B Verdrahtung")
title(c, "ABL eMH1 – Phasenumschaltung, Variante B: Übersicht",
      "Wallbox und Steuerbox mit den Leitungen dazwischen · aufgebaut und getestet, Stand 2026-12-11")

def enclosure(x, y, w, h, label):
    c.setStrokeColor(colors.black); c.setLineWidth(1.6); c.setDash(6, 3)
    c.rect(x, y, w, h, fill=0); c.setDash()
    text(c, x + 3 * mm, y + h - 6 * mm, label, 10, True)

# wallbox enclosure (left)
wx, wy, ww, wh = 18 * mm, 78 * mm, 88 * mm, 168 * mm
enclosure(wx, wy, ww, wh, "ABL eMH1 (Wallbox)")
box(c, wx + 6 * mm, wy + wh - 26 * mm, 76 * mm, 12 * mm, "FI 4-polig", None)
box(c, wx + 48 * mm, wy + wh - 48 * mm, 34 * mm, 12 * mm, "ABL-Board", "RJ45 \"Control\"")
text(c, wx + 48 * mm, wy + wh - 32 * mm, "Wallbox unverändert", 8, True, NEW)
box(c, wx + 6 * mm, wy + wh - 70 * mm, 76 * mm, 12 * mm, "ABL-Schütz 3-polig", None)
box(c, wx + 6 * mm, wy + wh - 92 * mm, 76 * mm, 12 * mm, "Stromwandler", None)
box(c, wx + 6 * mm, wy + 10 * mm, 76 * mm, 14 * mm, "Typ-2-Dose", None)
# internal power flow arrows (simple)
for yy in (wy + wh - 26 * mm, wy + wh - 70 * mm, wy + wh - 92 * mm):
    line(c, wx + 44 * mm, yy, wx + 44 * mm, yy - 10 * mm, GREY, 0.8)
line(c, wx + 23 * mm, wy + wh - 26 * mm, wx + 23 * mm, wy + wh - 58 * mm, GREY, 0.8)
line(c, wx + 44 * mm, wy + wh - 104 * mm, wx + 44 * mm, wy + 24 * mm, GREY, 0.8)
text(c, wx + 47 * mm, wy + 34 * mm, "Leistungsteil: Seite 2", 7.5, color=GREY)
text(c, wx + 47 * mm, wy + 30 * mm, "Steuerung: Seite 3", 7.5, color=GREY)

# W1 from the control box into the wallbox (top)
line(c, wx + 44 * mm, wy + wh + 10 * mm, wx + 44 * mm, wy + wh - 14 * mm, colors.black, 2.2)
line(c, wx + 44 * mm, wy + wh + 10 * mm, 140 * mm, wy + wh + 10 * mm, colors.black, 2.2)
line(c, 140 * mm, wy + wh + 10 * mm, 140 * mm, 246 * mm, colors.black, 2.2)
text(c, wx + 46 * mm, wy + wh + 12 * mm, "W1", 8.5, True)

# control enclosure (right)
sx, sy, sw, sh = 128 * mm, 150 * mm, 64 * mm, 96 * mm
enclosure(sx, sy, sw, sh, "Steuerbox")
box(c, sx + 6 * mm, sy + sh - 34 * mm, 52 * mm, 20 * mm, "Dingtian DT-R002", "ESP32, RELAY2, I2, RS485")
box(c, sx + 6 * mm, sy + 44 * mm, 30 * mm, 14 * mm, "Netzteil 12 V", "HDR-15-12")
box(c, sx + 40 * mm, sy + 44 * mm, 18 * mm, 14 * mm, "F 1 A", None)
box(c, sx + 6 * mm, sy + 27 * mm, 52 * mm, 12 * mm, "K1 (neu)", "L2/L3, + Hilfskontakt", new=True)
box(c, sx + 6 * mm, sy + 7 * mm, 52 * mm, 16 * mm, "Reihenklemmen", "Zuleitung durchgeschleift")
# supply into the control box
line(c, sx + sw, sy + 17 * mm, sx + sw + 6 * mm, sy + 17 * mm, colors.black, 2.2)
text(c, sx + sw - 2 * mm, sy + 2 * mm, "Zuleitung 5 × L1 L2 L3 N PE →", 7.5, True, align="r")

# LAN
line(c, sx + 40 * mm, sy + sh - 14 * mm, sx + 40 * mm, sy + sh + 10 * mm, colors.HexColor("#1f5fbf"), 1.6)
text(c, sx + 42 * mm, sy + sh + 6 * mm, "LAN / WLAN → evcc", 8, True)

# cables between the boxes
cables = [
    ("W1", "Zuleitung Wallbox: L1, L2 (K1), L3 (K1), N, PE", "wie die bisherige Zuleitung, z. B. NYM-J 5 × 2,5/4/6", colors.black, 2.0),
    ("W2", "RS485: A, B, GND → RJ45 am ABL-Board", "Patchkabel/CAT, verdrillt", colors.HexColor("#8e44ad"), 1.6),
]
yy = sy + 52 * mm
line(c, wx + ww, yy, sx, yy, cables[1][3], cables[1][4])
text(c, (wx + ww + sx) / 2, yy + 2 * mm, "W2", 8.5, True, cables[1][3], align="c")

# legend for the cables
ly = 128 * mm
text(c, sx, ly, "Leitungen zwischen den Gehäusen", 9, True)
for i, (tag, what, typ, col, wdt) in enumerate(cables):
    yy = ly - 7 * mm - i * 10 * mm
    line(c, sx, yy + 1 * mm, sx + 8 * mm, yy + 1 * mm, col, wdt)
    text(c, sx + 10 * mm, yy, tag + "  " + what, 7.5, True)
    text(c, sx + 10 * mm, yy - 3.8 * mm, typ, 7, color=GREY)

para(c, 128 * mm, 98 * mm, [
    "**Hinweise",
    "• K1 schaltet L2/L3 vor dem FI der",
    "  Wallbox; L1, N, PE gehen durch.",
    "• W1 führt 230 V, W2 Kleinspannung:",
    "  getrennt verlegen und klemmen.",
    "• Netzteil und Spule von K1 aus L1/N",
    "  der Zuleitung, mit eigener Sicherung.",
    "• W2: Stecker RJ45 am ABL-Board, offenes",
    "  Ende an A/H, B/L, GND am Dingtian.",
    "• Hilfskontakt von K1 liegt in der",
    "  Steuerbox: Öffner 21/22 an I2/GND.",
], size=7.8, lead=10)

disclaimer(c, 30 * mm)
footer(c, 1)
c.showPage()

# ---------------------------------------------------------------- page 2: power
title(c, "ABL eMH1 – Phasenumschaltung, Variante B: L2/L3-Schütz K1",
      "Leistungsteil · Stand 2026-12-11 · K1 in der Steuerbox schaltet L2/L3 vor dem FI der Wallbox")

xs = {"L1": 55 * mm, "L2": 70 * mm, "L3": 85 * mm, "N": 100 * mm, "PE": 115 * mm}
top = H - 40 * mm
text(c, xs["L1"] - 8 * mm, top + 4, "Zuleitung", 9, True)
for k, x in xs.items():
    text(c, x, top - 6, k, 8, True, align="c")

def frame(x, y, w, h, label):
    c.setStrokeColor(colors.black); c.setLineWidth(1.2); c.setDash(5, 3)
    c.rect(x, y, w, h, fill=0); c.setDash()
    text(c, x + 2 * mm, y + h - 4.5 * mm, label, 8.5, True)

y_term = top - 22 * mm
y_k1 = top - 42 * mm
y_rcd = top - 72 * mm
y_abl = top - 104 * mm
y_ct = top - 124 * mm
y_sock = top - 152 * mm

# control box: terminals, K1 on L2/L3
cx0 = 11 * mm
cx1 = xs["PE"] + 8 * mm
frame(cx0, y_k1 - 6 * mm, cx1 - cx0, (top - 10 * mm) - (y_k1 - 6 * mm), "Steuerbox")
for k, x in xs.items():
    c.setStrokeColor(colors.black); c.setFillColor(LIGHT); c.rect(x - 3 * mm, y_term, 6 * mm, 6 * mm, fill=1)
text(c, cx0 + 2 * mm, y_term + 1.5 * mm, "Reihenklemmen", 7, color=GREY)
box(c, xs["L2"] - 9 * mm, y_k1, xs["L3"] - xs["L2"] + 18 * mm, 14 * mm, "K1 (neu)", "2 S + Hilfskontakt", new=True)
for k in xs:
    line(c, xs[k], top - 10, xs[k], y_term + 6 * mm, colors.HexColor("#2e8b57") if k == "PE" else colors.black, 1.4 if k == "PE" else 1.2)
for k in ("L2", "L3"):
    line(c, xs[k], y_term, xs[k], y_k1 + 14 * mm)

# wallbox
wy0 = y_sock - 6 * mm
frame(cx0, wy0, cx1 - cx0, (y_rcd + 16 * mm) - wy0, "ABL eMH1 (unverändert)")
text(c, cx0 + 2 * mm, (y_k1 - 6 * mm + y_rcd + 16 * mm) / 2 - 1 * mm, "W1, 5-adrig", 7.5, True)
box(c, xs["L1"] - 7 * mm, y_rcd, xs["N"] - xs["L1"] + 14 * mm, 14 * mm, "FI 4-polig", "Eaton PXF-40/4/003-A, 30 mA, Typ A")
for k in ("L1", "N"):
    line(c, xs[k], y_term, xs[k], y_rcd + 14 * mm, colors.HexColor("#1f5fbf") if k == "N" else colors.black, 1.4 if k == "N" else 1.2)
for k in ("L2", "L3"):
    line(c, xs[k], y_k1, xs[k], y_rcd + 14 * mm)
line(c, xs["PE"], y_term, xs["PE"], y_sock + 16 * mm, colors.HexColor("#2e8b57"), 1.4)
line(c, xs["N"], y_rcd, xs["N"], y_sock + 16 * mm, colors.HexColor("#1f5fbf"), 1.4)

box(c, xs["L1"] - 9 * mm, y_abl, xs["L3"] - xs["L1"] + 18 * mm, 14 * mm, "ABL-Schütz 3-polig", "ISH01 = Schweißerkennung")
for k in ("L1", "L2", "L3"):
    line(c, xs[k], y_rcd, xs[k], y_abl + 14 * mm)
for k in ("L1", "L2", "L3"):
    line(c, xs[k], y_abl, xs[k], y_sock + 16 * mm)
    c.circle(xs[k], y_ct + 5 * mm, 3.2 * mm, fill=0)
text(c, cx0 + 3 * mm, y_ct + 4 * mm, "Stromwandler", 7.5, color=GREY)
text(c, cx0 + 3 * mm, y_ct + 0.5 * mm, "(interne Messung)", 7.5, color=GREY)
box(c, xs["L1"] - 7 * mm, y_sock, xs["PE"] - xs["L1"] + 14 * mm, 16 * mm, "Typ-2-Dose", "L1 L2 L3 N PE  (CP, PP vom ABL-Board)")

# ABL board supply from L1/N after the RCD
yb = y_rcd - 8 * mm
dot(c, xs["L1"], yb)
line(c, xs["L1"], yb, 30 * mm, yb, GREY, 0.9)
box(c, 14 * mm, yb - 22 * mm, 30 * mm, 14 * mm, "ABL-Board", "EVCC2, an L1 + N")
line(c, 30 * mm, yb, 30 * mm, yb - 8 * mm, GREY, 0.9)
text(c, 14 * mm, yb - 27 * mm, "N vom FI-Ausgang;", 6.5, color=GREY)
text(c, 14 * mm, yb - 30.5 * mm, "Abgriff im Gerät prüfen", 6.5, color=GREY)

# notes right side
nx = 128 * mm
ny = top - 4 * mm
ny = para(c, nx, ny, [
    "**Funktion",
    "K1 aus: nur L1 → 1-phasig laden",
    "K1 ein: L1 L2 L3 → 3-phasig laden",
    "L1/N bleiben immer an: die Box",
    "startet beim Umschalten nicht neu.",
    "Die Wallbox bleibt unverändert, die",
    "Zuleitung läuft über die Reihenklemmen",
    "der Steuerbox.",
    "",
    "**Schaltfolge (Firmware)",
    "1. Icmax 03E8 (kein Strom erlaubt)",
    "2. warten, bis Strom ≤ 0,5 A (1 s lang)",
    "3. E0E0: Box gesperrt, ABL-Schütz offen",
    "4. 1 s nach E0, Strom erneut prüfen,",
    "   dann K1 schalten, Hilfskontakt prüfen",
    "5. Pause (empfohlen 20 s)",
    "6. A1A1, Icmax von evcc setzen",
    "→ K1 schaltet nie unter Last.",
    "",
    "**K1 Anforderungen",
    "2 Schließer, Spule 230 V AC",
    "AC-1 ≥ Nennstrom der Box, Dauerlast:",
    "  16 A bei 11 kW, 32 A bei 22 kW",
    "brummfrei empfohlen (EMV)",
    "Hilfskontakt 1S/1Ö seitlich,",
    "  Rückmeldung über den Öffner",
    "Beispiel: ABB ESB-Reihe 2S",
    "  + EH04-11N, zusammen 26 mm",
], size=8.2, lead=11)

disclaimer(c, 30 * mm)
# legend
ly = 22 * mm
c.setFillColor(NEWBG); c.setStrokeColor(NEW); c.rect(18 * mm, ly, 8 * mm, 4 * mm, fill=1)
text(c, 28 * mm, ly + 1, "neu einzubauen", 8)
line(c, 60 * mm, ly + 2 * mm, 70 * mm, ly + 2 * mm, colors.HexColor("#1f5fbf"), 1.4); text(c, 72 * mm, ly + 1, "N", 8)
line(c, 82 * mm, ly + 2 * mm, 92 * mm, ly + 2 * mm, colors.HexColor("#2e8b57"), 1.4); text(c, 94 * mm, ly + 1, "PE", 8)
footer(c, 2)
c.showPage()

# ---------------------------------------------------------------- page 3: control
title(c, "ABL eMH1 – Variante B: Steuerung",
      "ESP32 (Dingtian DT-R002) ↔ K1 und ABL-Board · Klemmen wie auf der Platine bedruckt · RELAY1 und I1 bleiben frei")

# Dingtian board
y0 = H - 52 * mm
bx, bw = 18 * mm, 62 * mm
R = bx + bw
rows = ["RELAY2 COM", "RELAY2 NO", "I2", "GND", "A/H", "B/L", "V+", "V-"]
notes = {"RELAY2 COM": "Relais 3P", "I2": "Rückmeldung 3P", "GND": "für I2 und RS485", "A/H": "RS485 A", "B/L": "RS485 B", "V+": "12 V +", "V-": "12 V −"}
gpio = {}
ty = {t: y0 - i * 7 * mm for i, t in enumerate(rows)}
top_b, bot_b = y0 + 13 * mm, ty["V-"] - 13 * mm
box(c, bx, bot_b, bw, top_b - bot_b, "", None)
text(c, bx + bw / 2, top_b - 7 * mm, "Dingtian DT-R002 (ESP32)", 9, True, align="c")
text(c, bx + 3 * mm, bot_b + 6.5 * mm, "intern: RELAY2 = GPIO 2, I2 = GPIO 39", 6.2, color=GREY)
text(c, bx + 3 * mm, bot_b + 3 * mm, "Relaiskontakt potentialfrei (230 V Spule ok)", 6.2, color=GREY)
for t in rows:
    text(c, bx + 3 * mm, ty[t] - 2.5, t.strip(), 8, True)
    if t in notes:
        text(c, bx + 27 * mm, ty[t] - 2.5, notes[t], 7, color=GREY)
    if t in gpio:
        text(c, R - 3 * mm, ty[t] - 2.5, gpio[t], 6.5, color=GREY, align="r")
    c.circle(R, ty[t], 1.4, fill=0)

# L1 -> fuse -> COM
line(c, R, ty["RELAY2 COM"], 100 * mm, ty["RELAY2 COM"])
box(c, 100 * mm, ty["RELAY2 COM"] - 2.5 * mm, 14 * mm, 5 * mm, "F 1 A", None)
line(c, 114 * mm, ty["RELAY2 COM"], 168 * mm, ty["RELAY2 COM"])
text(c, 170 * mm, ty["RELAY2 COM"] - 2.5, "L1 (Zuleitung)", 8, True)

# NO -> K1 coil A1, A2 -> N
cx, ctop = 132 * mm, ty["RELAY2 NO"] - 6 * mm
line(c, R, ty["RELAY2 NO"], cx, ty["RELAY2 NO"])
line(c, cx, ty["RELAY2 NO"], cx, ctop)
box(c, 122 * mm, ctop - 14 * mm, 34 * mm, 14 * mm, "K1 Spule", "A1 oben, A2 unten", new=True)
line(c, cx, ctop - 14 * mm, cx, ctop - 19 * mm)
text(c, cx + 2 * mm, ctop - 19 * mm, "A2 → N", 8, True)

# auxiliary contact -> input
atop = ty["B/L"] - 1 * mm
box(c, 122 * mm, atop - 14 * mm, 40 * mm, 14 * mm, "K1 Hilfskontakt", "Öffner 21/22, potentialfrei", new=True)
line(c, R, ty["I2"], 112 * mm, ty["I2"])
line(c, 112 * mm, ty["I2"], 112 * mm, atop - 4 * mm)
line(c, 112 * mm, atop - 4 * mm, 122 * mm, atop - 4 * mm)
line(c, R, ty["GND"], 108 * mm, ty["GND"])
line(c, 108 * mm, ty["GND"], 108 * mm, atop - 10 * mm)
line(c, 108 * mm, atop - 10 * mm, 122 * mm, atop - 10 * mm)
text(c, 113.5 * mm, atop - 3.2 * mm, "21", 6.5, color=GREY)
text(c, 113.5 * mm, atop - 9.2 * mm, "22", 6.5, color=GREY)

# RS485 -> RJ45
PUR = colors.HexColor("#8e44ad")
rtop = ty["V-"] - 12 * mm
box(c, 122 * mm, rtop - 30 * mm, 52 * mm, 30 * mm, "", None)
text(c, 148 * mm, rtop - 6 * mm, "ABL-Board RJ45 links", 9, True, align="c")
text(c, 148 * mm, rtop - 10 * mm, "\"Control\", Abschluss-Jumper setzen", 7, align="c")
for i, (t, pin) in enumerate((("A/H", "Pin 1 = A"), ("B/L", "Pin 2 = B"), ("GND", "Pin 3 = GND (opt.)"))):
    xx = 90 * mm + i * 4 * mm
    yy = rtop - 16 * mm - i * 5 * mm
    line(c, R, ty[t], xx, ty[t], PUR, 1)
    line(c, xx, ty[t], xx, yy, PUR, 1)
    line(c, xx, yy, 122 * mm, yy, PUR, 1)
    if t == "GND":
        dot(c, xx, ty[t])
    text(c, 124 * mm, yy - 2.5, pin, 7.5)

# power supply
ptop = bot_b - 12 * mm
box(c, 18 * mm, ptop - 16 * mm, 50 * mm, 16 * mm, "Netzteil 12 V DC", "z. B. MeanWell HDR-15-12, 1 TE")
for t, xx, yy in (("V+", 86 * mm, ptop - 10 * mm), ("V-", 83 * mm, ptop - 4 * mm)):
    line(c, R, ty[t], xx, ty[t])
    line(c, xx, ty[t], xx, yy)
    line(c, xx, yy, 68 * mm, yy)
text(c, 70 * mm, ptop - 3.2 * mm, "−", 7, color=GREY)
text(c, 70 * mm, ptop - 9.2 * mm, "+", 7, color=GREY)
text(c, 18 * mm, ptop - 21 * mm, "Eingang: L1/N der Zuleitung", 7.5)

# connector tables
def table(c, x, y, title_, head, rows_, widths):
    text(c, x, y, title_, 8.5, True)
    y -= 5 * mm
    xx = x
    for h_, w_ in zip(head, widths):
        text(c, xx, y, h_, 7.3, True, GREY); xx += w_
    c.setStrokeColor(GREY); c.setLineWidth(0.4); c.line(x, y - 1.5 * mm, x + sum(widths), y - 1.5 * mm)
    for r in rows_:
        y -= 4.6 * mm
        xx = x
        for v, w_ in zip(r, widths):
            text(c, xx, y, v, 7.3); xx += w_
    return y

ty0 = 136 * mm
table(c, 18 * mm, ty0, "RS485 an der eMH1: RJ45 (neuere Platinen, T568B-Patchkabel)",
      ("Pin", "Ader", "Signal", "Hinweis"),
      [("1", "weiß-orange", "A", "an Testbox geprüft"),
       ("2", "orange", "B", "an Testbox geprüft"),
       ("3 (6)", "weiß-grün (grün)", "GND", "optional, alternativ GND an X10"),
       ("7 / 8", "weiß-braun / braun", "A / B Zähler-Bus", "nicht für die Steuerung")],
      (14 * mm, 30 * mm, 28 * mm, 50 * mm))
table(c, 140 * mm, ty0, "RJ12 (ältere Platinen, 6P6C)", ("Pin", "Signal"),
      [("3", "A"), ("4", "B"), ("2 / 5", "GND")], (14 * mm, 22 * mm))
text(c, 18 * mm, ty0 - 30 * mm, "RJ12 und GND-Belegung aus Quellen im Netz, nicht an einer Box geprüft. Die Bezeichnung A/B ist herstellerabhängig:", 7, color=GREY)
text(c, 18 * mm, ty0 - 33.5 * mm, "kommt keine Antwort, A und B tauschen (schadet nicht).", 7, color=GREY)

ny = 92 * mm
para(c, 18 * mm, ny, [
    "**Hinweise",
    "• GPIO 2 schaltet auf dem Board nur RELAY2. Dessen potentialfreier Kontakt COM/NO schaltet die 230-V-Spule von K1",
    "  (COM über kleine Sicherung an L1 der Zuleitung, NO an A1, A2 an N), wie bei der Heidelberg die Schützspulen.",
    "• I2 liest den Öffner 21/22 des Hilfskontakts gegen GND: geschlossen (GND) = K1 aus, offen = K1 an.",
    "  Ein abgerissener Draht wirkt wie \"K1 an\" und wird als Fehler erkannt, wenn K1 aus sein soll (0xE204).",
    "• RS485: A/H → RJ45 Pin 1, B/L → Pin 2, GND → Pin 3 (linke Buchse des ABL-Boards, Tabelle oben).",
    "  jrv/esphome-abl-emh1 verbindet GND des ESP zusätzlich mit X10 GND gegen Störungen.",
    "• K1, ESP32, Netzteil und Reihenklemmen sitzen in der Steuerbox neben der Wallbox. Zur Wallbox gehen nur",
    "  die durchgeschleifte Zuleitung (W1) und RS485 (W2); Spule und Hilfskontakt von K1 bleiben in der Steuerbox.",
    "• 12 V von X10 des ABL-Boards erst nutzen, wenn dessen Reserve bekannt ist.",
    "",
    "**Prüfliste vor der ersten Umschaltung",
    "1. K1 aus: Box läuft an L1 (Statusseite A1, kein Fehler), L2/L3 an der Zuleitung zur Wallbox (nach K1) spannungsfrei.",
    "2. K1 über die Weboberfläche schalten, ohne Auto: I2 folgt (Statusseite \"feedback\"), Box bleibt in A1 ohne F-Zustand,",
    "   Flags in 0x0006 unverändert.",
    "3. K1 mehrmals schalten (ohne Auto): Box startet nicht neu, FI und RDC-MD der Wallbox lösen nicht aus.",
    "4. Erst dann mit Auto: zuerst 1-phasig, dann 3-phasig.",
], size=8.2, lead=11)
disclaimer(c, 16 * mm)
footer(c, 3)
c.showPage()
c.save()
