"""Step 3h: the Dispatcher. One command normalizes the whole Data Lake:
0. the platform's security gate (src/ingest/security.py) for every file, also the files inside a
   container, before any converter touches the bytes; a rejected file goes to quarantine
1. detect the family of every file (config/file_types.yaml, the same list as the gate)
2. send it to the right normalize function (Router)
3. files inside a zip / email attachments: detect + normalize them too (Recursion)
4. broken or locked file -> the quarantine folder with the reason; the run goes on (Fault Tolerance)
5. one line per file in manifest.jsonl: what happened, where the output is, how long it took
6. incremental: a document whose bytes (sha256) and normalize settings did not change since its last
   conversion is not converted again (its earlier rows are kept)
Folders, Bronze sources and limits come from config/etl.yaml (etl/config.py).
Run:  .venv/bin/python -m etl.transform.normalize.dispatch                  # everything -> manifest
Test: .venv/bin/python -m etl.transform.normalize.dispatch --family pdf     # one family; manifest kept
"""
import argparse
import json
import shutil
import time
from pathlib import Path

from etl import config
from etl.transform.detect import detect
from etl.transform.normalize.container import normalize_archive, normalize_email, normalize_webarchive
from etl.transform.normalize.drawing import normalize_drawing
from etl.transform.normalize.image import normalize_image
from etl.transform.normalize.media import normalize_audio, normalize_video
from etl.transform.normalize.office import normalize_office
from etl.transform.normalize.pdf import normalize_pdf
from etl.transform.normalize import web_assets
from etl.transform.normalize.text import normalize_text
from src.ingest.security import check_file

MAX_DEPTH = config.setting("normalize", "max_depth")   # files inside files: stop at this depth

ROUTES = {                      # family -> function(src, mime, family, out_dir)
    "word":        lambda s, m, f, o: normalize_office(s, m, f, o),
    "slides":      lambda s, m, f, o: normalize_office(s, m, f, o),
    "spreadsheet": lambda s, m, f, o: normalize_office(s, m, f, o),
    "pdf":         lambda s, m, f, o: normalize_pdf(s, o),
    "image":       lambda s, m, f, o: normalize_image(s, o),
    "audio":       lambda s, m, f, o: normalize_audio(s, o),
    "video":       lambda s, m, f, o: normalize_video(s, o),
    "html":        lambda s, m, f, o: normalize_text(s, f, o),
    "text":        lambda s, m, f, o: normalize_text(s, f, o),
    "delimited":   lambda s, m, f, o: normalize_text(s, f, o),
    "structured":  lambda s, m, f, o: normalize_text(s, f, o),
    "vector":      lambda s, m, f, o: normalize_drawing(s, f, o),
    "cad":         lambda s, m, f, o: normalize_drawing(s, f, o),
    "webarchive":  lambda s, m, f, o: normalize_webarchive(s, o),
    "email":       lambda s, m, f, o: normalize_email(s, o),
    "archive":     lambda s, m, f, o: normalize_archive(s, o),
}
CHILD_FOLDERS = {"email": "attachments", "archive": "files"}   # real documents inside -> normalize them too


def quarantine(src: Path, doc_id: str, reason: str) -> None:
    folder = config.path("quarantine") / doc_id
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, folder / src.name)
    (folder / "reason.json").write_text(json.dumps({"file": src.name, "reason": reason}, indent=1),
                                        encoding="utf-8")


