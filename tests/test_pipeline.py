from datetime import date

import pytest

from app import engine, pipeline, reader, store
from samples.scenarios import SCENARIOS
from web_helpers import (app_data, enter_by_hand, fake_read, finished, sample_folder, scenario,  # noqa: F401
                         submit, upload_sample)


def failed(run_id):
    return {r.check_id for r in store.list_checks(run_id) if r.status == "failed" and not r.cleared_by}


@pytest.mark.parametrize("chosen", SCENARIOS, ids=[s.id for s in SCENARIOS])
def test_every_scenario(app_data, chosen):
    vendor_id, run_id = submit(app_data, chosen.id)
    vendor = store.get_vendor(vendor_id)
    assert store.get_run(run_id)["state"] == "done"
    assert vendor["status"] == chosen.expected_status
    expected = {chosen.expected_check, *chosen.also_fails} - {None}
    assert failed(run_id) == expected
    stages = store.list_stages(run_id)
    assert [s["status"] for s in stages] == ["done"] * 8
    assert all(s["started_at"] and s["finished_at"] and s["message"] for s in stages)
    assert store.get_run(run_id)["settings_json"]


def resubmit_with_renewed_licence(folder, vendor_id):
    chosen = scenario("2")
    renewed = chosen.replacement(date.today())
    old = store.latest_submission(vendor_id)["documents"]
    ids = [d["id"] for d in old if d["declared_type"] != "drug_licence"]
    ids.append(upload_sample(folder, "2", renewed))
    return pipeline.resubmit(vendor_id, chosen.form, ids)


def test_resubmission_reuses_unchanged_files_and_approves(app_data, monkeypatch):
    vendor_id, first = submit(app_data, "2")
    read = []
    monkeypatch.setattr(reader, "read_document", lambda p, t: read.append(t) or fake_read(p, t))

    run_id = resubmit_with_renewed_licence(app_data, vendor_id)
    finished(run_id)

    assert read == ["drug_licence"]
    documents = store.list_run_documents(run_id)
    assert sum(d["reading"].reused for d in documents) == len(documents) - 1
    assert store.get_vendor(vendor_id)["status"] == "approved"
    assert len(store.list_runs(vendor_id)) == 2
    assert failed(first) == {"document_expiry"}  # history is unchanged


def test_failed_reading_is_retried_by_run_again(app_data, monkeypatch):
    def flaky(path, declared_type):
        reading = fake_read(path, declared_type)
        if declared_type == "pan_card":
            return reading.model_copy(update={"fields": None, "error": "The AI took too long."})
        return reading

    monkeypatch.setattr(reader, "read_document", flaky)
    vendor_id, first = submit(app_data, "1")
    assert store.get_vendor(vendor_id)["needs_reviewer"]
    held = [(i, r) for i, r in enumerate(store.list_checks(first)) if r.outcome == "hold"]
    assert [r.check_id for _, r in held] == ["document_readable"]
    with pytest.raises(pipeline.NotAllowed):
        pipeline.clear_hold(vendor_id, first, held[0][0], "looks fine")

    monkeypatch.setattr(reader, "read_document", fake_read)
    second = pipeline.read_again(vendor_id)
    finished(second)
    pan = next(d for d in store.list_run_documents(second) if d["declared_type"] == "pan_card")
    assert not pan["reading"].reused
    assert store.get_vendor(vendor_id)["status"] == "approved"


def held_position(run_id):
    return next(i for i, r in enumerate(store.list_checks(run_id)) if pipeline.can_clear(r))


def test_clearing_a_hold_needs_a_reason_and_approves(app_data):
    vendor_id, first = submit(app_data, "3")
    with pytest.raises(pipeline.NotAllowed):
        pipeline.clear_hold(vendor_id, first, held_position(first), "   ")

    second = pipeline.clear_hold(vendor_id, first, held_position(first), "Group company, verified")
    finished(second)

    assert store.get_vendor(vendor_id)["status"] == "approved"
    assert store.list_clearances(vendor_id)[0].check_id == "gstin_contains_pan"
    assert store.list_actions(vendor_id)[0]["reason"] == "Group company, verified"
    with pytest.raises(pipeline.NotAllowed):  # the first run is no longer the latest
        pipeline.clear_hold(vendor_id, first, 0, "again")


def test_manual_rejection_is_neutral_and_final(app_data):
    vendor_id, _ = submit(app_data, "5")
    pipeline.reject(vendor_id, "Same people as Crestmoor")
    vendor = store.get_vendor(vendor_id)
    assert vendor["status"] == "rejected"
    assert "Crestmoor" not in vendor["rejection_message"]
    assert store.list_actions(vendor_id)[0]["reason"] == "Same people as Crestmoor"
    for action in (lambda: pipeline.read_again(vendor_id),
                   lambda: pipeline.resubmit(vendor_id, scenario("5").form, [])):
        with pytest.raises(pipeline.NotAllowed):
            action()


