"""Looks at the picture of a page for a stamp and a signature, which OCR text does not show.

Answers True (seen), False (not there) or None (not sure; a person should look).

How: the page is drawn in grey and joined-up patches of dark ink are measured.
- signature: a wide, tall, thin-lined patch just above "Authorised Signatory" or
  "(Signature)". Printed letters are small separate patches and a ruled line is flat.
- stamp: a round ring, or a box or ring with the word SEAL or STAMP inside it.

Limits: this is not handwriting or seal recognition. Any large scribble above the label
counts as a signature and any round logo counts as a stamp. A stamp over a signature or
over a table line, a very faint or broken stamp, a signature written in small separate
letters, or a page tilted or blurred much more than a normal scan can be missed.
"""

import math
import re
import threading

import pypdfium2
from PIL import ImageFilter

from app.ocr import MAX_PAGES, Item, Page

SCALE = 2  # pixels per PDF point
DARK = 170  # grey below this is ink; faint watermarks and scanner grain are lighter
BLACK = 90  # grey below this is a marker pen or a blacked-out box
RULE_LENGTH = 40  # points; a straight dark run this long is a ruled line, not part of a seal
SIGNATURE_LABELS = ["authorised signatory", "authorized signatory", "(signature)", "signature",
                    "signed by", "for and on behalf"]

# the PDF drawing library must not be used by two threads at once
_lock = threading.Lock()


def find_marks(data: bytes, pages: list[Page]) -> tuple[bool | None, bool | None]:
    """(stamped, signed) for a whole document."""
    with _lock:
        document = pypdfium2.PdfDocument(data)
        try:
            found = [page_marks(draw(document[number]), pages[number])
                     for number in range(min(len(document), len(pages), MAX_PAGES))]
        finally:
            document.close()
    return combine([stamp for stamp, _ in found]), combine([signed for _, signed in found])


def covered_values(data: bytes, pages: list[Page], values: list[str]) -> list[str]:
    """Those of the values that have a black block over or beside them, so digits may be hidden."""
    covered = []
    with _lock:
        document = pypdfium2.PdfDocument(data)
        try:
            for number in range(min(len(document), len(pages), MAX_PAGES)):
                page, picture = pages[number], None
                for value in values:
                    for item in page.items:
                        if value in re.sub(r"[ \-]", "", item.text.upper()):
                            picture = picture or draw(document[number])
                            if has_block(picture, picture.width / page.width, item):
                                covered.append(value)
        finally:
            document.close()
    return covered


def has_block(picture, scale: float, item: Item) -> bool:
    """Solid black, almost as tall as the text and wider than any printed letter's stroke."""
    reach = 2 * item.height  # a hidden digit would be this near
    box = (item.x - reach, item.y + 0.25 * item.height, item.x + item.width + reach,
           item.y + 0.75 * item.height)
    # never past the page: outside it the picture would be filled with black
    left, top, right, bottom = [round(edge * scale) for edge in box]
    part = picture.crop((max(left, 0), max(top, 0), min(right, picture.width), min(bottom, picture.height)))
    part = part.point(lambda value: 1 if value < BLACK else 0)
    width, height = part.size
    pixels = part.tobytes()
    run = longest = 0
    for column in range(width):
        run = run + 1 if sum(pixels[column::width]) >= 0.85 * height else 0
        longest = max(longest, run)
    return longest >= 0.5 * item.height * scale


def combine(answers: list[bool | None]) -> bool | None:
    """One answer for several pages: seen anywhere wins, then "not sure"."""
    if True in answers:
        return True
    return None if None in answers or not answers else False


def draw(page):
    """The page as a grey picture. A very large page is drawn smaller to save memory."""
    scale = min(SCALE, 2400 / max(page.get_size()))
    return page.render(scale=scale, grayscale=True).to_pil().convert("L")


def page_marks(picture, page: Page) -> tuple[bool | None, bool | None]:
    scale = picture.width / page.width
    patches = ink_patches(picture, scale)
    # a seal often touches a table line, so it is also looked for with the lines taken out
    without_rules = ink_patches(picture, scale, drop_rules=True)
    return (look_for_stamp(patches + without_rules, page),
            look_for_signature(patches, page))


def erase_rules(pixels: bytearray, width: int, height: int, length: int):
    """Blanks long straight horizontal and vertical runs of ink."""
    run = re.compile(b"\\x01{%d,}" % length)
    before = bytes(pixels)
    for row in range(height):
        for found in run.finditer(before, row * width, (row + 1) * width):
            pixels[found.start():found.end()] = bytes(found.end() - found.start())
    for column in range(width):
        for found in run.finditer(before[column::width]):
            blank = bytes(found.end() - found.start())
            pixels[column + found.start() * width:column + found.end() * width:width] = blank


