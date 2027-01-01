"""Draws the sample PDFs. Run:  python -m samples.generate"""

from datetime import date
from pathlib import Path

from reportlab.lib.colors import Color, HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen.canvas import Canvas

from samples.scenarios import SCENARIOS, SampleDoc

SAMPLE_MARK = "SAMPLE - NOT A REAL DOCUMENT"
OUTPUT_DIR = Path(__file__).parent / "output"

PAGE_WIDTH, PAGE_HEIGHT = A4
CARD_SIZE = (460, 300)
CHEQUE_SIZE = (560, 270)

INK = HexColor("#1a1a1a")
GREY = HexColor("#555555")
BLUE = HexColor("#1f3c88")
STAMP_COLOUR = HexColor("#5b2a86")

# How each document type looks. "name" is the label printed beside the holder's name.
TEMPLATES = {
    "pan_card": dict(layout="card", title="Permanent Account Number Card", name="Name"),
    "cancelled_cheque": dict(layout="cheque", title="Cheque", name="Account holder"),
    "gst_certificate": dict(
        layout="table", title="GST Registration Certificate", name="Legal name",
        issued="Date of registration"),
    "udyam_certificate": dict(
        layout="table", title="Udyam (MSME) Registration Certificate", name="Name of enterprise",
        number="Udyam registration number", issued="Date of registration"),
    "insurance": dict(
        layout="table", title="Insurance Policy Schedule", name="Insured", number="Policy number",
        issued="Policy start date", expires="Policy end date",
        body="Cover: workmen compensation and third party liability at the work site."),
    "pf_registration": dict(
        layout="table", title="Provident Fund Registration", name="Establishment",
        number="PF establishment code", issued="Date of coverage"),
    "esi_registration": dict(
        layout="table", title="Employees State Insurance Registration", name="Employer",
        number="Employer code", issued="Date of registration"),
    "incorporation_certificate": dict(
        layout="certificate", title="Certificate of Incorporation", name="Company name",
        number="Company identification number", issued="Date of incorporation",
        body="This certifies that the company named below is incorporated as a limited company."),
    "drug_licence": dict(
        layout="certificate", title="Drug Licence - Wholesale of Medicines", name="Licensee",
        number="Licence number", issued="Date of issue", expires="Valid until",
        body="The licensee is permitted to stock and sell medicines by wholesale."),
    "factory_licence": dict(
        layout="certificate", title="Factory Licence", name="Occupier", number="Licence number",
        issued="Date of issue", expires="Valid until",
        body="The occupier is licensed to run a factory at its registered premises."),
    "labour_licence": dict(
        layout="certificate", title="Contract Labour Licence", name="Contractor",
        number="Licence number", issued="Date of issue", expires="Valid until",
        body="The contractor is licensed to engage contract labour."),
    "quality_certificate": dict(
        layout="certificate", title="Certificate of Registration - Quality Management System",
        name="Awarded to", number="Certificate number", issued="Date of issue",
        expires="Valid until",
        body="The quality management system of this organisation has been audited and found "
             "to meet the standard shown below."),
    "security_certificate": dict(
        layout="certificate", title="Certificate of Registration - Information Security",
        name="Awarded to", number="Certificate number", issued="Date of issue",
        expires="Valid until",
        body="The information security management system of this organisation has been audited "
             "and found to meet the standard shown below."),
    "competent_authority_registration": dict(
        layout="certificate", title="Competent Authority Registration", name="Registered bidder",
        number="Registration number", issued="Date of registration", expires="Valid until",
        body="Registration for a bidder with owners from a country sharing a land border."),
    "bank_letter": dict(
        layout="letter", title="Bank Account Confirmation Letter", name="Account holder",
        number="Our reference", issued="Date",
        body="To whom it may concern. We confirm that the customer named below holds a current "
             "account with us. The account details are as follows."),
    "dealer_authorisation": dict(
        layout="letter", title="Dealer Authorisation Letter", name="Authorised dealer",
        number="Authorisation number", issued="Date", expires="Valid until",
        body="We are pleased to authorise the dealer named below to sell and service our "
             "products."),
    "ownership_declaration": dict(
        layout="letter", title="Declaration of Beneficial Ownership", name="Declaring company",
        number="Reference", issued="Date",
        body="We declare that the persons listed below are all the owners of our company."),
    "partnership_deed": dict(
        layout="letter", title="Partnership Deed", name="Name of the firm", number="Deed number",
        issued="Date of deed",
        body="This deed of partnership is made between the partners listed below, who agree to "
             "carry on business together and share profits in the ratio shown."),
    "nda": dict(
        layout="letter", title="Non-Disclosure Agreement", name="Supplier",
        number="Agreement number", issued="Date of agreement", expires="Valid until",
        body="The supplier agrees to keep confidential all drawings, data and information "
             "shared by the buyer, and to use them only for the buyer's work."),
    "contract": dict(
        layout="letter", title="Master Services Agreement (Contract)", name="Supplier",
        number="Agreement number", issued="Date of agreement", expires="Valid until",
        body="The supplier agrees to provide software services to the buyer on the terms of "
             "this agreement, including service levels and data protection duties."),
}