def normalize_file(src: Path, doc_id: str, title: str, out_dir: Path, depth: int, manifest: list) -> None:
    start = time.time()
    mime, family = detect(src)
    record = {"doc_id": doc_id, "title": title, "family": family, "mime": mime, "out": config.rel(out_dir)}
    try:
        check_file(src)                          # security gate first (RejectedFile -> quarantine)
        if family not in ROUTES:
            raise ValueError(f"no normalizer for family '{family}' ({mime})")
        ROUTES[family](src, mime, family, out_dir)
        record["status"] = "ok"
    except Exception as e:                       # Fault Tolerance: record it, quarantine it, go on
        record["status"] = "FAILED"
        record["error"] = f"{type(e).__name__}: {e}"
        quarantine(src, doc_id, record["error"])
    record["seconds"] = round(time.time() - start, 2)
    manifest.append(record)
    print(f"{'  ' * depth}{record['status']:6} {family:11} {title[:45]}")

    if record["status"] == "ok" and family in CHILD_FOLDERS:          # Recursion
        if depth >= MAX_DEPTH:
            print(f"{'  ' * depth}  (max depth {MAX_DEPTH}: children not opened)")
            return
        children = sorted(p for p in (out_dir / CHILD_FOLDERS[family]).rglob("*") if p.is_file())
        for i, child in enumerate(children):            # body.txt is NOT a child: it is the email itself
            normalize_file(child, f"{doc_id}__{i}", child.name, out_dir / "children" / f"{i}_{child.stem}",
                           depth + 1, manifest)


STAMP = "_normalize.key"           # in the output folder: Bronze sha256 @ normalize settings


def doc_key(doc: dict) -> str:
    pictures = web_assets.key(doc)                   # a web page's pictures; none: the key is as before
    return f"{doc['sha256']}@{config.settings_hash('normalize')}" + (f"+{pictures}" if pictures else "")


def old_manifest() -> dict[str, dict]:
    path = config.path("normalized") / "manifest.jsonl"
    rows = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return {r["doc_id"]: r for r in map(json.loads, rows)}


def normalize_doc(doc: dict, old: dict, force: bool = False) -> tuple[list[dict], bool]:
    """One Bronze document and the files inside it -> manifest rows, and True when nothing changed
    (same bytes, same settings as its last conversion: its earlier rows are kept, nothing is converted)."""
    out_dir = config.path("normalized") / doc["doc_id"]
    mine = [r for k, r in old.items() if k == doc["doc_id"] or k.startswith(doc["doc_id"] + "__")]
    stamp = out_dir / STAMP
    if not force and mine and stamp.exists() and stamp.read_text(encoding="utf-8") == doc_key(doc):
        return mine, True
    rows: list[dict] = []
    normalize_file(Path(doc["abs_path"]), doc["doc_id"], doc["title"], out_dir, 0, rows)
    if rows and rows[0]["status"] == "ok":
        if rows[0]["family"] == "html":              # the page's pictures next to it (security gate first)
            web_assets.copy(doc, out_dir)
        stamp.write_text(doc_key(doc), encoding="utf-8")
    return rows, False


def write_manifest(rows: list[dict]) -> None:
    out = config.path("normalized")
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "manifest.jsonl.tmp"
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    tmp.replace(out / "manifest.jsonl")


def upsert(rows: list[dict], doc_id: str) -> None:
    """Put one document's rows in the manifest (a document normalized alone, e.g. a new upload)."""
    keep = [r for k, r in old_manifest().items() if not (k == doc_id or k.startswith(doc_id + "__"))]
    write_manifest(keep + rows)


def run(families: list[str] | None = None, force: bool = False) -> None:
    """Normalize every Bronze document (incremental). With families: only those (top-level files),
    always converted, a test run that keeps the manifest, so one converter can be checked."""
    old = old_manifest()
    manifest, unchanged = [], 0
    for doc in config.bronze_docs():                    # every source listed in config/etl.yaml
        if families and detect(Path(doc["abs_path"]))[1] not in families:
            continue
        rows, same = normalize_doc(doc, old, force or bool(families))
        manifest += rows
        unchanged += same
    ok = sum(r["status"] == "ok" for r in manifest)
    summary = f"{len(manifest)} files: {ok} ok, {len(manifest) - ok} FAILED (see {config.rel(config.path('quarantine'))}/)"
    if families:
        print(f"\ntest run ({', '.join(families)}): {summary}; manifest not changed")
        return
    write_manifest(manifest)
    print(f"\n{summary} | {unchanged} documents unchanged (not converted again)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Normalize every Bronze document (Task 3.4)")
    ap.add_argument("--family", action="append", help="only this family, e.g. pdf (repeatable); manifest kept")
    ap.add_argument("--force", action="store_true", help="convert every document again")
    a = ap.parse_args()
    run(a.family, a.force)