"""Draw the README figures (SVG) from step4/results/results.json. Standard library only.

    python docs/readme/make_figures.py
"""
import json
import random
import statistics as st
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
D = json.loads((HERE.parents[1] / "step4/results/results.json").read_text(encoding="utf-8"))
R = {(r["chunking"], r["retriever"]): r for r in D["results"]}
PQ = D["per_question"]
INK, MUTED, TEAL, GREY, GRID, DARK = "#1F2933", "#5C6B73", "#0F9D9A", "#9AA8AE", "#E1E8E9", "#1F2933"
BASE, BEST = ("raw+fixed", "bm25"), ("silver+small2big", "hybrid+rerank")


def text(x, y, s, size=14, fill=INK, anchor="start", weight=400, extra=""):
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" font-weight="{weight}" {extra}>{escape(str(s))}</text>'


def save(name, w, h, body, title, bg="#FFFFFF"):
    (HERE / name).write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
        f'font-family="Segoe UI, Helvetica, Arial, sans-serif"><title>{escape(title)}</title>'
        f'<rect width="{w}" height="{h}" rx="14" fill="{bg}"/>' + "".join(body) + "</svg>", encoding="utf-8")


def pct(v):
    return f"{v * 100:.0f}%"


def hero():
    w, h = 1200, 400
    b = []
    rnd = random.Random(7)
    pts = [(rnd.randint(900, 1190), rnd.randint(10, 390)) for _ in range(30)]
    for i, (x, y) in enumerate(pts):
        for X, Y in pts[i + 1:]:
            if (x - X) ** 2 + (y - Y) ** 2 < 95 ** 2:
                b.append(f'<line x1="{x}" y1="{y}" x2="{X}" y2="{Y}" stroke="{TEAL}" stroke-opacity=".22"/>')
        b.append(f'<circle cx="{x}" cy="{y}" r="{rnd.choice([2, 3, 4])}" fill="#35C4BF" fill-opacity=".5"/>')
    b += [text(60, 75, "POLITECNICO DI TORINO  ·  IVECO  ·  TEAM T7", 15, "#35C4BF", weight=700, extra='letter-spacing="2"'),
          text(58, 135, "Enterprise AI Runtime Optimization", 48, "#FFFFFF", weight=700),
          text(60, 175, "Measured choices for extraction, indexing, models and latency", 21, "#C8D5D8")]
    cards = [("16", "containers in the platform mock-up"), ("98", "benchmark questions, 248 facts"),
             ("5,615", "structured elements from 118 docs"),
             (f"{pct(R[BASE]['fact'])} → {pct(R[BEST]['fact'])}", "facts found in the top 5 chunks")]
    for i, (n, l) in enumerate(cards):
        x = 60 + i * 274
        b += [f'<rect x="{x}" y="235" width="258" height="115" rx="12" fill="#2A3742" stroke="#3D4D59"/>',
              text(x + 129, 288, n, 36, "#35C4BF", "middle", 700), text(x + 129, 322, l, 14, "#DCE6E8", "middle")]
    save("hero.svg", w, h, b, "Enterprise AI Runtime Optimization: 16 containers, 98 questions, 5,615 elements, facts found 58% to 84%", DARK)


def results():
    rows = [("Raw text, keyword search (baseline)", BASE), ("Raw text, hybrid + reranker", ("raw+fixed", "hybrid+rerank")),
            ("Structured rows, hybrid", ("silver+rows", "hybrid")), ("Small-to-big, hybrid", ("silver+small2big", "hybrid")),
            ("Small-to-big, hybrid + reranker", BEST)]
    w, h, x0, sc = 1000, 370, 330, 6.2
    b = [text(40, 45, "Facts found in the top 5 chunks", 22, weight=700),
         text(40, 70, "90 answerable questions, same for every setup", 14, MUTED)]
    for i, (lab, k) in enumerate(rows):
        y, v = 100 + i * 47, R[k]["fact"] * 100
        L, c = v * sc, GREY if k[0].startswith("raw") else TEAL
        b += [text(x0 - 14, y + 19, lab, 15, anchor="end"),
              f'<path d="M{x0} {y}h{L - 4:.1f}a4 4 0 0 1 4 4v20a4 4 0 0 1 -4 4H{x0}z" fill="{c}"/>',
              text(x0 + L + 10, y + 20, f"{v:.0f}%", 16, weight=700)]
    b += [f'<line x1="{x0}" y1="94" x2="{x0}" y2="324" stroke="{GREY}"/>',
          f'<rect x="{x0}" y="338" width="12" height="12" rx="3" fill="{GREY}"/>', text(x0 + 18, 349, "raw page text", 13, MUTED),
          f'<rect x="{x0 + 130}" y="338" width="12" height="12" rx="3" fill="{TEAL}"/>', text(x0 + 148, 349, "our structured extraction", 13, MUTED)]
    save("results.svg", w, h, b, "Facts found in the top 5 chunks: 58, 66, 72, 78 and 84 percent")


