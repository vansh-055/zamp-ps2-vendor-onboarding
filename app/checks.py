"""One function per check, plus the list of checks. Pure code: no AI, database or clock.

Every check takes a Context and returns a list of CheckResult (one per document
when the check covers several). Missing data gives "skipped", never "passed".
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from unicodedata import category

from app.extract import parse_date
from app.models import CheckResult, KnownVendor, ReadDocument, VendorForm
from app.settings import DocumentRule, OrgSettings

BANK_TYPES = ["bank_letter", "cancelled_cheque"]
CERTIFICATE_TYPES = ["quality_certificate", "security_certificate"]
HOLDER_LETTERS = {
    "proprietorship": "P",
    "partnership": "F",
    "llp": "F",
    "private_limited": "C",
    "public_limited": "C",
}
SIMILAR_NAME_SCORE = 0.85

DOCUMENT_NAMES = {
    "pan_card": "PAN card",
    "gst_certificate": "GST registration certificate",
    "bank_proof": "bank proof (cancelled cheque or bank letter)",
    "bank_letter": "bank letter",
    "cancelled_cheque": "cancelled cheque",
    "incorporation_certificate": "certificate of incorporation",
    "partnership_deed": "partnership deed",
    "udyam_certificate": "Udyam (MSME) certificate",
    "drug_licence": "drug licence",
    "dealer_authorisation": "dealer authorisation from the manufacturer",
    "factory_licence": "factory licence",
    "quality_certificate": "quality certificate",
    "ownership_declaration": "ownership declaration",
    "competent_authority_registration": "competent authority registration",
    "nda": "non-disclosure agreement",
    "contract": "signed contract",
    "security_certificate": "information security certificate",
    "pf_registration": "PF registration",
    "esi_registration": "ESI registration",
    "labour_licence": "labour licence",
    "insurance": "insurance policy",
}

def document_names(settings: OrgSettings) -> dict[str, str]:
    """DOCUMENT_NAMES plus the documents this organisation added."""
    return {**DOCUMENT_NAMES, **{d.id: d.label for d in settings.custom_documents}}


COMPANY_PHRASES = {
    "proprietorship": "a proprietorship",
    "partnership": "a partnership",
    "llp": "an LLP",
    "private_limited": "a private limited company",
    "public_limited": "a public limited company",
}
# these titles already say which document they are about
TITLES_NAMING_DOCUMENT = ["pan_matches", "gstin_matches", "bank_details_match",
                          "bank_proof_complete", "bank_name_matches"]
PAIR_NAMES = {"pan": "PAN", "gstin": "GSTIN", "account": "account number", "ifsc": "IFSC",
              "date": "date of birth or incorporation"}

# id -> (title, kind)
CHECK_INFO = {
    "required_documents": ("Required documents", "there"),
    "document_readable": ("Document can be read", "valid"),
    "document_right_type": ("Right kind of document", "valid"),
    "pan_format": ("PAN format", "valid"),
    "pan_holder_type": ("PAN holder type", "valid"),
    "gstin_format": ("GSTIN format", "valid"),
    "ifsc_format": ("IFSC format", "valid"),
    "bank_proof_complete": ("Bank proof is accepted and complete", "valid"),
    "document_expiry": ("Document expiry", "valid"),
    "certificate_fits_work": ("Certificate fits the work", "valid"),
    "pan_matches": ("PAN matches PAN card", "match"),
    "gstin_contains_pan": ("GSTIN contains PAN", "match"),
    "gstin_matches": ("GSTIN matches GST certificate", "match"),
    "bank_details_match": ("Bank details match bank proof", "match"),
    "bank_name_matches": ("Account holder name", "match"),
    "names_match": ("Name on documents", "match"),
    "custom_field_matches": ("Box matches its document", "match"),
    "blacklist_pan": ("Blacklisted PAN", "restricted"),
    "blacklist_link": ("Links to blacklisted vendors", "restricted"),
    "duplicate_vendor": ("Already registered", "restricted"),
    "ownership": ("Ownership", "restricted"),
    "staff_relationship": ("Relationship with staff", "restricted"),
}


@dataclass
class Context:
    form: VendorForm
    documents: list[ReadDocument]
    settings: OrgSettings
    blacklist: list[KnownVendor]
    existing_vendors: list[KnownVendor]  # the caller must leave out the vendor being checked
    today: date


# ---------- building results ----------

def make_result(check_id, status, reason, **extra) -> CheckResult:
    title, kind = CHECK_INFO[check_id]
    return CheckResult(check_id=check_id, title=title, kind=kind, status=status, reason=reason, **extra)


def passed(check_id, reason, **extra):
    return make_result(check_id, "passed", reason, **extra)


def failed(check_id, outcome, reason, **extra):
    return make_result(check_id, "failed", reason, outcome=outcome, **extra)


def skipped(check_id, reason, **extra):
    return make_result(check_id, "skipped", reason, **extra)


# ---------- wording for people ----------

def plain(value: str) -> str:
    """A setting or form code as words: 'machined_parts' -> 'machined parts'."""
    special = {"llp": "LLP", "it_support": "IT support"}
    return special.get(value, value.replace("_", " "))


def show_date(value: date) -> str:
    return f"{value.day} {value:%b %Y}"


def check_label(result: CheckResult) -> str:
    """'Document expiry, drug licence'."""
    if not result.document or result.check_id in TITLES_NAMING_DOCUMENT:
        return result.title
    name = result.document_label or (
        "bank proof" if result.document == "bank_proof" else DOCUMENT_NAMES[result.document])
    return f"{result.title}, {name}"


# ---------- cleaning values ----------

def clean_code(value: str | None) -> str:
    """For PAN, GSTIN, IFSC and account numbers: no spaces or hyphens, upper case."""
    return re.sub(r"[\s\-]", "", value or "").upper()


def normalise_name(name: str | None) -> str:
    text = (name or "").lower().replace("&", " and ")
    text = re.sub(r"^\s*m\s*/\s*s\b\.?", " ", text)  # "M/s" in front of a firm's name
    text = re.sub(r"[.'’]", "", text)  # so "Pvt." and "P.V.T" become "pvt"
    words = re.sub(r"[\W_]+", " ", text).split()
    full_forms = {"pvt": "private", "ltd": "limited"}
    return "".join(full_forms.get(word, word) for word in words)


def same_name(first: str | None, second: str | None) -> bool:
    return bool(normalise_name(first)) and normalise_name(first) == normalise_name(second)


HONORIFICS = {"mr", "mrs", "ms", "miss", "shri", "sri", "smt", "shrimati", "dr", "kum", "kumari"}
CLOSE_NAME_SCORE = 0.90  # a bank holder's name this alike counts as the same person


def name_words(name: str | None) -> list[str]:
    text = re.sub(r"[.'’]", "", (name or "").lower())
    return [w for w in re.sub(r"[\W_]+", " ", text).split() if w not in HONORIFICS]


def close_person_name(first: str | None, second: str | None) -> float:
    """0 to 1: how alike two people's names are. Initials and titles are ignored, so
    'KAVITA R SHARMA' and 'Smt Kavita Sharma' score 1. Used for bank account holders only."""
    a = [w for w in name_words(first) if len(w) > 1]
    b = [w for w in name_words(second) if len(w) > 1]
    if not a or not b:
        return 0.0
    small, big = sorted((set(a), set(b)), key=len)
    if len(small) >= 2 and small <= big and len(big) - len(small) <= 1:
        return 1.0
    return SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio()


def similar_name(first: str, second: str) -> bool:
    """Loose comparison, only for spotting a blacklisted firm under a slightly new name."""
    endings = r"(private|limited|llp)+$"
    a = re.sub(endings, "", normalise_name(first))
    b = re.sub(endings, "", normalise_name(second))
    if not a or not b:
        return False
    return SequenceMatcher(None, a, b).ratio() >= SIMILAR_NAME_SCORE


def allowed_names(form: VendorForm) -> list[str]:
    # a proprietorship has no separate legal identity, so the owner's name is also right
    if form.company_type == "proprietorship" and form.owner_name:
        return [form.legal_name, form.owner_name]
    return [form.legal_name]


def last4(account: str) -> str:
    return clean_code(account)[-4:]


# ---------- finding documents ----------

def has_gst(form: VendorForm) -> bool:
    return bool(clean_code(form.gstin))


def rule_applies(rule: DocumentRule, form: VendorForm) -> bool:
    when = rule.when
    conditions = [
        when.category is None or form.category in when.category,
        when.role is None or form.role in when.role,
        when.company_type is None or form.company_type in when.company_type,
        when.msme is None or form.msme == when.msme,
        when.handles_data is None or form.handles_data == when.handles_data,
        when.has_gst is None or has_gst(form) == when.has_gst,
    ]
    return all(conditions)


def required_rules(ctx: Context) -> list[DocumentRule]:
    return [rule for rule in ctx.settings.documents if rule_applies(rule, ctx.form)]


def slot_of(document: ReadDocument) -> str:
    return "bank_proof" if document.declared_type in BANK_TYPES else document.declared_type


def uploads_for(ctx: Context, slot: str) -> list[ReadDocument]:
    return [doc for doc in ctx.documents if slot_of(doc) == slot]


def is_readable(document: ReadDocument) -> bool:
    return document.error is None and document.fields is not None and document.fields.readable


def is_custom(doc_type: str) -> bool:
    """A document the organisation added itself."""
    return doc_type.startswith("custom_")


def is_right_type(document: ReadDocument) -> bool:
    """False only when it is clearly another kind.

    An added document, or one we could not recognise ("other"), goes to a reviewer. Its details are
    still compared, so confirming what it is does not skip the other checks.
    """
    return is_custom(document.declared_type) or document.fields.seen_type in (document.declared_type, "other")


def is_usable(document: ReadDocument) -> bool:
    """Only a usable document's fields may be trusted by the other checks."""
    return is_readable(document) and is_right_type(document)


