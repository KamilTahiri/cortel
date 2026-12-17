"""Build the Engram logo assets from the source artwork.

    python scripts/build_logo.py [source-image]

With a source image (PNG/WebP with alpha), it is cleaned into the master
``src/engram/assets/brain-mark.png``: only the pink mark is kept (faint grey noise and
specks are dropped), every pixel gets the mark's single pink so no grey or
white fringe can show on dark backgrounds, and the mark is trimmed and
centred on a transparent square with 7% padding. Without an argument the
existing master is reused.

It then embeds small PNG renditions (header at 1x/2x/3x, favicon) into
``src/engram/ui.html`` between the ``logo:`` markers, so the page stays
one self-contained file, and writes the multi-resolution Windows icon
``src/engram/assets/brain-mark.ico`` (16-256 px) for the desktop app and its shortcuts. Needs Pillow (a dev-time tool; the dashboard itself
does not import it).
"""
from __future__ import annotations

import base64
import io
import re
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
MASTER = ROOT / "src" / "engram" / "assets" / "brain-mark.png"
ICO = ROOT / "src" / "engram" / "assets" / "brain-mark.ico"
PAGE = ROOT / "src" / "engram" / "ui.html"
PINK = (238, 150, 174)  # the artwork's solid colour (#EE96AE), measured from the source
MASTER_SIZE, PADDING = 2048, 0.07
HEADER_PX = 28
# Small renditions thicken the hairline links slightly before downscaling, so they survive at icon sizes
# (an "optical size"); the factor is the MaxFilter width in master pixels per 1 px of output.
SMALL_HINT = 0.45
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def clean(src: Image.Image) -> Image.Image:
    src = src.convert("RGBA")
    r, g, _, a = src.split()
    chroma = ImageChops.subtract(r, g)  # pink has R far above G; the grey/olive noise has R ~ G
    pinkness = chroma.point(lambda v: 0 if v < 15 else 255 if v > 40 else (v - 15) * 255 // 25)
    alpha = ImageChops.multiply(a, pinkness)
    near_mark = alpha.point(lambda v: 255 if v > 128 else 0).filter(ImageFilter.MaxFilter(13))
    alpha = ImageChops.multiply(alpha, near_mark).point(lambda v: 0 if v < 8 else v)  # drop isolated specks
    box = alpha.getbbox()
    if not box:
        raise SystemExit("no pink mark found in the source image")
    alpha = alpha.crop(box)
    side = max(alpha.size)
    canvas = round(side / (1 - 2 * PADDING))
    square = Image.new("L", (canvas, canvas), 0)
    square.paste(alpha, ((canvas - alpha.width) // 2, (canvas - alpha.height) // 2))
    square = square.resize((MASTER_SIZE, MASTER_SIZE), Image.LANCZOS)
    out = Image.new("RGBA", square.size, PINK + (0,))
    out.putalpha(square)
    return out


def rendition_image(master: Image.Image, px: int) -> Image.Image:
    alpha = master.getchannel("A")
    k = int(SMALL_HINT * master.width / px) | 1  # odd filter width
    if px <= 96 and k >= 3:
        alpha = alpha.filter(ImageFilter.MaxFilter(min(k, 31)))
    alpha = alpha.resize((px, px), Image.LANCZOS)
    img = Image.new("RGBA", (px, px), PINK + (0,))
    img.putalpha(alpha)
    return img


def rendition(master: Image.Image, px: int) -> bytes:
    buf = io.BytesIO()
    rendition_image(master, px).save(buf, "PNG", optimize=True)
    return buf.getvalue()


def build_ico(master: Image.Image, path: Path = ICO) -> Path:
    """Write a Windows .ico with one hand-made frame per size, so 16-32 px keep the thickened lines
    (Pillow would otherwise downscale a single image itself, and the hairlines vanish at 16 px)."""
    frames = [rendition_image(master, px) for px in ICO_SIZES]
    largest = frames[-1]
    largest.save(path, "ICO", sizes=[f.size for f in frames], append_images=frames[:-1])
    return path


def data_uri(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def embed(master: Image.Image) -> None:
    page = PAGE.read_text(encoding="utf-8")
    x1, x2, x3 = (data_uri(rendition(master, HEADER_PX * s)) for s in (1, 2, 3))
    # <picture> with resolution queries, not srcset: Chromium treats data: URIs as already cached and then
    # always shows the largest srcset candidate, which looks washed out at 1x.
    header = ('<picture class="markpic">'
              f'<source media="(min-resolution: 2.5dppx)" srcset="{x3}">'
              f'<source media="(min-resolution: 1.2dppx)" srcset="{x2}">'
              f'<img class="mark" id="brandMark" width="{HEADER_PX}" height="{HEADER_PX}" alt="" src="{x1}"></picture>')
    icons = "".join(f'<link rel="icon" type="image/png" sizes="{s}x{s}" href="{data_uri(rendition(master, s))}">'
                    for s in (32, 64))
    for name, html in (("header", header), ("favicon", icons)):
        pattern = re.compile(rf"<!-- logo:{name} -->.*?<!-- /logo:{name} -->", re.S)
        if not pattern.search(page):
            raise SystemExit(f"marker logo:{name} missing in {PAGE}")
        page = pattern.sub(lambda _m: f"<!-- logo:{name} -->{html}<!-- /logo:{name} -->", page)
    PAGE.write_text(page, encoding="utf-8")


def main() -> None:
    if len(sys.argv) > 1:
        master = clean(Image.open(sys.argv[1]))
        master.save(MASTER, "PNG", optimize=True)
        print(f"wrote {MASTER.relative_to(ROOT)} ({MASTER.stat().st_size // 1024} KB)")
    master = Image.open(MASTER).convert("RGBA")
    embed(master)
    build_ico(master)
    print(f"wrote {ICO.relative_to(ROOT)} ({', '.join(map(str, ICO_SIZES))} px)")
    print(f"embedded header {HEADER_PX}px (1x/2x/3x) and favicons 32/64 in {PAGE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
