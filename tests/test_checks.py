"""A passing and a failing case for every check."""

import pytest
from engine_helpers import (ACCOUNT, GSTIN, IFSC, NAME, PAN, TODAY, in_days, known, make_doc,
                            make_documents, make_form, make_gstin, one, problems, replace, results,
                            run)

from app import messages
from app.checks import gstin_check_digit, normalise_name, similar_name
from app.engine import evaluate, run_checks
from app.models import CheckResult, Clearance, Owner, ReadDocument
from app.settings import load_settings


def run_with(doc_type, org="hospital", form=None, **fields):
    """A clean application in which one document has the given AI fields."""
    form = form or make_form()
    documents = replace(make_documents(form, org), make_doc(doc_type, form, **fields))
    return run(form, documents, org)


def test_clean_application_is_approved():
    decision = run()
    assert decision.status == "approved"
    assert problems(decision) == []


# ---------- required, readable, right type ----------

def test_required_documents_one_result_each():
    found = results(run(), "required_documents")
    assert {r.document for r in found} == {"pan_card", "gst_certificate", "bank_proof",
                                           "incorporation_certificate", "dealer_authorisation"}
    assert all(r.status == "passed" for r in found)


def test_missing_document_is_one_fix_without_a_cascade():
    form = make_form()
    decision = run(form, make_documents(form, skip=["pan_card"]))
    assert problems(decision) == [("required_documents", "fix")]
    assert one(decision, "pan_matches").status == "skipped"
    assert decision.status == "pending" and decision.needs_vendor and not decision.needs_reviewer


def test_gst_not_required_without_gstin():
    form = make_form(gstin=None)
    decision = run(form)
    assert decision.status == "approved"
    for check_id in ("gstin_format", "gstin_contains_pan", "gstin_matches"):
        assert one(decision, check_id).status == "skipped"


def test_cancelled_cheque_counts_as_bank_proof():
    form = make_form()
    documents = make_documents(form, skip=["bank_letter"])
    documents.append(make_doc("cancelled_cheque", form, stamped=False, signed=False, issue_date=None))
    decision = run(form, documents)
    assert decision.status == "approved"
    assert one(decision, "bank_proof_complete").status == "skipped"


def failed_read(doc_type="pan_card"):
    return ReadDocument(declared_type=doc_type, filename="p.pdf", sha256="x", error="timeout")


def test_failed_reading_is_a_hold():
    form = make_form()
    decision = run(form, replace(make_documents(form), failed_read()))
    assert problems(decision) == [("document_readable", "hold")]
    pan_required = [r for r in results(decision, "required_documents") if r.document == "pan_card"]
    assert pan_required[0].status == "skipped"
    assert one(decision, "pan_matches").status == "skipped"
    assert decision.status == "pending" and decision.needs_reviewer and not decision.needs_vendor
    assert "clearer copy" not in decision.vendor_message


def test_unreadable_file_is_a_fix_asking_for_a_clearer_copy():
    decision = run_with("pan_card", readable=False)
    assert problems(decision) == [("document_readable", "fix")]
    assert one(decision, "pan_matches").status == "skipped"
    assert decision.status == "pending" and decision.needs_vendor and not decision.needs_reviewer
    assert "clearer copy of your PAN card" in decision.vendor_message


def test_wrong_type_is_one_fix_and_its_fields_are_not_used():
    decision = run_with("pan_card", seen_type="gst_certificate", pan="BBBCB0000B", name="Someone Else")
    assert problems(decision) == [("document_right_type", "fix")]
    assert one(decision, "pan_matches").status == "skipped"
    assert decision.status == "pending" and not decision.needs_reviewer


def test_an_unrecognised_document_goes_to_a_reviewer_and_is_still_compared():
    decision = run_with("pan_card", seen_type="other")
    assert problems(decision) == [("document_right_type", "hold")]
    assert decision.status == "pending" and not decision.needs_vendor
    assert one(decision, "pan_matches").status == "passed"
    wrong = run_with("pan_card", seen_type="other", pan="BBBCB0000B")
    assert ("pan_matches", "hold") in problems(wrong)