def usable_for(ctx: Context, slot: str) -> list[ReadDocument]:
    return [doc for doc in uploads_for(ctx, slot) if is_usable(doc)]


def relevant_uploads(ctx: Context) -> list[ReadDocument]:
    """Uploads this organisation cares about. Anything else is ignored and never blocks."""
    slots = {rule.type for rule in required_rules(ctx)}
    slots.update(document.id for document in ctx.settings.custom_documents)
    if ctx.settings.checks.ownership.enabled:
        slots.add("ownership_declaration")
    return [doc for doc in ctx.documents if slot_of(doc) in slots]


# ---------- is it there? ----------

def check_required_documents(ctx):
    results = [check_one_required(ctx, rule) for rule in required_rules(ctx)]
    return results + [check_one_added(ctx, d) for d in ctx.settings.custom_documents if d.required]


def check_one_added(ctx, added):
    """A required document the organisation added itself."""
    extra = {"document": added.id, "document_label": added.label}
    if usable_for(ctx, added.id):
        return passed("required_documents", f"{added.label} received", **extra)
    if uploads_for(ctx, added.id):
        return skipped("required_documents", f"{added.label} was uploaded but cannot be used", **extra)
    return failed("required_documents", "fix", f"{added.label} is missing",
                  vendor_problem=f"We have not received your {added.label}.",
                  vendor_request=f"Upload your {added.label}.", **extra)


