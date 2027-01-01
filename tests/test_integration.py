"""The hosted form, the API, API keys and the interviewer login."""

import json
from datetime import date

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import audit, auth, pipeline, store
from app.web import app
from web_helpers import app_data, as_vendor, enter_by_hand, finished, sample_folder, scenario, submit  # noqa: F401

ORIGIN = {"origin": "http://testserver"}
FIELDS = ["legal_name", "owner_name", "company_type", "role", "category", "pan", "gstin",
          "account_number", "ifsc", "contact_name", "contact_email"]


@pytest.fixture
def client(app_data):
    """No cookies and no Origin header: like another organisation's server."""
    with TestClient(app, follow_redirects=False) as test_client:
        yield test_client


def bearer(org_id):
    return {"authorization": "Bearer " + auth.new_api_key(org_id)}


def parts(folder, scenario_id, **changes):
    """The multipart body for one sample vendor."""
    chosen = scenario(scenario_id)
    data = {name: getattr(chosen.form, name) for name in FIELDS if getattr(chosen.form, name)}
    data.update(directors=chosen.form.directors, **changes)
    files = [("data", (None, json.dumps(data)))]
    for document in chosen.documents(date.today()):
        content = (folder / scenario_id / document.filename).read_bytes()
        files.append((document.doc_type, (document.filename, content, "application/pdf")))
    return files


def send(vendor_id):
    email = store.latest_email(vendor_id)
    pipeline.send_email(email["id"], vendor_id, email["subject"], email["body"])


def test_create_follow_and_resubmit_through_the_api(client, app_data):
    key = bearer("hospital")
    response = client.post("/api/v1/vendors", headers=key,
                           files=parts(app_data, "2", reference="ERP-77"))
    assert response.status_code == 202, response.text
    body = response.json()
    vendor_id = body["id"]
    assert body["reference"] == "ERP-77" and "/v/" in body["private_link"]
    finished(store.latest_run(vendor_id)["id"])

    url = f"/api/v1/vendors/{vendor_id}"
    status = client.get(url, headers=key).json()
    assert status["status"] == "being_reviewed" and status["waiting_on"] == "reviewer"
    assert status["needs_reviewer"] and status["to_fix"][0]["document"] == "drug_licence"

    send(vendor_id)
    status = client.get(url, headers=key).json()
    assert status["status"] == "pending" and status["waiting_on"] == "vendor"
    assert status["to_fix"][0]["document"] == "drug_licence" and not status["needs_reviewer"]

    renewed = scenario("2").replacement(date.today())
    content = (app_data / "2" / renewed.filename).read_bytes()
    response = client.post(url + "/resubmit", headers=key,
                           files=[("drug_licence", (renewed.filename, content))])
    assert response.status_code == 202, response.text
    finished(store.latest_run(vendor_id)["id"])
    send(vendor_id)
    assert client.get(url, headers=key).json()["status"] == "approved"
    who = {(e["who_kind"], e["who"]) for e in audit.events(vendor_id) if e["what"] == "submission"}
    assert who == {("api", "API key of Sanjeevani Hospital (demo)")}


def test_the_status_never_carries_secret_reasons(client, app_data):
    key = bearer("hospital")
    for chosen in ["1", "2", "4"]:
        vendor_id, _ = submit(app_data, chosen)
    vendor_id, run_id = enter_by_hand(app_data, "1")  # the same vendor again: a duplicate
    assert any(r.check_id == "duplicate_vendor" and r.status == "failed" for r in store.list_checks(run_id))
    send(vendor_id)
    answer = client.get(f"/api/v1/vendors/{vendor_id}", headers=key).text.lower()
    assert "duplicate" not in answer and "already" not in answer and "internal" not in answer


def test_the_same_idempotency_key_makes_one_vendor(client, app_data):
    key = {**bearer("hospital"), "idempotency-key": "abc-1"}
    first = client.post("/api/v1/vendors", headers=key, files=parts(app_data, "1"))
    second = client.post("/api/v1/vendors", headers=key, files=parts(app_data, "1"))
    assert first.status_code == second.status_code == 202
    assert first.json() == second.json() and len(store.list_vendors()) == 1
    finished(store.latest_run(first.json()["id"])["id"])


