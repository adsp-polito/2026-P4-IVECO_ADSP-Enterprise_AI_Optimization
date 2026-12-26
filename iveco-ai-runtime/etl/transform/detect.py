"""Step 2: find the real type of a file from its content (magic bytes), not from its name.

The type -> family list is config/file_types.yaml, the same list the platform's security gate uses
(src/ingest/file_types.py): the gate lets in exactly the families the ETL can convert, and a new
format is one line of config.
"""
from pathlib import Path

from src.ingest.file_types import detect_mime, family


def detect(path: Path) -> tuple[str, str]:
    """(mime, family) of one file. family 'unknown' = no converter for it."""
    mime = detect_mime(path)
    return mime, family(mime, path.suffix.lower())


if __name__ == "__main__":                      # test: detect every file of every Bronze source
    from collections import Counter

    from etl import config

    count = Counter()
    for doc in config.bronze_docs():
        mime, family_ = detect(Path(doc["abs_path"]))
        count[family_] += 1
        print(f"{family_:12} {mime:75} {doc['title'][:45]}")
    print("\nfiles per family:", dict(count))
