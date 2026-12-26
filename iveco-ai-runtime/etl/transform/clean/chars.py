"""Characters no reader may pass on, for every format: they carry no content and break the text or
its storage. One place, used by the page-JSON reader (the page it builds) and by Silver (every
element: text, table, section path, meta).
  lone surrogates     half of an emoji (cut by a CMS, or a JSON escape): not valid Unicode, cannot be
                      written as UTF-8 (on 24 Dec one in a page JSON field stopped the whole page)
  control characters  NUL, ESC ... (not tab, line feed, carriage return): PostgreSQL text refuses NUL,
                      XML parsers stop on them -> a space
  invisible marks     zero-width space, word joiner, byte-order mark, soft hyphen, and the bidi
                      embedding / override / isolate controls: they split words for search and can
                      hide or reverse text shown to a person or a model -> removed
Kept: tab, line feed, the zero-width joiner and non-joiner (Persian, Indic scripts, emoji) and the
left-to-right / right-to-left marks (right-to-left languages).
"""
from __future__ import annotations

import re

_SPACE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_DROP = re.compile("[\ud800-\udfff\u00ad\u200b\u2060\ufeff\u202a-\u202e\u2066-\u2069]")


def visible(s: str) -> str:
    """s without broken, control and invisible characters."""
    return _DROP.sub("", _SPACE.sub(" ", s))


def deep(v):
    """visible() on every string inside v (dicts, lists), keys too; other values as they are."""
    if isinstance(v, str):
        return visible(v)
    if isinstance(v, dict):
        return {deep(k): deep(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return type(v)(deep(x) for x in v)
    return v