def show_date(value: date) -> str:
    return value.strftime("%d %B %Y")


def build_rows(doc: SampleDoc, template: dict) -> list[tuple[str, str]]:
    """The label and value lines to print, taken from the document's true values."""
    truth = doc.truth
    pairs = [
        (template["name"], truth.name),
        ("Permanent Account Number (PAN)", truth.pan),
        # a company's card prints its date of incorporation, in day/month/year
        ("Date of incorporation", truth.pan_date and truth.pan_date.strftime("%d/%m/%Y")),
        ("GSTIN", truth.gstin),
        ("Account number", truth.account_number),
        ("IFSC code", truth.ifsc),
        # Real certificates print the revision or year; the reader should drop it.
        ("Standard", printed_standard(truth.standard)),
        (template.get("number", "Number"), truth.document_number),
        (template.get("issued", "Date of issue"), truth.issue_date and show_date(truth.issue_date)),
        (template.get("expires", "Valid until"), truth.expiry_date and show_date(truth.expiry_date)),
    ]
    rows = [(label, value) for label, value in pairs if value]
    rows += [("Owner", f"{o.name}, {o.country}, {o.percent:g}% share") for o in truth.owners]
    return rows + doc.extra_rows


def printed_standard(standard: str | None) -> str | None:
    printed = {"AS9100": "AS9100D", "ISO 9001": "ISO 9001:2015", "ISO 27001": "ISO/IEC 27001:2022"}
    return printed.get(standard, standard)


# ---- small drawing helpers ---------------------------------------------------

def draw_text(canvas, x, y, text, size=11, bold=False, colour=INK, centre=False):
    canvas.setFont("Helvetica-Bold" if bold else "Helvetica", size)
    canvas.setFillColor(colour)
    if centre:
        canvas.drawCentredString(x, y, text)
    else:
        canvas.drawString(x, y, text)


def draw_paragraph(canvas, x, y, text, width, size=11, colour=INK) -> float:
    """Wraps long text and returns the y position below it."""
    for line in simpleSplit(text, "Helvetica", size, width):
        draw_text(canvas, x, y, line, size, colour=colour)
        y -= size * 1.5
    return y


def draw_stamp(canvas, x, y, issuer: str | None):
    canvas.saveState()
    canvas.setStrokeColor(STAMP_COLOUR)
    canvas.setLineWidth(2)
    canvas.circle(x, y, 40)
    canvas.setLineWidth(1)
    canvas.circle(x, y, 33)
    # One word per line, so long issuer names stay inside the circle.
    words = (issuer or "Company").upper().split()[:3]
    top = y + 6 * (len(words) - 1) / 2 + 5
    for number, word in enumerate(words):
        draw_text(canvas, x, top - 8 * number, word, 6, True, STAMP_COLOUR, centre=True)
    draw_text(canvas, x, y - 22, "* SEAL *", 7, True, STAMP_COLOUR, centre=True)
    canvas.restoreState()


