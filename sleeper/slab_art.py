"""A graded card drawn as its slab: the official art in a clear case, under a label with the grade.

The label says only what the app knows. It has no barcode or certificate number: those belong to
the seller's own slab, and the seller's photo is still what a click or the deal's page opens."""

import io
import textwrap
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

# The words PSA prints beside each grade.
WORDS = {
    "10": "GEM MT",
    "9": "MINT",
    "8.5": "NM-MT+",
    "8": "NM-MT",
    "7.5": "NM+",
    "7": "NM",
    "6.5": "EX-MT+",
    "6": "EX-MT",
    "5.5": "EX+",
    "5": "EX",
    "4.5": "VG-EX+",
    "4": "VG-EX",
    "3.5": "VG+",
    "3": "VG",
    "2.5": "GOOD+",
    "2": "GOOD",
    "1.5": "FR",
    "1": "PR",
}
SIZE = (750, 1050)  # 5:7, the shape pages and the phone give a card, so no bars show round it
CARD = (560, 784)
RED, BLUE, INK, PAPER = "#c8262e", "#1d4f9c", "#16191b", "#f2f6f7"


def _plain(text: str) -> str:
    """Pillow's own font draws a box for an accent or a star."""
    text = text.replace("’", "'").replace("·", " ")
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(plain.upper().split())


def draw(art: Path, name: str, grade: str) -> bytes | None:
    """The slab as JPEG bytes; None when the art is not an image."""
    try:
        with Image.open(art) as img:
            card = ImageOps.fit(img.convert("RGB"), CARD, Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    shade = Image.linear_gradient("L").resize(SIZE)
    case = ImageOps.colorize(shade, "#93a1a7", "#68767c")
    pen = ImageDraw.Draw(case)
    pen.rounded_rectangle((6, 6, 743, 1043), 30, outline="#dbe4e7", width=5)

    pen.rounded_rectangle((28, 28, 721, 213), 10, PAPER, RED, 12)
    small, big = ImageFont.load_default(40), ImageFont.load_default(76)
    lines = textwrap.wrap(_plain(name), 19, max_lines=2, placeholder="...")
    for i, line in enumerate(lines):
        pen.text((54, 48 + i * 46), line, INK, small, stroke_width=0.6)
    pen.text((54, 196), "PSA", BLUE, ImageFont.load_default(46), "ls", stroke_width=2)
    pen.text((696, 48), WORDS[grade], INK, small, "ra", stroke_width=0.6)
    pen.text((696, 190), grade, INK, big, "rs", stroke_width=2)

    left, top = (SIZE[0] - CARD[0]) // 2, 238
    well = (left - 12, top - 12, left + CARD[0] + 11, top + CARD[1] + 11)
    pen.rounded_rectangle(well, 30, "#5c696e", "#dbe4e7", 3)
    mask = Image.new("L", CARD)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, CARD[0] - 1, CARD[1] - 1), 24, 255)
    case.paste(card, (left, top), mask)
    out = io.BytesIO()
    case.save(out, "JPEG", quality=85)
    return out.getvalue()