def check_one_required(ctx, rule):
    name = DOCUMENT_NAMES[rule.type]
    if usable_for(ctx, rule.type):
        return passed("required_documents", f"{name} received", document=rule.type)
    if uploads_for(ctx, rule.type):
        # not passed, and no second request: the readable / right type check reports it
        return skipped("required_documents", f"{name} was uploaded but cannot be used", document=rule.type)
    if rule.missing == "condition":
        request = rule.condition or f"The {name} must be received before work starts"
    elif rule.type == "bank_proof":
        kinds = " or ".join(DOCUMENT_NAMES[kind] for kind in ctx.settings.bank_proof_accepts)
        request = f"Upload your bank proof ({kinds})."
    else:
        request = f"Upload your {name}."
    return failed("required_documents", rule.missing, f"{name} is missing",
                  document=rule.type, vendor_problem=f"We have not received your {name}.",
                  vendor_request=request)


# ---------- is it valid? ----------

def check_document_readable(ctx):
    results = [check_one_readable(ctx, doc) for doc in relevant_uploads(ctx)]
    return results or [skipped("document_readable", "no documents uploaded")]


def check_one_readable(ctx, doc):
    slot = slot_of(doc)
    names = document_names(ctx.settings)
    label = names[slot] if is_custom(slot) else None
    if is_readable(doc):
        return passed("document_readable", f"{doc.filename} was read", document=slot,
                      document_label=label)
    evidence = {"file_sha256": doc.sha256}
    if doc.error or doc.fields is None:
        # our reading failed, so it is not the vendor's job; a reviewer asks for it to be read again
        return failed("document_readable", "hold", f"reading {doc.filename} failed: {doc.error}",
                      document=slot, evidence=evidence, document_label=label)
    why = doc.fields.notes or "it was marked unreadable"
    name = names[doc.declared_type]
    return failed("document_readable", "fix", f"{doc.filename} could not be read: {why}",
                  document=slot, evidence=evidence, document_label=label,
                  vendor_problem=f"The file uploaded as your {name} is too unclear, damaged or blank to read.",
                  vendor_request=f"Upload a clearer copy of your {name}.")


def check_document_right_type(ctx):
    results = []
    for doc in relevant_uploads(ctx):
        slot = slot_of(doc)
        if is_custom(slot):
            results.append(check_added_title(ctx, doc))
        elif not is_readable(doc):
            results.append(skipped("document_right_type", f"{doc.filename} could not be read", document=slot))
        elif doc.fields.seen_type == doc.declared_type:
            results.append(passed("document_right_type", f"{doc.filename} is as expected", document=slot))
        elif doc.fields.seen_type == "other":
            # we do not know what it is, which is not the same as knowing it is wrong
            results.append(failed(
                "document_right_type", "hold",
                f"could not tell what {doc.filename} is; "
                f"look at the file and check that it is the {DOCUMENT_NAMES[doc.declared_type]}",
                document=slot, evidence={"file_sha256": doc.sha256}))
        else:
            name = DOCUMENT_NAMES[doc.declared_type]
            seen = DOCUMENT_NAMES.get(doc.fields.seen_type, "another kind of document")
            results.append(failed(
                "document_right_type", "fix",
                f"{doc.filename} was uploaded as {name} but looks like: {seen}",
                document=slot, evidence={"file_sha256": doc.sha256},
                vendor_problem=f"The file uploaded as your {name} looks like {seen}.",
                vendor_request=f"Upload the {name}."))
    return results or [skipped("document_right_type", "no documents uploaded")]


def check_added_title(ctx, doc):
    """Is the added document's name printed on the file? If not, a person looks."""
    slot = slot_of(doc)
    name = document_names(ctx.settings)[slot]
    extra = {"document": slot, "document_label": name}
    if not is_readable(doc):
        return skipped("document_right_type", f"{doc.filename} could not be read", **extra)
    if doc.fields.title_seen:
        return passed("document_right_type", f"'{name}' is printed on {doc.filename}", **extra)
    return failed("document_right_type", "hold",
                  f"'{name}' was not found in the text of {doc.filename}; look at the file",
                  evidence={"file_sha256": doc.sha256}, **extra)


def pan_is_valid(pan: str) -> bool:
    return re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", clean_code(pan)) is not None


def check_pan_format(ctx):
    pan = clean_code(ctx.form.pan)
    if pan_is_valid(pan):
        return [passed("pan_format", f"PAN {pan} has the right format")]
    return [failed("pan_format", "fix", f"PAN '{pan}' is not 5 letters, 4 digits, 1 letter",
                   evidence={"pan": pan},
                   vendor_problem=f"The PAN entered, '{pan}', is not a valid PAN number.",
                   vendor_request="Check the PAN against your PAN card and enter it again.")]


def check_pan_holder_type(ctx):
    pan = clean_code(ctx.form.pan)
    if not pan_is_valid(pan):
        return [skipped("pan_holder_type", "PAN format is wrong")]
    expected = HOLDER_LETTERS[ctx.form.company_type]
    company = COMPANY_PHRASES[ctx.form.company_type]
    if pan[3] == expected:
        return [passed("pan_holder_type", f"4th letter {pan[3]} fits {company}")]
    return [failed("pan_holder_type", "fix",
                   f"4th letter of PAN {pan} is {pan[3]}, expected {expected} for {company}",
                   evidence={"pan": pan, "company_type": ctx.form.company_type},
                   vendor_problem=f"The PAN {pan} does not fit the company type you chose.",
                   vendor_request="Check the PAN and the company type, and correct whichever is wrong.")]


def gstin_check_digit(gstin: str) -> str:
    """The 15th character of a GSTIN, worked out from the first 14 (standard base-36 method)."""
    characters = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    total = 0
    for position, character in enumerate(gstin[:14].upper()):
        factor = 1 if position % 2 == 0 else 2
        product = characters.index(character) * factor
        total += product // 36 + product % 36
    return characters[(36 - total % 36) % 36]