def test_condition_goes_when_the_document_arrives(app_data):
    vendor_id, _ = submit(app_data, "7")
    assert store.get_vendor(vendor_id)["has_conditions"]
    insurance = store.save_upload(b"%PDF-insurance", "insurance", "insurance.pdf", ".pdf")
    from web_helpers import TRUTHS
    from samples.scenarios import document
    TRUTHS[insurance["sha256"]] = document(
        "insurance", name=scenario("7").form.legal_name,
        expiry_date=date(date.today().year + 2, 1, 1)).truth
    ids = [d["id"] for d in store.latest_submission(vendor_id)["documents"]] + [insurance["id"]]
    finished(pipeline.resubmit(vendor_id, scenario("7").form, ids))
    vendor = store.get_vendor(vendor_id)
    assert vendor["status"] == "approved" and not vendor["has_conditions"]


def test_a_vendor_entered_by_hand_is_still_checked_for_duplicates(app_data):
    first, _ = submit(app_data, "1")
    _, run_id = enter_by_hand(app_data, "1")
    assert failed(run_id) == {"duplicate_vendor"}
    assert len(store.list_vendors()) == 2  # nothing was archived


def test_crash_in_a_stage_is_pending_for_a_reviewer(app_data, monkeypatch):
    def boom(**arguments):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(engine, "evaluate", boom)
    vendor_id, run_id = submit(app_data, "1")
    run = store.get_run(run_id)
    vendor = store.get_vendor(vendor_id)
    assert run["state"] == "error" and "secret" not in run["error"]
    assert vendor["status"] == "pending" and vendor["needs_reviewer"]
    assert store.list_stages(run_id)[6]["status"] == "failed"


def test_unknown_category_ends_as_pending_not_approved(app_data):
    chosen = scenario("1")
    form = chosen.form.model_copy(update={"category": "nonsense"})
    vendor_id, run_id = pipeline.submit_new("hospital", form, [])
    finished(run_id)
    assert store.get_vendor(vendor_id)["status"] == "pending"


def test_interrupted_run_is_marked_and_can_be_run_again(app_data):
    vendor_id, _ = submit(app_data, "1")
    submission = store.latest_submission(vendor_id)
    stuck = store.create_run(vendor_id, submission["id"], "Run again", pipeline.STAGES)
    with pytest.raises(pipeline.NotAllowed):
        pipeline.read_again(vendor_id)  # only one run at a time

    pipeline.recover_interrupted()

    assert store.get_run(stuck)["state"] == "interrupted"
    assert store.get_vendor(vendor_id)["status"] == "pending"
    finished(pipeline.read_again(vendor_id))
    assert store.get_vendor(vendor_id)["status"] == "approved"


def test_run_is_marked_done_only_after_everything_else(app_data, monkeypatch):
    seen = []
    record = pipeline.record_outcome
    monkeypatch.setattr(pipeline, "record_outcome", lambda run_id, decision: (
        seen.append(store.get_run(run_id)["state"]), record(run_id, decision)))
    finish = store.finish_stage
    monkeypatch.setattr(store, "finish_stage", lambda run_id, number, *rest, **more: (
        seen.append(store.get_run(run_id)["state"]), finish(run_id, number, *rest, **more)))
    submit(app_data, "1")
    assert set(seen) == {"running"} and len(seen) == 9


def test_an_older_run_cannot_overwrite_a_newer_one(app_data):
    vendor_id, first = submit(app_data, "2")
    finished(resubmit_with_renewed_licence(app_data, vendor_id))
    old = engine.Decision.model_validate_json(store.get_run(first)["decision_json"])

    pipeline.record_outcome(first, old)  # the older run reports late
    pipeline.stop_run(first, "error", "late failure")

    assert store.get_vendor(vendor_id)["status"] == "approved"


def test_the_live_run_says_a_read_is_being_tried_again(app_data, monkeypatch):
    seen = []

    def busy_once(path, declared_type):
        reader._say_trying_again(2)  # what the reader does before its second try
        seen.append([row["message"] for row in
                     store.fetch_all("SELECT message FROM run_documents WHERE status = 'reading'")])
        return fake_read(path, declared_type)

    monkeypatch.setattr(reader, "read_document", busy_once)
    submit(app_data, "1")
    assert seen and all(any("Trying again (try 2)" in message for message in shown) for shown in seen)
