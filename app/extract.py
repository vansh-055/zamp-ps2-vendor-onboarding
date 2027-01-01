"""Turns the OCR's text into DocumentFields, with plain rules.

Pure functions: no files, no AI. The rules are never told what the vendor typed or what
the file was uploaded as. A value that cannot be found is left empty and named in the
notes; it is never guessed. Text in a document is only data.

Stamps and signatures are not text, so app/marks.py looks for those.
"""

import re
from datetime import date

from app.models import DocumentFields, Owner
from app.ocr import Item, Page

# ---------- what each kind of document is called ----------

# Looked for in the headings near the top of the first page. Spaces and punctuation are ignored.
TITLES = {
    "pan_card": ["permanent account number card", "income tax department"],
    "gst_certificate": ["gst registration certificate", "gst reg 06",
                        "goods and services tax registration certificate"],
    "bank_letter": ["bank account confirmation", "account confirmation letter",
                    "bank confirmation letter"],
    "cancelled_cheque": ["cancelled cheque", "cheque no", "or bearer"],
    "incorporation_certificate": ["certificate of incorporation"],
    "partnership_deed": ["partnership deed", "deed of partnership"],
    "udyam_certificate": ["udyam registration certificate", "udyam msme"],
    "drug_licence": ["drug licence", "drug license"],
    "dealer_authorisation": ["dealer authorisation", "dealer authorization",
                             "dealership authorisation", "dealership certificate"],
    "factory_licence": ["factory licence", "factory license"],
    "quality_certificate": ["quality management system", "iso 9001", "as9100", "nadcap"],
    "security_certificate": ["information security", "iso 27001", "iso iec 27001"],
    "ownership_declaration": ["beneficial ownership", "ownership declaration",
                              "declaration of ownership"],
    "competent_authority_registration": ["competent authority registration"],
    "nda": ["non disclosure agreement", "confidentiality agreement"],
    "contract": ["services agreement", "service agreement", "master agreement",
                 "supply agreement", "supply contract"],
    "pf_registration": ["provident fund registration", "employees provident fund"],
    "esi_registration": ["employees state insurance"],
    "labour_licence": ["labour licence", "labour license"],
    "insurance": ["insurance policy", "policy schedule"],
}

# ---------- what each value is called ----------

NAME_LABELS = {
    "pan_card": ["name"],
    "cancelled_cheque": ["account holder", "a/c holder", "account name"],
    "gst_certificate": ["legal name of business", "legal name"],
    "bank_letter": ["name of account holder", "account holder name", "account holder",
                    "account name", "a/c holder", "customer name", "beneficiary name"],
    "incorporation_certificate": ["company name", "name of the company", "name of company"],
    "partnership_deed": ["name of the firm", "name of firm", "firm name"],
    "udyam_certificate": ["name of enterprise", "name of the enterprise"],
    "drug_licence": ["name of licensee", "licensee", "licence holder"],
    "dealer_authorisation": ["authorised dealer", "authorized dealer", "name of dealer",
                             "dealer name"],
    "factory_licence": ["name of occupier", "occupier"],
    "quality_certificate": ["awarded to", "certificate holder", "issued to"],
    "security_certificate": ["awarded to", "certificate holder", "issued to"],
    "ownership_declaration": ["declaring company", "name of company", "company name"],
    "competent_authority_registration": ["registered bidder", "name of bidder", "bidder"],
    "nda": ["supplier name", "name of supplier", "supplier"],
    "contract": ["supplier name", "name of supplier", "supplier", "service provider"],
    "pf_registration": ["name of establishment", "establishment name", "establishment"],
    "esi_registration": ["name of employer", "employer"],
    "labour_licence": ["name of contractor", "contractor"],
    "insurance": ["name of insured", "insured name", "insured", "policy holder"],
}

