"""Step 3e: Normalize containers: files that hold other files.
email       -> body.txt + attachments/...
webarchive  -> document.html + assets/...   (a .mht page is a MIME message, like an e-mail; the page
               is made ready like any HTML file: UTF-8 with the charset it declares, regular tables)
archive     -> files/...                    (zip, 7z, tar.gz)
Every file taken out goes through the pipeline again (detect -> normalize -> ...).
"""
import email
import tarfile
import tempfile
import zipfile
from email import policy
from pathlib import Path, PurePosixPath

import py7zr

from etl.config import setting
from etl.transform.normalize.text import html_utf8

# protection against "zip bombs": a tiny archive that unpacks to millions of files or many GB
MAX_FILES = setting("normalize", "container_max_files")
MAX_TOTAL = setting("normalize", "container_max_mb") * 1024 * 1024


def safe_name(name: str) -> Path:
    """Never let a name like '../../etc/passwd' write outside our folder ('zip slip' attack)."""
    parts = [p for p in PurePosixPath(name.replace("\\", "/")).parts if p not in ("..", "/", "")]
    if not parts:
        raise ValueError(f"bad file name in container: {name!r}")
    return Path(*parts)


def write_children(items, out_dir: Path) -> list[Path]:
    """items = (name, bytes) pairs. Writes them with the safety limits, returns the paths."""
    written, total = [], 0
    for name, data in items:
        total += len(data)
        if len(written) >= MAX_FILES or total > MAX_TOTAL:
            raise ValueError("container too big: possible zip bomb")
        dst = out_dir / safe_name(name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        written.append(dst)
    return written


def mime_parts(src: Path):
    """Parse an e-mail / MHT file into a MIME message (the same format for both)."""
    return email.message_from_bytes(src.read_bytes(), policy=policy.default)


def normalize_email(src: Path, out_dir: Path) -> list[Path]:
    msg = mime_parts(src)
    out_dir.mkdir(parents=True, exist_ok=True)
    body = msg.get_body(preferencelist=("plain", "html"))
    header = f"From: {msg['From']}\nTo: {msg['To']}\nDate: {msg['Date']}\nSubject: {msg['Subject']}\n\n"
    (out_dir / "body.txt").write_text(header + (body.get_content() if body else ""), encoding="utf-8")
    attachments = [(f"attachments/{p.get_filename() or 'file'}", p.get_payload(decode=True))
                   for p in msg.iter_attachments()]
    return [out_dir / "body.txt", *write_children(attachments, out_dir)]


def normalize_webarchive(src: Path, out_dir: Path) -> list[Path]:
    msg = mime_parts(src)
    out_dir.mkdir(parents=True, exist_ok=True)
    html, assets = None, []
    for i, part in enumerate(msg.walk()):
        if part.is_multipart():
            continue
        if part.get_content_type() == "text/html" and html is None:
            html = part.get_content()
        else:
            name = PurePosixPath(part.get("Content-Location", f"asset_{i}")).name or f"asset_{i}"
            assets.append((f"assets/{name}", part.get_payload(decode=True)))
    if html is None:
        raise ValueError("no HTML page inside the web archive")
    (out_dir / "document.html").write_text(html_utf8(html), encoding="utf-8")   # decoded by its MIME charset
    return [out_dir / "document.html", *write_children(assets, out_dir)]


def check_declared(sizes: list[int]) -> None:
    """Zip-bomb guard BEFORE unpacking: the file sizes the archive declares in its own headers.
    (write_children checks the real bytes again while writing.)"""
    if len(sizes) > MAX_FILES or sum(sizes) > MAX_TOTAL:
        raise ValueError(f"container too big: {len(sizes)} files, {sum(sizes) / 1e6:.0f} MB unpacked "
                         "(possible zip bomb)")


def normalize_archive(src: Path, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as z:
            files = [i for i in z.infolist() if not i.is_dir()]
            check_declared([i.file_size for i in files])   # zipfile never reads past a declared size
            items = [(i.filename, z.read(i)) for i in files]
    elif py7zr.is_7zfile(src):
        with tempfile.TemporaryDirectory() as tmp, py7zr.SevenZipFile(src) as z:
            check_declared([f.uncompressed for f in z.list() if not f.is_directory])
            z.extractall(tmp)                            # py7zr refuses '../' names itself
            items = [(str(f.relative_to(tmp)), f.read_bytes()) for f in Path(tmp).rglob("*") if f.is_file()]
    elif tarfile.is_tarfile(src):
        with tarfile.open(src) as t:
            members = [m for m in t.getmembers() if m.isfile()]
            check_declared([m.size for m in members])
            items = [(m.name, t.extractfile(m).read()) for m in members]
    else:
        raise ValueError("unknown archive format")
    return write_children([(f"files/{n}", d) for n, d in items], out_dir)
