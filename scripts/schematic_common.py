# Shared drawing helpers for the circuit diagrams (scripts/abl_schematic_pdf.py,
# scripts/bench_wiring_pdf.py): A4 landscape frame with grid and title block,
# conductor colours, contacts, coils and terminals. Needs reportlab.
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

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


def frame(c, sheet, sheets, title, source, status):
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
    c.drawString(FX0 + 270, ty0 + 6, source)
    c.drawString(FX0 + 6, ty1 - 11, "Haftungsausschluss: Arbeiten nur durch Elektrofachkräfte.")
    c.drawString(FX0 + 6, ty1 - 21, "Nutzung auf eigene Gefahr, keine Haftung des Autors.")
    c.drawString(FX0 + 6, ty0 + 6, status)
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