NUMBER_LABELS = {
    "cancelled_cheque": ["cheque number", "cheque no"],
    "bank_letter": ["our reference", "reference number", "reference no", "reference", "ref no"],
    "incorporation_certificate": ["company identification number",
                                  "corporate identity number", "cin"],
    "partnership_deed": ["deed number", "deed no"],
    "udyam_certificate": ["udyam registration number", "udyam registration no"],
    "drug_licence": ["licence number", "licence no", "license number", "license no"],
    "factory_licence": ["licence number", "licence no", "license number", "license no"],
    "labour_licence": ["licence number", "licence no", "license number", "license no"],
    "dealer_authorisation": ["authorisation number", "authorisation no", "authorization number",
                             "authorization no", "reference number", "ref no"],
    "quality_certificate": ["certificate number", "certificate no"],
    "security_certificate": ["certificate number", "certificate no"],
    "ownership_declaration": ["reference number", "reference no", "reference", "ref no"],
    "competent_authority_registration": ["registration number", "registration no"],
    "nda": ["agreement number", "agreement no"],
    "contract": ["agreement number", "agreement no", "contract number", "contract no"],
    "pf_registration": ["pf establishment code", "establishment code"],
    "esi_registration": ["employer code", "employer's code"],
    "insurance": ["policy number", "policy no"],
}

PAN_LABELS = ["permanent account number (pan)", "permanent account number", "pan number",
              "pan no", "pan"]
GSTIN_LABELS = ["gstin/uin", "gstin", "gst number", "gst no", "gst registration number"]
ACCOUNT_LABELS = ["account number", "account no", "a/c number", "a/c no", "acct no"]
IFSC_LABELS = ["rtgs/neft ifsc code", "rtgs / neft ifsc code", "rtgs/neft ifsc", "ifsc code", "ifs code",
               "ifsc"]
ISSUE_LABELS = ["date of issue of certificate", "date of issue", "date of registration",
                "date of incorporation", "date of agreement", "date of deed", "date of coverage",
                "date of declaration", "policy start date", "issue date", "issued on", "dated",
                "date"]
EXPIRY_LABELS = ["valid until", "valid upto", "valid up to", "valid till", "validity upto",
                 "date of expiry", "expiry date", "policy end date", "expires on"]
OWNER_LABELS = ["beneficial owner", "shareholder", "owner"]

# these never name an outside body as their issuer
SELF_MADE = {"nda", "contract", "partnership_deed", "ownership_declaration"}
# words that show a heading is the body that issued the document
ISSUER_WORDS = r"\b(government|govt|office|department|bank|registrar|registry|bureau|authority" \
               r"|committee|commissioner|inspectorate|insurance|organisation)\b"
# types that normally show an expiry date, so a missing one is worth noting
EXPIRING = {"drug_licence", "factory_licence", "labour_licence", "quality_certificate",
            "security_certificate", "insurance", "dealer_authorisation"}

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
PAN_PATTERN = r"[A-Z]{5}[0-9]{4}[A-Z]"
GSTIN_PATTERN = r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]"
# what each position must be: L a letter, D a digit, * either, anything else exactly that
PAN_SHAPE = "LLLLLDDDDL"
GSTIN_SHAPE = "DDLLLLLDDDDL*Z*"
IFSC_SHAPE = "LLLL0******"
# characters the OCR mixes up, used only where the shape says which kind belongs there
TO_DIGIT = {"O": "0", "I": "1", "S": "5", "B": "8"}
TO_LETTER = {digit: letter for letter, digit in TO_DIGIT.items()}


# ---------- where things are on the page ----------

def is_diagonal(item: Item) -> bool:
    """A watermark or a word written across the page."""
    return 10 < item.rotation % 90 < 80


def is_blot(item: Item) -> bool:
    """The OCR "reading" a scribble or a logo as a few letters: very large, or unsure."""
    if item.confidence is None:
        return False
    return (item.height > 45 and len(item.text) <= 5) or (item.confidence < 0.7
                                                          and len(item.text) <= 8)


