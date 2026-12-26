"""Step 3d: Normalize text files. Every text-like file -> UTF-8, '\\n' line ends, one canonical format.
html        -> document.html  (UTF-8, and every declared charset says so; every <table> as a regular
               grid, see regular_tables). The same for the page inside a web archive (.mht), html_utf8.
text        -> document.txt / document.md  (UTF-8)
delimited   -> document.csv   (',' separator, UTF-8)
structured  -> document.json  (JSON / XML / YAML all become JSON)
"""
import copy
import csv
import io
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

from etl.config import setting
from etl.transform.clean.chars import deep

# Italian company: old files are mostly Windows Western-European (cp1252), not UTF-8
FALLBACK_ENCODINGS = tuple(setting("normalize", "fallback_encodings"))


def decode(data: bytes) -> str:
    """bytes -> str. Try the declared charset (HTML), then UTF-8, then old Windows encodings."""
    declared = re.search(rb'charset=["\']?([\w-]+)', data[:2000])
    tries = ([declared.group(1).decode()] if declared else []) + ["utf-8-sig", *FALLBACK_ENCODINGS]
    for enc in tries:
        try:
            text = data.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    return text.replace("\r\n", "\n").replace("\r", "\n")      # one kind of line end


def xml_to_dict(el: ET.Element):
    """XML element -> dict: attributes, children (lists when repeated) and text."""
    out = dict(el.attrib)
    for child in el:
        value = xml_to_dict(child)
        if child.tag in out:                                     # repeated tag -> list
            if not isinstance(out[child.tag], list):
                out[child.tag] = [out[child.tag]]
            out[child.tag].append(value)
        else:
            out[child.tag] = value
    text = (el.text or "").strip()
    if text:
        out["#text"] = text
    return out


MAX_COLSPAN = 1000                # HTML standard limits; bigger values are cut
MAX_ROWSPAN = 65534


def span(cell, name: str, limit: int) -> int:
    try:
        return max(0, min(int(str(cell.get(name, "1")).strip() or 1), limit))
    except ValueError:
        return 1


def table_grid(table) -> list[tuple[str, list]]:
    """A <table> -> its grid by the HTML standard's table algorithm: rows by row group (thead,
    tbody, tfoot, or rows straight in the table), every cell in each slot it covers (colspan,
    rowspan; a rowspan stops at the end of its row group; rowspan=0 = to the end), empty <tr>s
    counted. Returns (group, row) pairs; a row is a list of (cell, own) or None (empty slot)."""
    groups, loose = [], []
    for child in table.find_all(["thead", "tbody", "tfoot", "tr"], recursive=False):
        if child.name == "tr":
            loose.append(child)
            continue
        if loose:
            groups.append(("tbody", loose))
            loose = []
        groups.append((child.name, child.find_all("tr", recursive=False)))
    if loose:
        groups.append(("tbody", loose))
    out = []
    for name, rows in groups:
        grid: list[dict[int, tuple]] = [dict() for _ in rows]
        for r, tr in enumerate(rows):
            c = 0
            for cell in tr.find_all(["td", "th"], recursive=False):
                while c in grid[r]:
                    c += 1
                cs = span(cell, "colspan", MAX_COLSPAN) or 1
                rs = span(cell, "rowspan", MAX_ROWSPAN)
                last = len(rows) if rs == 0 else min(r + max(rs, 1), len(rows))
                for rr in range(r, last):
                    for cc in range(c, c + cs):
                        grid[rr].setdefault(cc, (cell, rr == r and cc == c))
                c += cs
        out += [(name, row) for row in grid]
    width = max((max(row) + 1 for _, row in out if row), default=0)
    return [(name, [row.get(c) for c in range(width)]) for name, row in out]


def regular_tables(html: str) -> str:
    """Every <table> -> a regular grid: one explicit cell per slot, no colspan / rowspan.
    Parsers (Docling) then read the table exactly as a browser shows it, even when the markup
    is irregular (empty rows, a rowspan over them, rows of different widths). A merged cell is
    copied into every slot it covers (the same as Docling's grid); rows and columns without any
    cell of their own are dropped; <th> stays <th>, so the header signals are kept."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    changed = False
    for table in reversed(soup.find_all("table")):             # inner tables first
        grid = table_grid(table)
        if not any(cell and (cell[0].get("colspan") or cell[0].get("rowspan"))
                   for _, row in grid for cell in row):
            continue                                           # already regular
        rows = [(g, row) for g, row in grid if any(cell and cell[1] for cell in row)]
        keep = [c for c in range(len(rows[0][1]) if rows else 0)
                if any(row[c] and row[c][1] for _, row in rows)]
        sections = {}
        for group, row in rows:
            tr = soup.new_tag("tr")
            for c in keep:
                cell = row[c]
                new = soup.new_tag(cell[0].name if cell else "td")
                if cell:
                    new.attrs = {k: v for k, v in cell[0].attrs.items() if k not in ("colspan", "rowspan")}
                    for part in cell[0].contents:
                        new.append(copy.copy(part))
                tr.append(new)
            sections.setdefault(group, soup.new_tag(group)).append(tr)
        caption = table.find("caption", recursive=False)
        table.clear()
        if caption is not None:
            table.append(caption)
        for group in ("thead", "tbody", "tfoot"):
            if group in sections:
                table.append(sections[group])
        changed = True
    return str(soup) if changed else html


META_CHARSET = re.compile(r'(<meta\b[^>]*?charset\s*=\s*["\']?)[\w.:-]+', re.I)
XML_ENCODING = re.compile(r'(<\?xml\b[^>]*?encoding\s*=\s*["\'])[\w.:-]+', re.I)


def html_utf8(text: str) -> str:
    """An HTML page as text -> ready to be written as UTF-8: every declared charset (<meta> tags, an
    XML declaration) says utf-8, and irregular <table> markup becomes a regular grid. A reader trusts
    the declared charset: on 24 Dec a web archive's page, written as UTF-8 but still declaring
    windows-1252, was read as 'DisponibilitÃ ' (mojibake)."""
    text = XML_ENCODING.sub(r"\1utf-8", META_CHARSET.sub(r"\1utf-8", text))
    return regular_tables(text)


def normalize_text(src: Path, family: str, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    text = decode(src.read_bytes())

    if family == "html":
        text = html_utf8(text)                       # the file is UTF-8 now; irregular tables -> a regular grid
        dst = out_dir / "document.html"
        dst.write_text(text, encoding="utf-8")

    elif family == "text":
        dst = out_dir / ("document.md" if src.suffix.lower() == ".md" else "document.txt")
        dst.write_text(text, encoding="utf-8")

    elif family == "delimited":
        lines = text.splitlines()
        dialect = csv.Sniffer().sniff("\n".join(lines[1:20]), delimiters=";,\t|")   # skip a title line
        rows = list(csv.reader(io.StringIO(text), dialect))
        dst = out_dir / "document.csv"
        with dst.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)                        # always ',' separator

    elif family == "structured":
        suffix = src.suffix.lower()
        if suffix in (".yaml", ".yml"):
            data = yaml.safe_load(text)                          # safe_load: never runs code from the file
        elif text.lstrip().startswith("<"):
            root = ET.fromstring(text.encode("utf-8"))
            data = {root.tag: xml_to_dict(root)}
        else:
            data = json.loads(text)
        data = deep(data)            # broken, control, invisible characters out ('\ud800' in JSON = half an emoji)
        dst = out_dir / "document.json"
        dst.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    else:
        raise ValueError(f"not a text family: {family}")
    return dst