def draw_signature(canvas, x, y):
    """A hand-drawn looking squiggle above a signature line."""
    canvas.saveState()
    canvas.setStrokeColor(BLUE)
    canvas.setLineWidth(1.4)
    path = canvas.beginPath()
    path.moveTo(x, y + 8)
    path.curveTo(x + 10, y + 45, x + 22, y - 8, x + 34, y + 20)
    path.curveTo(x + 42, y + 38, x + 40, y - 2, x + 56, y + 14)
    path.curveTo(x + 70, y + 30, x + 74, y, x + 92, y + 18)
    path.curveTo(x + 100, y + 25, x + 110, y + 12, x + 125, y + 22)
    canvas.drawPath(path)
    canvas.setStrokeColor(GREY)
    canvas.line(x, y, x + 140, y)
    canvas.restoreState()
    draw_text(canvas, x, y - 14, "Authorised Signatory", 9, colour=GREY)


def draw_stamp_and_signature(canvas, doc: SampleDoc, y):
    if doc.truth.stamped:
        draw_stamp(canvas, 130, y + 15, doc.truth.issuer)
    if doc.truth.signed:
        draw_signature(canvas, PAGE_WIDTH - 220, y)


def draw_sample_mark(canvas, width, height):
    canvas.saveState()
    # Faint, so it never hides the values underneath.
    canvas.setFillColor(Color(0.8, 0.1, 0.1, alpha=0.13))
    canvas.translate(width / 2, height / 2)
    canvas.rotate(30)
    canvas.setFont("Helvetica-Bold", min(width, height) / 17)
    canvas.drawCentredString(0, 0, SAMPLE_MARK)
    canvas.restoreState()
    draw_text(canvas, width / 2, 10, SAMPLE_MARK, 9, True, HexColor("#b00000"), centre=True)


# ---- one function per layout -------------------------------------------------

def draw_card(canvas, doc, template, rows):
    width, height = CARD_SIZE
    canvas.setFillColor(HexColor("#e6eef8"))
    canvas.roundRect(15, 25, width - 30, height - 40, 14, fill=1, stroke=0)
    draw_text(canvas, 35, height - 45, doc.truth.issuer, 11, colour=GREY)
    draw_text(canvas, 35, height - 68, template["title"], 15, True, BLUE)
    y = height - 98
    for label, value in rows:
        draw_text(canvas, 35, y, label, 9, colour=GREY)
        draw_text(canvas, 35, y - 17, value, 14, True)
        y -= 38


def draw_cheque(canvas, doc, template, rows):
    truth = doc.truth
    width, height = CHEQUE_SIZE
    canvas.setStrokeColor(GREY)
    canvas.rect(15, 25, width - 30, height - 40)
    draw_text(canvas, 30, height - 45, truth.issuer, 18, True, BLUE)
    draw_text(canvas, 30, height - 62, f"IFSC: {truth.ifsc}", 10)
    draw_text(canvas, width - 180, height - 45, f"Cheque No. {truth.document_number}", 11)
    draw_text(canvas, width - 180, height - 65, "Date: ____________", 11)
    draw_text(canvas, 30, height - 105, "Pay ______________________________________  or bearer", 11)
    draw_text(canvas, 30, height - 135, "Rupees ____________________________________", 11)
    draw_text(canvas, 30, height - 175, f"A/c No. {truth.account_number}", 13, True)
    draw_text(canvas, 30, 55, "Account holder:", 9, colour=GREY)
    draw_text(canvas, 30, 40, truth.name, 12, True)
    canvas.saveState()
    canvas.setStrokeColor(INK)
    canvas.setLineWidth(1.5)
    canvas.line(285, 45, 500, 165)
    canvas.line(315, 35, 530, 155)
    canvas.translate(410, 95)
    canvas.rotate(28)
    draw_text(canvas, 0, 0, "CANCELLED", 30, True, centre=True)
    canvas.restoreState()


def draw_certificate(canvas, doc, template, rows):
    middle = PAGE_WIDTH / 2
    canvas.setStrokeColor(BLUE)
    canvas.setLineWidth(3)
    canvas.rect(30, 30, PAGE_WIDTH - 60, PAGE_HEIGHT - 60)
    canvas.setLineWidth(1)
    canvas.rect(40, 40, PAGE_WIDTH - 80, PAGE_HEIGHT - 80)
    draw_text(canvas, middle, 760, doc.truth.issuer, 16, True, BLUE, centre=True)
    draw_text(canvas, middle, 710, template["title"], 15, True, centre=True)
    y = draw_paragraph(canvas, 80, 665, template["body"], PAGE_WIDTH - 160) - 25
    for label, value in rows:
        draw_text(canvas, middle, y, label, 10, colour=GREY, centre=True)
        draw_text(canvas, middle, y - 19, value, 14, True, centre=True)
        y -= 52
    draw_stamp_and_signature(canvas, doc, 95)


