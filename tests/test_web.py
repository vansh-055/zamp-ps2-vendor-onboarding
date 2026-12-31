import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import pipeline, store
from app.web import app
from web_helpers import app_data, finished, sample_folder, scenario, submit  # noqa: F401

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def client(app_data):
    with TestClient(app, headers=ORIGIN) as test_client:
        yield test_client


def run_id_from(response):
    assert response.status_code == 200, response.text
    return int(re.search(r"/runs/(\d+)", str(response.url)).group(1))


def form_data(scenario_id, **changes):
    form = scenario(scenario_id).form
    data = {name: getattr(form, name) or "" for name in (
        "legal_name", "company_type", "role", "category", "pan", "gstin", "account_number",
        "ifsc", "contact_name", "contact_email", "owner_name")}
    data["org"] = scenario(scenario_id).organisation_id
    data["directors"] = "\n".join(form.directors)
    data.update(changes)
    return data


def attached_documents(html):
    return dict(re.findall(r'name="(doc_[a-z_]+)" value="([0-9a-f]+)"', html))


def test_empty_pages_render(client):
    for url in ["/", "/new", "/new?org=defence", "/settings/hospital", "/blacklist", "/reset"]:
        assert client.get(url).status_code == 200, url
    assert "No vendors yet" in client.get("/").text


@pytest.mark.parametrize("chosen", ["1", "2", "6a", "6b", "7", "9", "10"])
def test_load_sample_attaches_files_and_submits(client, chosen):
    loaded = client.post("/new/sample", data={"sample": chosen})
    documents = attached_documents(loaded.text)
    assert len(documents) == len(scenario(chosen).documents(date.today()))

    data = form_data(chosen, sample_id=chosen, **documents)
    owners = scenario(chosen).form.owners
    data.update(owner_person=[o.name for o in owners], owner_country=[o.country for o in owners],
                owner_percent=[str(o.percent) for o in owners])
    for flag in ("msme", "handles_data"):
        if getattr(scenario(chosen).form, flag):
            data[flag] = "yes"
    run_id = run_id_from(client.post("/new", data=data))
    run = finished(run_id)
    vendor = store.get_vendor(run["vendor_id"])
    assert vendor["status"] == scenario(chosen).expected_status
    for url in [f"/runs/{run_id}", f"/runs/{run_id}/progress", f"/vendors/{vendor['id']}", "/"]:
        assert client.get(url).status_code == 200, url


def test_requirements_follow_the_engine_rules(client):
    query = "/api/requirements?org=hospital&company_type=private_limited&role=dealer&category=medicines"
    needed = client.get(query).json()
    assert {"drug_licence", "dealer_authorisation", "gst_certificate"} <= needed.keys()
    assert "gst_certificate" not in client.get(query + "&no_gst=true").json()
    builder = client.get("/api/requirements?org=construction&role=subcontractor"
                         "&company_type=llp&category=civil_works").json()
    assert builder["insurance"]["state"] == "condition"


def test_validation_keeps_input_and_files(client):
    pdf = ("card.pdf", b"%PDF-1.4 x", "application/pdf")
    response = client.post("/new", data=form_data("1", contact_email="nope"), files={"file_pan_card": pdf})
    assert response.status_code == 422
    assert "Enter an email address." in response.text
    assert "Kestrelvale" in response.text and "doc_pan_card" in response.text
    assert store.list_vendors() == []


@pytest.mark.parametrize("name, content, message", [
    ("virus.exe", b"MZ", "Upload a PDF, JPG or PNG"),
    ("photo.heic", b"\x00\x00\x00\x18ftypheic", "Upload a PDF, JPG or PNG"),
    ("photo.png", b"\x89PNG", "Upload a PDF, JPG or PNG"),
    ("scan.jpg", b"\xff\xd8\xff", "damaged or cannot be opened"),
    ("fake.pdf", b"<html>", "Upload a PDF, JPG or PNG"),
    ("big.pdf", b"%PDF" + b"0" * (10 * 1024 * 1024), "larger than 10 MB"),
])
def test_bad_uploads_are_refused(client, name, content, message):
    response = client.post("/new", data=form_data("1"), files={"file_pan_card": (name, content)})
    assert response.status_code == 422 and message in response.text
    assert list(store.uploads_dir().iterdir()) == []


def test_upload_name_cannot_leave_the_uploads_folder(client):
    client.post("/new", data=form_data("1", pan=""),
                files={"file_pan_card": ("..\\..\\x.pdf", b"%PDF-1")})
    saved = store.fetch_one("SELECT * FROM documents")
    assert saved["filename"] == "x.pdf" and saved["stored_name"] == saved["id"] + ".pdf"


def test_another_vendors_file_cannot_be_attached(client, app_data):
    first, _ = submit(app_data, "1")
    stolen = store.latest_submission(first)["documents"][0]["id"]
    run_id = run_id_from(client.post("/new", data=form_data("10", doc_pan_card=stolen)))
    vendor_id = finished(run_id)["vendor_id"]
    assert store.latest_submission(vendor_id)["documents"] == []


@pytest.mark.parametrize("headers", [{"origin": "http://evil.example"}, {"origin": "null"}, {}])
def test_cross_site_posts_are_blocked(app_data, headers):
    vendor_id, _ = submit(app_data, "3")
    with TestClient(app) as outsider:
        response = outsider.post(f"/vendors/{vendor_id}/reject", data={"reason": "x"}, headers=headers)
    assert response.status_code == 403
    assert store.get_vendor(vendor_id)["status"] == "pending"


