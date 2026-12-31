"""The scenarios of PLAN.md section 8, the messages, and run_checks."""

import pytest
from engine_helpers import (ACCOUNT, TODAY, in_days, known, make_doc, make_documents, make_form,
                            make_gstin, problems, replace, run)

from app.engine import run_checks
from app.models import Owner
from app.settings import load_settings


def test_1_everything_correct():
    assert run().status == "approved"


def test_2_expiring_drug_licence_then_renewed():
    form = make_form(category="medicines")
    documents = make_documents(form)
    old = replace(documents, make_doc("drug_licence", form, expiry_date=in_days(12)))
    first = run(form, old)
    assert first.status == "pending" and problems(first) == [("document_expiry", "fix")]
    assert "drug licence" in first.vendor_message
    assert run(form, documents).status == "approved"


def test_3_pan_and_gstin_of_different_companies():
    decision = run(make_form(gstin=make_gstin("AAACB9999C")))
    assert decision.status == "pending"
    assert problems(decision) == [("gstin_contains_pan", "hold")]


def test_4_account_in_a_directors_name():
    form = make_form()
    letter = make_doc("bank_letter", form, name="Asha Rao")
    decision = run(form, replace(make_documents(form), letter))
    assert problems(decision) == [("bank_name_matches", "hold")]


def test_5_bank_account_of_a_blacklisted_vendor():
    decision = run(blacklist=[known(account_number=ACCOUNT)])
    assert decision.status == "pending"
    assert problems(decision) == [("blacklist_link", "hold")]


def precision_parts_vendor():
    return make_form(
        role="manufacturer", category="machined_parts",
        owners=[Owner(name="Asha Rao", country="India", percent=70),
                Owner(name="Li Wei", country="China", percent=30)])


def test_6_same_vendor_and_documents_two_answers():
    form = precision_parts_vendor()
    documents = make_documents(form, "defence")
    # each organisation has its own category list, so only the category differs
    at_hospital = form.model_copy(update={"category": "medical_equipment"})
    assert run(at_hospital, documents, "hospital").status == "approved"
    defence = run(form, documents, "defence")
    assert defence.status == "pending" and problems(defence) == [("ownership", "hold")]


def test_7_subcontractor_with_insurance_to_follow():
    form = make_form(role="subcontractor", category="civil_works")
    decision = run(form, make_documents(form, "construction", skip=["insurance"]), "construction")
    assert decision.status == "approved"
    assert decision.conditions == ["Insurance must be received before work starts"]
    assert "Insurance must be received" in decision.vendor_message


def test_8_iso_9001_but_no_as9100():
    form = make_form(role="manufacturer", category="machined_parts")
    certificate = make_doc("quality_certificate", form, standard="ISO 9001")
    documents = replace(make_documents(form, "defence"), certificate)
    decision = run(form, documents, "defence")
    assert decision.status == "pending"
    assert problems(decision) == [("certificate_fits_work", "fix")]


def test_9_manufacturer():
    form = make_form(role="manufacturer", category="raw_materials", msme=True)
    assert run(form, org="manufacturer").status == "approved"


def test_10_it_services():
    form = make_form(role="service_provider", category="software_development", handles_data=True)
    assert run(form, org="it_services").status == "approved"


def test_11_blacklisted_pan():
    form = make_form()
    decision = run(form, blacklist=[known(pan=form.pan)])
    assert decision.status == "rejected"


# ---------- messages ----------

# mismatches and ownership are now explained to the vendor (PLAN section 11); these stay secret
SECRET_WORDS = ["blacklist", "duplicate", "another vendor", "already used", "china", "staff",
                "relationship", "director", "crestmoor"]


def assert_no_tip_off(message):
    for word in SECRET_WORDS:
        assert word not in message.lower(), word
    assert ACCOUNT not in message


def test_holds_never_tip_off_the_vendor():
    form = precision_parts_vendor().model_copy(update={"staff_relationship": "uncle"})
    documents = make_documents(form, "defence")
    documents = replace(documents, make_doc("bank_letter", form, account_number="1111", name="Zed"))
    documents = replace(documents, make_doc("pan_card", form, pan="AAACB9999C"))
    decision = run(form, documents, "defence",
                   blacklist=[known(account_number=ACCOUNT, directors=["Asha Rao"])],
                   existing=[known("V2", account_number=ACCOUNT)])
    assert decision.needs_reviewer
    assert_no_tip_off(decision.vendor_message)
    assert "being reviewed" in decision.vendor_message
    for title in ("Links to blacklisted vendors", "Already registered", "Bank details match bank proof"):
        assert title in decision.internal_note


def test_holds_with_hospital_staff_check_and_a_fix():
    form = make_form(staff_relationship="uncle")
    documents = make_documents(form, skip=["pan_card"])
    decision = run(form, documents, blacklist=[known(account_number=ACCOUNT)])
    assert decision.needs_vendor and decision.needs_reviewer
    assert "PAN card" in decision.vendor_message and "being reviewed" in decision.vendor_message
    assert_no_tip_off(decision.vendor_message)


def test_rejection_message_gives_no_reason():
    form = make_form()
    decision = run(form, blacklist=[known(pan=form.pan, reason="forged invoices")])
    assert_no_tip_off(decision.vendor_message)
    assert "forged" not in decision.vendor_message
    assert "forged" in decision.internal_note


def test_all_problems_are_reported_at_once():
    form = make_form(ifsc="bad")
    decision = run(form, make_documents(form, skip=["pan_card", "gst_certificate"]))
    assert decision.vendor_message.count("Upload your") == 2
    assert "IFSC" in decision.vendor_message


def test_run_checks_yields_the_same_results_one_by_one():
    form = make_form()
    stream = run_checks(form, make_documents(form), load_settings("hospital"), [], [], [], TODAY)
    assert next(stream).check_id == "required_documents"
    assert len(list(stream)) + 1 == len(run(form).checks)


@pytest.mark.parametrize("doc_type, fields, words", [
    ("pan_card", {"pan": "AAACB9999C"}, "PAN on the form"),
    ("gst_certificate", {"gstin": "27AAACB9999C1Z0"}, "GSTIN on the form"),
    ("bank_letter", {"account_number": "999988887777"}, "account number on the form"),
    ("bank_letter", {"name": "Someone Else"}, "name on your bank letter"),
    ("pan_card", {"name": "Someone Else"}, "name on your PAN card"),
])
def test_mismatches_are_explained_and_still_held(doc_type, fields, words):
    form = make_form()
    documents = replace(make_documents(form), make_doc(doc_type, form, **fields))
    decision = run(form, documents)
    assert decision.needs_vendor and decision.needs_reviewer
    assert words in decision.vendor_message
    assert "999988887777" not in decision.vendor_message and ACCOUNT not in decision.vendor_message
    assert "being reviewed" not in decision.vendor_message


def test_secret_checks_never_ask_the_vendor_for_anything():
    form = make_form(staff_relationship="uncle")
    documents = make_documents(form)
    broken = documents[0].model_copy(update={"fields": None, "error": "timeout"})
    decision = run(form, replace(documents, broken),
                   blacklist=[known(account_number=ACCOUNT), known("B2", pan=form.pan)],
                   existing=[known("V2", account_number=ACCOUNT)])
    secret = {"blacklist_pan", "blacklist_link", "duplicate_vendor", "staff_relationship",
              "document_readable"}
    failed = {r.check_id for r in decision.checks if r.status == "failed"}
    assert secret <= failed
    assert all(r.vendor_request is None for r in decision.checks if r.check_id in secret)
    assert all(r.vendor_problem is None for r in decision.checks if r.check_id in secret)