def heatmap():
    ch = [("raw+fixed", "Raw text, fixed size"), ("silver+fixed", "Structured, fixed size"), ("silver+section", "Structured, by heading"),
          ("silver+rows", "Structured, one per row"), ("silver+small2big", "Small-to-big")]
    re_ = [("bm25", "BM25"), ("dense-light", "MiniLM"), ("dense-e5", "e5-large"), ("hybrid", "Hybrid"), ("hybrid+rerank", "Hybrid + rerank")]
    vals = [R[(c, r)]["fact"] for c, _ in ch for r, _ in re_]
    lo, hi = min(vals), max(vals)
    A, B = (0xE3, 0xF3, 0xF2), (0x0A, 0x6B, 0x69)
    w, h, x0, y0, cw, rh = 1000, 420, 250, 120, 140, 54
    b = [text(40, 45, "All 25 combinations", 22, weight=700), text(40, 70, "Facts found in the top 5 chunks: darker is better", 14, MUTED)]
    for j, (_, l) in enumerate(re_):
        b.append(text(x0 + j * cw + cw / 2, y0 - 14, l, 14, MUTED, "middle", 600))
    for i, (c, l) in enumerate(ch):
        b.append(text(x0 - 14, y0 + i * rh + 32, l, 15, anchor="end"))
        for j, (r, _) in enumerate(re_):
            v = R[(c, r)]["fact"]
            t = (v - lo) / (hi - lo)
            col = "#%02X%02X%02X" % tuple(round(p + (q - p) * t) for p, q in zip(A, B))
            b += [f'<rect x="{x0 + j * cw + 1}" y="{y0 + i * rh + 1}" width="{cw - 2}" height="{rh - 2}" rx="5" fill="{col}"/>',
                  text(x0 + j * cw + cw / 2, y0 + i * rh + 33, pct(v), 17, "#FFFFFF" if t > .7 else INK, "middle", 700)]
    save("heatmap.svg", w, h, b, "Facts found for 5 chunking and 5 search methods")


def categories():
    names = {"C1": "Plain text", "C2": "Simple tables", "C3": "Complex tables", "C4": "Icons and layout *", "C5": "Hidden spec cards",
             "C6": "Charts", "C7": "Two knowledge bases", "C8": "Services", "C9": "Aggregation"}
    val = lambda k, c: st.mean(x["fact"] for x in PQ["|".join(k)] if x["cat"] == c) * 100
    w, h, x0, sc = 1000, 500, 240, 6.8
    b = [text(40, 45, "Where the gain comes from", 22, weight=700), text(40, 70, "Facts found per question type, baseline and best setup", 14, MUTED),
         f'<circle cx="{x0 + 440}" cy="64" r="7" fill="{GREY}"/>', text(x0 + 454, 69, "baseline", 14, MUTED),
         f'<circle cx="{x0 + 550}" cy="64" r="7" fill="{TEAL}"/>', text(x0 + 564, 69, "best setup", 14, MUTED)]
    for g in range(0, 101, 25):
        b += [f'<line x1="{x0 + g * sc}" y1="95" x2="{x0 + g * sc}" y2="440" stroke="{GRID}"/>', text(x0 + g * sc, 460, f"{g}%", 12, MUTED, "middle")]
    for i, (c, n) in enumerate(names.items()):
        y, p, q = 115 + i * 38, val(BASE, c), val(BEST, c)
        P, Q = x0 + p * sc, x0 + q * sc
        b += [text(x0 - 16, y + 5, n, 15, anchor="end"), f'<line x1="{P:.1f}" y1="{y}" x2="{Q:.1f}" y2="{y}" stroke="{GRID}" stroke-width="6"/>',
              f'<circle cx="{P:.1f}" cy="{y}" r="7" fill="{GREY}" stroke="#FFF" stroke-width="2"/>',
              f'<circle cx="{Q:.1f}" cy="{y}" r="7" fill="{TEAL}" stroke="#FFF" stroke-width="2"/>',
              text(min(P, Q) - 13, y + 5, f"{min(p, q):.0f}", 13, MUTED, "end"), text(max(P, Q) + 13, y + 5, f"{max(p, q):.0f}", 13, INK, weight=700)]
    b.append(text(40, 485, "* C4 counts a value as found even when the meaning of an icon cell is lost. 6 to 14 questions per type: indicative only.", 12, MUTED))
    save("categories.svg", w, h, b, "Facts found per question type, baseline against best setup")


def roadmap():
    S = [("Platform", 2), ("Benchmark", 2), ("Extraction", 2), ("Indexing", 1), ("RAG", 0), ("Model choice", 3), ("Agents, skills", 3), ("Latency", 3), ("Migration", 0), ("Evaluation", 0)]
    sty = {2: (DARK, "#FFFFFF", "done"), 1: ("#0B7F7C", "#FFFFFF", "in progress"), 3: ("#CFE7E6", INK, "started"), 0: ("#F3F6F6", INK, "next")}
    b = []
    for i, (n, s) in enumerate(S):
        x, (f, t, l) = 20 + i * 116.4, sty[s]
        b += [f'<rect x="{x:.1f}" y="20" width="108" height="110" rx="10" fill="{f}" stroke="#D5DFE0"/>', text(x + 54, 58, i + 1, 24, t, "middle", 700),
              text(x + 54, 84, n, 13.5, t, "middle", 600), text(x + 54, 110, l, 12, t, "middle")]
    save("roadmap.svg", 1200, 150, b, "Roadmap: steps 1 to 3 done, 4 in progress, 6 to 8 started, 5, 9 and 10 next")


def bootstrap():
    """Paired bootstrap of the gain over the baseline (printed, quoted in the README)."""
    base = [x["fact"] for x in PQ["|".join(BASE)]]
    for k in [("raw+fixed", "hybrid+rerank"), ("silver+rows", "hybrid"), ("silver+small2big", "hybrid"), BEST]:
        d = [x["fact"] - y for x, y in zip(PQ["|".join(k)], base)]
        rnd = random.Random(0)
        m = sorted(st.mean(rnd.choices(d, k=len(d))) for _ in range(10000))
        print(k, f"gain {st.mean(d) * 100:+.1f}, 95% CI [{m[250] * 100:.1f}, {m[9750] * 100:.1f}]")


if __name__ == "__main__":
    for f in (hero, results, heatmap, categories, roadmap, bootstrap):
        f()