def gstin_is_valid(gstin: str) -> bool:
    gstin = clean_code(gstin)
    # state code, PAN, entity number, the letter Z, check digit
    if not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]", gstin):
        return False
    return gstin_check_digit(gstin) == gstin[14]


def check_gstin_format(ctx):
    if not has_gst(ctx.form):
        return [skipped("gstin_format", "vendor declares no GST registration")]
    gstin = clean_code(ctx.form.gstin)
    if gstin_is_valid(gstin):
        return [passed("gstin_format", f"GSTIN {gstin} has the right format and check digit")]
    return [failed("gstin_format", "fix", f"GSTIN '{gstin}' has a wrong format or check digit",
                   evidence={"gstin": gstin},
                   vendor_problem=f"The GSTIN entered, '{gstin}', is not a valid GSTIN.",
                   vendor_request="Check the GSTIN against your GST certificate and enter it again.")]


# The first four letters of an IFSC name the bank. A short list of common banks, not the full RBI
# list: an unlisted bank goes to a person to look at, it is never rejected. DEMO is for the made-up samples.
KNOWN_BANK_CODES = {
    "SBIN", "HDFC", "ICIC", "UTIB", "PUNB", "BARB", "CNRB", "UBIN", "BKID", "IDIB", "INDB", "KKBK",
    "YESB", "IOBA", "CBIN", "MAHB", "UCBA", "SIBL", "FDRL", "KARB", "KVBL", "TMBL", "CIUB", "DLXB",
    "RATN", "AUBL", "IDFB", "PSIB", "JAKA", "BDBL", "CORP", "ANDB", "ALLA", "VIJB", "SBHY", "SBBJ",
    "SBMY", "SBTR", "SBPS", "HSBC", "SCBL", "CITI", "DBSS", "DEMO",
}


def check_ifsc_format(ctx):
    ifsc = clean_code(ctx.form.ifsc)
    if re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", ifsc) and ifsc[:4] not in KNOWN_BANK_CODES:
        return [failed("ifsc_format", "hold", f"IFSC {ifsc} has the right format but its bank code {ifsc[:4]} is not one we know",
                       evidence={"ifsc": ifsc},
                       vendor_problem=f"We could not match the bank in the IFSC '{ifsc}'.",
                       vendor_request="Check the IFSC against your cancelled cheque or bank letter. A person will also look at it.")]
    if re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", ifsc):
        return [passed("ifsc_format", f"IFSC {ifsc} has the right format")]
    return [failed("ifsc_format", "fix", f"IFSC '{ifsc}' has the wrong format",
                   evidence={"ifsc": ifsc},
                   vendor_problem=f"The IFSC entered, '{ifsc}', is not a valid IFSC code.",
                   vendor_request="Check the IFSC against your cancelled cheque or bank letter and enter it again.")]


def check_bank_proof_complete(ctx):
    proofs = usable_for(ctx, "bank_proof")
    if not proofs:
        return [skipped("bank_proof_complete", "no usable bank proof", document="bank_proof")]
    return [check_one_bank_proof(ctx, doc) for doc in proofs]


def check_one_bank_proof(ctx, doc):
    accepted = ctx.settings.bank_proof_accepts
    if doc.declared_type not in accepted:
        wanted = " or a ".join(DOCUMENT_NAMES[kind] for kind in accepted)
        sent = DOCUMENT_NAMES[doc.declared_type]
        return failed("bank_proof_complete", "fix", f"{doc.filename}: a {sent} is not accepted",
                      document="bank_proof", evidence={"file_sha256": doc.sha256},
                      vendor_problem=f"You sent a {sent}, which is not accepted as bank proof.",
                      vendor_request=f"Upload a {wanted}.")
    if doc.declared_type == "cancelled_cheque":
        return skipped("bank_proof_complete", "a cancelled cheque needs no stamp or date", document="bank_proof")
    problems = []
    if doc.fields.stamped is False:
        problems.append("bank stamp")
    if doc.fields.signed is False:
        problems.append("signature")
    if doc.fields.issue_date is None:
        problems.append("date")
    # None means the reader could not tell. That is not the vendor's fault: a person looks.
    unsure = []
    if doc.fields.stamped is None:
        unsure.append("bank stamp")
    if doc.fields.signed is None:
        unsure.append("signature")
    if not problems and unsure:
        return failed("bank_proof_complete", "hold",
                      f"{doc.filename}: could not tell whether there is a {' and a '.join(unsure)}; "
                      "look at the letter",
                      document="bank_proof", evidence={"file_sha256": doc.sha256})
    if not problems:
        return passed("bank_proof_complete", "bank letter is stamped, signed and dated", document="bank_proof")
    missing = ", ".join(problems)
    return failed("bank_proof_complete", "fix", f"{doc.filename}: could not see {missing}",
                  document="bank_proof", evidence={"file_sha256": doc.sha256},
                  vendor_problem=f"On your bank letter we could not see: {missing}.",
                  vendor_request=(f"Upload a bank letter for the account ending {last4(ctx.form.account_number)} "
                                  f"that is stamped, signed and dated."))


def check_document_expiry(ctx):
    results = []
    for rule in required_rules(ctx):
        for doc in usable_for(ctx, rule.type):
            # a printed expiry date is always checked; some rules also insist on having one
            if rule.expiry_warn_days is not None or doc.fields.expiry_date:
                results.append(check_one_expiry(ctx, rule, doc))
    return results or [skipped("document_expiry", "no usable document has an expiry date to check")]