def test_a_rejected_request_frees_its_idempotency_key(client, app_data):
    key = {**bearer("hospital"), "idempotency-key": "abc-2"}
    bad = client.post("/api/v1/vendors", headers=key, files=parts(app_data, "1", contact_email="no"))
    assert bad.status_code == 422 and "contact_email" in bad.json()["errors"]
    good = client.post("/api/v1/vendors", headers=key, files=parts(app_data, "1"))
    assert good.status_code == 202
    finished(store.latest_run(good.json()["id"])["id"])


@pytest.mark.parametrize("files, field", [
    ([("data", (None, "{not json"))], "data"),
    ([("data", (None, '{"surprise": 1}'))], "surprise"),
    ([("data", (None, '{"msme": "yes"}'))], "msme"),
    ([("data", (None, "{}"))], "legal_name"),
    ([("data", (None, "{}")), ("selfie", ("a.pdf", b"%PDF-1"))], "selfie"),
    ([("data", (None, "{}")), ("pan_card", ("a.exe", b"MZ"))], "pan_card"),
])
def test_errors_are_json_and_name_the_field(client, files, field):
    response = client.post("/api/v1/vendors", headers=bearer("hospital"), files=files)
    assert response.status_code == 422 and field in response.json()["errors"], response.text
    assert store.list_vendors() == []


def test_a_key_opens_only_its_own_organisation(client, app_data):
    vendor_id, _ = submit(app_data, "1")
    other = bearer("construction")
    url = f"/api/v1/vendors/{vendor_id}"
    assert client.get(url, headers=other).status_code == 404
    response = client.post(url + "/resubmit", headers=other, files=parts(app_data, "1"))
    assert response.status_code == 404 and len(store.list_runs(vendor_id)) == 1


def test_keys_are_checked_stored_as_hashes_and_replaceable(client, app_data):
    url = "/api/v1/requirements?company_type=llp&role=dealer&category=medicines"
    assert client.get(url).status_code == 401
    assert client.get(url, headers={"authorization": "Bearer zk_wrong"}).status_code == 401
    old = bearer("hospital")
    assert client.get(url, headers=old).status_code == 200
    stored = store.fetch_one("SELECT * FROM api_keys")
    assert old["authorization"].split()[1] not in stored["key_hash"]
    new = bearer("hospital")
    assert client.get(url, headers=old).status_code == 401
    assert client.get(url, headers=new).status_code == 200


def test_requirements_list_the_documents(client):
    query = "/api/v1/requirements?company_type=private_limited&role=dealer&category=medicines"
    needed = client.get(query, headers=bearer("hospital")).json()
    names = [kind for d in needed["documents"] for kind in d["file_part_names"]]
    assert {"pan_card", "bank_letter", "cancelled_cheque", "drug_licence"} <= set(names)
    bad = client.get(query.replace("dealer", "wizard"), headers=bearer("hospital"))
    assert bad.status_code == 422 and "role" in bad.json()["errors"]


def test_documentation_shows_only_the_api(client):
    assert client.get("/docs").status_code == 200
    paths = client.get("/openapi.json").json()["paths"]
    assert paths and all(path.startswith("/api/v1/") for path in paths)


def test_key_shown_once_and_never_audited(client):
    response = client.post("/settings/hospital/api-key", headers=ORIGIN)
    key = response.text.split('<code class="long">')[1].split("</code>")[0]
    assert key.startswith("zk_") and len(key) >= 43
    assert key not in client.get("/settings/hospital").text
    events = audit.events(org_id="hospital")
    assert events[-1]["what"] == "api_key" and key not in json.dumps(events)


# ---------- the hosted form ----------

