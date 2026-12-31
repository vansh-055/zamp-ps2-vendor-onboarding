"""In-memory vendors and documents for the engine tests. No files, no AI."""

from datetime import date, timedelta

from app.checks import gstin_check_digit, required_rules, Context
from app.engine import evaluate
from app.models import DocumentFields, KnownVendor, Owner, ReadDocument, VendorForm
from app.settings import load_settings

TODAY = date(2026, 12, 27)
NAME = "Acme Supplies Private Limited"
ACCOUNT = "123456789012"
IFSC = "DEMO0000001"


def make_gstin(pan):
    first14 = f"27{pan}1Z"
    return first14 + gstin_check_digit(first14)


PAN = "AAACA1234B"
GSTIN = make_gstin(PAN)


def in_days(number):
    return TODAY + timedelta(days=number)


def make_form(**changes):
    values = dict(
        legal_name=NAME, company_type="private_limited", role="dealer", category="consumables",
        pan=PAN, gstin=GSTIN, account_number=ACCOUNT, ifsc=IFSC,
        contact_name="Asha Rao", contact_email="asha@example.com",
        directors=["Asha Rao"], owners=[Owner(name="Asha Rao", country="India", percent=100)])
    values.update(changes)
    return VendorForm(**values)


def make_doc(doc_type, form, **changes):
    """A document that agrees with the form. Keyword arguments override AI fields."""
    values = dict(seen_type=doc_type, readable=True, name=form.legal_name, pan=form.pan,
                  gstin=form.gstin, account_number=form.account_number, ifsc=form.ifsc,
                  issue_date=in_days(-30), stamped=True, signed=True)
    if doc_type in ("drug_licence", "dealer_authorisation", "factory_licence",
                    "quality_certificate", "security_certificate", "labour_licence", "insurance"):
        values["expiry_date"] = in_days(400)
    if doc_type == "quality_certificate":
        values["standard"] = "AS9100"
    if doc_type == "security_certificate":
        values["standard"] = "ISO/IEC 27001:2022"
    if doc_type == "ownership_declaration":
        values["owners"] = form.owners
    values.update(changes)
    return ReadDocument(declared_type=doc_type, filename=f"{doc_type}.pdf",
                        sha256=f"sha-{doc_type}", fields=DocumentFields(**values))


def make_documents(form, org="hospital", skip=()):
    """Every document the organisation requires of this form, all in order."""
    settings = load_settings(org)
    context = Context(form, [], settings, [], [], TODAY)
    documents = []
    for rule in required_rules(context):
        doc_type = "bank_letter" if rule.type == "bank_proof" else rule.type
        if doc_type not in skip:
            documents.append(make_doc(doc_type, form))
    return documents


def replace(documents, new_document):
    kept = [d for d in documents if d.declared_type != new_document.declared_type]
    return kept + [new_document]


def run(form=None, documents=None, org="hospital", blacklist=(), existing=(), clearances=()):
    form = form or make_form()
    if documents is None:
        documents = make_documents(form, org)
    return evaluate(form, documents, load_settings(org), list(blacklist), list(existing),
                    list(clearances), TODAY)


def results(decision, check_id):
    return [r for r in decision.checks if r.check_id == check_id]


def one(decision, check_id):
    found = results(decision, check_id)
    assert len(found) == 1, found
    return found[0]


def problems(decision):
    """(check_id, outcome) of everything that failed."""
    return [(r.check_id, r.outcome) for r in decision.checks if r.status == "failed"]


def known(vendor_id="V1", **changes):
    values = dict(vendor_id=vendor_id, legal_name="Totally Different Traders", pan="ZZZCZ9999Z")
    values.update(changes)
    return KnownVendor(**values)
