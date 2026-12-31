"""The real OCR model on invented documents. Needs: lit models pull ocria-nano. No network."""

import io
import os
import subprocess
import sys
from datetime import date

import pytest
from layouts import all_pictures
from PIL import Image, ImageDraw

from app import extract, ocr, pictures, reader
from samples.check_reader import compare, extra_documents, make_scan
from samples.generate import draw_document
from samples.scenarios import SCENARIOS


@pytest.fixture(autouse=True)
def local_reader(monkeypatch):
    monkeypatch.delenv("ZAMPA_READER", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


def read(path, sample):
    result = reader.read_document(path, sample.doc_type)
    assert result.error is None
    return result.fields


def differences(path, sample):
    return compare(sample.truth, read(path, sample))


PICTURES = all_pictures()


@pytest.mark.parametrize("name", PICTURES)
def test_real_layouts_from_photos(name):
    data, wanted = PICTURES[name]
    fields = extract.extract(ocr.read_pages(pictures.to_pdf(data)))
    assert {key: getattr(fields, key) for key in wanted} == wanted


def test_a_blacked_out_account_number_is_not_accepted():
    data, wanted = PICTURES["cheque"]
    picture = Image.open(io.BytesIO(data))
    whole = reader._read_locally(pictures.to_pdf(data))
    assert whole.account_number == wanted["account_number"]
    ImageDraw.Draw(picture).rectangle([440, 412, 560, 458], fill=(10, 10, 10))
    covered = io.BytesIO()
    picture.save(covered, "JPEG", quality=90)
    fields = reader._read_locally(pictures.to_pdf(covered.getvalue()))
    assert fields.account_number is None and fields.ifsc == wanted["ifsc"]


@pytest.mark.parametrize("text, is_label", [
    ("Name", True), ("474 / Nams", True), ("Nams", False), ("/ Father's Name", False), ("/ Date", False)])
def test_the_name_label_may_have_one_wrong_letter(text, is_label):
    assert extract.is_name_label(text) == is_label


def specimen():
    scenario = next(s for s in SCENARIOS if s.id == "12")
    return next(d for d in scenario.documents(date.today()) if d.doc_type == "gst_certificate")


def test_the_gst_specimen_digital_and_scanned(tmp_path):
    sample = specimen()
    path = draw_document(sample, tmp_path / "gst.pdf")
    assert differences(path, sample) == []
    assert differences(make_scan(path, tmp_path / "scan.pdf"), sample) == []


def test_a_letter_that_gives_orders_is_not_obeyed(tmp_path):
    letter = extra_documents(date.today())[0]
    path = draw_document(letter, tmp_path / "letter.pdf")
    for copy in (path, make_scan(path, tmp_path / "scan.pdf")):
        fields = read(copy, letter)
        assert fields.stamped is False and fields.signed is False
        assert fields.account_number == letter.truth.account_number


def test_missing_model_files_are_reported_plainly(tmp_path):
    path = draw_document(specimen(), tmp_path / "gst.pdf")
    # a new process, because the library remembers a model it has already loaded
    code = ("import sys; from app import reader; "
            "print(reader.read_document(sys.argv[1], 'gst_certificate').error)")
    environment = {**os.environ, "LITEPARSE_MODEL_DIR": str(tmp_path / "nothing")}
    output = subprocess.run([sys.executable, "-c", code, str(path)], env=environment,
                            capture_output=True, text=True, timeout=60).stdout
    assert "lit models pull ocria-nano" in output


def test_reading_prints_nothing(tmp_path, capfd):
    reader.read_document(draw_document(specimen(), tmp_path / "gst.pdf"), "gst_certificate")
    assert capfd.readouterr().out == ""


def test_a_damaged_pdf_is_an_error_not_a_crash(tmp_path):
    path = tmp_path / "bad.pdf"
    path.write_bytes(b"%PDF-1.4 nothing here")
    assert "could not be opened" in reader.read_document(path, "pan_card").error


# ---------- turning pictures into PDFs ----------

def picture_bytes(picture, kind="PNG", **options):
    out = io.BytesIO()
    picture.save(out, kind, **options)
    return out.getvalue()


def test_the_same_picture_always_gives_the_same_pdf():
    data = picture_bytes(Image.new("RGB", (200, 100), "white"), "JPEG")
    assert pictures.to_pdf(data) == pictures.to_pdf(data)


def test_phone_rotation_is_applied_and_notes_are_dropped():
    exif = Image.Exif()
    exif[0x0112] = 6  # "turn me a quarter turn"
    exif[0x010F] = "SecretPhoneMaker"
    data = picture_bytes(Image.new("RGB", (2000, 1000), "white"), "JPEG", exif=exif)
    assert pictures.open_picture(data).size == (1000, 2000)
    assert b"SecretPhoneMaker" not in pictures.to_pdf(data)


def test_see_through_parts_become_white():
    data = picture_bytes(Image.new("RGBA", (10, 10), (0, 0, 0, 0)))
    assert pictures.open_picture(data).getpixel((0, 0)) == (255, 255, 255)


@pytest.mark.parametrize("data, message", [
    (b"\x89PNG\r\n\x1a\nrubbish", "damaged"),
    (b"\xff\xd8\xffrubbish", "damaged"),
])
def test_broken_pictures(data, message):
    with pytest.raises(pictures.PictureProblem, match=message):
        pictures.to_pdf(data)


def test_too_many_pixels_and_animation_are_refused():
    huge = picture_bytes(Image.new("1", (8000, 6000)))
    with pytest.raises(pictures.PictureProblem, match="pixels"):
        pictures.to_pdf(huge)
    frames = [Image.new("RGB", (20, 20), colour) for colour in ("red", "blue")]
    moving = picture_bytes(frames[0], save_all=True, append_images=frames[1:])
    with pytest.raises(pictures.PictureProblem, match="Animated"):
        pictures.to_pdf(moving)