def ink_patches(picture, scale: float, drop_rules: bool = False) -> list[dict]:
    """Every patch of joined dark pixels, with its box in PDF points."""
    # MinFilter thickens dark lines by a pixel, so a thin scanned stroke does not break up
    ink = picture.filter(ImageFilter.MinFilter(3)).point(lambda value: 1 if value < DARK else 0)
    width, height = ink.size
    pixels = bytearray(ink.tobytes())
    # blank the edges, so a patch can never wrap around from one side to the other
    pixels[:width] = pixels[-width:] = bytes(width)
    for row in range(height):
        pixels[row * width] = pixels[row * width + width - 1] = 0
    if drop_rules:
        erase_rules(pixels, width, height, round(RULE_LENGTH * scale))

    around = (-width - 1, -width, -width + 1, -1, 1, width - 1, width, width + 1)
    patches = []
    start = pixels.find(1)
    while start != -1:
        pixels[start] = 0
        members = [start]
        for position in members:  # the list grows while we walk along it
            for step in around:
                if pixels[position + step]:
                    pixels[position + step] = 0
                    members.append(position + step)
        if len(members) > 100:  # tiny specks and single letters are not marks
            patches.append(measure(members, width, scale))
        start = pixels.find(1, start)
    return patches


def measure(members: list[int], width: int, scale: float) -> dict:
    columns = [position % width for position in members]
    left, right = min(columns), max(columns) + 1
    top, bottom = min(members) // width, max(members) // width + 1
    return {"x": left / scale, "y": top / scale, "width": (right - left) / scale,
            "height": (bottom - top) / scale,
            "filled": len(members) / ((right - left) * (bottom - top)),
            "members": members, "row_length": width,
            "centre": ((left + right) / 2, (top + bottom) / 2),
            "half": ((right - left) / 2, (bottom - top) / 2)}


# ---------- stamp ----------

def is_ring(patch: dict) -> bool:
    """A round outline: ink near the edge of the circle in almost every direction."""
    w, h = patch["width"], patch["height"]
    if not (45 <= w <= 170 and 45 <= h <= 170 and 0.8 <= w / h <= 1.25 and patch["filled"] < 0.55):
        return False
    (cx, cy), (half_w, half_h) = patch["centre"], patch["half"]
    directions = set()
    for position in patch["members"]:
        dy, dx = divmod(position, patch["row_length"])
        x, y = (dx - cx) / half_w, (dy - cy) / half_h
        if 0.85 <= math.hypot(x, y) <= 1.1:  # a square's corners are further out than this
            directions.add(int((math.atan2(y, x) + math.pi) / (2 * math.pi) * 36) % 36)
    return len(directions) >= 32


def is_stamp_word(item: Item) -> bool:
    return bool(re.match(r"\W*(seal|stamp)\b", item.text, re.IGNORECASE)) and len(item.text) <= 40


def holds(patch: dict, item: Item) -> bool:
    """Is the middle of the word inside the patch's box?"""
    x, y = item.x + min(item.width, 30) / 2, item.y + item.height / 2
    return (patch["x"] <= x <= patch["x"] + patch["width"]
            and patch["y"] <= y <= patch["y"] + patch["height"])


def look_for_stamp(patches: list[dict], page: Page) -> bool | None:
    words = [item for item in page.items if is_stamp_word(item)]
    for patch in patches:
        if is_ring(patch):
            return True
        boxed = 45 <= patch["width"] <= 250 and 25 <= patch["height"] <= 120 \
            and patch["filled"] < 0.55
        if boxed and any(holds(patch, word) for word in words):
            return True
    # the word is there but we see no outline around it
    return None if words else False


# ---------- signature ----------

def is_scribble(patch: dict) -> bool:
    w, h = patch["width"], patch["height"]
    return (40 <= w <= 220 and 14 <= h <= 80 and w >= 1.3 * h and patch["filled"] < 0.4
            and not is_ring(patch))


def above_label(patch: dict, label: Item) -> bool:
    """Is the middle of the patch in the space where someone signs?"""
    x = patch["x"] + patch["width"] / 2
    y = patch["y"] + patch["height"] / 2
    return (label.x - 50 <= x <= label.x + max(label.width, 140) + 20
            and label.y - 60 <= y <= label.y + 2)


def overlaps_text(patch: dict, page: Page) -> bool:
    return any(item.x < patch["x"] + patch["width"] and patch["x"] < item.x + item.width
               and item.y < patch["y"] + patch["height"] and patch["y"] < item.y + item.height
               for item in page.items)


def look_for_signature(patches: list[dict], page: Page) -> bool | None:
    labels = [item for item in page.items
              if item.text.strip().lower().startswith(tuple(SIGNATURE_LABELS))]
    scribbles = [patch for patch in patches if is_scribble(patch)]
    if labels:
        return any(above_label(patch, label) for patch in scribbles for label in labels)
    # no place to sign was found: a loose scribble might still be a signature
    return None if any(not overlaps_text(patch, page) for patch in scribbles) else False
