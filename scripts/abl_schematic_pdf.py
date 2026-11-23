# Draws docs/abl-emh1-schematic.pdf: circuit diagram (Stromlaufplan) and
# terminal plan for the ABL eMH1, variant B (K1 on L2/L3 in a control box).
# Style follows docs/Wallbox_1p3p_Umschaltung.pdf (Heidelberg plan).
# Usage: python3 scripts/abl_schematic_pdf.py docs/abl-emh1-schematic.pdf  (needs reportlab)
import sys

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

OUT = sys.argv[1]
W, H = landscape(A4)  # 842 x 595 pt

BLACK = colors.black
GREY = colors.HexColor("#808080")
BLUE = colors.HexColor("#1e90ff")     # N
GREEN = colors.HexColor("#1a9a1a")    # PE
VIOLET = colors.HexColor("#8a2be2")   # 230 V control
ORANGE = colors.HexColor("#f39c12")   # feedback
DARK = colors.HexColor("#333333")     # 12 V DC
RS485 = colors.HexColor("#555555")
NEW = colors.HexColor("#c0392b")

# drawing frame
FX0, FY0, FX1, FY1 = 28, 70, W - 28, H - 28   # inner frame incl. grid bands
BAND = 14
COLS, ROWS = 12, 6


def frame(c, sheet, sheets, title):
    c.setLineWidth(0.8)
    c.setStrokeColor(BLACK)
    c.rect(FX0, FY0, FX1 - FX0, FY1 - FY0)
    c.rect(FX0 + BAND, FY0, FX1 - FX0 - BAND, FY1 - FY0 - BAND)
    cw = (FX1 - FX0 - BAND) / COLS
    rh = (FY1 - FY0 - BAND) / ROWS
    c.setFont("Helvetica", 7.5)
    for i in range(COLS):
        x = FX0 + BAND + i * cw
        if i:
            c.line(x, FY1 - BAND, x, FY1)
        c.drawCentredString(x + cw / 2, FY1 - BAND + 4, str(i + 1))
    for j in range(ROWS):
        y = FY1 - BAND - (j + 1) * rh
        if j < ROWS - 1:
            c.line(FX0, y, FX0 + BAND, y)
        c.drawCentredString(FX0 + BAND / 2, y + rh / 2 - 3, "ABCDEF"[j])
    # title block
    ty0, ty1 = 28, FY0 - 4
    c.rect(FX0, ty0, FX1 - FX0, ty1 - ty0)
    c.line(FX0 + 260, ty0, FX0 + 260, ty1)
    c.line(FX1 - 150, ty0, FX1 - 150, ty1)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(FX0 + 270, ty1 - 17, title)
    c.setFont("Helvetica", 7.5)
    c.setFillColor(GREY)
    c.drawString(FX0 + 270, ty0 + 6, "heidelberg-1p3p · ABL eMH1, Variante B · erzeugt mit scripts/abl_schematic_pdf.py")
    c.drawString(FX0 + 6, ty1 - 11, "Haftungsausschluss: Arbeiten nur durch Elektrofachkräfte.")
    c.drawString(FX0 + 6, ty1 - 21, "Nutzung auf eigene Gefahr, keine Haftung des Autors.")
    c.drawString(FX0 + 6, ty0 + 6, "Vorschlag, noch nicht aufgebaut · Stand 2026-11-23")
    c.drawString(FX1 - 144, ty1 - 11, "Blatt")
    c.setFillColor(BLACK)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(FX1 - 144, ty0 + 7, "%d / %d" % (sheet, sheets))


def ln(c, pts, color=BLACK, w=1.0, dash=None):
    c.setStrokeColor(color)
    c.setLineWidth(w)
    if dash:
        c.setDash(*dash)
    p = c.beginPath()
    p.moveTo(*pts[0])
    for q in pts[1:]:
        p.lineTo(*q)
    c.drawPath(p, stroke=1, fill=0)
    c.setDash()
    c.setStrokeColor(BLACK)
    c.setLineWidth(1.0)


def dot(c, x, y, color=BLACK):
    c.setFillColor(color)
    c.circle(x, y, 1.9, stroke=0, fill=1)
    c.setFillColor(BLACK)