def check_one_expiry(ctx, rule, doc):
    name = DOCUMENT_NAMES[rule.type]
    expiry = doc.fields.expiry_date
    if expiry is None:
        return failed("document_expiry", "hold", f"no expiry date could be read on the {name}",
                      document=rule.type, evidence={"file_sha256": doc.sha256})
    warn_days = rule.expiry_warn_days or 0
    evidence = {"file_sha256": doc.sha256, "expiry_date": expiry.isoformat()}
    if expiry < ctx.today:
        problem = f"expired on {show_date(expiry)}"
    elif warn_days and expiry <= ctx.today + timedelta(days=warn_days):
        problem = f"expires on {show_date(expiry)}, within {warn_days} days"
    else:
        return passed("document_expiry", f"{name} is valid until {show_date(expiry)}", document=rule.type)
    return failed("document_expiry", "fix", f"{name} {problem}", document=rule.type, evidence=evidence,
                  vendor_problem=f"The {name} you sent {problem}.",
                  vendor_request=f"Upload a renewed {name}.")


def clean_standard(standard: str) -> str:
    """'ISO/IEC 27001:2022' -> 'ISO27001', 'AS9100D' -> 'AS9100'."""
    text = standard.upper().split(":")[0].replace("/IEC", "")
    text = re.sub(r"[^A-Z0-9]", "", text)
    return re.sub(r"(?<=\d{4})[A-Z]$", "", text)  # drop a revision letter


def check_certificate_fits_work(ctx):
    settings = ctx.settings.checks.certificate_fits_work
    if not settings.enabled:
        return []
    results = []
    for rule in required_rules(ctx):
        if rule.type in CERTIFICATE_TYPES:
            for doc in usable_for(ctx, rule.type):
                results.append(check_one_certificate(ctx, settings.accepted, rule.type, doc))
    return results or [skipped("certificate_fits_work", "no usable certificate to check")]


def check_one_certificate(ctx, accepted_by_category, slot, doc):
    category = ctx.form.category
    standard = doc.fields.standard
    accepted = accepted_by_category.get(category, [])
    evidence = {"category": category, "standard": standard or "", "file_sha256": doc.sha256}
    if not accepted:
        return failed("certificate_fits_work", "hold", f"no accepted standard is set for the category {plain(category)}",
                      document=slot, evidence=evidence)
    if not standard:
        return failed("certificate_fits_work", "hold", f"no standard could be read on {doc.filename}",
                      document=slot, evidence=evidence)
    wanted = " or ".join(accepted)
    if clean_standard(standard) in [clean_standard(item) for item in accepted]:
        return passed("certificate_fits_work", f"{standard} is accepted for {plain(category)}", document=slot)
    return failed("certificate_fits_work", "fix", f"{standard} is not accepted for {plain(category)}; need {wanted}",
                  document=slot, evidence=evidence,
                  vendor_problem=f"Your certificate is for {standard}, which is not enough for {plain(category)} work.",
                  vendor_request=f"Upload a certificate for {wanted}.")


# ---------- does it match? ----------

def join_once(sentences) -> str:
    """Sentences one after another, without repeating any."""
    return " ".join(dict.fromkeys(sentences))


def compare_codes(check_id, doc, slot, pairs):
    """pairs: label -> (form value, document value). A value missing on the document is a hold."""
    evidence = {}
    problems = []
    found = []  # (what the vendor is told we found, what to do)
    document_name = DOCUMENT_NAMES[doc.declared_type]
    for label, (form_value, document_value) in pairs.items():
        ours, theirs = clean_code(form_value), clean_code(document_value)
        evidence[f"form_{label}"] = ours
        evidence[f"document_{label}"] = theirs
        name = PAIR_NAMES[label]
        if not theirs:
            problems.append(f"{name} could not be read on the document")
            found.append((f"We could not read the {name} on your {document_name}.",
                          f"Upload a clearer copy of your {document_name}."))
            evidence["file_sha256"] = doc.sha256
        elif ours != theirs:
            problems.append(f"{name} differs: form {ours}, document {theirs}")
            # an account number is only ever shown to the vendor by its last 4 digits
            if label == "account":
                ours, theirs = f"ending {last4(ours)}", f"ending {last4(theirs)}"
            found.append((f"The {name} on the form ({ours}) is not the same as on your {document_name} "
                          f"({theirs}).",
                          f"Correct the form, or upload the right {document_name}."))
    if problems:
        return failed(check_id, "hold", f"{doc.filename}: " + "; ".join(problems),
                      document=slot, evidence=evidence,
                      vendor_problem=join_once(problem for problem, _ in found),
                      vendor_request=join_once(request for _, request in found))
    compared = ", ".join(f"{PAIR_NAMES[label]} {clean_code(value)}" for label, (value, _) in pairs.items())
    return passed(check_id, f"form and {doc.filename} agree on {compared}", document=slot, evidence=evidence)


def check_pan_matches(ctx):
    results = []
    for doc in usable_for(ctx, "pan_card"):
        pairs = {"pan": (ctx.form.pan, doc.fields.pan)}
        if ctx.form.pan_date:  # asked on the form; compared with the date printed on the card
            pairs["date"] = (ctx.form.pan_date.strftime("%d/%m/%Y"),
                             doc.fields.pan_date.strftime("%d/%m/%Y") if doc.fields.pan_date else "")
        results.append(compare_codes("pan_matches", doc, "pan_card", pairs))
    return results or [skipped("pan_matches", "no usable PAN card", document="pan_card")]


def check_gstin_contains_pan(ctx):
    if not has_gst(ctx.form):
        return [skipped("gstin_contains_pan", "vendor declares no GST registration")]
    gstin, pan = clean_code(ctx.form.gstin), clean_code(ctx.form.pan)
    if not (gstin_is_valid(gstin) and pan_is_valid(pan)):
        return [skipped("gstin_contains_pan", "PAN or GSTIN format is wrong")]
    evidence = {"pan": pan, "gstin": gstin}
    if gstin[2:12] == pan:
        return [passed("gstin_contains_pan", f"GSTIN {gstin} contains PAN {pan}", evidence=evidence)]
    return [failed("gstin_contains_pan", "hold", f"GSTIN {gstin} is for PAN {gstin[2:12]}, not {pan}",
                   evidence=evidence,
                   vendor_problem=f"Your GSTIN {gstin} contains the PAN {gstin[2:12]}, but you entered PAN {pan}.",
                   vendor_request="Check both numbers: a GSTIN contains its holder's PAN.")]


