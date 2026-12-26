"""ETL settings from config/etl.yaml (Task 3.9): one place for folders, sources and limits.

Same pattern as the platform (src/platform/config.py): non-secret settings only, folders under
DATA_DIR, and the file can be swapped with ETL_CONFIG. A new Bronze source, folder or limit is a
change in config/etl.yaml, not in the code.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

import yaml

from src.crawl.bronze import load_catalog
from src.platform.config import DATA, ROOT


@lru_cache(maxsize=1)
def load() -> dict:
    path = Path(os.getenv("ETL_CONFIG", str(ROOT / "config" / "etl.yaml")))
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def setting(section: str, key: str):
    """One value, e.g. setting('normalize', 'max_depth')."""
    return load()[section][key]


def path(name: str) -> Path:
    """A stage folder, e.g. path('normalized') -> <DATA_DIR>/normalized."""
    return DATA / load()["paths"][name]


def rel(p: Path) -> str:
    """A path as stored in a manifest: relative to the repo when inside it (portable)."""
    p = Path(p).resolve()
    return p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p)


def bronze_docs():
    """Every Bronze document of every source, with 'abs_path' (the platform's own catalog reader)."""
    for source in load()["bronze_sources"]:
        yield from load_catalog(path("bronze") / source / "catalog.jsonl")


def normalized_docs(family: str | None = None):
    """Every file of the Normalize manifest with status ok, optionally of one family."""
    for line in (path("normalized") / "manifest.jsonl").read_text(encoding="utf-8").splitlines():
        doc = json.loads(line)
        if doc["status"] == "ok" and family in (None, doc["family"]):
            yield doc

def settings_hash(*sections: str) -> str:
    """Short hash of some config sections: part of an incremental key (a changed setting = run again)."""
    import hashlib
    picked = {s: load().get(s) for s in sections}
    return hashlib.sha256(json.dumps(picked, sort_keys=True).encode()).hexdigest()[:10]


@lru_cache(maxsize=1)
def _bronze_index() -> dict:
    return {d["doc_id"]: d for d in bronze_docs()}


def bronze_row(doc_id: str) -> dict:
    """Catalog row of a document; a file taken out of a container ('UP_x__0') gets its container's row."""
    index = _bronze_index()
    return index.get(doc_id) or index.get(doc_id.split("__")[0], {})


def source(doc_id: str) -> dict:
    """ETL settings of the document's Bronze source (config 'sources'), over the defaults."""
    sources = load()["sources"]
    return {**sources["default"], **(sources.get(bronze_row(doc_id).get("source", "")) or {})}


def data_class(doc_id: str) -> str:
    """public | internal | confidential: the catalog row's own class wins over its source's class."""
    return bronze_row(doc_id).get("data_class") or source(doc_id)["data_class"]


def may_use_llm(doc_id: str) -> bool:
    """Security rule: only these data classes may go to the LLM Engine Adapter's models."""
    return data_class(doc_id) in load()["llm"]["data_classes"]


def normalized_rows(doc_id: str) -> list[dict]:
    """The Normalize rows (status ok) of one Bronze document and of the files inside it ('<doc_id>__0' ...)."""
    return [r for r in normalized_docs() if r["doc_id"] == doc_id or r["doc_id"].startswith(doc_id + "__")]