def txt(c, x, y, s, size=7.5, bold=False, color=BLACK, align="l"):
    c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
    c.setFillColor(color)
    {"l": c.drawString, "c": c.drawCentredString, "r": c.drawRightString}[align](x, y, s)
    c.setFillColor(BLACK)


def terminal(c, x, y, num, color=BLACK):
    """Terminal of a terminal strip (Reihenklemme): small square with number."""
    c.setStrokeColor(color)
    c.setFillColor(colors.white)
    c.setLineWidth(0.9)
    c.rect(x - 5, y - 5, 10, 10, fill=1)
    c.setFillColor(color)
    c.setFont("Helvetica", 6)
    c.drawCentredString(x, y - 2.1, str(num))
    c.setFillColor(BLACK)
    c.setStrokeColor(BLACK)


def no_contact(c, x, ytop, ybot, color=BLACK, w=1.0):
    """Normally open contact, vertical, between ytop and ybot (ytop > ybot)."""
    mid = (ytop + ybot) / 2
    ln(c, [(x, ytop), (x, mid + 7)], color, w)
    ln(c, [(x, ybot), (x, mid - 7), (x - 6, mid + 6)], color, w)


def nc_contact(c, x, ytop, ybot, color=BLACK, w=1.0):
    """Normally closed contact."""
    mid = (ytop + ybot) / 2
    ln(c, [(x, ytop), (x, mid + 7), (x + 5, mid + 7)], color, w)
    ln(c, [(x, ybot), (x, mid - 7), (x + 6, mid + 9)], color, w)


def coil(c, x, ytop, ybot, color=BLACK):
    mid = (ytop + ybot) / 2
    ln(c, [(x, ytop), (x, mid + 7)], color)
    ln(c, [(x, ybot), (x, mid - 7)], color)
    c.setStrokeColor(color)
    c.rect(x - 9, mid - 7, 18, 14)
    c.setStrokeColor(BLACK)


# ============================================================ sheet 1
c = canvas.Canvas(OUT, pagesize=(W, H))
c.setTitle("ABL eMH1 Variante B Stromlaufplan")
frame(c, 1, 2, "ABL eMH1 1p3p-Umschaltung, Variante B: Stromlaufplan")

# main conductor columns
X = {"L1": 330, "L2": 360, "L3": 390, "N": 420, "PE": 450}
Y_X1 = 470       # supply terminals
Y_X2 = 118       # outgoing terminals
Y_K1T, Y_K1B = 330, 290   # K1 main contacts

txt(c, X["L1"] - 70, Y_X1 + 18, "von UV: vorhandener LS / FI der Wallbox-Zuleitung", 7, color=GREY)
txt(c, X["L1"] - 70, Y_X1 - 2.5, "-X1", 8.5, True)
txt(c, X["L1"] - 70, Y_X1 - 12, "Zuleitung", 7)
for i, k in enumerate(("L1", "L2", "L3", "N", "PE")):
    txt(c, X[k], Y_X1 + 9, k, 7.5, True, align="c")
txt(c, X["L1"] - 70, Y_X2 - 2.5, "-X2", 8.5, True)
txt(c, X["L1"] - 70, Y_X2 - 12, "Abgang Wallbox", 7)

col = {"L1": BLACK, "L2": BLACK, "L3": BLACK, "N": BLUE, "PE": GREEN}
# straight conductors L1, N, PE
for k in ("L1", "N"):
    ln(c, [(X[k], Y_X1 - 5), (X[k], Y_X2 + 5)], col[k], 1.4)
ln(c, [(X["PE"], Y_X1 - 5), (X["PE"], Y_X2 + 5)], GREEN, 1.4, dash=(5, 3))
# L2, L3 through K1
for k in ("L2", "L3"):
    ln(c, [(X[k], Y_X1 - 5), (X[k], Y_K1T)], BLACK, 1.4)
    no_contact(c, X[k], Y_K1T, Y_K1B, BLACK, 1.4)
    ln(c, [(X[k], Y_K1B), (X[k], Y_X2 + 5)], BLACK, 1.4)