def test_invited_page_shows_one_organisation_only(client, app_data):
    invite = store.create_invite("hospital", "Acme Ltd", "", "dealer", store.get_settings("hospital").categories[0], "test")
    page = as_vendor(client).get(f"/invite/{invite['code']}?reference=SITE-9").text
    assert "Sanjeevani Hospital" in page and "SITE-9" in page and "Acme Ltd" in page
    for other in store.all_settings():
        if other.id != "hospital":
            assert other.name not in page
    header = page.split("<main")[0]
    assert not any(f'href="/{staff}' in header for staff in ("outbox", "settings", "new", "vendors", "invites"))
    assert "Load a sample" not in page and f'action="/invite/{invite["code"]}"' in page
    assert client.get("/apply/no_such").status_code == 404
    assert client.get("/invite/AAAAA-AAAAA").status_code == 404


# ---------- the interviewer ----------

@pytest.fixture
def interviewer(client, monkeypatch):
    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", "admin-test-pass")
    monkeypatch.setenv("ZAMPA_INTERVIEWER_PASSWORD", "interview-test-pass")
    client.headers.update(ORIGIN)
    login = {"login": "interviewer", "password": "interview-test-pass"}
    assert client.post("/login", data=login).status_code == 303
    return client


def test_the_interviewer_is_refused_exactly_the_forbidden_pages(interviewer, app_data):
    vendor_id, run_id = submit(app_data, "2")
    values = {"vendor_id": vendor_id, "run_id": run_id, "org_id": "hospital", "token": "x", "category": "x",
              "invite_id": 1, "code": "x", "email_id": store.latest_email(vendor_id)["id"],
              "document_id": store.latest_submission(vendor_id)["documents"][0]["id"]}
    routes = [(method, route.path) for route in app.routes if isinstance(route, APIRoute)
              for method in route.methods]
    for method, path in routes:
        if path in ("/logout", "/login") or path.startswith("/api/v1/"):
            continue
        status = interviewer.request(method, path.format(**values)).status_code
        assert (status == 403) == (path in auth.NOT_FOR_INTERVIEWER), (method, path, status)


def test_the_interviewer_cannot_change_keys_passwords_or_data(interviewer, app_data):
    submit(app_data, "1")
    assert interviewer.post("/reset", data={"confirm": "yes"}).status_code == 403
    assert interviewer.post("/settings/hospital/api-key").status_code == 403
    assert store.api_key_created("hospital") is None and len(store.list_vendors()) == 1
    data = {"name": "Sunrise Clinic", "template": "hospital", "password": "chosen-by-me"}
    assert interviewer.post("/organisations/new", data=data).status_code == 422
    assert interviewer.post("/organisations/new", data={**data, "password": ""}).status_code == 303
    assert store.find_custom("org_sunrise_clinic")["password_hash"] == ""
    assert interviewer.post("/settings/org_sunrise_clinic/password",
                            data={"password": "chosen-by-me"}).status_code == 403
    settings = interviewer.get("/settings/hospital").text
    assert "Create an API key" not in settings and "New staff password" not in settings


def test_the_interviewer_sees_every_organisation_and_trail(interviewer, app_data):
    hospital, _ = submit(app_data, "6a")
    defence, _ = submit(app_data, "6b")
    for vendor_id in (hospital, defence):
        assert interviewer.get(f"/vendors/{vendor_id}/audit").status_code == 200
    assert interviewer.get(f"/compare/{defence}").status_code == 200


def test_the_api_refuses_a_resubmission_while_the_email_is_unsent(client, app_data):
    key = bearer("hospital")
    vendor_id, _ = submit(app_data, "2")
    url = f"/api/v1/vendors/{vendor_id}/resubmit"
    assert client.post(url, headers=key, files=parts(app_data, "2")).status_code == 409
    assert len(store.list_runs(vendor_id)) == 1
    send(vendor_id)
    assert client.post(url, headers=key, files=parts(app_data, "2")).status_code == 202
    finished(store.latest_run(vendor_id)["id"])
    # the new draft is unsent again
    assert client.post(url, headers=key, files=parts(app_data, "2")).status_code == 409
