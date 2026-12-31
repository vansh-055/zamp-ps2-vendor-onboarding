"""The audit trail: what it records, what it must never record, and who may read it."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import audit, pipeline, store, writer
from app.web import app
from samples.scenarios import SCENARIOS
from web_helpers import app_data, finished, sample_folder, scenario, submit  # noqa: F401

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def client(app_data):
    with TestClient(app, headers=ORIGIN) as test_client:
        yield test_client


def kinds(vendor_id):
    return [e["what"] for e in audit.events(vendor_id)]


def test_every_step_from_submission_to_sending(app_data):
    vendor_id, run_id = submit(app_data, "4")
    email = store.latest_email(vendor_id)
    pipeline.send_email(email["id"], vendor_id, "New subject", "New text", "hospital")
    hold = next(p for p, r in enumerate(store.list_checks(run_id)) if pipeline.can_clear(r))
    finished(pipeline.clear_hold(vendor_id, run_id, hold, "Checked by phone", "hospital"))
    pipeline.reject(vendor_id, "Changed our mind", "hospital")

    found = kinds(vendor_id)
    for what in ["submission", "file", "run_started", "ai_read", "check", "decision", "ai_draft", "draft",
                 "edited", "approved", "sent", "cleared", "reading_reused", "rejected"]:
        assert what in found, what
    events = {e["what"]: e for e in audit.events(vendor_id)}
    assert len([w for w in found if w == "check"]) >= len(store.list_checks(run_id))
    first = {e["what"]: e for e in reversed(audit.events(vendor_id))}
    assert first["file"]["output"]["sha256"] == store.latest_submission(vendor_id)["documents"][0]["sha256"]
    assert {"purpose", "model", "prompt_version"} <= first["ai_read"]["input"].keys()
    assert {"success", "seconds"} <= first["ai_read"]["output"].keys()
    assert first["decision"]["output"]["rule applied"]
    assert first["ai_draft"]["input"]["sent"]["items"]
    assert first["ai_draft"]["output"]["accepted_by_our_checks"] is True
    assert first["edited"]["output"]["message"] == "New text"
    assert events["rejected"]["output"]["reviewer's reason (internal)"] == "Changed our mind"


def test_refused_and_failed_ai_calls_are_recorded(app_data, monkeypatch):
    def broken(payload):
        raise writer.WriteProblem("The AI service did not answer.")

    monkeypatch.setattr(writer, "ask_ai", broken)
    vendor_id, _ = submit(app_data, "2")
    call = next(e for e in audit.events(vendor_id) if e["what"] == "ai_draft")
    assert call["output"]["success"] is False and "could not" in call["title"]


@pytest.mark.parametrize("chosen", SCENARIOS, ids=[s.id for s in SCENARIOS])
def test_no_full_account_number_anywhere(app_data, chosen):
    vendor_id, _ = submit(app_data, chosen.id)
    number = chosen.form.account_number
    recorded = json.dumps(audit.events(vendor_id))
    assert number not in recorded and number[-4:] in recorded


@pytest.mark.parametrize("text", ["account 123456789012", "1234 5678 9012", "1234-5678-9012-34"])
def test_numbers_typed_by_people_are_cut_down(text):
    safe = audit.without_account_numbers({"reason": text})["reason"]
    assert "ending" in safe and "1234567" not in safe and "5678 9012" not in safe


def test_dates_and_fingerprints_are_left_alone():
    values = {"date": "2027-01-08", "sha256": "ab12" + "1234567890" * 6, "gstin": "27AAKCK4821Q1Z5"}
    assert audit.without_account_numbers(values) == values


def test_events_cannot_be_changed(app_data):
    submit(app_data, "1")
    with pytest.raises(sqlite3.DatabaseError):
        store.execute("UPDATE audit_events SET title = 'x'")


def test_page_filter_and_download(client, app_data):
    vendor_id, _ = submit(app_data, "4")
    page = client.get(f"/vendors/{vendor_id}/audit")
    assert page.status_code == 200 and "checks run" in page.text and "Raw JSON" in page.text
    assert "Decision: Pending" in page.text
    only_ai = client.get(f"/vendors/{vendor_id}/audit?who=ai").text
    assert "The AI read" in only_ai and "Decision: Pending" not in only_ai
    download = client.get(f"/vendors/{vendor_id}/audit.json")
    assert "attachment" in download.headers["content-disposition"]
    assert len(download.json()["events"]) == len(audit.events(vendor_id))


def test_settings_changes_keep_before_and_after(client):
    client.post("/settings/hospital", data={"own_max": "25"})
    event = audit.events(org_id="hospital")[-1]
    assert event["what"] == "settings" and "documents" in event["output"]["changed"]
    assert event["input"]["before"] != event["output"]["after"]
    assert "Settings changed" in client.get("/settings/hospital/audit").text