def draw_letter(canvas, doc, template, rows):
    truth = doc.truth
    # A letter comes from whoever wrote it; agreements and declarations have no issuer.
    heading = truth.issuer or truth.name
    canvas.setFillColor(BLUE)
    canvas.rect(0, PAGE_HEIGHT - 20, PAGE_WIDTH, 20, fill=1, stroke=0)
    draw_text(canvas, 60, 775, heading, 17, True, BLUE)
    canvas.setStrokeColor(GREY)
    canvas.line(60, 760, PAGE_WIDTH - 60, 760)
    draw_text(canvas, 60, 720, template["title"], 14, True)
    y = draw_paragraph(canvas, 60, 690, template["body"], PAGE_WIDTH - 120) - 20
    for label, value in rows:
        draw_text(canvas, 60, y, f"{label}:", 11, colour=GREY)
        y = draw_paragraph(canvas, 230, y, value, PAGE_WIDTH - 290) - 6
    if doc.footnote:
        y = draw_paragraph(canvas, 60, y - 20, doc.footnote, PAGE_WIDTH - 120)
    draw_stamp_and_signature(canvas, doc, y - 90)


def draw_table(canvas, doc, template, rows):
    canvas.setFillColor(HexColor("#eeeeee"))
    canvas.rect(40, 735, PAGE_WIDTH - 80, 70, fill=1, stroke=0)
    draw_text(canvas, 55, 782, doc.truth.issuer, 11, colour=GREY)
    draw_text(canvas, 55, 752, template["title"], 16, True)
    y = 710
    canvas.setStrokeColor(GREY)
    for label, value in rows:
        canvas.rect(40, y - 30, 200, 30)
        canvas.rect(240, y - 30, PAGE_WIDTH - 280, 30)
        draw_text(canvas, 48, y - 19, label, 10, colour=GREY)
        draw_text(canvas, 248, y - 19, value, 11, True)
        y -= 30
    y = draw_paragraph(canvas, 40, y - 30, template.get("body", ""), PAGE_WIDTH - 80)
    draw_stamp_and_signature(canvas, doc, y - 100)


LAYOUTS = {
    "card": (draw_card, CARD_SIZE),
    "cheque": (draw_cheque, CHEQUE_SIZE),
    "certificate": (draw_certificate, A4),
    "letter": (draw_letter, A4),
    "table": (draw_table, A4),
}


def draw_document(doc: SampleDoc, path: Path) -> Path:
    template = TEMPLATES[doc.doc_type]
    draw_layout, size = LAYOUTS[template["layout"]]
    path.parent.mkdir(parents=True, exist_ok=True)
    # invariant: the same input gives byte-identical files, so unchanged files can be reused.
    if doc.picture:
        size = A4
    canvas = Canvas(str(path), pagesize=size, invariant=1, pageCompression=0)
    if doc.picture:
        canvas.drawImage(str(doc.picture), 0, 0, *size)
    else:
        draw_layout(canvas, doc, template, build_rows(doc, template))
    draw_sample_mark(canvas, *size)
    canvas.save()
    return path


def build_all(out_dir=OUTPUT_DIR, today: date | None = None) -> dict[str, list[Path]]:
    """Draws every scenario's files into out_dir/<scenario id>/ and returns their paths."""
    today = today or date.today()
    built = {}
    for scenario in SCENARIOS:
        docs = scenario.documents(today)
        if scenario.replacement:
            docs.append(scenario.replacement(today))
        folder = Path(out_dir) / scenario.id
        built[scenario.id] = [draw_document(doc, folder / doc.filename) for doc in docs]
    return built


if __name__ == "__main__":
    total = sum(len(paths) for paths in build_all().values())
    print(f"Wrote {total} files to {OUTPUT_DIR}")
