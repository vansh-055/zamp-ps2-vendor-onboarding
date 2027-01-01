"""Tests that the sample vendors and their PDFs are consistent. No network."""

from datetime import date, timedelta

import pytest

from app import engine, settings
from app.checks import gstin_is_valid
from app.models import ReadDocument
from samples.generate import SAMPLE_MARK, build_all
from samples.scenarios import BLACKLIST, SCENARIOS, make_gstin

TODAY = date(2026, 1, 15)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    folder = tmp_path_factory.mktemp("samples")
    return build_all(folder, TODAY)


def scenario(scenario_id):
    return next(s for s in SCENARIOS if s.id == scenario_id)


def test_gstin_check_digit_matches_a_published_example():
    assert make_gstin("27", "AAPFU0939F") == "27AAPFU0939F1ZV"


def test_all_scenarios_present():
    assert [s.id for s in SCENARIOS] == ["1", "2", "3", "4", "5", "6a", "6b", "7", "8", "9",
                                         "10", "11", "12", "13", "14"]


# scenario 12 uses the placeholder numbers printed on a real form layout, flaws and all
@pytest.mark.parametrize("item", [s for s in SCENARIOS if s.id != "12"], ids=lambda s: s.id)
def test_identifiers_are_well_formed(item):
    form = item.form
    holder_letter = {"proprietorship": "P", "partnership": "F", "llp": "F"}.get(
        form.company_type, "C")
    assert form.pan[3] == holder_letter
    assert form.ifsc.startswith("DEMO0") and len(form.ifsc) == 11
    if form.gstin:  # scenario 13 declares no GST
        assert make_gstin(form.gstin[:2], form.gstin[2:12]) == form.gstin


def test_scenario_12_keeps_the_numbers_printed_on_the_picture():
    form = scenario("12").form
    assert form.gstin == "22ABCDE1234F1Z5" and form.pan == "ABCDE1234F"
    assert not gstin_is_valid(form.gstin)  # wrong check digit
    assert form.company_type == "proprietorship" and form.pan[3] != "P"
    assert form.ifsc.startswith("DEMO0")


def test_menu_labels_name_the_vendor():
    assert scenario("1").menu_label == "Kestrelvale Medisupply: everything correct"
    assert scenario("11").menu_label == "Gravelstone Medical Traders: PAN is on the blacklist"


def test_every_file_is_built_and_marked(built):
    for paths in built.values():
        for path in paths:
            content = path.read_bytes()
            assert content.startswith(b"%PDF")
            assert SAMPLE_MARK.encode() in content


def test_the_two_owner_scenarios_use_identical_files(built):
    hospital = {p.name: p.read_bytes() for p in built["6a"]}
    defence = {p.name: p.read_bytes() for p in built["6b"]}
    assert hospital == defence


def test_only_scenario_5_shares_a_bank_account_with_the_blacklist():
    accounts = {v.account_number for v in BLACKLIST}
    assert [s.id for s in SCENARIOS if s.form.account_number in accounts] == ["5"]


def test_only_scenario_11_is_on_the_blacklist_by_pan():
    pans = {v.pan for v in BLACKLIST}
    assert [s.id for s in SCENARIOS if s.form.pan in pans] == ["11"]


def test_different_vendors_never_share_pan_or_account():
    forms = [s.form for s in SCENARIOS if s.id != "6b"]
    assert len({f.pan for f in forms}) == len(forms)
    assert len({f.account_number for f in forms}) == len(forms)


def test_licence_expires_soon_and_its_replacement_does_not():
    item = scenario("2")
    old = next(d for d in item.documents(TODAY) if d.doc_type == "drug_licence")
    new = item.replacement(TODAY)
    assert old.truth.expiry_date == TODAY + timedelta(days=12)
    assert new.truth.expiry_date > TODAY + timedelta(days=365)
    assert new.filename != old.filename


@pytest.mark.parametrize("item", SCENARIOS, ids=lambda s: s.id)
def test_engine_gives_the_expected_result_for_a_perfect_reading(item):
    """Feeds the true values to the engine, so only the rules are being tested."""
    organisation = settings.load_settings(item.organisation_id)

    def decide(documents):
        reads = [ReadDocument(declared_type=d.doc_type, filename=d.filename, sha256=d.filename,
                              fields=d.truth) for d in documents]
        return engine.evaluate(item.form, reads, organisation, BLACKLIST, [], [], TODAY)

    documents = item.documents(TODAY)
    decision = decide(documents)
    failed = [c.check_id for c in decision.checks if c.status == "failed"]
    assert decision.status == item.expected_status
    main = [item.expected_check] if item.expected_check else []
    assert sorted(failed) == sorted(main + list(item.also_fails))

    if item.replacement:
        new = item.replacement(TODAY)
        documents = [new if d.doc_type == new.doc_type else d for d in documents]
        assert decide(documents).status == item.second_status


def test_scanned_copy_has_no_text_layer(built, tmp_path):
    pypdfium2 = pytest.importorskip("pypdfium2")
    from samples.check_reader import make_scan

    source = next(p for p in built["6a"] if p.name == "pan_card.pdf")
    scan = make_scan(source, tmp_path / "scan.pdf")
    page = pypdfium2.PdfDocument(scan)[0]
    assert scan.read_bytes().startswith(b"%PDF-")
    assert page.get_textpage().get_text_range().strip() == ""
