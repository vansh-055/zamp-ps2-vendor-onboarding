"""Logins, per-organisation access, the vendor's private link, limits and bank proof."""

import io
from datetime import date

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas

from app import audit, auth, limits, mailer, pipeline, reader, store, writer
from app.settings import SettingsError
from app.web import app
from samples.scenarios import SCENARIOS
from web_helpers import app_data, as_vendor, finished, sample_folder, scenario, submit, upload_sample  # noqa: F401

ORIGIN = {"origin": "http://testserver"}
PASSWORDS = {"admin": "admin-test-pass", "hospital": "hospital-test-pass",
             "construction": "construction-test-pass"}


@pytest.fixture
def passwords(monkeypatch):
    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", PASSWORDS["admin"])
    monkeypatch.setenv("ZAMPA_PASSWORD_HOSPITAL", PASSWORDS["hospital"])
    monkeypatch.setenv("ZAMPA_PASSWORD_CONSTRUCTION", PASSWORDS["construction"])


@pytest.fixture
def browser(app_data, passwords):
    """browser() is a visitor; browser("hospital") is logged in."""
    opened = []

    def make(login=None):
        client = TestClient(app, headers=ORIGIN, follow_redirects=False)
        client.__enter__()
        opened.append(client)
        if login:
            data = {"login": login, "password": PASSWORDS[login]}
            assert client.post("/login", data=data).status_code == 303
        return client

    yield make
    for client in opened:
        client.__exit__(None, None, None)


@pytest.fixture
def hospital_vendor(app_data):
    """A vendor of the hospital with a run, documents and a draft email."""
    vendor_id, run_id = submit(app_data, "2")
    return {"vendor_id": vendor_id, "run_id": run_id, "email": store.latest_email(vendor_id),
            "document_id": store.latest_submission(vendor_id)["documents"][0]["id"],
            "token": store.vendor_token(vendor_id)}


def page_routes():
    return [(method, route.path) for route in app.routes if isinstance(route, APIRoute)
            for method in route.methods]


def address(path, item):
    values = dict(item, org_id="hospital", token="no-such-token", email_id=item["email"]["id"],
                  invite_id=1, code="AAAAA-AAAAA")
    return path.format(**values)


# ---------- every page needs a login unless it is on the short list ----------

def test_the_public_list_is_short():
    assert auth.PUBLIC_PAGES == {"/", "/health", "/login", "/logout", "/signup", "/register", "/find",
                                 "/account", "/invite/{code}", "/open", "/open/{org_id}/{category}", "/api/requirements",
                                 "/v/{token}", "/v/{token}/resubmit", "/v/{token}/account", "/v/{token}/message"}


def test_every_other_page_needs_a_login(browser, hospital_vendor):
    visitor = browser()
    checked = 0
    for method, path in page_routes():
        if path not in auth.PUBLIC_PAGES:
            response = visitor.request(method, address(path, hospital_vendor))
            if path.startswith("/api/v1/"):
                assert response.status_code == 401, (method, path)
            else:
                assert response.status_code == 303, (method, path)
                assert response.headers["location"] == "/login", (method, path)
            checked += 1
    assert checked > 15