def check_gstin_matches(ctx):
    if not has_gst(ctx.form):
        return [skipped("gstin_matches", "vendor declares no GST registration")]
    results = [compare_codes("gstin_matches", doc, "gst_certificate",
                             {"gstin": (ctx.form.gstin, doc.fields.gstin)})
               for doc in usable_for(ctx, "gst_certificate")]
    return results or [skipped("gstin_matches", "no usable GST certificate", document="gst_certificate")]


def check_bank_details_match(ctx):
    results = []
    for doc in usable_for(ctx, "bank_proof"):
        pairs = {"account": (ctx.form.account_number, doc.fields.account_number),
                 "ifsc": (ctx.form.ifsc, doc.fields.ifsc)}
        results.append(compare_codes("bank_details_match", doc, "bank_proof", pairs))
    return results or [skipped("bank_details_match", "no usable bank proof", document="bank_proof")]


def compare_name(ctx, check_id, doc, slot):
    seen = doc.fields.name
    allowed = allowed_names(ctx.form)
    evidence = {"legal_name": ctx.form.legal_name, "owner_name": ctx.form.owner_name or "",
                "document_name": seen or ""}
    document_name = DOCUMENT_NAMES[doc.declared_type]
    if not seen:
        evidence["file_sha256"] = doc.sha256
        request = f"Upload a clearer copy of your {document_name}."
        if doc.declared_type == "cancelled_cheque":  # many cheques have no name printed at all
            request = "Upload a cancelled cheque with the account holder's name printed on it"
            letter = "bank_letter" in ctx.settings.bank_proof_accepts
            request += f", or a {DOCUMENT_NAMES['bank_letter']}." if letter else "."
        return failed(check_id, "hold", f"no name could be read on {doc.filename}",
                      document=slot, evidence=evidence,
                      vendor_problem=f"We could not read a name on your {document_name}.",
                      vendor_request=request)
    if any(same_name(seen, name) for name in allowed):
        return passed(check_id, f"name on {doc.filename} is '{seen}'", document=slot, evidence=evidence)
    expected = "' or '".join(allowed)
    if slot == "bank_proof" and ctx.form.company_type == "proprietorship":  # a person's own account
        score = max(close_person_name(seen, name) for name in allowed)
        evidence["name_score"] = f"{score:.0%}"
        if score >= CLOSE_NAME_SCORE:  # initials, a title or a small spelling difference
            return passed(check_id, f"name on {doc.filename} is '{seen}', close to '{expected}' ({score:.0%})",
                          document=slot, evidence=evidence)
    if slot == "bank_proof":
        how = f"Send bank proof for an account held in the name '{expected}'."
    else:
        how = f"Upload your {document_name} in that name, or correct the legal name on the form."
    return failed(check_id, "hold", f"name on {doc.filename} is '{seen}', expected '{expected}'",
                  document=slot, evidence=evidence,
                  vendor_problem=f"The name on your {document_name} is '{seen}', not '{expected}'.",
                  vendor_request=how)


def check_bank_name_matches(ctx):
    results = [compare_name(ctx, "bank_name_matches", doc, "bank_proof")
               for doc in usable_for(ctx, "bank_proof")]
    return results or [skipped("bank_name_matches", "no usable bank proof", document="bank_proof")]


def check_names_match(ctx):
    results = []
    for rule in required_rules(ctx):
        if rule.type == "bank_proof":
            continue  # covered by bank_name_matches
        for doc in usable_for(ctx, rule.type):
            results.append(compare_name(ctx, "names_match", doc, rule.type))
    return results or [skipped("names_match", "no usable document to compare names with")]


# ---------- the boxes an organisation added ----------

def as_number(text: str) -> Decimal | None:
    """'Rs. 1,20,000/-' -> 120000. None if it is not a number."""
    text = "".join(c for c in text if c != "," and not c.isspace() and category(c) != "Sc")
    text = re.sub(r"^(rs\.?|inr)|/-$", "", text, flags=re.IGNORECASE)
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def letters_and_digits(text: str) -> str:
    """For comparing: case, spaces and punctuation do not matter."""
    return "".join(c for c in text.casefold() if c.isalnum()) or text.casefold().strip()


def same_value(kind: str, typed: str, printed: str) -> bool | None:
    """None if the printed text is not the kind of value the box asks for."""
    if kind == "number":
        ours, theirs = as_number(typed), as_number(printed)
    elif kind == "date":
        ours, theirs = parse_date(typed), parse_date(printed)
    else:
        ours, theirs = letters_and_digits(typed), letters_and_digits(printed)
    if ours is None or theirs is None:
        return None
    return ours == theirs


def check_custom_fields(ctx):
    names = document_names(ctx.settings)
    names["bank_proof"] = "bank proof"
    results = []
    for box in ctx.settings.custom_fields:
        if box.match_document is None:
            continue
        name = names[box.match_document]
        about = {"title": f"{box.label} matches", "document": box.match_document, "custom_field": box.id,
                 "document_label": name if is_custom(box.match_document) else None}
        typed = ctx.form.custom.get(box.id, "")
        uploads = uploads_for(ctx, box.match_document)
        if not typed:
            results.append(box_result("skipped", f"{box.label} was left empty", about))
        elif not uploads:
            results.append(box_result("skipped", f"{name} was not uploaded", about))
        else:
            results += [check_one_box(box, typed, name, doc, about) for doc in uploads]
    return results


