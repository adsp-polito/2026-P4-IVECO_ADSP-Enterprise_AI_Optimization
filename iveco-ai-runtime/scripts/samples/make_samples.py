"""Sample files of every data type an IVECO knowledge base can hold.

IVECO named PDF, PPT, Excel, tables, images and charts; best practice also covers the other formats
found in company KBs: Word, CSV, e-mail, Markdown/text, JSON exports, the old binary Office formats,
and audio / video (needs ffmpeg + espeak-ng on the machine: sudo apt-get install ffmpeg espeak-ng).

Real IVECO knowledge bases are internal and confidential, so we cannot crawl them. These samples are
built ONLY from public numbers already in our web crawl (iveco.com S-Way / Natural Gas pages, FPT
On-Road brochure), and every file says it is a SAMPLE. They go into the Data Lake exactly like a user
upload: content-addressed blob in data/bronze/uploads/blobs + one line in data/bronze/uploads/catalog.jsonl.

Each file carries the difficulties a real KB file has, so Extraction can be practised on them:
merged header cells, repeated header/footer noise, speaker notes, a native chart, a scanned page.

Run from the repo root: .venv/bin/python scripts/samples/make_samples.py   (idempotent)
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
from pathlib import Path

import pymupdf
from docx import Document
from docx.shared import Pt
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches
from pptx.util import Pt as PPt

UPLOADS = Path("data/bronze/uploads")
NOTE = "SAMPLE - built from public iveco.com / fptindustrial.com data, not an internal IVECO document"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

# public data, copied from our crawl (S-Way Cabinato / S-Way Natural Gas pages, FPT On-Road brochure p.11)
SWAY_DIESEL = [  # engine, litres, turbo, CV, kW, rpm power, Nm, rpm torque
    ("C9", "8,7", "WG", 340, 251, "1.710 - 2.200", 1400, "1.100 - 1.710"),
    ("C9", "8,7", "WG", 360, 265, "1.530 - 2.200", 1650, "1.200 - 1.530"),
    ("C9", "8,7", "eVGT", 400, 294, "1.655 - 2.200", 1700, "1.200 - 1.655"),
    ("XC13", "12,9", "eVGT", 460, 338, "1.600 - 1.650", 2500, "820 - 1.100"),
    ("XC13", "12,9", "eVGT", 500, 368, "1.600 - 1.650", 2600, "843 - 1.100"),
    ("XC13", "12,9", "eVGT", 540, 397, "1.500 - 1.650", 2700, "950 - 1.200"),
    ("XC13", "12,9", "eVGT", 580, 426, "1.450 - 1.850", 2800, "980 - 1.450"),
]
SWAY_NG = [
    ("C9G", "8,7", "WG", 340, 251, "1.600 - 2.000", 1500, "1.100 - 1.600"),
    ("C9G", "8,7", "WG", 400, 294, "1.575 - 2.000", 1700, "1.200 - 1.575"),
    ("XC13", "12,9", "eWG", 500, 368, "1.600 - 1.700", 2200, "1.000 - 1.500"),
]
F1A = [  # kW, hp, rpm, Nm, rpm, emission
    (115, 156, "3,500", 400, "1,600", "Euro 6d final / Euro VI E"),
    (100, 136, "3,500", 370, "1,400", "Euro 6d final / Euro VI E"),
    (85, 116, "3,500", 340, "1,500", "Euro 6d final"),
]


def engine_sheet(ws, title: str, rows) -> None:
    """Two-level header with merged cells (= colspan/rowspan in Excel) and merged engine names."""
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=13)
    ws.merge_cells("A1:H1")
    ws["A2"] = NOTE
    ws["A2"].font = Font(italic=True, size=8)
    ws.merge_cells("A2:H2")
    for col, name in zip("ABC", ("Motore", "Cilindrata (litri)", "Turbo")):
        ws[f"{col}4"] = name
        ws.merge_cells(f"{col}4:{col}5")                      # rowspan 2
    ws["D4"], ws["G4"] = "Potenza", "Coppia"
    ws.merge_cells("D4:F4")                                   # colspan 3
    ws.merge_cells("G4:H4")                                   # colspan 2
    for col, name in zip("DEFGH", ("CV", "kW", "giri/min", "Nm", "giri/min")):
        ws[f"{col}5"] = name
    for r in ws["A4:H5"]:
        for c in r:
            c.font, c.alignment = Font(bold=True), Alignment(horizontal="center", vertical="center")
    start = 6
    for i, row in enumerate(rows):
        for j, v in enumerate(row):
            ws.cell(start + i, j + 1, v)
    i = 0                                                     # merge repeated engine / litres cells
    while i < len(rows):
        k = i
        while k + 1 < len(rows) and rows[k + 1][0] == rows[i][0]:
            k += 1
        if k > i:
            ws.merge_cells(start_row=start + i, start_column=1, end_row=start + k, end_column=1)
            ws.merge_cells(start_row=start + i, start_column=2, end_row=start + k, end_column=2)
        i = k + 1
    for col, w in zip("ABCDEFGH", (10, 18, 8, 8, 8, 16, 8, 16)):
        ws.column_dimensions[col].width = w


def make_xlsx() -> bytes:
    wb = Workbook()
    engine_sheet(wb.active, "IVECO S-Way - Line-up motori Diesel", SWAY_DIESEL)
    wb.active.title = "Diesel"
    engine_sheet(wb.create_sheet("Natural Gas"), "IVECO S-Way Natural Gas - Line-up motori", SWAY_NG)
    ws = wb.create_sheet("Autonomia")
    ws.append(["Alimentazione", "Autonomia"])
    ws.append(["CNG", "Fino a 1.000 km"])
    ws.append(["LNG", "Fino a 1.700 km"])
    ws.append([])
    ws.append([NOTE])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_pptx() -> bytes:
    prs = Presentation()

    def footer(slide):                                        # repeated on every slide = noise
        tb = slide.shapes.add_textbox(Inches(0.3), Inches(7.0), Inches(9), Inches(0.4))
        tb.text_frame.text = "FPT Industrial | " + NOTE
        tb.text_frame.paragraphs[0].runs[0].font.size = PPt(9)

    s = prs.slides.add_slide(prs.slide_layouts[0])
    s.shapes.title.text = "FPT F1A - Motore Diesel 2.3 litri"
    s.placeholders[1].text = "Panoramica per il team commerciale (SAMPLE)"
    footer(s)

    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "F1A in breve"
    body = s.placeholders[1].text_frame
    body.text = "4 cilindri in linea, 2,3 litri"
    for line in ("Turbo eVGT, iniezione Common Rail 2.000 bar",
                 "Peso a secco 202 kg; dimensioni 707 x 662 x 826 mm",
                 "Post-trattamento EGR + DOC + SCRoF + SCR + CUC"):
        body.add_paragraph().text = line
    s.notes_slide.notes_text_frame.text = "Speaker note: ricordare che i dati sono quelli del brochure On-Road."
    footer(s)

    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "F1A - Potenze e coppie"
    tbl = s.shapes.add_table(len(F1A) + 1, 6, Inches(0.4), Inches(1.6), Inches(9.2), Inches(2)).table
    for j, h in enumerate(("kW", "Hp", "rpm", "Nm", "rpm", "Emission standard")):
        tbl.cell(0, j).text = h
    for i, row in enumerate(F1A, 1):
        for j, v in enumerate(row):
            tbl.cell(i, j).text = str(v)
    footer(s)

    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "F1A - Potenza per versione"
    data = CategoryChartData()
    data.categories = [f"{r[1]} Hp" for r in F1A]
    data.add_series("Potenza (kW)", [r[0] for r in F1A])
    data.add_series("Coppia (Nm / 10)", [r[3] / 10 for r in F1A])
    s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.8), Inches(1.6), Inches(8.4), Inches(5),
                       data)                                  # native chart: its numbers live in the file
    s.notes_slide.notes_text_frame.text = "Coppia divisa per 10 per stare nella stessa scala."
    footer(s)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def make_docx() -> bytes:
    d = Document()
    sec = d.sections[0]
    sec.header.paragraphs[0].text = "IVECO - Scheda prodotto | " + NOTE       # noise on every page
    sec.footer.paragraphs[0].text = "Documento di esempio - pagina"
    d.add_heading("IVECO S-Way Natural Gas", 0)
    d.add_heading("1. Panoramica", 1)
    d.add_paragraph("S-Way Natural Gas usa motori a gas naturale (CNG o LNG). "
                    "I dati sotto vengono dalla pagina pubblica iveco.com.")
    d.add_heading("2. Motori", 1)
    t = d.add_table(rows=2 + len(SWAY_NG), cols=6)
    t.style = "Table Grid"
    t.cell(0, 0).merge(t.cell(1, 0)).text = "Motore"                          # rowspan 2
    t.cell(0, 1).merge(t.cell(1, 1)).text = "Turbo"
    t.cell(0, 2).merge(t.cell(0, 3)).text = "Potenza"                         # colspan 2
    t.cell(0, 4).merge(t.cell(0, 5)).text = "Coppia"
    for j, h in zip(range(2, 6), ("CV", "kW", "Nm", "giri/min")):
        t.cell(1, j).text = h
    for i, r in enumerate(SWAY_NG, 2):
        for j, v in enumerate((r[0], r[2], r[3], r[4], r[6], r[7])):
            t.cell(i, j).text = str(v)
    d.add_heading("3. Autonomia", 1)
    for line in ("CNG: fino a 1.000 km", "LNG: fino a 1.700 km"):
        d.add_paragraph(line, style="List Bullet")
    for p in d.paragraphs:
        for run in p.runs:
            run.font.size = run.font.size or Pt(11)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def page_image() -> Image.Image:
    """A datasheet page as a picture: what a scanner produces (no text layer)."""
    img = Image.new("RGB", (1240, 1754), "white")             # A4 at 150 dpi
    dr = ImageDraw.Draw(img)
    f, fb, fs = ImageFont.truetype(FONT, 26), ImageFont.truetype(FONT_B, 40), ImageFont.truetype(FONT, 18)
    dr.text((90, 90), "IVECO S-Way - Scheda motori Diesel", font=fb, fill="black")
    dr.text((90, 150), NOTE, font=fs, fill="gray")
    heads = ("Motore", "Litri", "Turbo", "CV", "kW", "Nm")
    xs = (90, 260, 400, 560, 700, 840, 1000)
    y = 240
    dr.rectangle((xs[0], y, xs[-1], y + 50 * (len(SWAY_DIESEL) + 1)), outline="black", width=2)
    for j, h in enumerate(heads):
        dr.text((xs[j] + 10, y + 10), h, font=ImageFont.truetype(FONT_B, 26), fill="black")
    for i, r in enumerate(SWAY_DIESEL, 1):
        yy = y + 50 * i
        dr.line((xs[0], yy, xs[-1], yy), fill="black", width=1)
        for j, v in enumerate((r[0], r[1], r[2], r[3], r[4], r[6])):
            dr.text((xs[j] + 10, yy + 10), str(v), font=f, fill="black")
    for x in xs[1:-1]:
        dr.line((x, y, x, y + 50 * (len(SWAY_DIESEL) + 1)), fill="black", width=1)
    dr.text((90, 1650), "Pagina 1 di 1", font=fs, fill="gray")
    return img.rotate(0.8, expand=False, fillcolor="white")   # a scan is never perfectly straight


def make_scanned_pdf() -> bytes:
    buf = io.BytesIO()
    page_image().convert("L").save(buf, "JPEG", quality=80)   # scanners save JPEG
    pdf = pymupdf.open()
    page = pdf.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=buf.getvalue())       # image only: get_text() returns nothing
    return pdf.tobytes()


def make_chart_png() -> bytes:
    """Bar chart as a picture: the numbers exist only as pixels."""
    W, H = 1000, 640
    img = Image.new("RGB", (W, H), "white")
    dr = ImageDraw.Draw(img)
    f, fb, fs = ImageFont.truetype(FONT, 20), ImageFont.truetype(FONT_B, 26), ImageFont.truetype(FONT, 14)
    dr.text((60, 25), "FPT F1A 2.3 - Potenza (kW) per versione", font=fb, fill="black")
    x0, y0, y1 = 120, 560, 120
    dr.line((x0, y0, W - 60, y0), fill="black", width=2)
    dr.line((x0, y0, x0, y1), fill="black", width=2)
    vmax = 140
    for v in range(0, vmax + 1, 20):
        y = y0 - (y0 - y1) * v / vmax
        dr.line((x0 - 6, y, x0, y), fill="black")
        dr.text((x0 - 50, y - 10), str(v), font=f, fill="black")
    for i, (kw, hp, *_rest) in enumerate(F1A):
        cx = x0 + 120 + i * 250
        top = y0 - (y0 - y1) * kw / vmax
        dr.rectangle((cx, top, cx + 140, y0), fill=(31, 78, 145))
        dr.text((cx + 45, top - 30), f"{kw} kW", font=f, fill="black")
        dr.text((cx + 35, y0 + 12), f"{hp} Hp", font=f, fill="black")
    dr.text((60, H - 30), NOTE, font=fs, fill="gray")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def make_photo_jpg() -> bytes:
    """A phone photo of a printed table: perspective, uneven light, JPEG noise."""
    img = page_image().crop((60, 60, 1180, 700)).convert("RGB")
    w, h = img.size
    img = img.transform((w, h), Image.Transform.PERSPECTIVE,
                        (1.05, 0.06, -30, 0.02, 1.08, -20, 0.00004, 0.00006), fillcolor=(90, 80, 70))
    shade = Image.linear_gradient("L").resize((w, h)).point(lambda v: 255 - v // 3)
    img = Image.composite(img, Image.new("RGB", (w, h), (40, 40, 40)), shade)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def make_typed_text_png() -> bytes:
    """Screenshot of a typed service note: only prose, no table. Needs OCR."""
    img = Image.new("RGB", (1200, 760), (250, 250, 247))
    dr = ImageDraw.Draw(img)
    fb, f, fs = ImageFont.truetype(FONT_B, 30), ImageFont.truetype(FONT, 24), ImageFont.truetype(FONT, 15)
    dr.text((60, 50), "Nota tecnica - Motore FPT F1A", font=fb, fill="black")
    lines = ["Il motore F1A è un diesel a 4 cilindri in linea da 2,3 litri.",
             "Usa un turbocompressore eVGT e l'iniezione Common Rail a 2.000 bar.",
             "È disponibile in tre versioni di potenza: 85 kW (116 Hp),",
             "100 kW (136 Hp) e 115 kW (156 Hp).",
             "La versione da 115 kW eroga 400 Nm a 1.600 giri/min.",
             "Il peso a secco è di 202 kg; le dimensioni sono 707 x 662 x 826 mm.",
             "Il post-trattamento usa EGR + DOC + SCRoF + SCR + CUC."]
    for i, line in enumerate(lines):
        dr.text((60, 130 + 60 * i), line, font=f, fill=(25, 25, 25))
    dr.text((60, 710), NOTE, font=fs, fill="gray")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def make_handwritten_jpg() -> bytes:
    """Photo of handwritten notes on lined paper (Caveat font, OFL licence): needs Vision / handwriting OCR."""
    import random
    rnd = random.Random(7)
    hand = Path(__file__).with_name("fonts") / "Caveat.ttf"
    W, H = 1400, 1000
    img = Image.new("RGB", (W, H), (247, 244, 232))
    dr = ImageDraw.Draw(img)
    for y in range(140, H, 64):                                # lined paper
        dr.line((0, y, W, y), fill=(170, 190, 220), width=2)
    dr.line((110, 0, 110, H), fill=(220, 140, 140), width=2)
    lines = ["Riunione 4/12 - concessionario Milano",
             "- Daily con F1A: chiede 136 Hp (100 kW)",
             "- coppia 370 Nm a 1.400 giri",
             "- S-Way LNG: autonomia fino a 1.700 km !!",
             "- XC13 da 500 CV -> 2.600 Nm",
             "  da richiamare venerdì",
             "(esempio - dati pubblici)"]
    for i, line in enumerate(lines):
        x, y = 130, 80 + 64 * i
        for ch in line:                                         # every letter a bit different, like a pen
            font = ImageFont.truetype(str(hand), rnd.randint(46, 52))
            dr.text((x, y + rnd.randint(-3, 3)), ch, font=font, fill=(20, 30, 110))
            x += font.getlength(ch) + rnd.uniform(-0.5, 1.5)
    img = img.rotate(-2.5, expand=False, fillcolor=(70, 60, 50))
    shade = Image.linear_gradient("L").rotate(90).resize((W, H)).point(lambda v: 255 - v // 4)
    img = Image.composite(img, Image.new("RGB", (W, H), (30, 30, 30)), shade)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=72)
    return buf.getvalue()


def make_diagram_png() -> bytes:
    """Flow diagram (boxes + arrows): the meaning is in the order and links, not in sentences."""
    W, H = 1500, 440
    img = Image.new("RGB", (W, H), "white")
    dr = ImageDraw.Draw(img)
    fb, f, fs = ImageFont.truetype(FONT_B, 28), ImageFont.truetype(FONT_B, 26), ImageFont.truetype(FONT, 15)
    dr.text((40, 30), "FPT F1A - Sistema di post-trattamento dei gas di scarico", font=fb, fill="black")
    # exhaust line in series; EGR is a loop that sends part of the gas back to the engine intake
    boxes = ["Motore", "DOC", "SCRoF", "SCR", "CUC", "Scarico"]
    x, y, bw, bh, gap = 40, 230, 170, 90, 70
    centers = []
    for i, name in enumerate(boxes):
        fill = (31, 78, 145) if name not in ("Motore", "Scarico") else (120, 120, 120)
        dr.rounded_rectangle((x, y, x + bw, y + bh), 14, fill=fill)
        dr.text((x + (bw - f.getlength(name)) / 2, y + 28), name, font=f, fill="white")
        centers.append(x + bw / 2)
        if i < len(boxes) - 1:
            ax, my = x + bw, y + bh / 2
            dr.line((ax + 4, my, ax + gap - 6, my), fill="black", width=4)
            dr.polygon([(ax + gap - 4, my), (ax + gap - 18, my - 10), (ax + gap - 18, my + 10)], fill="black")
        x += bw + gap
    tap = 40 + bw + gap / 2                                    # EGR tap between engine and DOC
    ex, ey = tap - 85, 95
    dr.rounded_rectangle((ex, ey, ex + 170, ey + 70), 14, fill=(170, 90, 30))
    dr.text((ex + (170 - f.getlength("EGR")) / 2, ey + 20), "EGR", font=f, fill="white")
    dr.line((tap, y + bh / 2, tap, ey + 70), fill=(170, 90, 30), width=4)          # up to EGR
    dr.line((ex, ey + 35, centers[0], ey + 35), fill=(170, 90, 30), width=4)     # back over the engine
    dr.line((centers[0], ey + 35, centers[0], y - 6), fill=(170, 90, 30), width=4)
    dr.polygon([(centers[0], y - 2), (centers[0] - 10, y - 16), (centers[0] + 10, y - 16)], fill=(170, 90, 30))
    dr.text((centers[0] - 10, ey - 30), "ricircolo gas -> aspirazione", font=fs, fill=(170, 90, 30))
    dr.text((40, H - 40), NOTE, font=fs, fill="gray")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def make_csv() -> bytes:
    """Italian Excel export: ';' separator, decimal comma, a title line above the header."""
    lines = ["IVECO S-Way Natural Gas - motori (" + NOTE + ")",
             "Motore;Cilindrata (litri);Turbo;CV;kW;Nm"]
    lines += [f"{r[0]};{r[1]};{r[2]};{r[3]};{r[4]};{r[6]}" for r in SWAY_NG]
    return ("\n".join(lines) + "\n").encode("utf-8-sig")   # BOM, as Excel writes it


def make_eml() -> bytes:
    """Dealer question + answer thread: quoted history, signature and disclaimer are noise."""
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"] = "Supporto Prodotto <support@example.com>"
    m["To"] = "Concessionario <dealer@example.com>"
    m["Subject"] = "RE: Potenza motore F1A per Daily"
    m["Date"] = "Fri, 04 Dec 2026 10:15:00 +0100"
    m.set_content(
        "Buongiorno,\n\n"
        "il motore FPT F1A 2.3 è disponibile in tre versioni: 85 kW (116 Hp), 100 kW (136 Hp) "
        "e 115 kW (156 Hp). La coppia massima della versione 115 kW è 400 Nm a 1.600 giri/min.\n"
        "In allegato la tabella completa.\n\n"
        "Cordiali saluti,\nSupporto Prodotto\nTel. +39 000 000000\n\n"
        "Questo messaggio è un esempio (" + NOTE + ").\n\n"
        "> Il giorno 03/12/2026 Concessionario ha scritto:\n"
        "> Buongiorno, che potenza ha il motore F1A? Grazie\n")
    table = "kW;Hp;Nm\n" + "".join(f"{r[0]};{r[1]};{r[3]}\n" for r in F1A)
    m.add_attachment(table.encode("utf-8"), maintype="text", subtype="csv", filename="F1A_versioni.csv")
    return bytes(m)


def make_md() -> bytes:
    """Internal FAQ note in Markdown: headings and a pipe table."""
    return ("# FAQ interne - S-Way Natural Gas\n\n_" + NOTE + "_\n\n"
            "## Quale autonomia ha la versione LNG?\n\nFino a 1.700 km.\n\n"
            "## Quali motori sono disponibili?\n\n"
            "| Motore | CV | Nm |\n|---|---|---|\n"
            + "".join(f"| {r[0]} | {r[3]} | {r[6]} |\n" for r in SWAY_NG)).encode("utf-8")


def make_json() -> bytes:
    """Structured export from a product system: nested objects, no prose."""
    data = {"_note": NOTE, "model": "IVECO S-Way", "engines": [
        {"engine": r[0], "displacement_l": float(r[1].replace(",", ".")), "turbo": r[2],
         "power": {"hp": r[3], "kw": r[4], "rpm": r[5]}, "torque": {"nm": r[6], "rpm": r[7]}}
        for r in SWAY_DIESEL]}
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def legacy(build, src_ext: str, dst_ext: str):
    """Old binary Office formats (.xls/.doc/.ppt), made by converting with LibreOffice."""
    def make() -> bytes:
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / f"sample.{src_ext}"
            src.write_bytes(build())
            subprocess.run(["soffice", "--headless", "--convert-to", dst_ext, "--outdir", tmp, str(src)],
                           check=True, capture_output=True, timeout=180)
            return (Path(tmp) / f"sample.{dst_ext}").read_bytes()
    return make


def _run(*cmd: str) -> None:
    import subprocess
    subprocess.run(cmd, check=True, capture_output=True, timeout=300)


def _speak(text: str, wav: Path) -> None:
    """Synthetic Italian voice (espeak-ng); real recordings will sound better, the pipeline is the same."""
    _run("espeak-ng", "-v", "it", "-s", "150", "-w", str(wav), text)


def make_mp3() -> bytes:
    """Voice memo after a dealer meeting: spoken facts mixed with filler words (noise)."""
    import tempfile
    text = ("Allora, ehm, appunti della riunione con il concessionario. "
            "Il cliente chiede il Daily con motore F1A. Il motore F1A da due virgola tre litri "
            "ha tre versioni: ottantacinque, cento e centoquindici chilowatt. "
            "La versione da centoquindici chilowatt ha quattrocento newton metro di coppia. "
            "Ehm, poi, per lo S-Way a gas, la versione LNG arriva fino a millesettecento chilometri. "
            "Questo audio è un esempio costruito con dati pubblici.")
    with tempfile.TemporaryDirectory() as tmp:
        wav, mp3 = Path(tmp) / "a.wav", Path(tmp) / "a.mp3"
        _speak(text, wav)
        _run("ffmpeg", "-y", "-i", str(wav), "-ac", "1", "-codec:a", "libmp3lame", "-b:a", "64k", str(mp3))
        return mp3.read_bytes()


def make_mp4() -> bytes:
    """Training video: the F1A slides with a spoken explanation. Facts are in the pixels AND in the audio."""
    import tempfile
    narration = [
        "Presentazione del motore FPT F1A, diesel da due virgola tre litri.",
        "Il motore F1A ha quattro cilindri in linea, turbo eVGT e iniezione common rail a duemila bar. "
        "Il peso a secco è di duecentodue chilogrammi.",
        "Le versioni sono tre: centoquindici chilowatt con quattrocento newton metro, "
        "cento chilowatt con trecentosettanta newton metro, ottantacinque chilowatt con trecentoquaranta newton metro.",
        "Il grafico confronta la potenza delle tre versioni. Questo video è un esempio con dati pubblici.",
    ]
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "s.pptx").write_bytes(make_pptx())
        _run("soffice", "--headless", "--convert-to", "pdf", "--outdir", tmp, str(t / "s.pptx"))
        pdf = pymupdf.open(t / "s.pdf")
        parts = []
        for i, (page, text) in enumerate(zip(pdf, narration)):
            png, wav, seg = t / f"{i}.png", t / f"{i}.wav", t / f"{i}.mp4"
            page.get_pixmap(dpi=96).save(png)
            _speak(text, wav)
            _run("ffmpeg", "-y", "-loop", "1", "-i", str(png), "-i", str(wav), "-vf",
                 "scale=1280:-2,format=yuv420p", "-c:v", "libx264", "-tune", "stillimage", "-r", "5",
                 "-c:a", "aac", "-b:a", "64k", "-shortest", str(seg))
            parts.append(f"file '{seg}'")
        (t / "list.txt").write_text("\n".join(parts))
        _run("ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(t / "list.txt"), "-c", "copy",
             str(t / "out.mp4"))
        return (t / "out.mp4").read_bytes()


# ----------------------------------------------------------------------------- format variants
# The same content in the other formats of each family, to practise the Normalize step
# (every format of a family -> one canonical format) before Extraction.
_CACHE: dict = {}


def once(build):
    """Build a base sample only once, even if several variants convert it."""
    def get() -> bytes:
        if build not in _CACHE:
            _CACHE[build] = build()
        return _CACHE[build]
    return get


def via_ffmpeg(build, src_ext: str, dst_ext: str, *args: str):
    def make() -> bytes:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / f"in.{src_ext}", Path(tmp) / f"out.{dst_ext}"
            src.write_bytes(once(build)())
            _run("ffmpeg", "-y", "-i", str(src), *args, str(dst))
            return dst.read_bytes()
    return make


def via_pillow(fmt: str, *builds):
    """Re-save images with Pillow; several builds -> one multi-page file (TIFF / GIF)."""
    def make() -> bytes:
        imgs = [Image.open(io.BytesIO(once(b)())).convert("RGB") for b in builds]
        buf = io.BytesIO()
        imgs[0].save(buf, fmt, save_all=len(imgs) > 1, append_images=imgs[1:])
        return buf.getvalue()
    return make


def make_tsv() -> bytes:
    return make_csv().decode("utf-8-sig").replace(";", "\t").encode("utf-8")


def make_txt_latin1() -> bytes:
    """Old Windows text file: not UTF-8 (latin-1), CRLF line ends. Must be decoded right or accents break."""
    text = ("Nota: la versione LNG dello S-Way arriva fino a 1.700 km di autonomia.\r\n"
            "Il motore XC13 da 500 CV eroga 2.600 Nm. Disponibilità: venerdì.\r\n" + NOTE + "\r\n")
    return text.encode("latin-1")


def make_xml() -> bytes:
    """Same export as the JSON sample, as XML (attributes + nested elements)."""
    from xml.sax.saxutils import escape
    rows = "".join(
        f'  <engine name="{r[0]}" displacement_l="{r[1].replace(",", ".")}" turbo="{r[2]}">\n'
        f'    <power hp="{r[3]}" kw="{r[4]}" rpm="{r[5]}"/>\n    <torque nm="{r[6]}" rpm="{r[7]}"/>\n'
        f'  </engine>\n' for r in SWAY_DIESEL)
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<!-- {escape(NOTE)} -->\n'
            f'<model name="IVECO S-Way">\n{rows}</model>\n').encode("utf-8")


def make_yaml() -> bytes:
    lines = [f"# {NOTE}", "model: IVECO S-Way", "engines:"]
    for r in SWAY_DIESEL:
        lines += [f"  - engine: {r[0]}", f"    displacement_l: {r[1].replace(',', '.')}", f"    turbo: {r[2]}",
                  f"    power: {{hp: {r[3]}, kw: {r[4]}, rpm: \"{r[5]}\"}}",
                  f"    torque: {{nm: {r[6]}, rpm: \"{r[7]}\"}}"]
    return ("\n".join(lines) + "\n").encode("utf-8")


def make_htm() -> bytes:
    """A saved web page from an intranet: old .htm, windows-1252 charset declared in the page."""
    rows = "".join(f"<tr><td>{r[0]}</td><td>{r[3]}</td><td>{r[6]}</td></tr>" for r in SWAY_NG)
    html = ('<html><head><meta http-equiv="Content-Type" content="text/html; charset=windows-1252">'
            '<title>S-Way Natural Gas</title></head><body><div class="menu">Home | Prodotti | Contatti</div>'
            '<h1>S-Way Natural Gas - motori</h1><table border="1"><tr><th>Motore</th><th>CV</th><th>Nm</th></tr>'
            f'{rows}</table><p>Autonomia LNG: fino a 1.700 km. Disponibilità immediata.</p>'
            f'<div class="footer">&copy; esempio - {NOTE}</div></body></html>')
    return html.encode("cp1252")


def make_zip() -> bytes:
    """An archive with documents inside: each inner file must go through the pipeline on its own."""
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("documenti/S-Way_Natural_Gas_scheda.docx", once(make_docx)())
        z.writestr("documenti/F1A_grafico.png", once(make_chart_png)())
        z.writestr("LEGGIMI.txt", "Pacchetto di esempio. " + NOTE + "\n")
    return buf.getvalue()


# ----------------------------------------------------------------------------- rarer formats
def make_heic() -> bytes:
    """iPhone photo format (HEIF)."""
    import pillow_heif
    pillow_heif.register_heif_opener()
    buf = io.BytesIO()
    Image.open(io.BytesIO(once(make_handwritten_jpg)())).save(buf, "HEIF", quality=70)
    return buf.getvalue()


def macro_enabled(build, kind: str):
    """.xlsm/.docm/.pptm: same zip package, main part declared 'macroEnabled' (no real macro inside)."""
    swap = {"word": ("wordprocessingml.document.main+xml", "ms-word.document.macroEnabled.main+xml"),
            "excel": ("spreadsheetml.sheet.main+xml", "ms-excel.sheet.macroEnabled.main+xml"),
            "ppt": ("presentationml.presentation.main+xml", "ms-powerpoint.presentation.macroEnabled.main+xml")}

    def make() -> bytes:
        import zipfile
        src, out = zipfile.ZipFile(io.BytesIO(once(build)())), io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == "[Content_Types].xml":
                    old, new = swap[kind]
                    data = data.replace(b"vnd.openxmlformats-officedocument." + old.encode(),
                                        b"vnd." + new.encode())
                z.writestr(item, data)
        return out.getvalue()
    return make


def make_dxf() -> bytes:
    """CAD drawing (DXF): engine envelope 707 x 662 mm (public F1A data) with dimensions and labels."""
    import ezdxf
    doc = ezdxf.new("R2010", setup=True)
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (707, 0), (707, 662), (0, 662)], close=True)
    msp.add_text("FPT F1A - ingombro motore (vista dall'alto)", height=20).set_placement((0, 720))
    msp.add_text("Altezza 826 mm - peso a secco 202 kg", height=14).set_placement((0, 690))
    msp.add_text(NOTE, height=8).set_placement((0, -80))
    msp.add_linear_dim(base=(0, -40), p1=(0, 0), p2=(707, 0)).render()
    msp.add_linear_dim(base=(760, 0), p1=(707, 0), p2=(707, 662), angle=90).render()
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def make_svg() -> bytes:
    """Vector drawing: the text is real text inside XML, not pixels."""
    boxes = ["Motore", "DOC", "SCRoF", "SCR", "CUC", "Scarico"]
    parts = [f'<rect x="{20 + i * 150}" y="60" width="120" height="50" rx="8" fill="#1f4e91"/>'
             f'<text x="{80 + i * 150}" y="90" fill="white" text-anchor="middle" font-size="16">{b}</text>'
             for i, b in enumerate(boxes)]
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="920" height="160">'
            '<text x="20" y="35" font-size="20">FPT F1A - post-trattamento</text>' + "".join(parts) +
            f'<text x="20" y="145" font-size="10" fill="gray">{NOTE}</text></svg>').encode("utf-8")


def make_7z() -> bytes:
    import py7zr
    buf = io.BytesIO()
    with py7zr.SevenZipFile(buf, "w") as z:
        z.writestr(once(make_docx)(), "S-Way_Natural_Gas_scheda.docx")
        z.writestr(once(make_csv)(), "S-Way_Natural_Gas_motori.csv")
    return buf.getvalue()


def make_targz() -> bytes:
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in (("export/S-Way_motori.json", once(make_json)()),
                           ("export/FAQ.md", once(make_md)())):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def make_mht() -> bytes:
    """Web page saved by a browser as ONE file (MHTML): the HTML and its picture inside one MIME message."""
    from email.mime.image import MIMEImage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    m = MIMEMultipart("related")
    m["Subject"] = "S-Way Natural Gas - pagina salvata"
    m["Snapshot-Content-Location"] = "https://intranet.example.com/s-way-ng"
    html = once(make_htm)().decode("cp1252").replace(
        "</table>", '</table><img src="https://intranet.example.com/grafico.png">')
    part = MIMEText(html, "html", "utf-8")
    part["Content-Location"] = "https://intranet.example.com/s-way-ng"
    m.attach(part)
    img = MIMEImage(once(make_chart_png)(), "png")
    img["Content-Location"] = "https://intranet.example.com/grafico.png"
    m.attach(img)
    return bytes(m)


def make_encrypted_pdf() -> bytes:
    """Password-protected PDF (password 'iveco'): without the password nothing can be read -> quarantine."""
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((60, 80), "FPT F1A - versioni (riservato)", fontsize=16)
    for i, r in enumerate(F1A):
        page.insert_text((60, 120 + 20 * i), f"{r[0]} kW / {r[1]} Hp - {r[3]} Nm", fontsize=12)
    page.insert_text((60, 800), NOTE, fontsize=7)
    return pdf.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="iveco", owner_pw="iveco-owner")


def make_corrupted_docx() -> bytes:
    """A broken upload: the file was cut in half. The pipeline must log it and go on, not crash."""
    data = once(make_docx)()
    return data[: len(data) // 2]


SAMPLES = [  # file name, mime, kb, language, builder, what it teaches
    ("S-Way_lineup_motori_SAMPLE.xlsx",
     "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "vehicles", "it", make_xlsx),
    ("FPT_F1A_presentazione_SAMPLE.pptx",
     "application/vnd.openxmlformats-officedocument.presentationml.presentation", "engines", "it", make_pptx),
    ("S-Way_Natural_Gas_scheda_SAMPLE.docx",
     "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "vehicles", "it", make_docx),
    ("S-Way_scheda_motori_SCANSIONE_SAMPLE.pdf", "application/pdf", "vehicles", "it", make_scanned_pdf),
    ("FPT_F1A_grafico_potenza_SAMPLE.png", "image/png", "engines", "it", make_chart_png),
    ("S-Way_tabella_motori_FOTO_SAMPLE.jpg", "image/jpeg", "vehicles", "it", make_photo_jpg),
    ("FPT_F1A_nota_tecnica_TESTO_SAMPLE.png", "image/png", "engines", "it", make_typed_text_png),
    ("Appunti_riunione_MANOSCRITTO_SAMPLE.jpg", "image/jpeg", "vehicles", "it", make_handwritten_jpg),
    ("FPT_F1A_schema_scarico_DIAGRAMMA_SAMPLE.png", "image/png", "engines", "it", make_diagram_png),
    ("S-Way_Natural_Gas_motori_SAMPLE.csv", "text/csv", "vehicles", "it", make_csv),
    ("RE_Potenza_motore_F1A_SAMPLE.eml", "message/rfc822", "engines", "it", make_eml),
    ("FAQ_S-Way_Natural_Gas_SAMPLE.md", "text/markdown", "vehicles", "it", make_md),
    ("S-Way_motori_export_SAMPLE.json", "application/json", "vehicles", "it", make_json),
    ("S-Way_lineup_motori_VECCHIO_SAMPLE.xls", "application/vnd.ms-excel", "vehicles", "it",
     legacy(make_xlsx, "xlsx", "xls")),
    ("S-Way_Natural_Gas_scheda_VECCHIO_SAMPLE.doc", "application/msword", "vehicles", "it",
     legacy(make_docx, "docx", "doc")),
    ("FPT_F1A_presentazione_VECCHIO_SAMPLE.ppt", "application/vnd.ms-powerpoint", "engines", "it",
     legacy(make_pptx, "pptx", "ppt")),
    ("Riunione_concessionario_AUDIO_SAMPLE.mp3", "audio/mpeg", "engines", "it", make_mp3),
    ("FPT_F1A_formazione_VIDEO_SAMPLE.mp4", "video/mp4", "engines", "it", make_mp4),
    # --- format variants (same content, other formats of the same family)
    ("S-Way_Natural_Gas_scheda_SAMPLE.odt", "application/vnd.oasis.opendocument.text", "vehicles", "it",
     legacy(make_docx, "docx", "odt")),
    ("S-Way_Natural_Gas_scheda_SAMPLE.rtf", "application/rtf", "vehicles", "it", legacy(make_docx, "docx", "rtf")),
    ("FPT_F1A_presentazione_SAMPLE.odp", "application/vnd.oasis.opendocument.presentation", "engines", "it",
     legacy(make_pptx, "pptx", "odp")),
    ("S-Way_lineup_motori_SAMPLE.ods", "application/vnd.oasis.opendocument.spreadsheet", "vehicles", "it",
     legacy(make_xlsx, "xlsx", "ods")),
    ("S-Way_Natural_Gas_motori_SAMPLE.tsv", "text/tab-separated-values", "vehicles", "it", make_tsv),
    ("Nota_S-Way_LATIN1_SAMPLE.txt", "text/plain", "vehicles", "it", make_txt_latin1),
    ("S-Way_motori_export_SAMPLE.xml", "application/xml", "vehicles", "it", make_xml),
    ("S-Way_motori_export_SAMPLE.yaml", "application/yaml", "vehicles", "it", make_yaml),
    ("S-Way_Natural_Gas_intranet_SAMPLE.htm", "text/html", "vehicles", "it", make_htm),
    ("Pacchetto_documenti_SAMPLE.zip", "application/zip", "vehicles", "it", make_zip),
    ("FPT_F1A_immagini_MULTIPAGINA_SAMPLE.tiff", "image/tiff", "engines", "it",
     via_pillow("TIFF", make_chart_png, make_typed_text_png)),
    ("FPT_F1A_grafico_potenza_SAMPLE.webp", "image/webp", "engines", "it", via_pillow("WEBP", make_chart_png)),
    ("FPT_F1A_schema_scarico_SAMPLE.bmp", "image/bmp", "engines", "it", via_pillow("BMP", make_diagram_png)),
    ("FPT_F1A_schema_scarico_SAMPLE.gif", "image/gif", "engines", "it", via_pillow("GIF", make_diagram_png)),
    ("Riunione_concessionario_AUDIO_SAMPLE.wav", "audio/wav", "engines", "it",
     via_ffmpeg(make_mp3, "mp3", "wav")),
    ("Riunione_concessionario_AUDIO_SAMPLE.m4a", "audio/mp4", "engines", "it",
     via_ffmpeg(make_mp3, "mp3", "m4a", "-c:a", "aac", "-b:a", "64k")),
    ("Riunione_concessionario_AUDIO_SAMPLE.ogg", "audio/ogg", "engines", "it",
     via_ffmpeg(make_mp3, "mp3", "ogg", "-c:a", "libvorbis")),
    ("Riunione_concessionario_AUDIO_SAMPLE.flac", "audio/flac", "engines", "it",
     via_ffmpeg(make_mp3, "mp3", "flac")),
    ("FPT_F1A_formazione_VIDEO_SAMPLE.mov", "video/quicktime", "engines", "it",
     via_ffmpeg(make_mp4, "mp4", "mov", "-c", "copy")),
    ("FPT_F1A_formazione_VIDEO_SAMPLE.mkv", "video/x-matroska", "engines", "it",
     via_ffmpeg(make_mp4, "mp4", "mkv", "-c", "copy")),
    ("FPT_F1A_formazione_VIDEO_SAMPLE.avi", "video/x-msvideo", "engines", "it",
     via_ffmpeg(make_mp4, "mp4", "avi", "-c:v", "mpeg4", "-q:v", "5", "-c:a", "libmp3lame")),
    ("FPT_F1A_formazione_VIDEO_SAMPLE.webm", "video/webm", "engines", "it",
     via_ffmpeg(make_mp4, "mp4", "webm", "-c:v", "libvpx-vp9", "-b:v", "300k", "-c:a", "libopus")),
    # --- rarer formats and broken files
    ("Appunti_riunione_IPHONE_SAMPLE.heic", "image/heic", "vehicles", "it", make_heic),
    ("S-Way_lineup_motori_MACRO_SAMPLE.xlsm", "application/vnd.ms-excel.sheet.macroEnabled.12", "vehicles", "it",
     macro_enabled(make_xlsx, "excel")),
    ("S-Way_Natural_Gas_scheda_MACRO_SAMPLE.docm", "application/vnd.ms-word.document.macroEnabled.12",
     "vehicles", "it", macro_enabled(make_docx, "word")),
    ("FPT_F1A_presentazione_MACRO_SAMPLE.pptm", "application/vnd.ms-powerpoint.presentation.macroEnabled.12",
     "engines", "it", macro_enabled(make_pptx, "ppt")),
    ("FPT_F1A_ingombro_CAD_SAMPLE.dxf", "image/vnd.dxf", "engines", "it", make_dxf),
    ("FPT_F1A_schema_scarico_VETTORIALE_SAMPLE.svg", "image/svg+xml", "engines", "it", make_svg),
    ("Pacchetto_documenti_SAMPLE.7z", "application/x-7z-compressed", "vehicles", "it", make_7z),
    ("Export_dati_SAMPLE.tar.gz", "application/gzip", "vehicles", "it", make_targz),
    ("S-Way_Natural_Gas_pagina_salvata_SAMPLE.mht", "multipart/related", "vehicles", "it", make_mht),
    ("FPT_F1A_riservato_PASSWORD_SAMPLE.pdf", "application/pdf", "engines", "it", make_encrypted_pdf),
    ("S-Way_scheda_ROTTO_SAMPLE.docx",
     "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "vehicles", "it",
     make_corrupted_docx),
]


def main() -> None:
    blobs, catalog = UPLOADS / "blobs", UPLOADS / "catalog.jsonl"
    blobs.mkdir(parents=True, exist_ok=True)
    lines = catalog.read_text(encoding="utf-8").splitlines() if catalog.exists() else []
    # Office files embed a save time, so the bytes change on every run: dedupe by sample title
    known = {d["title"] for d in map(json.loads, filter(str.strip, lines)) if d.get("source") == "sample"}
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    with catalog.open("a", encoding="utf-8") as out:
        for name, mime, kb, lang, build in SAMPLES:
            if name in known:
                print(f"exists   {name}")
                continue
            data = build()
            sha = hashlib.sha256(data).hexdigest()
            rel = f"blobs/{sha[:2]}/{sha}{Path(name).suffix}"
            (UPLOADS / rel).parent.mkdir(parents=True, exist_ok=True)
            (UPLOADS / rel).write_bytes(data)
            out.write(json.dumps({
                "doc_id": f"UP_{sha[:12]}", "url": "", "source": "sample", "kb": kb, "language": lang,
                "content_type": mime, "sha256": sha, "path": rel, "size": len(data), "title": name,
                "uploaded_by": "make_samples", "uploaded_at": now, "assets": []}, ensure_ascii=False) + "\n")
            print(f"added    {name:42} {len(data):8} bytes  {mime}")


if __name__ == "__main__":
    main()