def test_a_cheque_without_a_name_asks_for_one_with_it():
    form = make_form()
    others = [d for d in make_documents(form) if d.declared_type != "bank_letter"]
    decision = run(form, others + [make_doc("cancelled_cheque", form, name=None)])
    result = one(decision, "bank_name_matches")
    assert result.outcome == "hold" and "name printed on it" in result.vendor_request


def test_documents_not_required_are_ignored():
    form = make_form()
    extra = make_doc("insurance", form, readable=False, name="Wrong", expiry_date=in_days(-5))
    decision = run(form, make_documents(form) + [extra])
    assert decision.status == "approved"


# ---------- formats ----------

@pytest.mark.parametrize("pan", ["AAACA123B", "1AACA1234B", "AAACA12345"])
def test_bad_pan_format(pan):
    decision = run(make_form(pan=pan))
    assert one(decision, "pan_format").outcome == "fix"
    assert one(decision, "pan_holder_type").status == "skipped"


def test_pan_format_accepts_lower_case_and_spaces():
    assert one(run(make_form(pan=" aaaca1234b ")), "pan_format").status == "passed"


@pytest.mark.parametrize("company_type, letter", [
    ("proprietorship", "P"), ("partnership", "F"), ("llp", "F"),
    ("private_limited", "C"), ("public_limited", "C")])
def test_pan_holder_type(company_type, letter):
    good = run(make_form(company_type=company_type, pan=f"AAA{letter}A1234B"))
    assert one(good, "pan_holder_type").status == "passed"
    bad = run(make_form(company_type=company_type, pan="AAATA1234B"))
    assert one(bad, "pan_holder_type").outcome == "fix"


def test_gstin_check_digit_known_value():
    assert gstin_check_digit("27AAPFU0939F1Z") == "V"


def test_gstin_wrong_check_digit():
    wrong = GSTIN[:14] + ("0" if GSTIN[14] != "0" else "1")
    decision = run(make_form(gstin=wrong))
    assert one(decision, "gstin_format").outcome == "fix"
    assert one(decision, "gstin_contains_pan").status == "skipped"


def test_gstin_format_passes():
    assert one(run(), "gstin_format").status == "passed"


def test_ifsc_format():
    assert one(run(), "ifsc_format").status == "passed"
    for bad in ["DEMO1000001", "DEM00000001", "DEMO000001"]:
        assert one(run(make_form(ifsc=bad)), "ifsc_format").outcome == "fix"


def test_ifsc_of_an_unknown_bank_goes_to_a_person():
    result = one(run(make_form(ifsc="ZZZZ0123456")), "ifsc_format")
    assert result.outcome == "hold" and "bank code" in result.reason


def proprietor_bank_name(holder, legal="Kavita Sharma"):
    form = make_form(company_type="proprietorship", legal_name=legal)
    return one(run_with("bank_letter", form=form, name=holder), "bank_name_matches")


@pytest.mark.parametrize("holder", ["KAVITA R SHARMA", "Smt Kavita Sharma", "Sharma Kavita", "Kavita Sharmaa"])
def test_a_proprietors_bank_name_may_differ_by_initials_titles_or_spelling(holder):
    result = proprietor_bank_name(holder)
    assert result.status == "passed"


@pytest.mark.parametrize("holder", ["Kavita", "Rohan Mehta", "Kavita Rao"])
def test_a_different_person_is_still_a_hold(holder):
    assert proprietor_bank_name(holder).outcome == "hold"


def test_a_company_bank_name_must_still_be_exact():
    form = make_form(legal_name="Acme Traders Private Limited")
    result = one(run_with("bank_letter", form=form, name="Acme Private Limited"), "bank_name_matches")
    assert result.outcome == "hold"


# ---------- bank letter, expiry, certificate ----------

@pytest.mark.parametrize("field, value", [
    ("stamped", False), ("signed", False), ("issue_date", None)])
def test_bank_letter_incomplete(field, value):
    decision = run_with("bank_letter", **{field: value})
    result = one(decision, "bank_proof_complete")
    assert result.outcome == "fix"
    assert "9012" in result.vendor_request and ACCOUNT not in result.vendor_request