def box_result(status, reason, about, **extra):
    about = dict(about)
    title = about.pop("title")  # each box has its own title
    result = make_result("custom_field_matches", status, reason, **about, **extra)
    return result.model_copy(update={"title": title})


def check_one_box(box, typed, name, doc, about):
    evidence = {"box": box.label, "label_on_document": box.match_label, "typed_value": typed,
                "printed_value": "", "file_sha256": doc.sha256}
    if not is_readable(doc):
        return box_result("failed", f"{doc.filename} could not be read, so {box.label} was not checked",
                          about, outcome="hold", evidence=evidence)
    if not is_right_type(doc):
        return box_result("skipped", f"{doc.filename} is the wrong document", about)
    printed = doc.fields.labelled.get(box.match_label)
    if printed is None:
        return box_result("failed", f"'{box.match_label}' and its value were not found on {doc.filename}",
                          about, outcome="hold", evidence=evidence)
    evidence["printed_value"] = printed
    same = same_value(box.kind, typed, printed)
    if same:
        return box_result("passed", f"form and {doc.filename} agree on {box.label}: {printed}",
                          about, evidence=evidence)
    if same is None:
        return box_result("failed", f"what is printed beside '{box.match_label}' on {doc.filename} "
                          f"is not a {box.kind}: '{printed}'", about, outcome="hold", evidence=evidence)
    shown = show_date(parse_date(typed)) if box.kind == "date" else typed
    return box_result(
        "failed", f"{box.label} differs: form '{typed}', {doc.filename} '{printed}'", about,
        outcome="fix", evidence=evidence,
        vendor_problem=(f"The {box.label} on the form ({shown}) is not the same as on your {name} "
                        f"({printed})."),
        vendor_request=f"Correct {box.label} on the form, or upload the right {name}.")


# ---------- is it restricted? ----------

def check_blacklist_pan(ctx):
    pan = clean_code(ctx.form.pan)
    if not pan:
        return [skipped("blacklist_pan", "no PAN given")]
    for entry in ctx.blacklist:
        if clean_code(entry.pan) == pan:
            why = entry.reason or "no reason recorded"
            return [failed("blacklist_pan", "reject",
                           f"PAN {pan} is blacklisted ({entry.vendor_id}, {entry.legal_name}: {why})",
                           evidence={"pan": pan, "vendor_id": entry.vendor_id})]
    return [passed("blacklist_pan", f"PAN {pan} is not on the blacklist")]


def shared_people(form: VendorForm, entry: KnownVendor) -> list[str]:
    ours = form.directors + ([form.owner_name] if form.owner_name else [])
    theirs = {normalise_name(name) for name in entry.directors} - {""}
    return [name for name in ours if normalise_name(name) in theirs]


def same_account(account: str, entry: KnownVendor) -> bool:
    return bool(clean_code(account)) and clean_code(account) == clean_code(entry.account_number)


def check_blacklist_link(ctx):
    links = []
    for entry in ctx.blacklist:
        found = []
        if same_account(ctx.form.account_number, entry):
            found.append("same bank account")
        found += [f"same director or owner {name}" for name in shared_people(ctx.form, entry)]
        if similar_name(ctx.form.legal_name, entry.legal_name):
            found.append("similar name")
        if found:
            links.append(f"{entry.vendor_id} ({entry.legal_name}): {', '.join(found)}")
    if not links:
        return [passed("blacklist_link", "no shared account, director or similar name with the blacklist")]
    evidence = {"legal_name": ctx.form.legal_name,
                "account": clean_code(ctx.form.account_number),
                "directors": ", ".join(ctx.form.directors),
                "links": " | ".join(sorted(links))}
    return [failed("blacklist_link", "hold", "linked to blacklisted vendor: " + " | ".join(links),
                   evidence=evidence)]


def check_duplicate_vendor(ctx):
    pan = clean_code(ctx.form.pan)
    matches = []
    for other in ctx.existing_vendors:
        found = []
        if pan and clean_code(other.pan) == pan:
            found.append("same PAN")
        if same_account(ctx.form.account_number, other):
            found.append("same bank account")
        if found:
            matches.append(f"{other.vendor_id} ({other.legal_name}): {', '.join(found)}")
    if not matches:
        return [passed("duplicate_vendor", "PAN and bank account are not used by another vendor")]
    evidence = {"pan": pan, "account": clean_code(ctx.form.account_number),
                "matches": " | ".join(sorted(matches))}
    return [failed("duplicate_vendor", "hold", "already used by: " + " | ".join(matches), evidence=evidence)]


def describe_owners(owners) -> str:
    """A fixed text form of an owner list, so two lists can be compared."""
    parts = [f"{normalise_name(o.name)}, {o.country.strip().lower()}, {o.percent:g}%" for o in owners]
    return "; ".join(sorted(parts))


def listed_share(owners, countries) -> float:
    listed = {country.strip().lower() for country in countries}
    total = sum(owner.percent for owner in owners if owner.country.strip().lower() in listed)
    return round(total, 4)  # avoid 25.000000000001 counting as over 25


def valid_registration(ctx) -> ReadDocument | None:
    """A competent authority registration that is readable, in date and in this vendor's name."""
    for doc in usable_for(ctx, "competent_authority_registration"):
        if doc.fields.seen_type == "other":
            continue  # it lifts a restriction, so it must be recognised
        in_date = doc.fields.expiry_date is None or doc.fields.expiry_date >= ctx.today
        if in_date and any(same_name(doc.fields.name, name) for name in allowed_names(ctx.form)):
            return doc
    return None


# Each ownership problem is three texts:
# (reason for the reviewer, what the vendor is told we found, what the vendor should do).