def text_extent(page: Page) -> tuple[float, float]:
    """Where the writing starts and ends, top to bottom. A photo may have wide margins."""
    if not page.items:
        return 0, page.height
    return min(i.y for i in page.items), max(i.y + i.height for i in page.items)


def clean_pages(pages: list[Page]) -> list[Page]:
    return [Page(page.width, page.height,
                 sorted((i for i in page.items if not is_diagonal(i) and not is_blot(i)),
                        key=lambda i: (i.y, i.x)))
            for page in pages]


def centre(item: Item) -> tuple[float, float]:
    return item.x + item.width / 2, item.y + item.height / 2


def right_of(label: Item, items: list[Item]) -> list[Item]:
    """Items on the same line, to the right. The allowance grows with distance for tilted scans."""
    found = []
    for item in items:
        gap = item.x - label.x
        allowed = 0.6 * min(item.height, label.height) + 0.035 * gap
        if item is not label and item.x >= label.x + label.width - 3 \
                and abs(centre(item)[1] - centre(label)[1]) <= allowed:
            found.append(item)
    return sorted(found, key=lambda i: i.x)


def below(label: Item, items: list[Item]) -> list[Item]:
    """Items just under the label, lined up with its left edge or its middle."""
    found = [item for item in items
             if centre(item)[1] > centre(label)[1] + 0.5 * label.height
             and item.y - (label.y + label.height) <= max(22, 1.8 * label.height)
             and (abs(item.x - label.x) <= max(15, 1.2 * label.height)
                  or abs(centre(item)[0] - centre(label)[0]) <= max(30, 2.5 * label.height))]
    return sorted(found, key=lambda i: i.y)


def after_label(text: str, label: str) -> tuple[str, str] | None:
    """(separator, rest) if the text starts with this label, else None."""
    text = re.sub(r"^\s*\d{1,2}\s*[.)]\s*", "", text)  # the "1." of a numbered form
    pattern = r"\s*".join(re.escape(word) for word in label.split()) + r"(?![a-z0-9])"
    found = re.match(pattern, text, re.IGNORECASE)
    if not found:
        return ("", "") if misread(text, label) else None
    rest = text[found.end():]
    value = rest.lstrip(" \t:.-–")
    return rest[:len(rest) - len(value)], value.strip()


def misread(text: str, label: str) -> bool:
    """The whole line is a longish label with one letter read wrongly ("Employen")."""
    text, label = squash(text), squash(label)
    return (len(label) >= 8 and len(text) == len(label)
            and sum(a != b for a, b in zip(text, label)) == 1)


def find_value(pages: list[Page], labels: list[str], parse, needs_colon=False):
    """The first value next to or under one of the labels that parse() accepts.

    needs_colon: free text such as a name is only taken from the label's own line after
    a colon, so "Name of enterprise" is not read as the name "of enterprise".
    """
    for label in labels:
        for page in pages:
            for item in page.items:
                matched = after_label(item.text, label)
                if matched is None:
                    continue
                separator, rest = matched
                if rest:
                    if needs_colon and ":" not in separator:
                        continue
                    candidates = [rest]
                else:
                    nearby = right_of(item, page.items)[:1] + below(item, page.items)[:1]
                    candidates = [other.text for other in nearby]
                for candidate in candidates:
                    value = parse(candidate.strip())
                    if value is not None:
                        return value
    return None


# ---------- reading one value ----------

def fix_shape(code: str, shape: str) -> str | None:
    """The code if it has this shape, after correcting look-alike characters. Else None."""
    if len(code) != len(shape):
        return None
    fixed = []
    for character, kind in zip(code, shape):
        if kind == "D":
            character = TO_DIGIT.get(character, character)
            good = character in "0123456789"
        elif kind == "L":
            character = TO_LETTER.get(character, character)
            good = "A" <= character <= "Z"
        elif kind == "*":
            good = character.isascii() and character.isalnum()
        else:
            if TO_DIGIT.get(character) == kind:
                character = kind
            good = character == kind
        if not good:
            return None
        fixed.append(character)
    return "".join(fixed)


