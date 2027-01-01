"""The rules that turn OCR text into fields. No files and no OCR: the text is typed here."""

from datetime import date

import pytest

from app.extract import extract
from app.ocr import Item, Page


def page(*lines):
    """lines: (x, y, text), 12 points high and about 6 points wide a letter."""
    return [Page(595, 842, [Item(text, x, y, 6 * len(text), 12) for x, y, text in lines])]


def test_label_and_value_on_one_line_or_side_by_side():
    fields = extract(page((60, 50, "Demo Bank"), (60, 100, "Bank Account Confirmation Letter"),
                          (60, 150, "Account holder:"), (230, 150, "Acme Traders"),
                          (60, 170, "A/c No. 5011 0023 4871"), (60, 190, "IFSC: DEMO0000101"),
                          (60, 210, "Date: 7th December 2026")))
    assert (fields.seen_type, fields.name, fields.issuer) == ("bank_letter", "Acme Traders", "Demo Bank")
    assert (fields.account_number, fields.ifsc) == ("501100234871", "DEMO0000101")
    assert fields.issue_date == date(2026, 12, 7)


def test_value_on_the_line_below_a_centred_label():
    fields = extract(page((200, 50, "Demo Drugs Control Office"), (240, 100, "Drug Licence"),
                          (270, 150, "Licensee"), (250, 168, "Acme Pharma"),
                          (262, 200, "Licence No."), (240, 218, "DL-MH-20B-004512"),
                          (260, 250, "Valid upto"), (255, 268, "31/03/2028")))
    assert (fields.name, fields.document_number) == ("Acme Pharma", "DL-MH-20B-004512")
    assert fields.expiry_date == date(2028, 3, 31)
    assert "issue date" in fields.notes  # not on the document, so not guessed


def test_a_pan_is_never_taken_from_a_gstin():
    fields = extract(page((60, 50, "GST Registration Certificate"),
                          (60, 100, "GSTIN: 27AAKCK4821Q1ZW"), (60, 120, "PAN:"),
                          (230, 120, "27AAKCK4821Q1ZW")))
    assert fields.gstin == "27AAKCK4821Q1ZW" and fields.pan is None
    assert fields.document_number is None


@pytest.mark.parametrize("number", ["AAKCK4821Q", "27AAKCK4821Q1ZW", "501100234871"])
def test_a_document_number_is_never_a_pan_gstin_or_account(number):
    fields = extract(page((60, 50, "Bank Account Confirmation Letter"),
                          (60, 100, "Account number: 501100234871"),
                          (60, 130, f"Our reference: {number}")))
    assert fields.document_number is None


def test_look_alikes_are_corrected_only_where_the_format_decides_and_it_is_noted():
    fields = extract(page((60, 50, "Permanent Account Number Card"),
                          (60, 100, "PAN: AAKCK482IQ"), (60, 130, "IFSC: DEMOO000101")))
    assert fields.pan == "AAKCK4821Q" and fields.ifsc == "DEMO0000101"
    assert "corrected" in fields.notes


def test_a_wrong_check_digit_is_kept_as_printed():
    fields = extract(page((60, 50, "GST Registration Certificate"),
                          (60, 100, "Registration Number : 22ABCDE1234F1Z5")))
    assert fields.gstin == "22ABCDE1234F1Z5"


def test_owners_only_for_declarations():
    lines = [(60, 100, "Owner:"), (230, 100, "Asha Rao, India, 60% share"),
             (60, 130, "Owner: Li Na, China, 40% share")]
    declaration = extract(page((60, 50, "Declaration of Beneficial Ownership"), *lines))
    assert [(o.name, o.country, o.percent) for o in declaration.owners] == [
        ("Asha Rao", "India", 60), ("Li Na", "China", 40)]
    assert extract(page((60, 50, "Partnership Deed"), *lines)).owners == []


def test_standard_drops_the_year_and_agreements_have_no_issuer():
    certificate = extract(page((60, 50, "Demo Bureau of Audit"), (60, 80, "Quality Management System"),
                               (60, 120, "Standard: AS9100D")))
    assert certificate.standard == "AS9100"
    agreement = extract(page((60, 30, "Acme Traders Office"), (60, 80, "Non-Disclosure Agreement"),
                             (60, 120, "Supplier: Acme Traders")))
    assert (agreement.issuer, agreement.name) == (None, "Acme Traders")


