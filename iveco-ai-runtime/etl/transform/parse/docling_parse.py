"""Step 5b (Parse): every normalized file Docling can read -> one DoclingDocument, saved whole.

Docling (free, on our VM) reads PDF, scans and images, HTML, Word, PowerPoint, Excel, CSV, Markdown
and audio. Its AI models label every part of a page:
  layout model (heron)   title, text, list, table, picture, page header / footer, index
  TableFormer            rows, columns, merged cells, header cells
  picture classifier     chart, diagram, drawing, photo, logo ... (step 5c: which ones a vision model reads)
  Tesseract OCR          text in scans and images, Italian + English
  Whisper                speech in audio and video, to text
The full result is saved as JSON (lossless, picture crops included), so Clean, Tables, Pictures and
Silver read it again without running the models again (the 39-page brochure takes ~6 min).
Incremental: a document is parsed again only when its files (sha256), the parse settings or the
Docling version change. Files Docling does not read keep Docling's status: 'skipped' (a format it
does not take: DXF, SVG) or 'failure' (e.g. JSON data): the Silver step takes their data with its
own readers, or their preview image here. An exception while reading = 'error' with the reason:
the run goes on, and Silver reports it (a document with nothing read is an error there).

Input:  data/normalized/<doc_id>/<file>      (normalized/manifest.jsonl, status ok)
Output: data/parse/<doc_id>/<file>.json      one DoclingDocument per file (a video: frames + audio)
        data/parse/<doc_id>/_parse.json      incremental key + per file: status, pages, tables, pictures, seconds
Run:    .venv/bin/python -m etl.transform.parse.docling_parse [--doc ID ...] [--family pdf ...] [--force]
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import time
from functools import lru_cache
from importlib.metadata import version
from io import BytesIO
from pathlib import Path

from etl import config
from etl.transform.parse import page_json

S = config.load()["parse"]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def inputs(folder: Path) -> list[Path]:
    """The files of one normalized document that go to Docling, in config order."""
    files = sorted(p for p in folder.iterdir() if p.is_file())
    picked: list[Path] = []
    for pattern in S["inputs"]:
        picked += [p for p in files if fnmatch.fnmatch(p.name, pattern) and p not in picked]
    return picked


def doc_key(files: list[Path]) -> str:
    """Changes when a file's bytes, the parse settings or the Docling version change."""
    parts = [f"{p.name}:{sha256(p)}" for p in files]
    parts += [json.dumps(S, sort_keys=True), "docling " + version("docling")]
    if any(p.suffix.lower() == ".html" for p in files):     # page JSON rules and the page's pictures
        parts.append(json.dumps(page_json.S, sort_keys=True))
        parts.append(f"web pictures {config.load()['pictures']['web']['parse_side']}")
        listing = files[0].parent / "assets.json"
        if listing.exists():
            parts.append(sha256(listing))
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


@lru_cache(maxsize=1)
def converter():
    """One converter for every format; the AI models load once."""
    from docling.datamodel import asr_model_specs
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.backend_options import HTMLBackendOptions
    from docling.datamodel.pipeline_options import (AsrPipelineOptions, ConvertPipelineOptions, PdfPipelineOptions,
                                                    TableFormerMode, TesseractCliOcrOptions)
    from docling.document_converter import (AudioFormatOption, DocumentConverter, HTMLFormatOption,
                                            ImageFormatOption, PdfFormatOption)

    page = PdfPipelineOptions(                    # PDF pages and images: the same models
        do_ocr=True, ocr_options=TesseractCliOcrOptions(lang=S["ocr_langs"]),
        do_table_structure=True, do_picture_classification=True,
        generate_picture_images=True, images_scale=S["images_scale"])
    page.table_structure_options.mode = TableFormerMode.ACCURATE
    asr = AsrPipelineOptions(asr_options=getattr(asr_model_specs, S["asr_model"]).model_copy(
        update={"speaker_attribution": False}))
    # HTML: pictures only from inline data (page_json.py puts the downloaded ones there), never from a
    # file or the network; the picture classifier labels them (step 5c checks every web picture)
    web = HTMLFormatOption(pipeline_options=ConvertPipelineOptions(do_picture_classification=True),
                           backend_options=HTMLBackendOptions(fetch_images=True, enable_local_fetch=False,
                                                              enable_remote_fetch=False))
    return DocumentConverter(format_options={
        InputFormat.PDF: PdfFormatOption(pipeline_options=page),
        InputFormat.IMAGE: ImageFormatOption(pipeline_options=page),
        InputFormat.AUDIO: AudioFormatOption(pipeline_options=asr),
        InputFormat.HTML: web,
    })