# contact numbers
txt(c, X["L2"] + 3, Y_K1T - 3, "1", 6, color=GREY)
txt(c, X["L2"] + 3, Y_K1B + 1, "2", 6, color=GREY)
txt(c, X["L3"] + 3, Y_K1T - 3, "3", 6, color=GREY)
txt(c, X["L3"] + 3, Y_K1B + 1, "4", 6, color=GREY)
# mechanical link of K1's main contacts
ln(c, [(X["L2"] - 3, (Y_K1T + Y_K1B) / 2), (X["L3"] - 3, (Y_K1T + Y_K1B) / 2)], GREY, 0.7, dash=(2, 2))
txt(c, X["L1"] - 8, (Y_K1T + Y_K1B) / 2 + 2, "-K1", 8.5, True, NEW, align="r")
txt(c, X["L1"] - 8, (Y_K1T + Y_K1B) / 2 - 8, "Hauptkontakte", 6.5, color=GREY, align="r")

for i, k in enumerate(("L1", "L2", "L3", "N", "PE")):
    terminal(c, X[k], Y_X1, i + 1, GREEN if k == "PE" else BLACK)
    terminal(c, X[k], Y_X2, i + 1, GREEN if k == "PE" else BLACK)
    txt(c, X[k], Y_X2 - 15, k, 7.5, True, align="c")
txt(c, (X["L1"] + X["PE"]) / 2, Y_X2 - 27, "W1 → ABL eMH1, Einspeiseklemmen vor dem FI", 7.5, True, align="c")
txt(c, (X["L1"] + X["PE"]) / 2, Y_X2 - 36, "K1 aus: nur L1 = 1-phasig · K1 ein: L1 L2 L3 = 3-phasig", 7, color=GREY, align="c")

# ---- Dingtian -Q2 (pins in the order printed on the board)
DX0, DX1, DY0, DY1 = 150, 300, 185, 270
top_pins = {"NC1": 165, "COM1": 185, "NO1": 205, "NC2": 235, "COM2": 255, "NO2": 275}
bot = {"V-": 160, "V+": 177, "GND": 196, "I2": 214, "I1": 232, "B/L": 252, "A/H": 272}

# ---- control supply: L1 -> F1 B6 straight above Relais 2 COM
Y_TAP = 445
XF = top_pins["COM2"]
dot(c, X["L1"], Y_TAP)
ln(c, [(X["L1"], Y_TAP), (XF, Y_TAP), (XF, 430)], BLACK, 1.0)
no_contact(c, XF, 430, 400)
ln(c, [(XF - 3, 427), (XF + 3, 433)], BLACK); ln(c, [(XF - 3, 433), (XF + 3, 427)], BLACK)
c.rect(XF - 3.5, 389, 7, 9)
ln(c, [(XF, 400), (XF, 398)])
txt(c, XF - 10, 418, "-F1", 8.5, True, align="r")
txt(c, XF - 10, 408, "B6, 1-polig", 7, align="r")
Y_L1C = 372   # control L1 tap to the power supply
Y_NC = 360    # control N rail
ln(c, [(XF, 389), (XF, DY1 + 2.2)], VIOLET, 1.0)
dot(c, XF, Y_L1C, VIOLET)
dot(c, X["N"], Y_NC, BLUE)

# ---- power supply -Q1 (230 V AC -> 12 V DC), left above the board
QX, QY = 105, 322
c.rect(QX - 18, QY - 18, 36, 36)
ln(c, [(QX - 18, QY - 18), (QX + 18, QY + 18)], BLACK, 0.7)
txt(c, QX - 13, QY + 6, "~", 9)
txt(c, QX + 6, QY - 14, "=", 9)
txt(c, QX + 24, QY + 8, "-Q1", 8.5, True)
txt(c, QX + 24, QY - 2, "Netzteil 12 V DC", 7)
txt(c, QX + 24, QY - 11, "z. B. HDR-15-12", 7)
txt(c, QX - 15, QY + 21, "L", 6, color=GREY); txt(c, QX + 12, QY + 21, "N", 6, color=GREY)
txt(c, QX - 16, QY - 26, "+", 7, color=GREY); txt(c, QX + 12, QY - 26, "−", 7, color=GREY)
ln(c, [(XF, Y_L1C), (QX - 10, Y_L1C), (QX - 10, QY + 18)], VIOLET)
ln(c, [(X["N"], Y_NC), (QX + 10, Y_NC), (QX + 10, QY + 18)], BLUE)
# 12 V DC down the left side of the board to V+ / V-
ln(c, [(QX - 10, QY - 18), (QX - 10, 160), (bot["V+"], 160), (bot["V+"], DY0 - 2.2)], DARK)
ln(c, [(QX + 10, QY - 18), (QX + 10, 168), (bot["V-"], 168), (bot["V-"], DY0 - 2.2)], DARK)