@pytest.mark.parametrize("field", ["stamped", "signed"])
def test_bank_letter_not_sure_is_a_hold_that_does_not_blame_the_vendor(field):
    decision = run_with("bank_letter", **{field: None})
    result = one(decision, "bank_proof_complete")
    assert result.outcome == "hold" and "look at the letter" in result.reason
    assert result.vendor_problem is None and result.vendor_request is None
    assert decision.status == "pending"
    assert decision.needs_reviewer and not decision.needs_vendor
    assert messages.VERIFYING in decision.vendor_message


def test_bank_letter_missing_and_unsure_still_asks_the_vendor():
    result = one(run_with("bank_letter", stamped=False, signed=None), "bank_proof_complete")
    assert result.outcome == "fix"
    assert "bank stamp" in result.vendor_problem and "signature" not in result.vendor_problem


def test_a_reviewer_can_clear_an_unsure_bank_letter():
    form = make_form()
    documents = replace(make_documents(form), make_doc("bank_letter", form, signed=None))
    held = one(run(form, documents), "bank_proof_complete")
    clearance = Clearance(check_id=held.check_id, document=held.document,
                          evidence=held.evidence, reason="Signature is there")
    assert run(form, documents, clearances=[clearance]).status == "approved"


def test_bank_letter_complete():
    assert one(run(), "bank_proof_complete").status == "passed"


@pytest.mark.parametrize("days, outcome", [(-1, "fix"), (0, "fix"), (30, "fix"), (31, None)])
def test_expiry_with_warning_period(days, outcome):
    decision = run_with("dealer_authorisation", expiry_date=in_days(days))
    assert one(decision, "document_expiry").outcome == outcome


def test_required_expiry_date_not_read_is_a_hold():
    decision = run_with("dealer_authorisation", expiry_date=None)
    assert one(decision, "document_expiry").outcome == "hold"
    assert decision.status == "pending"


def test_printed_expiry_is_checked_even_without_a_warning_period():
    decision = run_with("incorporation_certificate", expiry_date=in_days(-1))
    assert problems(decision) == [("document_expiry", "fix")]


def test_expiry_one_result_per_document():
    form = make_form(category="medicines")
    assert len(results(run(form), "document_expiry")) == 2


def defence_form(**changes):
    return make_form(category="machined_parts", role="manufacturer", **changes)


@pytest.mark.parametrize("category, standard, status", [
    ("machined_parts", "AS9100D", "passed"),
    ("machined_parts", "ISO 9001:2015", "failed"),
    ("special_processes", "NADCAP", "passed"),
    ("general_supplies", "ISO 9001:2015", "passed"),
])
def test_certificate_fits_work(category, standard, status):
    form = make_form(category=category, role="manufacturer")
    decision = run_with("quality_certificate", "defence", form, standard=standard)
    assert one(decision, "certificate_fits_work").status == status


def test_certificate_without_a_standard_is_a_hold():
    decision = run_with("quality_certificate", "defence", defence_form(), standard=None)
    assert one(decision, "certificate_fits_work").outcome == "hold"


def test_certificate_category_with_no_rule_is_a_hold():
    settings = load_settings("defence")
    del settings.checks.certificate_fits_work.accepted["machined_parts"]
    form = defence_form()
    decision = evaluate(form, make_documents(form, "defence"), settings, [], [], [], TODAY)
    assert one(decision, "certificate_fits_work").outcome == "hold"


@pytest.mark.parametrize("org", ["hospital", "defence"])
def test_unknown_category_raises(org):
    form = make_form(category="Medicines")
    arguments = (form, [], load_settings(org), [], [], [], TODAY)
    with pytest.raises(ValueError, match="unknown category 'Medicines'"):
        evaluate(*arguments)
    with pytest.raises(ValueError, match="unknown category"):
        list(run_checks(*arguments))


def test_security_certificate_only_when_handling_data():
    form = make_form(category="cloud_services", role="service_provider", handles_data=True)
    assert one(run(form, org="it_services"), "certificate_fits_work").status == "passed"
    bad = run_with("security_certificate", "it_services", form, standard="ISO 9001")
    assert one(bad, "certificate_fits_work").outcome == "fix"
    quiet = run(form.model_copy(update={"handles_data": False}), org="it_services")
    assert one(quiet, "certificate_fits_work").status == "skipped"


