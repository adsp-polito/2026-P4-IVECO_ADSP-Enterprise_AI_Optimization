"""Grounding checks: is a model's answer backed by its source? (Task 3.9: models decide, rules check.)

A model may restructure or read data, never invent it. These checks compare the answer with the
source text: words and values must be found there, and no number of the source may be lost.
Numbers are read as Italian (1.400 / 10,8) and English (1,400 / 10.8), as the benchmark's matcher
does; this is an own copy on purpose, so the ETL check and the ETL measurement stay independent.
"""
from __future__ import annotations

import re

NUM = re.compile(r"\d[\d.,]*")


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).replace("\xa0", " ")).strip().casefold()


def read_number(token: str) -> set[float]:
    """One number token -> its value(s): '1,800' may be 1800 (English) or 1.8 (Italian)."""
    t, out = token.rstrip(".,"), set()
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


def number_tokens(text: str) -> list[str]:
    return [t.rstrip(".,") for t in NUM.findall(str(text)) if t.rstrip(".,")]


def numbers(text: str) -> set[float]:
    out: set[float] = set()
    for t in number_tokens(text):
        out |= read_number(t)
    return out


def numbers_kept(source: str, answer: str) -> tuple[int, int]:
    """(numbers of the source found in the answer, numbers of the source)."""
    have = numbers(answer)
    tokens = number_tokens(source)
    return sum(bool(read_number(t) & have) for t in tokens), len(tokens)


def found_in(value: str, sources: list[str]) -> bool:
    """A value is grounded when it is written in one of the source texts (spaces and case ignored)."""
    v = norm(value)
    return not v or any(v in norm(s) for s in sources)