def code_parser(shape: str, corrections: list[str], name: str):
    def parse(text: str) -> str | None:
        words = text.split()
        if not words:
            return None
        printed = words[0].strip(".,;:").upper()
        fixed = fix_shape(printed, shape)
        if fixed and fixed != printed:
            corrections.append(f"{name} read as {printed} and corrected to {fixed}")
        return fixed
    return parse


def account_parser(corrections: list[str]):
    def parse(text: str) -> str | None:
        found = re.match(r"[0-9OISB][0-9OISB \-]{7,28}(?![0-9A-Za-z])", text)
        if not found:
            return None
        printed = re.sub(r"[ \-]", "", found.group())
        fixed = fix_shape(printed, "D" * len(printed))
        # mostly real digits, or it was never a number
        if not fixed or not 9 <= len(fixed) <= 18 or sum(c.isdigit() for c in printed) < 7:
            return None
        if fixed != printed:
            corrections.append(f"account number read as {printed} and corrected")
        return fixed
    return parse


def parse_name(text: str) -> str | None:
    text = text.strip(" :-")
    if len(text) < 3 or not re.search(r"[A-Za-z]{2}", text):
        return None
    return text


def parse_number(text: str) -> str | None:
    """A certificate or reference number. Never a PAN, a GSTIN or a date."""
    text = text.strip(" .:")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/\-. ]{1,39}", text) or not re.search(r"\d", text):
        return None
    compact = re.sub(r"[ \-/.]", "", text).upper()
    if re.fullmatch(PAN_PATTERN, compact) or re.fullmatch(GSTIN_PATTERN, compact) or parse_date(text):
        return None
    return text


def make_date(year, month, day) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def parse_date(text: str) -> date | None:
    """A date at the start of the text. Numbers are day first, as written in India."""
    text = text.strip().lower()
    found = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if found:
        return make_date(*found.groups())
    found = re.match(r"(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{4})", text)
    if found:
        day, month, year = found.groups()
        return make_date(year, month, day)
    found = re.match(r"(\d{1,2})(?:st|nd|rd|th)?[\s\-]*" + MONTH + r"[\s,\-]*(\d{4})", text)
    if found:
        day, month, year = found.groups()
        return make_date(year, MONTHS.index(month) + 1, day)
    found = re.match(MONTH + r"\s*(\d{1,2})(?:st|nd|rd|th)?\s*,\s*(\d{4})", text)
    if found:
        month, day, year = found.groups()
        return make_date(year, MONTHS.index(month) + 1, day)
    return None


def parse_standard(text: str) -> str | None:
    """'ISO/IEC 27001:2022' -> 'ISO 27001', 'AS9100D' -> 'AS9100'."""
    text = text.upper()
    if re.match(r"AS\s?9100", text):
        return "AS9100"
    if text.startswith("NADCAP"):
        return "NADCAP"
    found = re.match(r"ISO\s*(?:/\s*IEC)?\s*(\d{4,5})", text)
    return f"ISO {found.group(1)}" if found else None


# ---------- the parts of a document ----------