def test_an_unknown_title_and_an_empty_page():
    unknown = extract(page((60, 50, "Minutes of the annual picnic of the club")))
    assert unknown.seen_type == "other" and unknown.readable
    assert extract(page((60, 50, "ab"))).readable is False
    assert extract([]).readable is False


def test_a_watermark_across_the_page_is_ignored():
    pages = page((60, 50, "Permanent Account Number Card"), (60, 100, "Name"),
                 (60, 120, "Acme Traders"))
    pages[0].items.append(Item("SAMPLE - NOT A REAL DOCUMENT", 20, 105, 500, 300, None, 330))
    assert extract(pages).name == "Acme Traders"


def test_fathers_name_is_not_the_name_when_the_holder_cannot_be_found():
    fields = extract(page((60, 40, "INCOME TAX DEPARTMENT"), (60, 130, "Father's Name"),
                          (60, 148, "MOHAN LAL SAHNI"), (60, 180, "14/08/1984"),
                          (60, 240, "BQKPS4821M")))
    assert fields.seen_type == "pan_card" and fields.pan == "BQKPS4821M"
    assert fields.name is None and fields.issue_date is None


def test_one_unlabelled_name_on_a_persons_card_is_too_unsure_to_take():
    fields = extract(page((60, 40, "INCOME TAX DEPARTMENT"), (60, 130, "MOHAN LAL SAHNI"),
                          (60, 180, "14/08/1984"), (60, 240, "BQKPS4821M")))
    assert fields.name is None


def test_a_micr_line_is_not_an_account_number():
    fields = extract(page((60, 40, "Demo Bank"), (60, 100, "Pay"), (500, 100, "or bearer"),
                          (60, 130, "Rupees"), (60, 160, "IFSC DEMO0000101"),
                          (300, 300, "160229002")))
    assert fields.seen_type == "cancelled_cheque" and fields.ifsc == "DEMO0000101"
    assert fields.account_number is None


# ---------- PAN card: date of birth or incorporation, and a name that wraps ----------

def test_the_date_of_birth_is_read_from_a_pan_card():
    fields = extract(page((60, 40, "INCOME TAX DEPARTMENT"), (60, 90, "Permanent Account Number Card"),
                          (60, 130, "BQKPS4821M"), (60, 180, "Name"), (60, 198, "RAVINDRA KUMAR SAHNI"),
                          (60, 250, "Father's Name"), (60, 268, "MOHAN LAL SAHNI"),
                          (60, 320, "Date of Birth"), (60, 338, "14/08/1984")))
    assert fields.pan_date == date(1984, 8, 14) and fields.name == "RAVINDRA KUMAR SAHNI"


def test_a_firms_date_of_incorporation_is_read_too():
    fields = extract(page((60, 40, "INCOME TAX DEPARTMENT"), (60, 130, "Name"),
                          (60, 148, "MERIDIAN SUPPLIES PRIVATE LIMITED"),
                          (60, 200, "Date of Incorporation"), (60, 218, "02/04/2015"),
                          (60, 260, "AAFCM4821M")))
    assert fields.pan_date == date(2015, 4, 2)


def test_a_holders_name_that_wraps_onto_a_second_line_is_joined():
    fields = extract(page((60, 40, "INCOME TAX DEPARTMENT"), (60, 90, "Permanent Account Number Card"),
                          (60, 130, "BQKPS4821M"), (60, 180, "Name"),
                          (60, 198, "VENKATA SUBRAMANIAN"), (60, 214, "RAMACHANDRAN IYER"),
                          (60, 266, "Father's Name"), (60, 284, "MOHAN LAL SAHNI"),
                          (60, 340, "Date of Birth"), (60, 358, "14/08/1984")))
    assert fields.name == "VENKATA SUBRAMANIAN RAMACHANDRAN IYER"


def test_an_unlabelled_firms_name_on_two_lines_is_joined():
    fields = extract(page((60, 40, "INCOME TAX DEPARTMENT"), (60, 130, "SILENT FUTURE MULTI TRADE PRIVATE"),
                          (60, 148, "LIMITED"), (60, 200, "04/02/2002"),
                          (60, 240, "Permanent Account Number"), (60, 270, "AAACF6600Q")))
    assert fields.name == "SILENT FUTURE MULTI TRADE PRIVATE LIMITED"
    assert fields.pan_date == date(2002, 2, 4)