# board outline and pins
c.setLineWidth(1.0)
c.rect(DX0, DY0, DX1 - DX0, DY1 - DY0)
txt(c, (DX0 + DX1) / 2, (DY0 + DY1) / 2 + 4, "Dingtian DT-R002", 8.5, True, align="c")
txt(c, (DX0 + DX1) / 2, (DY0 + DY1) / 2 - 7, "ESP32, Firmware heidelberg-1p3p, Modell ABL eMH1", 6, color=GREY, align="c")
txt(c, DX0 - 6, DY1 - 4, "-Q2", 8.5, True, align="r")
for name, x in top_pins.items():
    c.circle(x, DY1, 2.2, fill=0)
    txt(c, x, DY1 - 10, name[:-1], 6, color=GREY if name.endswith("1") else BLACK, align="c")
txt(c, 185, DY1 - 19, "Relais 1 frei", 6.5, color=GREY, align="c")
txt(c, 255, DY1 - 19, "Relais 2", 6.5, align="c")
for name, x in bot.items():
    c.circle(x, DY0, 2.2, fill=0)
    txt(c, x, DY0 + 6, name, 5.8, color=GREY if name == "I1" else BLACK, align="c")
txt(c, (DX0 + DX1) / 2, DY0 + 16, "Klemmen wie auf der Platine bedruckt", 5.8, color=GREY, align="c")

# ---- K1 coil, right of the main conductors
KX = 520
Y_CT, Y_CB = 330, 290
Y_A1 = 395
ln(c, [(top_pins["NO2"], DY1 + 2.2), (top_pins["NO2"], Y_A1), (KX, Y_A1), (KX, Y_CT)], VIOLET)
coil(c, KX, Y_CT, Y_CB, NEW)
txt(c, KX + 3, Y_CT - 4, "A1", 5.5, color=GREY)
txt(c, KX + 3, Y_CB + 1, "A2", 5.5, color=GREY)
txt(c, KX - 13, (Y_CT + Y_CB) / 2 - 2.5, "-K1", 8.5, True, NEW, align="r")
ln(c, [(KX, Y_CB), (KX, 282), (575, 282), (575, Y_NC), (X["N"], Y_NC)], BLUE)
txt(c, KX - 30, 266, "Schütz 2 S, Spule 230 V AC", 6.5, color=GREY)
txt(c, KX - 30, 257, "Hilfskontakt 1 S / 1 Ö", 6.5, color=GREY)
# contact mirror
my = 240
for i, s_ in enumerate(("1–2  L2", "3–4  L3", "21–22  → I2", "13–14  frei")):
    txt(c, KX - 30, my - i * 8, s_, 6, color=GREY)

# ---- K1 auxiliary NC 21/22 -> I2 / GND
AX = 625
Y_I2, Y_GND = 145, 153
nc_contact(c, AX, 330, 290, NEW)
txt(c, AX - 4, 333, "21", 6, color=GREY, align="r")
txt(c, AX - 4, 283, "22", 6, color=GREY, align="r")
txt(c, AX - 12, 312, "-K1", 8.5, True, NEW, align="r")
ln(c, [(AX, 330), (AX, 345), (660, 345), (660, Y_I2), (bot["I2"], Y_I2), (bot["I2"], DY0 - 2.2)], ORANGE)
ln(c, [(AX, 290), (AX, Y_GND), (bot["GND"], Y_GND), (bot["GND"], DY0 - 2.2)], ORANGE)
dot(c, bot["GND"], Y_GND, ORANGE)