def test_disabled_optional_checks_give_no_results():
    decision = run()
    assert results(decision, "certificate_fits_work") == []
    assert results(decision, "ownership") == []


# ---------- matching ----------

@pytest.mark.parametrize("doc_type, field, value, check_id", [
    ("pan_card", "pan", "AAACB9999C", "pan_matches"),
    ("pan_card", "pan", None, "pan_matches"),
    ("gst_certificate", "gstin", make_gstin("AAACB9999C"), "gstin_matches"),
    ("gst_certificate", "gstin", None, "gstin_matches"),
    ("bank_letter", "account_number", "999999999999", "bank_details_match"),
    ("bank_letter", "account_number", None, "bank_details_match"),
    ("bank_letter", "ifsc", "DEMO0000999", "bank_details_match"),
    ("bank_letter", "ifsc", None, "bank_details_match"),
    ("bank_letter", "name", "Asha Rao", "bank_name_matches"),
    ("bank_letter", "name", None, "bank_name_matches"),
    ("pan_card", "name", "Acme Supply Private Limited", "names_match"),
    ("incorporation_certificate", "name", None, "names_match"),
])
def test_mismatch_or_missing_value_is_a_hold(doc_type, field, value, check_id):
    decision = run_with(doc_type, **{field: value})
    assert problems(decision) == [(check_id, "hold")]
    assert decision.status == "pending"


def test_match_checks_pass():
    decision = run()
    for check_id in ("pan_matches", "gstin_contains_pan", "gstin_matches",
                     "bank_details_match", "bank_name_matches"):
        assert one(decision, check_id).status == "passed"
    assert all(r.status == "passed" for r in results(decision, "names_match"))


def test_gstin_for_another_pan_is_a_hold():
    form = make_form(gstin=make_gstin("AAACB9999C"))
    assert problems(run(form)) == [("gstin_contains_pan", "hold")]


def test_spaces_in_account_number_do_not_matter():
    decision = run_with("bank_letter", account_number="1234 5678 9012", ifsc=IFSC.lower())
    assert one(decision, "bank_details_match").status == "passed"


@pytest.mark.parametrize("written", [
    "M/s Acme Supplies Pvt. Ltd.", "ACME SUPPLIES PVT LTD", "Acme  Supplies (Private) Limited"])
def test_names_that_are_equal(written):
    assert normalise_name(written) == normalise_name(NAME)


def test_ampersand_equals_and_but_similar_is_not_equal():
    assert normalise_name("A & B Traders") == normalise_name("A and B Traders")
    assert normalise_name("Acme Supply") != normalise_name("Acme Supplies")


def test_proprietorship_may_use_the_owners_name():
    form = make_form(company_type="proprietorship", owner_name="Asha Rao", pan="AAAPA1234B",
                     gstin=make_gstin("AAAPA1234B"), legal_name="Acme Traders")
    documents = make_documents(form)
    documents = replace(documents, make_doc("pan_card", form, name="Asha Rao"))
    documents = replace(documents, make_doc("bank_letter", form, name="ASHA RAO"))
    assert run(form, documents).status == "approved"


def test_a_company_may_not_use_the_owners_name():
    decision = run_with("bank_letter", form=make_form(owner_name="Asha Rao"), name="Asha Rao")
    assert one(decision, "bank_name_matches").outcome == "hold"


# ---------- restricted ----------

def test_blacklisted_pan_is_rejected():
    decision = run(blacklist=[known(pan=PAN.lower())])
    assert one(decision, "blacklist_pan").outcome == "reject"
    assert decision.status == "rejected"
    assert not decision.needs_vendor and not decision.needs_reviewer


@pytest.mark.parametrize("entry", [
    {"account_number": ACCOUNT},
    {"directors": ["ASHA  RAO"]},
    {"legal_name": "Acme Suplies Pvt Ltd"},
])
def test_blacklist_link_is_a_hold(entry):
    decision = run(blacklist=[known(**entry)])
    assert problems(decision) == [("blacklist_link", "hold")]


