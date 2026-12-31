"""Invented pictures of real Indian layouts (PAN card, GST REG-06, cheque). All made up.

Each comes as a clean image and as a tilted, grey, low-contrast "phone photo".
"""

import io
import random
from datetime import date

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFont

PAN = "BQKPS4821M"
FIRM_PAN = "AAFCM4821M"
HOLDER, FATHER = "RAVINDRA KUMAR SAHNI", "MOHAN LAL SAHNI"
FIRM = "NAVKIRAN TRADERS"
ACCOUNT, IFSC, BANK = "914020045671238", "DEMO0004521", "DEMO NATIONAL BANK"
GSTIN = "27BQKPS4821M1Z5"


def sheet(width, height, lines, background=(232, 240, 236)):
    """A picture with text. lines: (x, y, text, size)."""
    picture = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(picture)
    for x, y, text, size in lines:
        draw.text((x, y), text, fill=(25, 25, 35), font=ImageFont.load_default(size=size))
    return picture


def pan_new_layout():
    return sheet(1000, 630, [
        (60, 40, "INCOME TAX DEPARTMENT", 34), (660, 40, "GOVT. OF INDIA", 34),
        (250, 110, "Permanent Account Number Card", 32), (360, 160, PAN, 46),
        (60, 250, "TH / Name", 24), (60, 285, HOLDER, 34),
        (60, 345, "fTH / Father's Name", 24), (60, 380, FATHER, 34),
        (60, 440, "Date of Birth", 24), (60, 475, "14/08/1984", 34),
        (600, 540, "Signature", 24)])


def pan_old_layout():
    return sheet(1000, 630, [
        (60, 40, "INCOME TAX DEPARTMENT", 34), (660, 40, "GOVT. OF INDIA", 34),
        (60, 130, HOLDER, 34), (60, 200, FATHER, 34), (60, 270, "14/08/1984", 34),
        (60, 350, "Permanent Account Number", 28), (60, 395, PAN, 46), (600, 540, "Signature", 24)])


def pan_company():
    return sheet(1000, 630, [
        (60, 40, "INCOME TAX DEPARTMENT", 34), (660, 40, "GOVT. OF INDIA", 34),
        (60, 160, "MERIDIAN SUPPLIES PRIVATE LIMITED", 34), (60, 270, "02/04/2015", 34),
        (60, 350, "Permanent Account Number", 28), (60, 395, FIRM_PAN, 46)])


def cheque():
    picture = sheet(1600, 740, [
        (60, 40, BANK, 44), (60, 100, "Sector 17 Branch, Chandigarh - 160017", 26),
        (60, 140, f"RTGS / NEFT IFSC : {IFSC}", 28), (1150, 40, "VALID FOR 3 MONTHS ONLY", 24),
        (60, 230, "Pay", 32), (1400, 230, "or Bearer", 30), (60, 310, "Rupees", 32),
        (1250, 310, "Rs.", 40), (60, 420, "A/c No.", 30), (220, 415, ACCOUNT, 40),
        (1100, 470, "For " + FIRM, 30), (1180, 590, "Please sign above", 26),
        (350, 670, '"000417"  160229002: 004521"  31', 34)], background=(236, 238, 226))
    # "CANCELLED" scrawled across the page
    draw = ImageDraw.Draw(picture)
    draw.line([(500, 560), (640, 420), (660, 520), (800, 330), (850, 440), (1000, 250)],
              fill=(30, 40, 120), width=6)
    return picture


def cheque_boxed_number():
    """No "A/c No." label and no "For": the number stands in a box, the name above the signing line."""
    picture = sheet(1600, 740, [
        (60, 40, BANK, 44), (60, 100, f"IFS Code : {IFSC}", 28), (60, 230, "Pay", 32),
        (1400, 230, "or Bearer", 30), (60, 310, "Rupees", 32), (100, 420, ACCOUNT, 40),
        (1150, 520, HOLDER, 30), (1180, 590, "Please sign above", 26),
        (350, 670, '"000417"  160229002: 004521"  31', 34)], background=(236, 238, 226))
    ImageDraw.Draw(picture).rectangle([80, 405, 520, 480], outline=(40, 40, 40), width=3)
    return picture


def gst():
    return sheet(1240, 1500, [
        (480, 60, "Government of India", 30), (500, 100, "Form GST REG-06", 30),
        (430, 160, "Registration Certificate", 40),
        (80, 250, f"Registration Number : {GSTIN}", 30),
        (80, 340, "1.", 26), (140, 340, "Legal Name", 26), (600, 340, HOLDER, 26),
        (80, 410, "2.", 26), (140, 410, "Trade Name, if any", 26), (600, 410, FIRM, 26),
        (80, 480, "3.", 26), (140, 480, "Constitution of Business", 26), (600, 480, "Proprietorship", 26),
        (80, 550, "5.", 26), (140, 550, "Date of Liability", 26), (600, 550, "01/07/2021", 26),
        (80, 680, "8.", 26), (140, 680, "Particulars of Approving", 26),
        (600, 680, "Name : Sunil Arora", 26), (600, 720, "Designation : Superintendent", 26),
        (80, 900, "Date of Issue of Certificate : 12/07/2021", 26)], background=(255, 255, 255))


def as_photo(picture):
    """Tilted on a darker table, grey, washed out and grainy."""
    grey = picture.convert("L")
    grey = ImageEnhance.Contrast(grey).enhance(0.55)
    table = Image.new("L", (grey.width + 160, grey.height + 160), 120)
    table.paste(grey, (80, 80))
    table = table.rotate(2.5, resample=Image.Resampling.BICUBIC, fillcolor=120)
    grain = random.Random(7).randbytes(table.width * table.height)
    noise = Image.frombytes("L", table.size, grain).point(lambda value: value // 12)
    return ImageChops.subtract(table, noise)


def as_bytes(picture) -> bytes:
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=80)
    return out.getvalue()


def all_pictures() -> dict[str, tuple[bytes, dict]]:
    """name -> (JPEG bytes, the fields that must be read from it)."""
    pan = {"seen_type": "pan_card", "name": HOLDER, "pan": PAN, "issue_date": None}
    company = {"seen_type": "pan_card", "name": "MERIDIAN SUPPLIES PRIVATE LIMITED",
               "pan": FIRM_PAN, "issue_date": None}
    bank = {"seen_type": "cancelled_cheque", "account_number": ACCOUNT, "ifsc": IFSC,
            "issuer": BANK, "issue_date": None}
    certificate = {"seen_type": "gst_certificate", "name": HOLDER, "gstin": GSTIN,
                   "issue_date": date(2021, 7, 12), "document_number": None, "pan": None}
    layouts = {"pan new": (pan_new_layout(), pan), "pan old": (pan_old_layout(), pan),
               "pan company": (pan_company(), company),
               "cheque": (cheque(), {**bank, "name": FIRM}),
               "cheque boxed": (cheque_boxed_number(), {**bank, "name": HOLDER}),
               "gst": (gst(), certificate)}
    found = {}
    for name, (picture, fields) in layouts.items():
        found[name] = (as_bytes(picture), fields)
        found[name + " photo"] = (as_bytes(as_photo(picture)), fields)
    return found
