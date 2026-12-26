"""Ground truth for the IVECO technical Q&A benchmark: schema, loading and source checks.

    python -m src.eval.ground_truth                      # validate eval/ground_truth/tech_qa.jsonl
    python -m src.eval.ground_truth --catalog data/bronze/web/catalog.jsonl --gt eval/ground_truth/tech_qa.jsonl

The checks read the Bronze documents directly (visible HTML text, CMS page-state JSON, PDF page
text) and never call the extractors under evaluation, so the reference answers stay independent
of the pipeline they are used to score. For every item:

  schema     required fields, allowed categories / KBs / languages / answer types, unique ids
  coverage   every fact appears in the reference answer (numbers compared as numbers, it/en formats)
  evidence   every cited document exists; every fact 'raw' string and every quote is found in the
             cited document (PDF: on the cited page)
  absence    C10 (unanswerable) patterns match nowhere in the scoped corpus

Visual facts (C4 icons and layout labels, C6 chart bars, drawn table marks) can be checked here
only for presence of their text. Their association was verified on the stored screenshots and
renders (evidence/*.png).
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from src.crawl.bronze import resolve

CATEGORIES = {
    "C1": "fact in running text",
    "C2": "simple table (one header level)",
    "C3": "complex table (multi-level headers, spans, transposed, spreads, legends)",
    "C4": "meaning carried by icons or by layout (labels positioned above column groups)",
    "C5": "CMS spec cards rendered by JavaScript, dual unit systems",
    "C6": "chart (values associated to series only through the layout)",
    "C7": "multi-KB: the answer needs documents from two knowledge bases",
    "C8": "services text",
    "C9": "aggregation / comparison over many rows or documents",
    "C10": "unanswerable from the sources (the system must abstain)",
}
KBS = {"vehicles", "engines", "services"}
LANGS = {"it", "en"}
ANSWER_TYPES = {"numeric", "list", "text", "boolean", "abstain"}
DIFFICULTY = {"easy", "medium", "hard"}
EVIDENCE_KINDS = {"text", "html_table", "div_grid", "cms_state", "pdf_text", "pdf_table", "pdf_chart", "visual"}
REQUIRED = ("id", "category", "kb", "lang", "question", "answer", "facts", "evidence", "answer_type",
            "difficulty", "verified_by", "verified_on")

NUM = re.compile(r"\d[\d.,]*")


# ---------------------------------------------------------------------------- loading
def load(path: str | Path) -> list[dict]:
    items = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ValueError(f"{path}:{n}: invalid JSON ({e})") from e
    return items


# ---------------------------------------------------------------------------- normalisation
def norm(s: str) -> str:
    s = html.unescape(s).replace("\xa0", " ").replace("’", "'").replace("‘", "'")
    return re.sub(r"\s+", " ", s).strip().casefold()


def numbers(text: str) -> set[float]:
    """Every number of a text, read both as Italian (1.400 / 10,8) and English (1,400 / 10.8)."""
    out: set[float] = set()
    for tok in NUM.findall(text):
        t = tok.rstrip(".,")
        for dec, thou in ((",", "."), (".", ",")):
            parts = t.split(dec)
            if len(parts) > 2:
                continue
            whole = parts[0]
            if thou in whole and not re.fullmatch(r"\d{1,3}(\%s\d{3})+" % thou, whole):
                continue
            try:
                out.add(float(whole.replace(thou, "") + ("." + parts[1] if len(parts) == 2 and parts[1] else "")))
            except ValueError:
                pass
    return out


def fact_in_answer(fact: dict, answer: str) -> bool:
    v = fact.get("value")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return any(abs(x - float(v)) < 1e-9 for x in numbers(answer))
    return norm(str(v)) in norm(answer)


# ---------------------------------------------------------------------------- source texts
@dataclass
class Corpus:
    catalog: dict[str, dict]
    base: Path
    cache: dict = field(default_factory=dict)

    @classmethod
    def open(cls, catalog_path: str | Path) -> "Corpus":
        p = Path(catalog_path)
        rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
        return cls({r["doc_id"]: r for r in rows}, p.parent)

    def path(self, doc: dict) -> Path:
        return resolve(self.base, doc)          # same lookup as the pipeline (VM, laptop, Blob copy)

    def text(self, doc_id: str, page: int | None = None) -> str:
        key = (doc_id, page)
        if key not in self.cache:
            doc = self.catalog[doc_id]
            if doc.get("content_type") == "application/pdf":
                self.cache[key] = norm(_pdf_text(self.path(doc), page))
            else:
                self.cache[key] = norm(_html_text(self.path(doc)))
        return self.cache[key]

    def kb_docs(self, scope: str) -> list[str]:
        return [d for d, r in self.catalog.items() if scope == "all" or r.get("kb") == scope]


def _html_text(path: Path) -> str:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="replace"), "lxml")
    state = soup.find("script", id="__JSS_STATE__")
    strings: list[str] = []
    if state and state.string:
        try:
            _strings(json.loads(state.string), strings)
        except json.JSONDecodeError:
            pass
    for t in soup(["script", "style", "noscript", "template", "svg"]):
        t.decompose()
    cms = " | ".join(re.sub(r"<[^>]+>", " ", s) for s in strings)
    return soup.get_text(" ") + "\n" + cms


def _strings(o, out: list[str]) -> None:
    if isinstance(o, str):
        out.append(o)
    elif isinstance(o, dict):
        for v in o.values():
            _strings(v, out)
    elif isinstance(o, list):
        for v in o:
            _strings(v, out)


def _pdf_text(path: Path, page: int | None) -> str:
    import pymupdf
    with pymupdf.open(path) as d:
        pages = [d[page - 1]] if page else list(d)
        return "\n".join(p.get_text("text") for p in pages)


# ---------------------------------------------------------------------------- checks
def check_item(it: dict, corpus: Corpus | None, seen: set[str]) -> list[str]:
    errs: list[str] = []
    for k in REQUIRED:
        if k not in it:
            errs.append(f"missing field '{k}'")
    if errs:
        return errs
    if it["id"] in seen:
        errs.append("duplicate id")
    seen.add(it["id"])
    if it["category"] not in CATEGORIES:
        errs.append(f"unknown category {it['category']}")
    if not it["id"].startswith(it["category"] + "-"):
        errs.append("id does not start with its category")
    if not it["kb"] or not set(it["kb"]) <= KBS:
        errs.append(f"bad kb {it['kb']}")
    if it["category"] == "C7" and len(set(it["kb"])) < 2:
        errs.append("C7 needs two knowledge bases")
    if it["lang"] not in LANGS:
        errs.append(f"bad lang {it['lang']}")
    if it["answer_type"] not in ANSWER_TYPES or it["difficulty"] not in DIFFICULTY:
        errs.append("bad answer_type / difficulty")
    if it["category"] == "C10":
        if it["answer_type"] != "abstain" or it["facts"] or not it.get("absent_patterns"):
            errs.append("C10 items: answer_type 'abstain', no facts, absent_patterns required")
    elif not it["facts"] or not it["evidence"]:
        errs.append("answerable items need facts and evidence")

    for fct in it["facts"]:
        if not fact_in_answer(fct, it["answer"]):
            errs.append(f"fact {fct.get('value')!r} not stated in the reference answer")
    for e in it["evidence"]:
        if e.get("kind") not in EVIDENCE_KINDS:
            errs.append(f"bad evidence kind {e.get('kind')}")
    if corpus is None:
        return errs

    # evidence: raw fact strings and quotes must be found in the cited sources
    cited = [e for e in it["evidence"] if e.get("doc_id")]
    for e in cited:
        if e["doc_id"] not in corpus.catalog:
            errs.append(f"unknown doc {e['doc_id']}")
    cited = [e for e in cited if e["doc_id"] in corpus.catalog]
    texts = [corpus.text(e["doc_id"], e.get("page")) for e in cited]
    for fct in it["facts"]:
        raw = norm(str(fct.get("raw", fct.get("value"))))
        if not any(raw in t for t in texts):
            errs.append(f"raw {fct.get('raw')!r} not found in the cited sources")
    for e, t in zip(cited, texts):
        for q in e.get("quotes", []):
            if norm(q) not in t:
                errs.append(f"quote not found in {e['doc_id']}: {q!r}")
    absent = it.get("absent_patterns")
    if absent:
        for d in corpus.kb_docs(absent.get("scope", "all")):
            t = corpus.text(d)
            for p in absent["patterns"]:
                m = re.search(p, t, re.I | re.S)
                if m:
                    errs.append(f"'unanswerable' but /{p}/ matches in {d}: {t[max(0, m.start() - 40):m.end() + 40]!r}")
    return errs


def validate(items: list[dict], corpus: Corpus | None) -> dict[str, list[str]]:
    seen: set[str] = set()
    return {it.get("id", f"#{k}"): check_item(it, corpus, seen) for k, it in enumerate(items)}


def summary(items: list[dict]) -> str:
    from collections import Counter
    by = Counter(i["category"] for i in items)
    lang = Counter(i["lang"] for i in items)
    kb = Counter(k for i in items for k in i["kb"])
    lines = [f"{len(items)} items | languages {dict(lang)} | KB mentions {dict(kb)}"]
    for c in sorted(CATEGORIES, key=lambda x: int(x[1:])):
        lines.append(f"  {c:4} {by.get(c, 0):3}  {CATEGORIES[c]}")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gt", default="eval/ground_truth/tech_qa.jsonl")
    ap.add_argument("--catalog", default="data/bronze/web/catalog.jsonl",
                    help="Bronze catalog; without it only schema and coverage are checked")
    ap.add_argument("--schema-only", action="store_true")
    args = ap.parse_args()
    items = load(args.gt)
    corpus = None if args.schema_only or not Path(args.catalog).exists() else Corpus.open(args.catalog)
    if corpus is None:
        print("(no Bronze catalog: schema and coverage checks only)")
    res = validate(items, corpus)
    bad = {k: v for k, v in res.items() if v}
    print(summary(items))
    for k, v in bad.items():
        for e in v:
            print(f"  ! {k}: {e}")
    print(f"{len(items) - len(bad)}/{len(items)} items pass")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