# ---- RS485 to -X3 (order as on the board: GND, B, A)
X3 = [("GND", 196), ("B", 218), ("A", 240)]
ln(c, [(bot["GND"], Y_GND), (bot["GND"], Y_X2 + 5)], RS485)
ln(c, [(bot["B/L"], DY0 - 2.2), (bot["B/L"], 140), (218, 140), (218, Y_X2 + 5)], RS485)
ln(c, [(bot["A/H"], DY0 - 2.2), (bot["A/H"], 132), (240, 132), (240, Y_X2 + 5)], RS485)
for i, (name, x) in enumerate(X3):
    terminal(c, x, Y_X2, i + 1)
    txt(c, x, Y_X2 - 15, name, 7, True, align="c")
txt(c, 184, Y_X2 - 2.5, "-X3", 8.5, True, align="r")
txt(c, 184, Y_X2 - 12, "RS485", 7, align="r")
txt(c, 218, Y_X2 - 27, "W2 → ABL-Board RJ45 links", 7.5, True, align="c")
txt(c, 218, Y_X2 - 36, "A = Pin 1, B = Pin 2, GND = Pin 3", 7, color=GREY, align="c")

# notes
nx, ny = 686, 470
for i, s_ in enumerate([
    "Hinweise",
    "• Wallbox bleibt unverändert; die Zuleitung",
    "  wird über -X1 / -X2 durchgeschleift.",
    "• K1 schaltet L2/L3 vor dem FI der Box,",
    "  nur bei offenem ABL-Schütz (E0) und",
    "  ohne Strom: nie unter Last.",
    "• L1/N bleiben an: die Box startet beim",
    "  Umschalten nicht neu.",
    "• Öffner 21/22 an I2/GND: geschlossen =",
    "  K1 aus, offen = K1 ein. Drahtbruch wird",
    "  als Fehler erkannt (0xE204).",
    "• Abzweig zu -F1 kurzschlussfest verlegen.",
    "• W1 (230 V) und W2 (Kleinspannung)",
    "  getrennt verlegen und klemmen.",
    "• Relais 1 und I1 bleiben frei.",
]):
    txt(c, nx, ny - i * 10, s_, 6.9 if i else 8, i == 0)

# legend
lx, ly = 686, 300
txt(c, lx, ly, "Leiterfarben", 8, True)
for i, (colr, s_, dash) in enumerate([
    (BLACK, "L1 / L2 / L3", None), (BLUE, "N", None), (GREEN, "PE", (5, 3)),
    (VIOLET, "230 V Steuerung", None), (ORANGE, "Rückmeldung", None),
    (DARK, "12 V DC", None), (RS485, "RS485", None)]):
    yy = ly - 12 - i * 10
    ln(c, [(lx, yy + 2.5), (lx + 18, yy + 2.5)], colr, 1.3, dash)
    txt(c, lx + 24, yy, s_, 7)
txt(c, lx, ly - 90, "rot: neu einzubauen (K1)", 7, color=NEW)

c.showPage()

# ============================================================ sheet 2
frame(c, 2, 2, "ABL eMH1 Variante B: Klemmenplan, Betriebsmittel")


def table(c, x, y, title, head, rows, widths, size=7.5, lead=12):
    txt(c, x, y, title, 9, True)
    y -= 15
    xx = x
    for h_, w_ in zip(head, widths):
        txt(c, xx, y, h_, size, True, GREY)
        xx += w_
    c.setStrokeColor(GREY); c.setLineWidth(0.5)
    c.line(x, y - 4, x + sum(widths), y - 4)
    for r in rows:
        y -= lead
        xx = x
        for v, w_ in zip(r, widths):
            txt(c, xx, y, v, size)
            xx += w_
        c.setStrokeColor(colors.HexColor("#dddddd"))
        c.line(x, y - 4, x + sum(widths), y - 4)
    c.setStrokeColor(BLACK)
    return y


