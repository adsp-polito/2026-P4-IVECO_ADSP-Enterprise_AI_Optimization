"""Step 3a: Normalize office files. Every Word / slides / spreadsheet format -> .docx / .pptx / .xlsx."""
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from etl.config import setting

CANONICAL = {"word": "docx", "slides": "pptx", "spreadsheet": "xlsx"}
TIMEOUT_S = setting("normalize", "convert_timeout_s")

ALREADY_CANONICAL = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def is_macro_enabled(path: Path) -> bool:
    """.docm/.xlsm/.pptm look like .docx/.xlsx/.pptx to magic; the package says 'macroEnabled'."""
    with zipfile.ZipFile(path) as z:                    # a broken file raises here -> quarantine
        return b"macroEnabled" in z.read("[Content_Types].xml")


def normalize_office(src: Path, mime: str, family: str, out_dir: Path) -> Path:
    """Write the canonical file into out_dir and return its path."""
    ext = CANONICAL[family]
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / f"document.{ext}"
    if mime in ALREADY_CANONICAL and not is_macro_enabled(src):
        shutil.copyfile(src, dst)                       # fast path: nothing to convert
        return dst
    with tempfile.TemporaryDirectory() as tmp:          # slow path: LibreOffice converts it
        subprocess.run(["soffice", "--headless", "--convert-to", ext, "--outdir", tmp, str(src)],
                       check=True, capture_output=True, timeout=TIMEOUT_S)
        result = Path(tmp) / f"{src.stem}.{ext}"
        if not result.exists():
            raise RuntimeError(f"LibreOffice could not convert {src.name}")
        shutil.move(result, dst)
    return dst
