"""Accepts a photo or scan (JPG or PNG) by turning it into a one-page PDF, once, at upload.

Everything after the upload (storing, viewing, fingerprinting, reading) then only ever
sees PDFs. The same picture always gives the same bytes, so unchanged files are recognised.
"""

import io

from PIL import Image, ImageOps
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

PDF_START = b"%PDF"
PICTURE_STARTS = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")  # JPEG and PNG
MAX_PIXELS = 40_000_000  # checked before decoding: a tiny file can unpack into gigabytes
MAX_BYTES = 10 * 1024 * 1024
PAGE_LONG_SIDE = 842  # points, the long side of A4; the OCR draws this about 3500 pixels wide
SMALLEST_LONG_SIDE = 1600  # smaller pictures are enlarged smoothly, which helps the OCR
ASK_FOR = "Upload a PDF, JPG or PNG."


class PictureProblem(Exception):
    """A reason the picture cannot be used, worded for a person."""


def is_picture(data: bytes) -> bool:
    """Judged by the first bytes, never by the file's name."""
    return data.startswith(PICTURE_STARTS)


def open_picture(data: bytes) -> Image.Image:
    """The whole picture, decoded, the right way up, without transparency."""
    too_big = "The picture has too many pixels (the limit is 40 million). Upload a smaller copy."
    try:
        picture = Image.open(io.BytesIO(data), formats=["JPEG", "PNG"])
        if picture.width * picture.height > MAX_PIXELS:
            raise PictureProblem(too_big)
        # an animated PNG; extra frames in a phone's JPEG are thumbnails and are ignored
        if picture.format == "PNG" and getattr(picture, "n_frames", 1) > 1:
            raise PictureProblem("Animated pictures are not accepted. " + ASK_FOR)
        picture.load()
        picture = ImageOps.exif_transpose(picture)  # phones store "turn me" as a note
        return flatten(picture)
    except PictureProblem:
        raise
    except Image.DecompressionBombError:
        raise PictureProblem(too_big) from None
    except Exception:
        raise PictureProblem("The picture is damaged or cannot be opened. " + ASK_FOR) from None


def flatten(picture: Image.Image) -> Image.Image:
    """Grey or colour, with see-through parts shown as white paper."""
    if picture.mode in ("RGBA", "LA", "PA") or "transparency" in picture.info:
        picture = picture.convert("RGBA")
        paper = Image.new("RGBA", picture.size, "white")
        return Image.alpha_composite(paper, picture).convert("RGB")
    return picture.convert("L" if picture.mode in ("1", "L") else "RGB")


def enlarge_if_small(picture: Image.Image) -> Image.Image:
    factor = SMALLEST_LONG_SIDE / max(picture.size)
    if factor <= 1:
        return picture
    size = (round(picture.width * factor), round(picture.height * factor))
    return picture.resize(size, Image.Resampling.LANCZOS)


def one_page_pdf(picture: Image.Image, quality: int) -> bytes:
    """The picture re-saved without any notes (such as where it was taken), filling a page."""
    jpeg = io.BytesIO()
    picture.save(jpeg, "JPEG", quality=quality)
    scale = PAGE_LONG_SIDE / max(picture.size)
    width, height = picture.width * scale, picture.height * scale
    pdf = io.BytesIO()
    canvas = Canvas(pdf, pagesize=(width, height), invariant=1)
    jpeg.seek(0)
    canvas.drawImage(ImageReader(jpeg), 0, 0, width, height)
    canvas.save()
    return pdf.getvalue()


def to_pdf(data: bytes) -> bytes:
    """A JPG or PNG as a one-page PDF of at most 10 MB."""
    picture = enlarge_if_small(open_picture(data))
    for quality in (92, 80, 65):
        pdf = one_page_pdf(picture, quality)
        if len(pdf) <= MAX_BYTES:
            return pdf
    picture.thumbnail((4000, 4000))  # only for enormous, very detailed pictures
    return one_page_pdf(picture, 80)