def test_no_blacklist_match():
    decision = run(blacklist=[known(account_number="555", directors=["Nobody"])])
    assert one(decision, "blacklist_pan").status == "passed"
    assert one(decision, "blacklist_link").status == "passed"
    assert not similar_name("Acme Supplies", "Zenith Surgicals")


@pytest.mark.parametrize("entry", [{"pan": PAN}, {"account_number": ACCOUNT}])
def test_duplicate_vendor(entry):
    assert problems(run(existing=[known(**entry)])) == [("duplicate_vendor", "hold")]


def test_not_a_duplicate():
    assert one(run(existing=[known(account_number="555")]), "duplicate_vendor").status == "passed"


def test_staff_relationship():
    assert one(run(), "staff_relationship").status == "passed"
    decision = run(make_form(staff_relationship="Brother works in purchasing"))
    assert problems(decision) == [("staff_relationship", "hold")]


# ---------- ownership ----------

def owners(*rows):
    return [Owner(name=name, country=country, percent=percent) for name, country, percent in rows]


@pytest.mark.parametrize("foreign, status", [(25, "passed"), (25.01, "failed")])
def test_ownership_limit_is_strictly_greater(foreign, status):
    form = defence_form(owners=owners(("A", "India", 100 - foreign), ("B", "china", foreign)))
    assert one(run(form, org="defence"), "ownership").status == status


def test_listed_holdings_are_added_together():
    form = defence_form(owners=owners(("A", "India", 70), ("B", "CHINA", 15), ("C", " Nepal ", 15)))
    assert one(run(form, org="defence"), "ownership").outcome == "hold"


def test_unlisted_country_does_not_count():
    form = defence_form(owners=owners(("A", "Japan", 100)))
    assert one(run(form, org="defence"), "ownership").status == "passed"


def test_declaration_that_differs_from_the_form_is_a_hold():
    decision = run_with("ownership_declaration", "defence", defence_form(),
                        owners=owners(("Asha Rao", "India", 60), ("Li", "China", 40)))
    assert problems(decision) == [("ownership", "hold")]
    assert "differ" in one(decision, "ownership").reason


def test_declaration_with_no_owners_is_a_hold():
    decision = run_with("ownership_declaration", "defence", defence_form(), owners=[])
    assert one(decision, "ownership").outcome == "hold"


def test_no_owners_on_the_form_is_a_hold():
    assert one(run(defence_form(owners=[]), org="defence"), "ownership").outcome == "hold"


def test_missing_declaration_is_skipped_not_passed():
    form = defence_form()
    documents = make_documents(form, "defence", skip=["ownership_declaration"])
    decision = run(form, documents, "defence")
    assert one(decision, "ownership").status == "skipped"
    assert problems(decision) == [("required_documents", "fix")]


def foreign_form():
    return defence_form(owners=owners(("A", "India", 60), ("B", "China", 40)))


def test_competent_authority_registration_allows_the_holding():
    form = foreign_form()
    documents = make_documents(form, "defence") + [make_doc("competent_authority_registration", form)]
    assert run(form, documents, "defence").status == "approved"


@pytest.mark.parametrize("fields", [
    {"readable": False}, {"seen_type": "other"}, {"name": "Another Company"},
    {"expiry_date": in_days(-1)}])
def test_bad_registration_does_not_allow_the_holding(fields):
    form = foreign_form()
    registration = make_doc("competent_authority_registration", form, **fields)
    decision = run(form, make_documents(form, "defence") + [registration], "defence")
    assert one(decision, "ownership").outcome == "hold"


def test_hidden_share_that_could_break_the_limit_is_a_hold():
    form = defence_form(owners=owners(("Asha Rao", "India", 60)))
    decision = run(form, org="defence")  # the declaration lists the same single owner
    assert problems(decision) == [("ownership", "hold")]
    reason = one(decision, "ownership").reason
    assert "40% is undisclosed" in reason and "owned from a listed country" not in reason


@pytest.mark.parametrize("listed, indian, status", [
    (0, 75, "passed"), (0, 74, "failed"), (10, 85, "passed"), (20, 70, "failed")])
def test_listed_plus_undisclosed_share(listed, indian, status):
    form = defence_form(owners=owners(("A", "India", indian), ("B", "China", listed)))
    assert one(run(form, org="defence"), "ownership").status == status


