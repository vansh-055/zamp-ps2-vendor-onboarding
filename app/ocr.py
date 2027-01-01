"""PDF to text and positions, using the OCR model OCRia-nano-1.5 on this computer.

A digital PDF gives its own text layer; a scanned page is read by the model. Nothing is
sent anywhere. The model files are downloaded once with: lit models pull ocria-nano
"""

import os
import threading
from dataclasses import dataclass
from pathlib import Path

from liteparse import LiteParse

MODEL_NAME = "OCRia-nano-1.5"
MAX_PAGES = 10  # vendor documents are short; this stops a huge file tying up the server
MISSING_MODEL = "The OCR model is not installed. To install it, run: lit models pull ocria-nano"


class OcrProblem(Exception):
    """A reason the OCR could not run, worded for a person."""


@dataclass
class Item:
    """A piece of text and where it is, in PDF points from the top left."""

    text: str
    x: float
    y: float
    width: float
    height: float
    confidence: float | None = None  # None: taken from the PDF's text, not read by OCR
    rotation: float = 0


@dataclass
class Page:
    width: float
    height: float
    items: list[Item]


# One parser is shared, and only one thread uses it at a time, to be safe.
_lock = threading.Lock()
_parser = None


def _get_parser() -> LiteParse:
    global _parser
    if _parser is None:
        # naming the backend means it can never quietly use another OCR program instead
        # ZAMPA_OCR_WORKERS=1 keeps memory low on a small host; unset, the library picks its own number
        workers = int(os.environ.get("ZAMPA_OCR_WORKERS") or 0) or None
        _parser = LiteParse(ocr_backend="ocria-nano", output_format="text", quiet=True,
                            max_pages=MAX_PAGES, num_workers=workers)
    return _parser


def read_pages(source: str | Path | bytes) -> list[Page]:
    """The pages of a PDF, given as a path or as the file's bytes."""
    try:
        with _lock:
            result = _get_parser().parse(source)
    except Exception as failure:
        if "models not found" in str(failure):
            raise OcrProblem(MISSING_MODEL) from None
        raise OcrProblem("The file could not be opened as a PDF. It may be damaged or "
                         "protected by a password.") from None
    return [_page(page) for page in result.pages]


def _page(page) -> Page:
    items = [Item(item.text, item.x, item.y, item.width, item.height, item.confidence,
                  item.rotation or 0)
             for item in page.text_items]
    return Page(page.width, page.height, items)