def squash(text: str) -> str:
    """Only letters and digits, in lower case."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def find_title(page: Page) -> tuple[str, Item | None]:
    """(type of document, the heading that says so), from the topmost heading that names one."""
    top, bottom = text_extent(page)
    for item in page.items:
        words = squash(item.text)
        if item.y > top + 0.6 * (bottom - top) or len(words) > 70:
            continue  # low down or long: a sentence, not a heading
        found = [(len(squash(title)), doc_type) for doc_type, titles in TITLES.items()
                 for title in titles if squash(title) in words]
        if found:
            return max(found)[1], item
    return guess_type(page), None


def guess_type(page: Page) -> str:
    """For real documents whose heading is missing or unreadable."""
    text = squash(" ".join(item.text for item in page.items))
    if "goodsandservicestax" in text and "registrationcertificate" in text:
        return "gst_certificate"
    if "permanentaccountnumber" in text and any(re.fullmatch(PAN_PATTERN, word)
                                                for item in page.items for word in item.text.split()):
        return "pan_card"
    return "cancelled_cheque" if looks_like_a_cheque(page) else "other"


def looks_like_a_cheque(page: Page) -> bool:
    """A cheque has no title, and "CANCELLED" written by hand may not be readable."""
    lines = [item.text.strip().lower() for item in page.items]
    text = " ".join(lines)
    only_on_cheques = [any(re.match(r"pay(\b|_)", line) for line in lines),
                       "or bearer" in text or "orbearer" in text,
                       any(line.startswith("rupees") for line in lines),
                       "please sign above" in text,
                       bool(re.search(r"valid for (3|three) months", text))]
    also_on_cheques = [bool(re.search(r"\bifsc?\b|ifs code", text)),
                       bool(re.search(r"a/c\.? ?no|account no", text))]
    return any(only_on_cheques) and sum(only_on_cheques + also_on_cheques) >= 2


def find_issuer(page: Page, doc_type: str, title: Item | None) -> str | None:
    """The body named above the title."""
    if title is None or doc_type in SELF_MADE:
        return None
    above = [item for item in page.items if item is not title and item.y <= title.y + 5]
    for item in above:
        if re.search(ISSUER_WORDS, item.text, re.IGNORECASE):
            return item.text.strip()
    for item in above:  # for example a maker's name heading its own letter
        if len(item.text.split()) >= 2 and parse_name(item.text) and ":" not in item.text:
            return item.text.strip()
    return None


def only_one(pages: list[Page], pattern: str) -> str | None:
    """The single whole word of this format in the document. None if there are several."""
    found = {word for page in pages for item in page.items for word in item.text.split()
             if re.fullmatch(pattern, word)}
    return found.pop() if len(found) == 1 else None


def find_expiry(pages: list[Page]) -> date | None:
    expiry = find_value(pages, EXPIRY_LABELS, parse_date)
    if expiry:
        return expiry
    # "Period of Validity  From 01/06/2024  To 31/05/2027"
    for page in pages:
        for item in page.items:
            if after_label(item.text, "period of validity"):
                line = " ".join([item.text] + [i.text for i in right_of(item, page.items)])
                found = re.search(r"\bto\b\s*:?\s*(.+)", line, re.IGNORECASE)
                return parse_date(found.group(1)) if found else None
    return None


def find_owners(pages: list[Page]) -> list[Owner]:
    """Lines such as "Owner:  Asha Rao, India, 60% share"."""
    owners = []
    for page in pages:
        for item in page.items:
            for label in OWNER_LABELS:
                matched = after_label(item.text, label)
                if matched is None:
                    continue
                line = " ".join([matched[1]] + [i.text for i in right_of(item, page.items)]).strip()
                found = re.match(r"([^,]+),\s*([A-Za-z .]+?),\s*(\d{1,3}(?:\.\d+)?)\s*%", line)
                if found:
                    name, country, percent = found.groups()
                    owners.append(Owner(name=name.strip(), country=country.strip(),
                                        percent=float(percent)))
                break
    return owners


def is_readable(pages: list[Page]) -> bool:
    text = "".join(squash(item.text) for page in pages for item in page.items)
    return len(text) >= 20


# ---------- PAN cards ----------

PAN_CARD_WORDS = ["income tax", "department", "govt", "government", "india", "permanent",
                  "account", "number", "card", "signature", "name", "father", "mother", "date",
                  "birth", "incorporation", "formation", "male", "female", "sample"]


def english_label(text: str) -> str:
    """The English half of a bilingual label: "... / Father's Name" -> "Father's Name"."""
    parts = text.split("/")
    if len(parts) > 1 and re.match(r"\s*[A-Za-z]{2}", parts[-1]):
        return parts[-1].strip()
    return text.strip()


def is_name_label(text: str) -> bool:
    """"Name", or the small print "/ Name" on a card with one letter read wrongly ("/ Nams")."""
    label = english_label(text).lower().strip(" :")
    # the Hindi half can come out as junk in front, without the "/"
    if label == "name" or re.fullmatch(r"[^a-z]*\S{0,6}\s+name", label):
        return True
    return "/" in text and len(label) == 4 and sum(a != b for a, b in zip(label, "name")) == 1


def is_person_or_firm(text: str) -> bool:
    """Could this line be a name printed on a PAN card?"""
    words = re.findall(r"[a-z]+", text.lower())
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z .&'()\-]{2,}", text.strip())) \
        and not any(word in PAN_CARD_WORDS for word in words)


def wrapped_part(value: Item, page: Page, father_lines: list) -> str:
    """A long name can run onto a second line. It is taken only when that line is also a name in
    capitals: the father's label and the father's name never are."""
    for line in below(value, page.items)[:1]:
        if line not in father_lines and line.text.isupper() and is_person_or_firm(line.text) \
                and not is_name_label(line.text):
            return " " + line.text.strip()
    return ""


DATE_ON_CARD = re.compile(r"\b\d{1,2}\s*[/\-.]\s*\d{1,2}\s*[/\-.]\s*\d{4}\b")


def pan_card_date(page: Page) -> date | None:
    """The date of birth (a person) or of incorporation (a firm) printed on a PAN card."""
    found = []
    for item in page.items:
        match = DATE_ON_CARD.search(item.text)
        parsed = parse_date(match.group(0)) if match else None
        if parsed:
            found.append((item, parsed))
    if len(found) == 1:
        return found[0][1]
    for item in page.items:  # several dates: the one under or beside the birth / incorporation label
        if re.search(r"birth|incorporation|formation", item.text, re.IGNORECASE):
            near = below(item, page.items)
            for other, parsed in found:
                if other is item or other in near:
                    return parsed
    return None


def pan_holder_name(page: Page, pan: str | None) -> str | None:
    """The holder's name, never the father's.

    Newer cards label it "Name". Older cards have no labels: header, holder's name,
    father's name, date of birth. Without a label the name is only taken when both of
    those names (or, for a business, its one name) are clearly there.
    """
    father_lines = []
    for item in page.items:
        label = english_label(item.text).lower().strip(" :")
        if "father" in label or "mother" in label:
            father_lines += below(item, page.items)[:1]
    for item in page.items:
        if is_name_label(item.text):
            for value in below(item, page.items)[:1]:
                if value not in father_lines and parse_name(value.text) \
                        and not value.text.rstrip().endswith(("name", "Name")):
                    return value.text.strip() + wrapped_part(value, page, father_lines)

    # no usable label: the lines in capitals between the header and the date
    header = [i for i in page.items if re.search(r"income\s*tax|govt|permanent", i.text, re.IGNORECASE)]
    if not header:
        return None
    start = min(i.y + 0.5 * i.height for i in header)
    dates = [i.y for i in page.items if i.y > start and re.search(r"\d{2}[/\-]\d{2}[/\-]\d{4}", i.text)]
    if not dates:
        return None
    names = [i for i in page.items if start < i.y < min(dates) - 2 and i not in father_lines
             and i.text.isupper() and is_person_or_firm(i.text)]
    a_person = pan is None or pan[3] == "P"
    if not a_person and len(names) == 2 and wrapped_part(names[0], page, father_lines).strip() == names[1].text.strip():
        return names[0].text.strip() + " " + names[1].text.strip()  # a firm's long name on two lines
    if len(names) == (2 if a_person else 1) or (a_person and father_lines and len(names) == 1):
        return names[0].text.strip()
    return None


# ---------- cheques ----------

NOT_A_HOLDER = r"bank|branch|sign|bearer|rupees|valid|payable|ifsc|a/c|account|only|cancel"


def cheque_holder_name(page: Page) -> str | None:
    """Printed near where the holder signs: "For ADITYA ENTERPRISES", or above "Please sign above"."""
    for item in page.items:
        found = re.match(r"(?:for|For|FOR)\s+(?:M/[Ss]\.?\s*)?([A-Z][A-Z0-9 .&'\-]{2,})$", item.text.strip())
        if found and not re.search(NOT_A_HOLDER, found.group(1), re.IGNORECASE):
            return found.group(1).strip()
    for item in page.items:
        if re.search(r"please sign|sign above|proprietor|signator", item.text, re.IGNORECASE):
            above = [other for other in page.items
                     if 0 < item.y - other.y <= 6 * item.height
                     and abs(centre(other)[0] - centre(item)[0]) <= max(other.width, item.width)
                     and other.text.isupper() and parse_name(other.text)
                     and not re.search(NOT_A_HOLDER + r"|\d", other.text, re.IGNORECASE)]
            if above:
                return max(above, key=lambda other: other.y).text.strip()
    return None


def cheque_bank(page: Page) -> str | None:
    for item in page.items:
        if re.search(r"\bbank\b", item.text, re.IGNORECASE):
            return item.text.strip()
    return None


def cheque_ifsc(page: Page, corrections: list[str]) -> str | None:
    """An IFSC in the middle of a line, or standing alone."""
    parse = code_parser(IFSC_SHAPE, corrections, "IFSC")
    for item in page.items:
        found = re.search(r"\bIFS(?:C)?(?:\s*CODE)?\W*([A-Z0-9]{11})\b", item.text, re.IGNORECASE)
        if found and parse(found.group(1)):
            return parse(found.group(1))
    return only_one([page], r"[A-Z]{4}0[A-Z0-9]{6}")


def cheque_account(page: Page) -> str | None:
    """A bare 9 to 18 digit number, as printed in the account box.

    Never from the MICR line at the bottom, and only if there is exactly one such number.
    """
    for item in page.items:
        found = re.search(r"a/c\.?\s*(?:no\.?)?\s*[:\-]?\s*(\d{9,18})\b", item.text, re.IGNORECASE)
        if found:
            return found.group(1)
    top, bottom = text_extent(page)
    near_micr = [other for item in page.items if "micr" in item.text.lower()
                 for other in [item] + right_of(item, page.items)[:1] + below(item, page.items)[:1]]
    found = {re.sub(r" ", "", item.text.strip()) for item in page.items
             if item not in near_micr and item.y < top + 0.78 * (bottom - top)
             and re.fullmatch(r"\d[\d ]{7,22}\d", item.text.strip())}
    found = {number for number in found if 9 <= len(number) <= 18}
    return found.pop() if len(found) == 1 else None


# ---------- boxes an organisation added ----------

def printed_text(text: str) -> str | None:
    """Whatever is printed, as it is. Characters are not corrected."""
    text = text.strip(" \t:.-–")
    return text[:200] if any(c.isalnum() for c in text) else None


def printed_number(text: str) -> str | None:
    """A value with a digit in it: safe to take from the label's own line without a colon."""
    return printed_text(text) if any(c.isdigit() for c in text) else None


