"""Before/after screenshot sheets for a factory job.

Usage: python sheets.py <source dir> <output dir>

Pairs every <state>-before.png with <state>-after.png in the source folder and
writes sheet-01.png, sheet-02.png, ... (up to PER_SHEET states each, one row per
state: before on the left, after on the right) plus index.json mapping each
sheet to its states. Few large images keep the upload count low.
"""
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PER_SHEET = 6
PAD, HEAD = 16, 40
BG, FG = (24, 24, 27), (230, 230, 230)


def font():
    try:
        return ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 22)
    except OSError:
        return ImageFont.load_default()


def row(name, before, after, f):
    w = before.width + after.width + PAD * 3
    h = max(before.height, after.height) + HEAD + PAD
    img = Image.new("RGB", (w, h), BG)
    d = ImageDraw.Draw(img)
    d.text((PAD, 10), f"{name}: before", fill=FG, font=f)
    d.text((before.width + PAD * 2, 10), "after", fill=FG, font=f)
    img.paste(before, (PAD, HEAD))
    img.paste(after, (before.width + PAD * 2, HEAD))
    return img


def main():
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    names = sorted(p.name[: -len("-before.png")] for p in src.glob("*-before.png")
                   if (src / (p.name[: -len("-before.png")] + "-after.png")).exists())
    if not names:
        sys.exit("no complete before/after pairs")
    f = font()
    index = {}
    for k in range(0, len(names), PER_SHEET):
        chunk = names[k:k + PER_SHEET]
        rows = [row(n, Image.open(src / f"{n}-before.png").convert("RGB"),
                    Image.open(src / f"{n}-after.png").convert("RGB"), f) for n in chunk]
        sheet = Image.new("RGB", (max(r.width for r in rows),
                                  sum(r.height for r in rows) + PAD), BG)
        y = PAD
        for r in rows:
            sheet.paste(r, (0, y))
            y += r.height
        name = f"sheet-{k // PER_SHEET + 1:02d}.png"
        sheet.save(out / name, optimize=True)
        index[name] = chunk
    (out / "index.json").write_text(json.dumps(index, indent=2) + "\n")


if __name__ == "__main__":
    main()
