"""Every row of the decision table, and clearances."""

import pytest
from engine_helpers import known, make_doc, make_documents, make_form, one, replace, run

from app.checks import make_result
from app.decide import decide
from app.models import Clearance, ReadDocument


def failing(outcome, **extra):
    # a plain "hold" is a secret one, which asks the vendor for nothing
    extra.setdefault("vendor_request", None if outcome == "hold" else "ask")
    return make_result("pan_format", "failed", "x", outcome=outcome, **extra)


@pytest.mark.parametrize("outcomes, status, needs_vendor, needs_reviewer", [
    (["reject", "hold", "fix", "condition"], "rejected", False, False),
    (["hold"], "pending", False, True),
    (["fix"], "pending", True, False),
    (["hold", "fix"], "pending", True, True),
    (["hold", "condition"], "pending", False, True),
    (["condition"], "approved", False, False),
    ([], "approved", False, False),
])
def test_decision_table(outcomes, status, needs_vendor, needs_reviewer):
    verdict = decide([failing(outcome) for outcome in outcomes])
    assert (verdict.status, verdict.needs_vendor, verdict.needs_reviewer) == (
        status, needs_vendor, needs_reviewer)


def test_hold_the_vendor_can_fix_waits_on_both():
    verdict = decide([failing("hold", vendor_request="ask")])
    assert (verdict.status, verdict.needs_vendor, verdict.needs_reviewer) == ("pending", True, True)


def test_conditions_are_listed():
    assert decide([failing("condition")]).conditions == ["ask"]


def test_skipped_checks_do_not_decide_anything():
    assert decide([make_result("pan_format", "skipped", "x")]).status == "approved"


def clearance_for(result, reason="checked by phone"):
    return Clearance(check_id=result.check_id, document=result.document,
                     evidence=result.evidence, reason=reason)


BLACKLIST = [known(account_number="123456789012")]


def test_cleared_hold_stays_cleared_while_evidence_is_the_same():
    held = one(run(blacklist=BLACKLIST), "blacklist_link")
    again = run(blacklist=BLACKLIST, clearances=[clearance_for(held)])
    assert again.status == "approved"
    assert one(again, "blacklist_link").cleared_by == "checked by phone"
    assert "checked by phone" in again.internal_note


def test_clearance_ends_when_the_evidence_changes():
    held = one(run(blacklist=BLACKLIST), "blacklist_link")
    more = BLACKLIST + [known("V2", account_number="123456789012")]
    assert run(blacklist=more, clearances=[clearance_for(held)]).status == "pending"


def test_clearance_needs_same_document_and_a_reason():
    held = one(run(blacklist=BLACKLIST), "blacklist_link")
    wrong_document = clearance_for(held).model_copy(update={"document": "pan_card"})
    assert run(blacklist=BLACKLIST, clearances=[wrong_document]).status == "pending"
    assert run(blacklist=BLACKLIST, clearances=[clearance_for(held, "  ")]).status == "pending"


def clear_everything(decision):
    return [clearance_for(r) for r in decision.checks if r.status == "failed"]


@pytest.mark.parametrize("how", ["failed reading", "unreadable", "wrong type"])
@pytest.mark.parametrize("doc_type", ["pan_card", "gst_certificate", "bank_letter",
                                      "incorporation_certificate", "dealer_authorisation"])
def test_unusable_required_document_is_never_approved(how, doc_type):
    form = make_form()
    if how == "failed reading":
        bad = ReadDocument(declared_type=doc_type, filename="f.pdf", sha256="x", error="timeout")
    elif how == "unreadable":
        bad = make_doc(doc_type, form, readable=False)
    else:
        bad = make_doc(doc_type, form, seen_type="nda")
    documents = replace(make_documents(form), bad)
    first = run(form, documents)
    again = run(form, documents, clearances=clear_everything(first))
    assert again.status == "pending"
    assert all(r.cleared_by is None for r in again.checks if r.check_id == "document_readable")


def test_decide_never_approves_an_unusable_required_document():
    result = make_result("required_documents", "skipped", "uploaded but cannot be used")
    assert decide([result]).status == "pending"


@pytest.mark.parametrize("doc_type, field, check_id, form_field, old, new", [
    ("pan_card", "name", "names_match", "legal_name", "Other Name", "Third Name"),
    ("pan_card", "pan", "pan_matches", "pan", "AAACB9999C", "AAACD8888E"),
    ("bank_letter", "account_number", "bank_details_match", "account_number", "1111", "2222"),
    ("bank_letter", "ifsc", "bank_details_match", "ifsc", "DEMO0000999", "DEMO0000888"),
    ("bank_letter", "name", "bank_name_matches", "legal_name", "Other Name", "Third Name"),
])
def test_match_clearance_ends_when_either_value_changes(doc_type, field, check_id,
                                                        form_field, old, new):
    form = make_form()

    def with_document_value(value, current_form=form, clearances=()):
        documents = replace(make_documents(form), make_doc(doc_type, form, **{field: value}))
        decision = run(current_form, documents, clearances=clearances)
        return [r for r in decision.checks if r.check_id == check_id and r.document
                == ("bank_proof" if doc_type == "bank_letter" else doc_type)][0]

    held = with_document_value(old)
    cleared = [clearance_for(held)]
    assert with_document_value(old, clearances=cleared).cleared_by
    # the document now says something else
    assert with_document_value(new, clearances=cleared).cleared_by is None
    # the vendor changed the form
    changed_value = {"legal_name": "New Legal Name", "pan": "AAACF7777G",
                     "account_number": "3333", "ifsc": "DEMO0000777"}[form_field]
    changed = form.model_copy(update={form_field: changed_value})
    result = with_document_value(old, changed, cleared)
    assert result.status == "failed" and result.cleared_by is None


def test_a_fix_cannot_be_cleared():
    form = make_form()
    documents = make_documents(form, skip=["pan_card"])
    missing = [r for r in run(form, documents).checks if r.status == "failed"][0]
    assert run(form, documents, clearances=[clearance_for(missing)]).status == "pending"