def test_registration_covers_an_undisclosed_share():
    form = defence_form(owners=owners(("A", "India", 60)))
    documents = make_documents(form, "defence") + [make_doc("competent_authority_registration", form)]
    assert run(form, documents, "defence").status == "approved"


@pytest.mark.parametrize("total, status", [(100.5, "passed"), (100.6, "failed"), (130, "failed")])
def test_ownership_above_100_percent_is_a_hold(total, status):
    form = defence_form(owners=owners(("A", "India", total)))
    documents = make_documents(form, "defence") + [make_doc("competent_authority_registration", form)]
    assert one(run(form, documents, "defence"), "ownership").status == status


def test_ownership_is_said_once_when_form_and_declaration_agree():
    reason = one(run(foreign_form(), org="defence"), "ownership").reason
    assert reason == ("40% is owned from a listed country (limit 25%), "
                      "and there is no competent authority registration.")


def test_people_read_no_internal_ids():
    form = make_form(company_type="private_limited", pan="AAAPA1234B")
    decision = run(form)
    text = decision.internal_note + " ".join(r.reason for r in decision.checks)
    for raw in ("private_limited", "pan_holder_type", "gstin_contains_pan", "[", "item(s)"):
        assert raw not in text, raw
    assert "a private limited company" in text


# ---------- what the vendor is told ----------

def ownership_result(rows, **declared):
    form = defence_form(owners=owners(*rows))
    if declared:
        return one(run_with("ownership_declaration", "defence", form, **declared), "ownership")
    return one(run(form, org="defence"), "ownership")


@pytest.mark.parametrize("rows, words", [
    ([("A", "India", 70), ("B", "China", 30)], ["30% of your business is owned from a listed country", "25%"]),
    ([("A", "India", 60)], ["owners of 40% of your business are not disclosed", "25%"]),
    ([("A", "India", 80), ("B", "India", 40)], ["add up to 120%, not 100%"]),
])
def test_the_vendor_is_told_the_share_and_the_limit(rows, words):
    result = ownership_result(rows)
    for word in words:
        assert word in result.vendor_problem
    assert result.vendor_request and result.vendor_request not in result.vendor_problem


def test_the_vendor_is_told_that_form_and_declaration_disagree():
    result = ownership_result([("Asha Rao", "India", 100)],
                              owners=owners(("Asha Rao", "India", 60), ("Li", "China", 40)))
    assert "not the same as on your ownership declaration" in result.vendor_problem
    assert "By your declaration: 40% of your business" in result.vendor_problem


def test_problem_and_request_always_come_together():
    form = make_form(pan="BAD", ifsc="BAD", staff_relationship="uncle")
    decision = run(form, make_documents(form, skip=["pan_card"]))
    for result in decision.checks:
        assert bool(result.vendor_problem) == bool(result.vendor_request), result.check_id


def test_an_old_saved_result_without_a_problem_still_opens():
    saved = ('{"check_id": "pan_format", "title": "PAN format", "kind": "valid", "status": "failed", '
             '"outcome": "fix", "reason": "wrong", "vendor_request": "Correct your PAN."}')
    result = CheckResult.model_validate_json(saved)
    assert result.vendor_problem is None
    assert messages.problems_and_fixes([result]) == ["1. Correct your PAN."]


# ---------- the PAN card's date of birth or incorporation ----------

def test_the_pan_date_on_the_form_is_checked_against_the_card():
    from datetime import date as day
    form = make_form(pan_date=day(1984, 8, 14))
    same = one(run_with("pan_card", form=form, pan_date=day(1984, 8, 14)), "pan_matches")
    assert same.status == "passed"
    other = one(run_with("pan_card", form=form, pan_date=day(1985, 8, 14)), "pan_matches")
    assert other.outcome == "hold" and "date of birth or incorporation" in other.vendor_problem
    unread = one(run_with("pan_card", form=form, pan_date=None), "pan_matches")
    assert unread.outcome == "hold" and "could not read" in unread.vendor_problem


def test_no_pan_date_on_the_form_means_no_date_check():
    assert one(run_with("pan_card", pan_date=None), "pan_matches").status == "passed"