def attach(d, put: list[dict]) -> None:
    """What page_json.py knows about each picture it put in the page (file, tag, place, alt, headings)
    -> the picture's meta (page_json.META), matched in page order: the count and the sizes must agree,
    else nothing is attached (the pictures step then skips them) and it is said. The small copy that
    Docling read is then dropped from the document: the full picture is the page's Normalize file
    (assets/), so the saved document stays small."""
    from docling_core.types.doc.document import PictureMeta
    sizes = [[round(p.image.size.width), round(p.image.size.height)] if p.image else None for p in d.pictures]
    matched = sizes == [p["size"] for p in put]
    if not matched:
        print(f"   page_json: {len(put)} pictures put in the page, {len(d.pictures)} read by Docling: not matched")
    for i, pic in enumerate(d.pictures):
        if matched:
            old = pic.meta.model_dump(exclude_none=True) if pic.meta is not None else {}
            pic.meta = PictureMeta.model_validate({**old, page_json.META: put[i]})
        pic.image = None


def convert(path: Path):
    """One file -> ConversionResult. Plain text (an e-mail body) is read as Markdown; a web page that
    carries its content as JSON is read by its tags (page_json.py), not by its HTML."""
    from docling.datamodel.base_models import DocumentStream
    source = path
    if path.suffix.lower() in S["as_markdown"]:
        source = DocumentStream(name=path.stem + ".md", stream=BytesIO(path.read_bytes()))
    elif path.suffix.lower() == ".html":
        built = page_json.page_html(path.read_text(encoding="utf-8", errors="replace"), path.parent)
        if built:
            page, put = built
            res = converter().convert(DocumentStream(name=page_json.STREAM, stream=BytesIO(page.encode("utf-8"))),
                                      raises_on_error=False)
            if res.status.value in ("success", "partial_success"):
                attach(res.document, put)
            return res
    return converter().convert(source, raises_on_error=False)


def parse(doc: dict, force: bool = False) -> dict:
    """Parse one normalized document; nothing is done when nothing changed since the last run."""
    from docling_core.types.doc import ImageRefMode
    files = inputs(config.ROOT / doc["out"])
    key = doc_key(files)
    dst = config.path("parse") / doc["doc_id"]
    meta_path = dst / "_parse.json"
    if not force and meta_path.exists() and json.loads(meta_path.read_text(encoding="utf-8"))["key"] == key:
        return {"doc_id": doc["doc_id"], "skipped": True}
    dst.mkdir(parents=True, exist_ok=True)
    for old in dst.glob("*.*.json"):                 # outputs of an earlier run (a file may be gone)
        old.unlink()
    rows = []
    for f in files:
        t0 = time.perf_counter()
        row = {"file": f.name}
        try:
            res = convert(f)
            row["status"] = res.status.value
            if res.status.value in ("success", "partial_success"):
                d = res.document
                d.save_as_json(dst / f"{f.name}.json", image_mode=ImageRefMode.EMBEDDED)
                row.update(pages=len(d.pages), texts=len(d.texts), tables=len(d.tables), pictures=len(d.pictures))
            if res.errors:
                row["errors"] = [e.error_message[:200] for e in res.errors[:3]]
        except Exception as e:                       # the reading failed: Silver reports it, the run goes on
            row.update(status="error", error=f"{type(e).__name__}: {e}"[:200])
        row["seconds"] = round(time.perf_counter() - t0, 1)
        rows.append(row)
    meta = {"doc_id": doc["doc_id"], "family": doc["family"], "key": key, "files": rows}
    tmp = meta_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(meta_path)
    return meta


def main() -> None:
    ap = argparse.ArgumentParser(description="Parse normalized documents with Docling (incremental).")
    ap.add_argument("--doc", nargs="*", help="only these doc_ids")
    ap.add_argument("--family", nargs="*", help="only these families (pdf, html, image, audio ...)")
    ap.add_argument("--force", action="store_true", help="parse again even if nothing changed")
    a = ap.parse_args()
    done = skipped = 0
    for doc in config.normalized_docs():
        if (a.doc and doc["doc_id"] not in a.doc) or (a.family and doc["family"] not in a.family):
            continue
        m = parse(doc, a.force)
        if m.get("skipped"):
            skipped += 1
            continue
        done += 1
        for r in m["files"]:
            print(f"{doc['doc_id'][:48]:48} {r['file'][:16]:16} {r['status']:15} {r['seconds']:6.1f}s "
                  f"pages {r.get('pages', '-')} tables {r.get('tables', '-')} pictures {r.get('pictures', '-')}"
                  + (f"  {r.get('error') or r.get('errors')}" if r.get("error") or r.get("errors") else ""),
                  flush=True)
    print(f"parsed {done} documents, {skipped} unchanged (skipped)")


if __name__ == "__main__":
    main()
