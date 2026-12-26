"""Step 3b: Normalize images. Every image format -> one PNG per page (page_1.png, page_2.png, ...)."""
from pathlib import Path

import pillow_heif
from PIL import Image, ImageOps, ImageSequence

from etl.config import setting

pillow_heif.register_heif_opener()      # teaches Pillow to open iPhone .heic photos

MAX_SIDE = setting("normalize", "image_max_side")     # bigger images only cost time


def normalize_image(src: Path, out_dir: Path) -> list[Path]:
    """Write page_N.png files into out_dir and return their paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pages = []
    with Image.open(src) as img:
        for n, frame in enumerate(ImageSequence.Iterator(img), 1):   # TIFF / GIF can have many pages
            page = ImageOps.exif_transpose(frame)                    # phone photos: turn them upright
            page = page.convert("RGB")                               # one colour mode for all
            page.thumbnail((MAX_SIDE, MAX_SIDE))                     # shrink only if too big
            dst = out_dir / f"page_{n}.png"
            page.save(dst, "PNG")
            pages.append(dst)
    return pages