def test_another_organisation_cannot_open_or_change_anything(browser, hospital_vendor, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send", lambda *email: sent.append(email))
    other = browser("construction")
    before = store.get_vendor(hospital_vendor["vendor_id"])
    email = hospital_vendor["email"]
    data = {"email_id": email["id"], "subject": "x", "body": "y", "reason": "r",
            "run_id": hospital_vendor["run_id"], "position": 0, "sample": "1", "org": "hospital"}
    for method, path in page_routes():
        owned = "{" in path and "{token}" not in path and path not in auth.PUBLIC_PAGES
        if owned and not path.startswith("/api/") or path in ("/blacklist", "/reset", "/new/sample",
                                                             "/organisations/new"):
            response = other.request(method, address(path, hospital_vendor), data=data)
            assert response.status_code == 404, (method, path)
    assert other.get("/new?org=hospital").status_code == 404
    assert other.post("/new", data=data).status_code == 404
    assert store.get_vendor(hospital_vendor["vendor_id"]) == before
    assert store.latest_email(hospital_vendor["vendor_id"]) == email
    assert len(store.list_runs(hospital_vendor["vendor_id"])) == 1 and sent == []
    assert not store.settings_are_edited("hospital")
    name = store.get_vendor(hospital_vendor["vendor_id"])["legal_name"]
    for url in ["/outbox?org=hospital", "/outbox?tab=waiting"]:
        assert name not in other.get(url).text
    assert other.get("/notifications").json() == {"emails": 0, "holds": 0}
    dashboard = other.get("/?org=hospital").text
    assert store.get_vendor(hospital_vendor["vendor_id"])["legal_name"] not in dashboard


def test_an_organisations_staff_can_open_their_own(browser, hospital_vendor):
    staff = browser("hospital")
    for url in ["/", "/new", f"/vendors/{hospital_vendor['vendor_id']}",
                f"/runs/{hospital_vendor['run_id']}", f"/documents/{hospital_vendor['document_id']}",
                "/settings/hospital", f"/vendors/{hospital_vendor['vendor_id']}/resubmit"]:
        assert staff.get(url).status_code == 200, url
    assert staff.get("/settings").headers["location"] == "/settings/hospital"
    assert "/blacklist" not in staff.get("/").text


def test_reviewer_actions_record_who(browser, hospital_vendor):
    staff = browser("hospital")
    url = f"/vendors/{hospital_vendor['vendor_id']}/reject"
    assert staff.post(url, data={"reason": "test"}).status_code == 303
    assert store.list_actions(hospital_vendor["vendor_id"])[0]["who"] == "hospital"


def test_same_organisation_check_does_not_replace_same_origin(browser, hospital_vendor):
    staff = browser("hospital")
    response = staff.post(f"/vendors/{hospital_vendor['vendor_id']}/reject", data={"reason": "x"},
                          headers={"origin": "http://elsewhere.example"})
    assert response.status_code == 403


# ---------- logging in and out ----------

def test_wrong_password_and_logout(browser, hospital_vendor):
    client = browser()
    wrong = client.post("/login", data={"login": "hospital", "password": "no"})
    assert wrong.status_code == 401 and auth.COOKIE not in client.cookies
    client = browser("hospital")
    token = client.cookies[auth.COOKIE]
    assert client.post("/logout").status_code == 303
    assert token not in auth.sessions
    client.cookies.set(auth.COOKIE, token)  # replaying the old cookie does nothing
    assert client.get("/outbox").status_code == 303


def test_cookie_is_protected(browser):
    client = browser()
    data = {"login": "admin", "password": PASSWORDS["admin"]}
    cookie = client.post("/login", data=data).headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "max-age" in cookie
    assert "secure" not in cookie


@pytest.mark.parametrize("trusted", [False, True])
def test_proxy_headers_are_believed_only_when_told(browser, monkeypatch, trusted):
    if trusted:
        monkeypatch.setenv("ZAMPA_TRUST_PROXY", "1")
    data = {"login": "admin", "password": PASSWORDS["admin"]}
    response = browser().post("/login", data=data, headers={"x-forwarded-proto": "https"})
    assert ("secure" in response.headers["set-cookie"].lower()) == trusted


def test_expired_session_must_log_in_again(browser):
    client = browser("admin")
    token = client.cookies[auth.COOKIE]
    auth.sessions[token] = ("admin", None, 0)
    assert client.get("/outbox").headers["location"] == "/login"


def test_repeated_wrong_passwords_are_stopped(browser):
    client = browser()
    for _ in range(auth.MAX_WRONG):
        assert client.post("/login", data={"login": "admin", "password": "no"}).status_code == 401
    data = {"login": "admin", "password": PASSWORDS["admin"]}
    assert client.post("/login", data=data).status_code == 429
    # a made-up forwarding header does not give a fresh start
    assert client.post("/login", data=data, headers={"x-forwarded-for": "9.9.9.9"}).status_code == 429


def test_new_organisation_gets_a_staff_login_stored_as_a_hash(browser):
    admin = browser("admin")
    data = {"name": "Sunrise Clinic", "template": "hospital"}
    assert admin.post("/organisations/new", data=data).status_code == 422
    assert admin.post("/organisations/new", data={**data, "password": "short"}).status_code == 422
    assert admin.post("/organisations/new", data={**data, "password": "sunrise-pass"}).status_code == 303
    stored = store.find_custom("org_sunrise_clinic")["password_hash"]
    assert "sunrise-pass" not in stored
    staff = browser()
    login = {"login": "org_sunrise_clinic", "password": "sunrise-pass"}
    assert staff.post("/login", data=login).status_code == 303
    assert staff.get("/settings/org_sunrise_clinic").status_code == 200
    assert staff.get("/settings/hospital").status_code == 404


# ---------- without passwords: the open demo, this computer only ----------

def test_an_organisation_registers_itself(browser):
    client = browser()
    assert 'action="/register"' in client.get("/register").text
    data = {"name": "Sunrise Clinic", "template": "hospital", "password": "short"}
    assert client.post("/register", data=data).status_code == 422
    data["password"] = "sunrise-pass"
    # copying another organisation's own template is for the administrator
    other = store.add_organisation("Private Works", "hospital")
    assert "Private Works" not in client.get("/register").text
    assert client.post("/register", data=data | {"template": other}).status_code == 422

    response = client.post("/register", data=data)
    assert response.headers["location"] == "/settings/org_sunrise_clinic/form?created=true"
    assert "org_sunrise_clinic</strong>" in client.get(response.headers["location"]).text
    assert client.get("/settings/hospital").status_code == 404  # only its own
    assert client.get("/register").headers["location"] == "/"
    assert store.list_events(org_id="org_sunrise_clinic")[0]["who"] == "org_sunrise_clinic"
    login = {"login": "org_sunrise_clinic", "password": "sunrise-pass"}
    assert browser().post("/login", data=login).status_code == 303
    assert browser("admin").get("/register").headers["location"] == "/organisations/new"


def test_registering_is_limited(browser, monkeypatch):
    monkeypatch.setattr(limits, "registrations", {})
    monkeypatch.setattr(limits, "MAX_REGISTRATIONS_PER_HOUR", 1)
    client = browser()
    data = {"name": "", "template": "hospital", "password": "sunrise-pass"}
    assert client.post("/register", data=data).status_code == 422
    assert client.post("/register", data=data).status_code == 429


def test_own_login_does_not_wipe_out_wrong_guesses(browser):
    client = browser()
    for _ in range(auth.MAX_WRONG - 1):
        client.post("/login", data={"login": "admin", "password": "no"})
    own = {"login": "hospital", "password": PASSWORDS["hospital"]}
    assert client.post("/login", data=own).status_code == 303
    assert client.post("/login", data={"login": "admin", "password": "no"}).status_code == 401
    assert client.post("/login", data={"login": "admin", "password": "no"}).status_code == 429


def test_open_demo_answers_only_this_computer(app_data):
    with TestClient(app) as local:
        assert local.get("/").status_code == 200
        assert local.get("/", headers={"host": "evil.example"}).status_code == 403
        assert local.get("/", headers={"x-forwarded-for": "1.2.3.4"}).status_code == 403
    with TestClient(app, client=("10.0.0.5", 5000)) as remote:
        assert remote.get("/").status_code == 403


def test_refuses_to_start_openly(monkeypatch):
    assert auth.unsafe_to_start("127.0.0.1") == ""
    assert auth.unsafe_to_start("0.0.0.0")
    monkeypatch.setenv("ZAMPA_TRUST_PROXY", "1")
    assert auth.unsafe_to_start("127.0.0.1")
    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", "something-long")
    assert auth.unsafe_to_start("0.0.0.0") == ""


# ---------- the vendor's private link ----------

def test_private_page_shows_what_to_fix_at_once_but_the_email_only_once_approved(browser, hospital_vendor):
    visitor = browser()
    url = f"/v/{hospital_vendor['token']}"
    page = visitor.get(url).text
    email = hospital_vendor["email"]
    assert "Being reviewed" in page and "What to fix" in page  # the list does not wait for the email
    assert email["subject"] not in page and "Approved words." not in page
    assert "Internal note" not in page and "Reviewer" not in page and "/documents/" not in page
    assert visitor.get(url + "/resubmit").status_code == 200

    pipeline.send_email(email["id"], hospital_vendor["vendor_id"], email["subject"], "Approved words.")
    page = visitor.get(url).text
    assert "Approved words." in page and "What to fix" in page
    internal = store.get_run(hospital_vendor["run_id"])["decision_json"]
    assert "Internal note" not in page and "Reviewer" not in page and "Checks" not in page
    assert internal not in page and "/documents/" not in page
    form = visitor.get(url + "/resubmit").text
    assert "/documents/" not in form and "/vendors/" not in form and "Load a sample" not in form


def test_a_rejection_is_not_shown_before_its_email_is_approved(browser, hospital_vendor):
    vendor_id, email = hospital_vendor["vendor_id"], hospital_vendor["email"]
    pipeline.send_email(email["id"], vendor_id, email["subject"], "First answer.")
    pipeline.reject(vendor_id, "Internal reason")
    page = browser().get(f"/v/{hospital_vendor['token']}").text
    assert "Being reviewed" in page and "First answer." not in page
    assert "Rejected" not in page and "Internal reason" not in page


def test_a_database_from_before_logins_still_opens(app_data):
    vendor_id, _ = submit(app_data, "1")
    with store.connect() as db:
        db.execute("DROP INDEX vendor_account")
        for table, column in store.NEW_COLUMNS:
            db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    store.init()
    assert store.vendor_token(vendor_id)
    with TestClient(app, headers=ORIGIN) as client:
        assert client.get(f"/vendors/{vendor_id}").status_code == 200


def test_a_token_opens_only_its_own_vendor(browser, app_data, hospital_vendor):
    other_id, _ = submit(app_data, "1")
    other = store.get_vendor(other_id)["legal_name"]
    visitor = browser()
    page = visitor.get(f"/v/{hospital_vendor['token']}").text
    assert other not in page and store.vendor_token(other_id) != hospital_vendor["token"]
    assert visitor.get("/v/wrong-token").status_code == 404
    assert visitor.get(f"/vendors/{other_id}").status_code == 303


def test_a_vendor_submits_gets_a_link_and_resubmits(browser, app_data):
    visitor = as_vendor(browser())
    chosen = scenario("2")
    ids = {f"doc_{'bank_proof' if d.doc_type in ('bank_letter', 'cancelled_cheque') else d.doc_type}":
           upload_sample(app_data, "2", d) for d in chosen.documents(date.today())}
    data = {name: getattr(chosen.form, name) or "" for name in (
        "legal_name", "company_type", "role", "category", "pan", "gstin", "account_number", "ifsc",
        "contact_name", "contact_email", "owner_name")}
    data.update(directors="\n".join(chosen.form.directors), **ids)

    invite = store.create_invite("hospital", data["legal_name"], "", data["role"], data["category"], "staff")
    response = visitor.post(f"/invite/{invite['code']}", data=data)
    link = response.headers["location"]
    assert response.status_code == 303 and link.startswith("/v/")
    vendor = store.vendor_by_token(link[3:])
    finished(store.latest_run(vendor["id"])["id"])
    email = store.latest_email(vendor["id"])
    pipeline.send_email(email["id"], vendor["id"], email["subject"], email["body"])

    assert visitor.post(link + "/resubmit", data=data).headers["location"] == link
    finished(store.latest_run(vendor["id"])["id"])
    assert len(store.list_runs(vendor["id"])) == 2
    assert "Being reviewed" in visitor.get(link).text  # the new draft is not approved yet


def test_pages_with_vendor_data_are_not_cached(browser, hospital_vendor):
    for url in ["/v/" + hospital_vendor["token"], "/login"]:
        assert browser().get(url).headers["cache-control"] == "no-store"
    document = browser("admin").get(f"/documents/{hospital_vendor['document_id']}")
    assert document.headers["cache-control"] == "no-store"


# ---------- limits ----------

def pdf_with_pages(number: int) -> bytes:
    buffer = io.BytesIO()
    canvas = Canvas(buffer)
    for _ in range(number):
        canvas.drawString(50, 50, "page")
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


@pytest.fixture
def local(app_data):
    with TestClient(app, headers=ORIGIN, follow_redirects=False) as client:
        yield client


def test_submissions_per_hour(local, monkeypatch):
    monkeypatch.setenv("ZAMPA_MAX_SUBMISSIONS_PER_HOUR", "2")
    codes = [local.post("/new", data={"org": "hospital"}).status_code for _ in range(3)]
    assert codes == [422, 422, 429]


@pytest.mark.parametrize("pages, refused", [(limits.MAX_PAGES, False), (limits.MAX_PAGES + 1, True)])
def test_page_limit(local, pages, refused):
    files = {"file_pan_card": ("long.pdf", pdf_with_pages(pages))}
    response = local.post("/new", data={"org": "hospital"}, files=files)
    assert ("pages. At most" in response.text) == refused


def test_too_many_files(local, monkeypatch):
    monkeypatch.setattr(limits, "MAX_FILES", 1)
    files = [(f"file_{kind}", ("a.pdf", b"%PDF-1")) for kind in ("pan_card", "gst_certificate")]
    response = local.post("/new", data={"org": "hospital"}, files=files)
    assert response.status_code == 422 and "at most 1 files" in response.text
    many = [("file_x", ("a.pdf", b"%PDF-1"))] * 10
    assert local.post("/new", data={"org": "hospital"}, files=many).status_code == 400


def test_request_size(local, monkeypatch):
    monkeypatch.setattr(limits, "MAX_REQUEST_BYTES", 1000)
    response = local.post("/new", data={"org": "hospital", "legal_name": "x" * 2000})
    assert response.status_code == 413


def test_ai_calls_per_day(monkeypatch, tmp_path):
    monkeypatch.setenv("ZAMPA_MAX_AI_CALLS_PER_DAY", "1")
    monkeypatch.setenv("ZAMPA_READER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    assert store.count_ai_call() and not store.count_ai_call()

    # the reader does not reach the service once the limit is used up
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF-1")
    assert "limit" in reader.read_document(path, "pan_card").error


# ---------- which bank proof is accepted ----------

@pytest.mark.parametrize("accepts", [["bank_letter"], ["cancelled_cheque"],
                                     ["bank_letter", "cancelled_cheque"]])
@pytest.mark.parametrize("sends", ["bank_letter", "cancelled_cheque"])
def test_bank_proof_choice(app_data, accepts, sends):
    chosen = next(s for s in SCENARIOS
                  if any(d.doc_type == sends for d in s.documents(date.today())))
    settings = store.get_settings(chosen.organisation_id).model_dump(exclude_none=True)
    store.save_settings({**settings, "bank_proof_accepts": accepts})
    _, run_id = submit(app_data, chosen.id)
    result = next(r for r in store.list_checks(run_id) if r.check_id == "bank_proof_complete")
    if sends in accepts:
        assert result.status != "failed"
    else:
        assert result.status == "failed" and result.outcome == "fix"
        wanted = accepts[0].replace("_", " ")
        assert f"Upload a {wanted}" in result.vendor_request


def test_bank_proof_needs_at_least_one_kind(local):
    with pytest.raises(SettingsError):
        store.save_settings({**store.get_settings("hospital").model_dump(exclude_none=True),
                             "bank_proof_accepts": []})
    response = local.post("/settings/hospital", data={"bank_choice": "yes", "own_max": "25"})
    assert response.status_code == 422
    local.post("/settings/hospital",
               data={"bank_choice": "yes", "accept_bank_letter": "on", "own_max": "25"})
    assert store.get_settings("hospital").bank_proof_accepts == ["bank_letter"]
    page = local.get("/new?org=hospital").text
    assert '<option value="bank_letter"' in page and '<option value="cancelled_cheque"' not in page


def test_administrator_replaces_a_staff_password(browser):
    admin = browser("admin")
    admin.post("/organisations/new",
               data={"name": "Sunrise Clinic", "template": "hospital", "password": "first-password"})
    url = "/settings/org_sunrise_clinic"
    staff = browser()
    login = {"login": "org_sunrise_clinic", "password": "first-password"}
    assert staff.post("/login", data=login).status_code == 303
    assert staff.post(url + "/password", data={"password": "staff-chosen-1"}).status_code == 404
    assert "New staff password" not in staff.get(url).text

    assert admin.post(url + "/password", data={"password": "short"}).status_code == 422
    assert admin.post(url + "/password", data={"password": "second-password"}).status_code == 303
    assert "second-password" not in admin.get(url).text
    assert "second-password" not in store.find_custom("org_sunrise_clinic")["password_hash"]
    assert staff.get(url).status_code == 303  # the old session ended
    assert browser().post("/login", data=login).status_code == 401
    login["password"] = "second-password"
    assert browser().post("/login", data=login).status_code == 303
    assert admin.post("/settings/hospital/password", data={"password": "whatever-1"}).status_code == 404


# ---------- a vendor writes back ----------

def test_a_vendor_who_is_not_approved_can_write_to_us(browser, hospital_vendor):
    visitor = browser()
    url = f"/v/{hospital_vendor['token']}"
    assert "Send message" in visitor.get(url).text
    done = visitor.post(url + "/message", data={"message": "The account is my director's. Letter attached soon."})
    assert done.status_code == 303
    assert "The account is my director&#39;s." in visitor.get(url).text
    events = [e for e in audit.events(hospital_vendor["vendor_id"]) if e["what"] == "vendor_message"]
    assert len(events) == 1 and events[0]["who_kind"] == "vendor"


def test_the_vendor_message_is_kept_small_and_does_not_change_the_decision(browser, hospital_vendor):
    visitor = browser()
    url = f"/v/{hospital_vendor['token']}/message"
    before = store.get_vendor(hospital_vendor["vendor_id"])["status"]
    assert visitor.post(url, data={"message": "   "}).status_code == 422
    assert visitor.post(url, data={"message": "x" * 1001}).status_code == 422
    for number in range(5):
        assert visitor.post(url, data={"message": f"note {number}"}).status_code == 303
    assert visitor.post(url, data={"message": "one more"}).status_code == 422
    assert store.get_vendor(hospital_vendor["vendor_id"])["status"] == before


def test_nobody_writes_on_a_wrong_link_and_an_approved_vendor_has_nothing_to_dispute(browser):
    assert browser().post("/v/wrong-token/message", data={"message": "hi"}).status_code == 404
    from app.web import can_message
    assert not can_message({"status": "approved"}) and not can_message({"status": "processing"})
    assert can_message({"status": "pending"}) and can_message({"status": "rejected"})