def find_labelled(pages: list[Page], label: str) -> str | None:
    """The value printed beside or under a label the organisation typed."""
    label = label.strip(" :.-–")
    if not squash(label) and not any(c.isalnum() for c in label):
        return None
    return (find_value(pages, [label], printed_text, needs_colon=True)
            or find_value(pages, [label], printed_number))


def title_in_text(pages: list[Page], title: str) -> bool:
    """Is the document's name printed anywhere on it? Case and spacing are ignored."""
    def joined(text):
        return "".join(text.casefold().split())
    return joined(title) in joined("".join(item.text for page in pages for item in page.items))


# ---------- the whole document ----------

def extract(raw_pages: list[Page], labels=(), title: str | None = None) -> DocumentFields:
    """labels: printed labels to look for. title: the name of a document the organisation added."""
    fields = extract_known(raw_pages)
    pages = clean_pages(raw_pages)
    fields.labelled = {label: find_labelled(pages, label) if fields.readable else None
                       for label in labels}
    if title:
        fields.title_sought = title
        fields.title_seen = fields.readable and title_in_text(pages, title)
        if fields.readable:
            fields.notes = None  # the notes are about the built-in kinds of document
    return fields


def extract_known(raw_pages: list[Page]) -> DocumentFields:
    """The fields the built-in checks use."""
    pages = clean_pages(raw_pages)
    if not pages or not is_readable(pages):
        return DocumentFields(seen_type="other", readable=False,
                              notes="Almost no text could be read.")
    doc_type, title = find_title(pages[0])
    corrections: list[str] = []
    fields = DocumentFields(seen_type=doc_type, readable=True)

    fields.name = find_value(pages, NAME_LABELS.get(doc_type, []), parse_name, needs_colon=True)
    fields.issuer = find_issuer(pages[0], doc_type, title)
    fields.pan = find_value(pages, PAN_LABELS, code_parser(PAN_SHAPE, corrections, "PAN"))
    gstin_labels = GSTIN_LABELS + (["registration number"] if doc_type == "gst_certificate" else [])
    fields.gstin = find_value(pages, gstin_labels, code_parser(GSTIN_SHAPE, corrections, "GSTIN"))
    # on the card or certificate itself, the number may stand alone without a label
    if doc_type == "pan_card" and not fields.pan:
        fields.pan = only_one(pages, PAN_PATTERN)
    if doc_type == "gst_certificate" and not fields.gstin:
        fields.gstin = only_one(pages, GSTIN_PATTERN)
    fields.account_number = find_value(pages, ACCOUNT_LABELS, account_parser(corrections))
    fields.ifsc = find_value(pages, IFSC_LABELS, code_parser(IFSC_SHAPE, corrections, "IFSC"))

    if doc_type == "pan_card":
        fields.name = pan_holder_name(pages[0], fields.pan)
        fields.pan_date = pan_card_date(pages[0])
    if doc_type == "cancelled_cheque":
        fields.name = fields.name or cheque_holder_name(pages[0])
        fields.issuer = cheque_bank(pages[0]) or fields.issuer
        fields.ifsc = fields.ifsc or cheque_ifsc(pages[0], corrections)
        fields.account_number = fields.account_number or cheque_account(pages[0])

    number = find_value(pages, NUMBER_LABELS.get(doc_type, []), parse_number)
    if number and re.sub(r"[ \-]", "", number) != fields.account_number:
        fields.document_number = number
    if doc_type not in ("pan_card", "cancelled_cheque"):
        fields.issue_date = find_value(pages, ISSUE_LABELS, parse_date)
        fields.expiry_date = find_expiry(pages)
    if doc_type in ("quality_certificate", "security_certificate"):
        fields.standard = find_value(pages, ["standard"], parse_standard)
    if doc_type in ("ownership_declaration", "competent_authority_registration"):
        fields.owners = find_owners(pages)

    fields.notes = write_notes(fields, corrections)
    return fields


def write_notes(fields: DocumentFields, corrections: list[str]) -> str | None:
    """What was corrected, and what should be there but was not found."""
    doc_type = fields.seen_type
    if doc_type == "other":
        return "The title was not recognised, so the kind of document is not known."
    expected = ["name"]
    expected += {"pan_card": ["pan"], "gst_certificate": ["gstin"],
                 "bank_letter": ["account_number", "ifsc"],
                 "cancelled_cheque": ["account_number", "ifsc"],
                 "ownership_declaration": ["owners"]}.get(doc_type, [])
    if doc_type not in ("pan_card", "cancelled_cheque"):
        expected.append("issue_date")
    if doc_type in EXPIRING:
        expected.append("expiry_date")
    if doc_type in ("quality_certificate", "security_certificate"):
        expected.append("standard")
    missing = [name.replace("_", " ") for name in expected if not getattr(fields, name)]
    notes = list(dict.fromkeys(corrections))
    if missing:
        notes.append("not found: " + ", ".join(missing))
    return "; ".join(notes) or None
