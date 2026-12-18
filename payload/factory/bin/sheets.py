"""Before/after screenshot sheets for a factory job.

Usage: python sheets.py <source dir> <output dir>

Pairs every <state>-before.png with <state>-after.png in the source folder and
writes sheet-01.png, sheet-02.png, ... (up to PER_SHEET states each, one row per
state: before on the left, after on the right) plus index.json mapping each
sheet to its states. Few large images keep the upload count low.

The job controls both folders, so no link is followed: each folder of both
paths is opened with O_NOFOLLOW (the helper passes real paths, which have no
link in them), a screenshot must be a plain file with one link, and every
output is removed and created anew (O_EXCL).
"""
import io
import json
import os
import stat
import sys

from PIL import Image, ImageDraw, ImageFont

PER_SHEET = 6
PAD, HEAD = 16, 40
BG, FG = (24, 24, 27), (230, 230, 230)
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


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


def open_dir(path, create=False):
    """An fd of the folder `path`, walked from / one folder at a time with
    O_NOFOLLOW: a link anywhere on the way raises OSError, never followed.
    `create` makes the last folder when it is missing."""
    parts = os.path.abspath(path).split("/")[1:]
    fd = os.open("/", DIR_FLAGS)
    try:
        for i, part in enumerate(parts):
            if create and i == len(parts) - 1:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            nfd = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = nfd
    except BaseException:
        os.close(fd)
        raise
    return fd


def load(dfd, name):
    """The image `name` in the folder `dfd`: a plain file with one link,
    opened with O_NOFOLLOW, or OSError."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(f"{name} is not a plain file with one link")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read()
    finally:
        os.close(fd)
    return Image.open(io.BytesIO(data)).convert("RGB")


def write(dfd, name, data):
    """Write `data` to `name` in the folder `dfd`: whatever is there (a link
    too) is removed and the file is created anew, never through a link."""
    try:
        os.unlink(name, dir_fd=dfd)
    except FileNotFoundError:
        pass
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=dfd)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def main():
    try:
        src = open_dir(sys.argv[1])
        out = open_dir(sys.argv[2], create=True)
    except OSError as e:
        sys.exit(f"cannot open the folders without following a link: {e}")
    for old in os.listdir(out):
        if old.startswith("sheet-") and old.endswith(".png"):
            os.unlink(old, dir_fd=out)
    files = set(os.listdir(src))
    names = sorted(n[: -len("-before.png")] for n in files if n.endswith("-before.png")
                   and n[: -len("-before.png")] + "-after.png" in files)
    if not names:
        sys.exit("no complete before/after pairs")
    f = font()
    index = {}
    for k in range(0, len(names), PER_SHEET):
        chunk = names[k:k + PER_SHEET]
        try:
            rows = [row(n, load(src, f"{n}-before.png"), load(src, f"{n}-after.png"), f)
                    for n in chunk]
        except OSError as e:
            sys.exit(f"screenshot refused: {e}")
        sheet = Image.new("RGB", (max(r.width for r in rows),
                                  sum(r.height for r in rows) + PAD), BG)
        y = PAD
        for r in rows:
            sheet.paste(r, (0, y))
            y += r.height
        name = f"sheet-{k // PER_SHEET + 1:02d}.png"
        buf = io.BytesIO()
        sheet.save(buf, format="PNG", optimize=True)
        write(out, name, buf.getvalue())
        index[name] = chunk
    write(out, "index.json", (json.dumps(index, indent=2) + "\n").encode())


if __name__ == "__main__":
    main()