def share_problems(owners, limits, registration_missing: str) -> list[tuple[str, str, str]]:
    """What is wrong with the percentages in one list of owners.

    registration_missing is empty when a valid registration allows the holding.
    """
    total = round(sum(owner.percent for owner in owners), 4)
    if total > 100.5:  # 0.5 allows for rounding
        return [(f"Ownership adds up to {total:g}%, more than 100%.",
                 f"The ownership shares add up to {total:g}%, not 100%.",
                 "Correct the ownership shares.")]
    known = listed_share(owners, limits.countries)
    # an owner who is not named could be from a listed country
    undisclosed = max(0, round(100 - total, 4))
    if round(known + undisclosed, 4) <= limits.max_percent or not registration_missing:
        return []
    parts, found = [], []
    if known:
        parts.append(f"{known:g}% is owned from a listed country")
        found.append(f"{known:g}% of your business is owned from a listed country.")
    if undisclosed:
        parts.append(f"{undisclosed:g}% is undisclosed and could be from a listed country")
        found.append(f"The owners of {undisclosed:g}% of your business are not disclosed, "
                     "so that share could be held from a listed country.")
    found.append(f"The limit without a competent authority registration is {limits.max_percent:g}%, "
                 f"and {registration_missing}.")
    request = ("Send a valid competent authority registration, in your business's name and not expired."
               if "valid" in registration_missing else "Send your competent authority registration.")
    return [(f"{' and '.join(parts)} (limit {limits.max_percent:g}%), and {registration_missing}.",
             " ".join(found),
             f"{request} If the owners or shares you declared are wrong, correct them instead.")]


def list_owners(owners) -> str:
    return "; ".join(f"{o.name} ({o.country}, {o.percent:g}%)" for o in owners) or "nobody"


def owners_not_in(owners, others) -> list:
    seen = {describe_owners([other]) for other in others}
    return [owner for owner in owners if describe_owners([owner]) not in seen]


def declaration_problems(form_owners, declared, limits,
                         registration_missing) -> list[tuple[str, str, str]]:
    """What one ownership declaration adds to what the form already says."""
    if describe_owners(declared) == describe_owners(form_owners):
        return []  # the same list, so its percentages have been reported once already
    lists = (f"Only on the form: {list_owners(owners_not_in(form_owners, declared))}. "
             f"Only on the declaration: {list_owners(owners_not_in(declared, form_owners))}.")
    differs = (f"The form and the ownership declaration differ. {lists}",
               f"The owners on the form are not the same as on your ownership declaration. {lists}",
               "Correct whichever is wrong: the form or the declaration.")
    shares = share_problems(declared, limits, registration_missing)
    return [differs] + [(f"By the declaration: {why}", f"By your declaration: {found}", ask)
                        for why, found, ask in shares]


def check_ownership(ctx):
    limits = ctx.settings.checks.ownership
    if not limits.enabled:
        return []
    form_owners = ctx.form.owners
    declarations = usable_for(ctx, "ownership_declaration")
    registration = valid_registration(ctx)

    registration_missing = ""
    if registration is None:
        uploaded = uploads_for(ctx, "competent_authority_registration")
        kind = "valid " if uploaded else ""
        registration_missing = f"there is no {kind}competent authority registration"

    problems = []
    if not form_owners:
        problems.append(("No owners are listed on the form.",
                         "No owners are listed on the form.",
                         "List the owners of your business, with each owner's country and share."))
    else:
        problems += share_problems(form_owners, limits, registration_missing)
    for doc in declarations:
        if not doc.fields.owners:
            problems.append((f"No owners could be read on {doc.filename}.",
                             "We could not read the owners on your ownership declaration.",
                             "Upload a clearer copy of your ownership declaration."))
            continue
        problems += declaration_problems(form_owners, doc.fields.owners, limits, registration_missing)

    evidence = {
        "form_owners": describe_owners(form_owners),
        "declared_owners": " | ".join(describe_owners(doc.fields.owners) for doc in declarations),
        "declaration_files": " ".join(doc.sha256 for doc in declarations),
        "registration_file": registration.sha256 if registration else "",
        "countries": ", ".join(sorted(limits.countries)),
        "max_percent": f"{limits.max_percent:g}",
    }
    if problems:
        return [failed("ownership", "hold", join_once(why for why, _, _ in problems), evidence=evidence,
                       vendor_problem=join_once(found for _, found, _ in problems),
                       vendor_request=join_once(ask for _, _, ask in problems))]

    declaration_expected = any(rule.type == "ownership_declaration" for rule in required_rules(ctx))
    declaration_uploaded = bool(uploads_for(ctx, "ownership_declaration"))
    if not declarations and (declaration_expected or declaration_uploaded):
        return [skipped("ownership", "no usable ownership declaration to compare with the form")]
    share = listed_share(form_owners, limits.countries)
    return [passed("ownership", f"{share:g}% owned from listed countries, within the rule", evidence=evidence)]


def check_staff_relationship(ctx):
    if not ctx.settings.checks.staff_relationship.enabled:
        return []
    declared = (ctx.form.staff_relationship or "").strip()
    if not declared:
        return [passed("staff_relationship", "no relationship with staff declared")]
    return [failed("staff_relationship", "hold", f"declared relationship with staff: {declared}",
                   evidence={"declared": declared})]


# the order here is the order the results appear on screen
CHECKS = [
    check_required_documents,
    check_document_readable,
    check_document_right_type,
    check_pan_format,
    check_pan_holder_type,
    check_gstin_format,
    check_ifsc_format,
    check_bank_proof_complete,
    check_document_expiry,
    check_certificate_fits_work,
    check_pan_matches,
    check_gstin_contains_pan,
    check_gstin_matches,
    check_bank_details_match,
    check_bank_name_matches,
    check_names_match,
    check_custom_fields,
    check_blacklist_pan,
    check_blacklist_link,
    check_duplicate_vendor,
    check_ownership,
    check_staff_relationship,
]
