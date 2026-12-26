"""Step 3g: Normalize drawings made of lines, not pixels (SVG vector, DXF CAD).
We keep the original (its texts and numbers are real text inside: the Parse step reads them exactly)
and add preview.png (a picture of the drawing) for a Vision model, because the meaning is also in the shapes.
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

import ezdxf
from ezdxf.addons.drawing import Frontend, RenderContext, config, layout, pymupdf

from etl.config import setting

EXT = {"vector": "svg", "cad": "dxf"}
TIMEOUT_S = setting("normalize", "convert_timeout_s")


def render_dxf(src: Path, png: Path) -> None:
    """CAD: ezdxf reads the drawing, PyMuPDF paints it (LibreOffice mixes up DXF texts)."""
    doc = ezdxf.readfile(src)
    backend = pymupdf.PyMuPdfBackend()
    cfg = config.Configuration(background_policy=config.BackgroundPolicy.WHITE)
    Frontend(RenderContext(doc), backend, cfg).draw_layout(doc.modelspace())
    png.write_bytes(backend.get_pixmap_bytes(layout.Page(0, 0, layout.Units.mm), fmt="png", dpi=150))


def render_svg(src: Path, png: Path) -> None:
    """SVG: LibreOffice Draw renders it."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["soffice", "--headless", "--convert-to", "png", "--outdir", tmp, str(src)],
                       check=True, capture_output=True, timeout=TIMEOUT_S)
        result = Path(tmp) / f"{src.stem}.png"
        if not result.exists():
            raise RuntimeError(f"LibreOffice could not render {src.name}")
        shutil.move(result, png)


def normalize_drawing(src: Path, family: str, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    original = out_dir / f"document.{EXT[family]}"
    shutil.copyfile(src, original)
    preview = out_dir / "preview.png"
    (render_dxf if family == "cad" else render_svg)(original, preview)
    return original, preview