y = FY1 - BAND - 22
x0 = FX0 + BAND + 12
yA = table(c, x0, y, "-X1 Zuleitung (von der Unterverteilung)", ("Kl.", "Leiter", "innen nach", "Querschnitt"), [
    ("1", "L1", "-X2:1, Abzweig -F1", "wie Zuleitung"),
    ("2", "L2", "-K1:1", "wie Zuleitung"),
    ("3", "L3", "-K1:3", "wie Zuleitung"),
    ("4", "N", "-X2:4, Abzweig -Q1 N, -K1 A2", "wie Zuleitung"),
    ("5", "PE", "-X2:5 (PE-Klemme)", "wie Zuleitung"),
], (24, 34, 150, 70))
yB = table(c, x0, yA - 26, "-X2 Abgang Wallbox (W1)", ("Kl.", "Leiter", "innen von", "außen nach"), [
    ("1", "L1", "-X1:1", "ABL Einspeisung L1"),
    ("2", "L2", "-K1:2", "ABL Einspeisung L2"),
    ("3", "L3", "-K1:4", "ABL Einspeisung L3"),
    ("4", "N", "-X1:4", "ABL Einspeisung N"),
    ("5", "PE", "-X1:5", "ABL PE"),
], (24, 34, 90, 130))
yC = table(c, x0, yB - 26, "-X3 RS485 (W2, Kleinspannung)", ("Kl.", "Signal", "innen von", "außen nach"), [
    ("1", "GND", "-Q2 GND", "ABL RJ45 links, Pin 3 (weiß-grün), opt."),
    ("2", "B", "-Q2 B/L", "ABL RJ45 links, Pin 2 (orange)"),
    ("3", "A", "-Q2 A/H", "ABL RJ45 links, Pin 1 (weiß-orange)"),
], (24, 34, 90, 170))
txt(c, x0, yC - 18, "Alternativ W2 direkt an -Q2 ohne -X3. Abschluss-Jumper am ABL-Board setzen.", 7, color=GREY)
txt(c, x0, yC - 28, "Keine Antwort: A und B tauschen (schadet nicht).", 7, color=GREY)

x1 = 430
yD = table(c, x1, y, "Betriebsmittel", ("BMK", "Funktion", "Beispiel / Daten"), [
    ("-X1", "Reihenklemmen Zuleitung", "5 × Durchgang, PE-Klemme, passend zum Querschnitt"),
    ("-X2", "Reihenklemmen Abgang Wallbox", "5 × Durchgang, PE-Klemme"),
    ("-X3", "Reihenklemmen RS485", "3 × Durchgang klein, getrennt von -X1/-X2"),
    ("-F1", "LS Steuerstromkreis", "B6 1-polig (Netzteil + Spule K1)"),
    ("-K1", "Schütz L2/L3 (neu)", "2 S, Spule 230 V AC, AC-1 ≥ Nennstrom der Box"),
    ("", "", "16 A bei 11 kW, 32 A bei 22 kW, brummfrei empf."),
    ("", "Hilfskontakt", "1 S / 1 Ö seitlich, Ö 21/22 → I2"),
    ("", "", "z. B. ABB ESB-Reihe + EH04-11N"),
    ("-Q1", "Netzteil 12 V DC", "z. B. MeanWell HDR-15-12, 1 TE"),
    ("-Q2", "Steuerung", "Dingtian DT-R002, Firmware heidelberg-1p3p"),
    ("W1", "Leitung zur Wallbox", "wie die Zuleitung, z. B. NYM-J 5 × 2,5/4/6"),
    ("W2", "RS485 zur Wallbox", "Patch-/CAT-Kabel, RJ45-Stecker am ABL-Board"),
], (34, 120, 220))

ny = yD - 30
for i, s in enumerate([
    "Prüfliste vor der ersten Umschaltung",
    "1. K1 aus: Box läuft an L1 (Statusseite A1, kein Fehler), -X2:2/3 spannungsfrei.",
    "2. K1 über die Weboberfläche schalten, ohne Auto: I2 folgt (Statusseite 'feedback'),",
    "    Box bleibt in A1 ohne F-Zustand.",
    "3. K1 mehrmals schalten (ohne Auto): Box startet nicht neu, FI und RDC-MD lösen nicht aus.",
    "4. Erst dann mit Auto: zuerst 1-phasig, dann 3-phasig.",
    "",
    "Grenze: Fällt der ESP32 beim 3p-Laden aus (Absturz, Stromausfall), fällt K1 unter Last ab.",
    "Geplante Neustarts stoppen das Laden vorher; K1 muss den Ladestrom trennen können (AC-1).",
]):
    txt(c, x1, ny - i * 11, s, 7.5 if i else 9, i == 0)

c.showPage()
c.save()