def test_resubmit_shows_items_to_fix_and_approves_with_renewed_licence(client, app_data):
    vendor_id, _ = submit(app_data, "2")
    page = client.get(f"/vendors/{vendor_id}/resubmit").text
    assert "Fix these first" in page
    assert page.index('data-slot="drug_licence"') < page.index("Change other details")

    attached = client.post(f"/vendors/{vendor_id}/sample-replacement").text
    assert "drug_licence_renewed.pdf" in attached
    data = form_data("2", **attached_documents(attached))
    run = finished(run_id_from(client.post(f"/vendors/{vendor_id}/resubmit", data=data)))
    assert store.get_vendor(run["vendor_id"])["status"] == "approved"


def test_reviewer_clears_then_rejects(client, app_data):
    vendor_id, run_id = submit(app_data, "4")
    page = client.get(f"/vendors/{vendor_id}").text
    assert "Clear this hold" in page and "Message to the vendor" in page
    position = re.search(r'name="position" value="(\d+)"', page).group(1)

    response = client.post(f"/vendors/{vendor_id}/clear",
                           data={"run_id": run_id, "position": position, "reason": ""})
    assert response.status_code == 409

    finished(run_id_from(client.post(f"/vendors/{vendor_id}/clear",
                                     data={"run_id": run_id, "position": position, "reason": "Verified"})))
    assert client.post(f"/vendors/{vendor_id}/reject", data={"reason": "Changed my mind"}).status_code == 200
    page = client.get(f"/vendors/{vendor_id}").text
    assert "Changed my mind" in page and "Resubmit</a>" not in page
    assert client.get(f"/vendors/{vendor_id}/resubmit").status_code == 409
    assert client.get(f"/vendors/{vendor_id}?run={run_id}").status_code == 200


def test_read_again_route(client, app_data):
    vendor_id, _ = submit(app_data, "1")
    finished(run_id_from(client.post(f"/vendors/{vendor_id}/read-again")))
    assert len(store.list_runs(vendor_id)) == 2


def test_document_text_is_escaped(client):
    data = form_data("1", legal_name="<script>alert(1)</script>")
    run = finished(run_id_from(client.post("/new", data=data)))
    page = client.get(f"/vendors/{run['vendor_id']}").text
    assert "<script>alert(1)" not in page and "&lt;script&gt;" in page


def test_compare_the_same_vendor_in_two_organisations(client, app_data):
    hospital, _ = submit(app_data, "6a")
    defence, _ = submit(app_data, "6b")
    assert f"/compare/{hospital}" in client.get("/").text
    assert f"/compare/{defence}" in client.get(f"/vendors/{defence}").text
    page = client.get(f"/compare/{defence}").text
    outcome = page.split("What changes the outcome")[1].split("<details>")[0]
    assert "Ownership" in outcome and "Not checked" in outcome
    assert "identical files" in page


def test_settings_edit_changes_future_runs_only(client, app_data):
    vendor_id, first = submit(app_data, "1")
    data = {"ask_dealer_authorisation": "on", "staff_enabled": "on",
            "ask_contract": "on", "missing_contract": "condition", "condition_contract": "Sign first",
            "own_max": "25"}
    assert client.post("/settings/hospital", data=data).status_code == 200
    assert "Edited here" in client.get("/settings/hospital").text
    assert '"contract"' not in store.get_run(first)["settings_json"]

    finished(run_id_from(client.post(f"/vendors/{vendor_id}/read-again")))
    assert store.get_vendor(vendor_id)["has_conditions"]

    client.post("/settings/hospital/restore")
    assert not store.settings_are_edited("hospital")


def test_bad_settings_are_not_saved(client):
    response = client.post("/settings/hospital", data={"own_enabled": "on", "own_max": "250"})
    assert response.status_code == 422 and "Not saved" in response.text
    assert not store.settings_are_edited("hospital")


def test_reset_needs_confirmation(client, app_data):
    submit(app_data, "1")
    client.post("/reset")
    assert len(store.list_vendors()) == 1
    client.post("/reset", data={"confirm": "yes"})
    assert store.list_vendors() == []


def test_unknown_pages_and_crashes_show_no_details(client, monkeypatch):
    assert client.get("/vendors/99").status_code == 404
    assert client.get("/settings/..%2Fx").status_code == 404
    monkeypatch.setattr(store, "list_blacklist", lambda: 1 / 0)
    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as quiet:
        response = quiet.get("/blacklist")
    assert response.status_code == 500
    assert "ZeroDivision" not in response.text and "Traceback" not in response.text


def test_running_run_page_and_interrupted_vendor(client, app_data):
    vendor_id, _ = submit(app_data, "1")
    submission = store.latest_submission(vendor_id)
    stuck = store.create_run(vendor_id, submission["id"], "Run again", pipeline.STAGES)
    assert 'data-run-state="running"' in client.get(f"/runs/{stuck}").text
    assert client.get(f"/vendors/{vendor_id}").status_code == 200
    pipeline.recover_interrupted()
    assert "interrupted" in client.get(f"/vendors/{vendor_id}").text
