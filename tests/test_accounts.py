"""Invites, vendor accounts and the public home page."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import audit, auth, limits, store
from app.web import app
from web_helpers import app_data, finished, sample_folder, scenario, submit, upload_sample  # noqa: F401

ORIGIN = {"origin": "http://testserver"}
PASSWORDS = {"admin": "admin-test-pass", "hospital": "hospital-test-pass", "construction": "construction-test-pass"}


@pytest.fixture
def passwords(monkeypatch):
    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", PASSWORDS["admin"])
    monkeypatch.setenv("ZAMPA_PASSWORD_HOSPITAL", PASSWORDS["hospital"])
    monkeypatch.setenv("ZAMPA_PASSWORD_CONSTRUCTION", PASSWORDS["construction"])


@pytest.fixture
def make_client(app_data, passwords):
    opened = []

    def make(login=None):
        client = TestClient(app, headers=ORIGIN, follow_redirects=False)
        client.__enter__()
        opened.append(client)
        if login:
            assert client.post("/login", data={"login": login, "password": PASSWORDS[login]}).status_code == 303
        return client

    yield make
    for client in opened:
        client.__exit__(None, None, None)


@pytest.fixture
def visitor(make_client):
    return make_client()


@pytest.fixture
def vendor(make_client):
    """A vendor who has signed up and is logged in."""
    client = make_client()
    assert sign_up(client, store.create_invite("hospital", "Signup", "", "dealer",
                                               store.get_settings("hospital").categories[0], "staff")["code"],
                   email="signed@example.com").status_code == 303
    return client


def hospital_category():
    return store.get_settings("hospital").categories[0]


def invite(company="Asha Traders", org="hospital", email="", role="dealer", category=None):
    return store.create_invite(org, company, email, role, category or hospital_category(), "staff")


def sign_up(client, code=None, email="asha@example.com", password="long-enough-1", name="Asha Traders"):
    """Makes a vendor login directly (in real life it is offered once the checks pass) and logs in."""
    if store.account_by_email(email.lower()) is None:
        store.create_account(email.lower(), name, auth.hash_password(password))
    return client.post("/login", data={"as": "vendor", "login": email.lower(), "password": password})


# ---------- the front page and the invite code ----------

def test_visitors_see_apply_code_and_login_on_the_home_page(visitor):
    html = visitor.get("/").text
    assert 'name="code"' in html and "/login?as=vendor" in html and "/register/vendor" not in html


def test_nobody_signs_up_before_applying(visitor):
    assert visitor.get("/register/vendor").status_code in (303, 404, 405)
    assert visitor.post("/register/vendor", data={}).status_code in (303, 404, 405)
    assert visitor.get("/signup").headers["location"] == "/"


def test_a_visitor_can_type_a_code_and_open_the_form_without_an_account(visitor):
    code = invite()["code"]
    assert visitor.get("/find", params={"code": code}).headers["location"] == f"/invite/{code}"
    assert visitor.get(f"/invite/{code}").status_code == 200
    assert visitor.get("/find", params={"code": "AAAAA-AAAAA"}).status_code == 404


def test_logging_in_continues_to_the_invite_but_never_to_another_site(visitor, vendor):
    code = invite()["code"]
    visitor.cookies.clear()
    login = {"as": "vendor", "login": "signed@example.com", "password": "long-enough-1"}
    assert visitor.post("/login", data={**login, "next": f"/invite/{code}"}).headers["location"] == f"/invite/{code}"
    for bad in ("https://evil.example", "//evil.example", "/outbox", "/invite/../x"):
        visitor.cookies.clear()
        assert visitor.post("/login", data={**login, "next": bad}).headers["location"] == "/account"


def test_a_code_opens_the_form_however_it_is_typed(vendor):
    code = invite()["code"]
    for typed in (code, code.lower(), code.replace("-", " "), " " + code + " "):
        found = vendor.get("/find", params={"code": typed})
        assert found.status_code == 303 and found.headers["location"] == f"/invite/{code}"


def test_a_wrong_code_does_not_work(vendor):
    assert vendor.get("/find", params={"code": "AAAAA-AAAAA"}).status_code == 404
    assert vendor.get("/find", params={"code": "short"}).status_code == 404


def test_the_old_open_form_is_gone(visitor):
    assert visitor.get("/apply/hospital").headers["location"] == "/login"
    assert visitor.post("/apply/hospital", data={}).status_code in (303, 404, 405)


def test_guessing_codes_is_slowed(vendor):
    codes = [vendor.get("/find", params={"code": f"AAAAA-AAAA{i}"}).status_code for i in range(32)]
    assert codes[-1] == 429 and "Too many" in vendor.get("/find", params={"code": "AAAAA-BBBBB"}).text
    limits.code_tries.clear()


# ---------- the invited form ----------

def test_the_invite_fixes_role_and_category_and_fills_the_name(vendor):
    settings = store.get_settings("hospital")
    chosen = settings.categories[-1]
    code = invite("Asha Traders", email="asha@example.com", role="subcontractor", category=chosen)["code"]
    html = vendor.get(f"/invite/{code}").text
    assert "Asha Traders" in html and "signed@example.com" in html and f'action="/invite/{code}"' in html
    assert html.count('<option value="subcontractor"') == 1 and html.count('<option value="dealer"') == 0
    assert f'<option value="{chosen}"' in html
    for other in settings.categories:
        if other != chosen:
            assert f'<option value="{other}"' not in html


def application(app_data_folder, role="dealer", category=None):
    chosen = scenario("2")
    ids = {f"doc_{'bank_proof' if d.doc_type in ('bank_letter', 'cancelled_cheque') else d.doc_type}":
           upload_sample(app_data_folder, "2", d) for d in chosen.documents(date.today())}
    data = {name: getattr(chosen.form, name) or "" for name in (
        "legal_name", "company_type", "role", "category", "pan", "gstin", "account_number", "ifsc",
        "contact_name", "contact_email", "owner_name")}
    data.update(directors="\n".join(chosen.form.directors), **ids)
    return data


def test_an_invite_works_once(vendor, app_data):
    data = application(app_data)
    code = invite(category=data["category"], role=data["role"])["code"]
    first = vendor.post(f"/invite/{code}", data=data)
    assert first.status_code == 303 and first.headers["location"].startswith("/v/")
    placed = store.vendor_by_token(first.headers["location"][3:])
    finished(store.latest_run(placed["id"])["id"])
    used = store.find_invite(code)
    assert store.invite_state(used) == "used" and used["vendor_id"] == placed["id"]
    again = vendor.post(f"/invite/{code}", data=application(app_data))
    assert again.status_code == 410 and len(store.list_vendors()) == 1
    assert vendor.get(f"/invite/{code}").status_code == 410


def test_the_vendor_cannot_change_what_the_organisation_chose(vendor, app_data):
    data = application(app_data)
    chosen = [c for c in store.get_settings("hospital").categories if c != data["category"]][0]
    code = invite(category=chosen, role="manufacturer")["code"]
    response = vendor.post(f"/invite/{code}", data=data)  # the form says another role and category
    assert response.status_code in (303, 422)
    if response.status_code == 303:
        vendor = store.vendor_by_token(response.headers["location"][3:])
        finished(store.latest_run(vendor["id"])["id"])
        form = store.latest_submission(vendor["id"])["form"]
        assert form.category == chosen and form.role == "manufacturer"


def test_a_failed_form_does_not_use_up_the_invite(vendor, app_data):
    code = invite()["code"]
    assert vendor.post(f"/invite/{code}", data={"legal_name": ""}).status_code == 422
    assert store.invite_state(store.find_invite(code)) == "open"


def test_an_expired_or_cancelled_invite_is_refused(vendor):
    old = invite()
    store.execute("UPDATE invites SET expires_at = ? WHERE id = ?", "2000-01-01T00:00:00.000", old["id"])
    assert vendor.get(f"/invite/{old['code']}").status_code == 410
    assert vendor.get("/find", params={"code": old["code"]}).status_code == 404
    gone = invite()
    assert store.revoke_invite(gone["id"], "hospital")
    assert vendor.get(f"/invite/{gone['code']}").status_code == 410


# ---------- a login is offered only once the checks have passed ----------

def approved_applicant(folder, email="who@example.com"):
    """An application made without an account whose checks passed."""
    vendor_id, _ = submit(folder, "1")
    store.update_vendor(vendor_id, status="approved")
    submission = store.latest_submission(vendor_id)
    form = submission["form"].model_copy(update={"contact_email": email})
    store.execute("UPDATE submissions SET form_json = ? WHERE id = ?", form.model_dump_json(), submission["id"])
    return vendor_id, store.vendor_token(vendor_id)


def test_no_login_is_offered_before_the_checks_pass(visitor, app_data):
    vendor_id, _ = submit(app_data, "1")
    store.update_vendor(vendor_id, status="pending")
    token = store.vendor_token(vendor_id)
    assert "Create your login" not in visitor.get(f"/v/{token}").text
    assert visitor.post(f"/v/{token}/account", data={"password": "long-enough-1"}).status_code == 404
    assert store.account_by_email("who@example.com") is None


def test_an_approved_vendor_makes_a_login_with_the_email_on_the_application(visitor, app_data):
    vendor_id, token = approved_applicant(app_data)
    html = visitor.get(f"/v/{token}").text
    assert "Create your login" in html and "who@example.com" in html
    done = visitor.post(f"/v/{token}/account", data={"password": "long-enough-1", "email": "other@example.com"})
    assert done.status_code == 303 and auth.VENDOR_COOKIE in visitor.cookies
    account = store.account_by_email("who@example.com")  # the typed email is ignored
    assert account and store.account_by_email("other@example.com") is None
    assert [v["id"] for v in store.vendors_of_account(account["id"])] == [vendor_id]
    assert "Create your login" not in visitor.get(f"/v/{token}").text  # once only
    assert visitor.post(f"/v/{token}/account", data={"password": "long-enough-1"}).status_code == 404


def test_a_short_password_makes_no_login(visitor, app_data):
    _, token = approved_applicant(app_data)
    response = visitor.post(f"/v/{token}/account", data={"password": "short"})
    assert response.status_code == 422 and store.account_by_email("who@example.com") is None


def test_an_email_that_already_has_a_login_needs_its_password(visitor, app_data):
    store.create_account("who@example.com", "Earlier", auth.hash_password("earlier-pass-1"))
    vendor_id, token = approved_applicant(app_data)
    assert "already has a login" in visitor.get(f"/v/{token}").text
    assert visitor.post(f"/v/{token}/account", data={"password": "wrong-wrong-1"}).status_code == 422
    assert store.vendors_of_account(store.account_by_email("who@example.com")["id"]) == []
    assert visitor.post(f"/v/{token}/account", data={"password": "earlier-pass-1"}).status_code == 303
    assert len(store.vendors_of_account(store.account_by_email("who@example.com")["id"])) == 1


def test_an_anonymous_application_creates_no_account(visitor, app_data):
    data = application(app_data)
    code = invite(category=data["category"], role=data["role"])["code"]
    response = visitor.post(f"/invite/{code}", data=data)
    assert response.status_code == 303 and response.headers["location"].startswith("/v/")
    finished(store.latest_run(store.vendor_by_token(response.headers["location"][3:])["id"])["id"])
    assert visitor.get("/account").status_code == 303
    assert store.account_by_email(data["contact_email"].lower()) is None


def test_vendor_login_and_wrong_password(visitor):
    sign_up(visitor)
    visitor.cookies.clear()
    wrong = visitor.post("/login", data={"as": "vendor", "login": "asha@example.com", "password": "nope-nope-1"})
    assert wrong.status_code == 401 and auth.VENDOR_COOKIE not in visitor.cookies
    unknown = visitor.post("/login", data={"as": "vendor", "login": "who@example.com", "password": "nope-nope-1"})
    assert unknown.status_code == 401
    ok = visitor.post("/login", data={"as": "vendor", "login": "asha@example.com", "password": "long-enough-1"})
    assert ok.status_code == 303 and auth.VENDOR_COOKIE in visitor.cookies


def test_a_vendor_account_is_not_staff(visitor):
    sign_up(visitor)
    for path in ("/outbox", "/settings", "/new", "/blacklist", "/invites"):
        assert visitor.get(path).status_code == 303, path
    assert visitor.get("/").headers["location"] == "/account"


def test_staff_do_not_get_a_vendor_account(make_client):
    staff = make_client("hospital")
    assert staff.get("/account").headers["location"] == "/login?as=vendor"


def test_logout_ends_the_vendor_session(visitor):
    sign_up(visitor)
    token = visitor.cookies[auth.VENDOR_COOKIE]
    assert visitor.post("/logout").status_code == 303
    assert token not in auth.vendor_sessions
    visitor.cookies.set(auth.VENDOR_COOKIE, token)
    assert visitor.get("/account").headers["location"] == "/login?as=vendor"


# ---------- accounts and applications ----------

def test_an_application_with_an_account_is_linked_and_listed(visitor, app_data):
    data = application(app_data)
    sign_up(visitor, invite(category=data["category"], role=data["role"])["code"])
    code = invite("Second", category=data["category"], role=data["role"])["code"]
    response = visitor.post(f"/invite/{code}", data=application(app_data))
    assert response.status_code == 303
    account_id = store.account_by_email("asha@example.com")["id"]
    vendors = store.vendors_of_account(account_id)
    assert [v["id"] for v in vendors] == [store.vendor_by_token(response.headers["location"][3:])["id"]]
    finished(store.latest_run(vendors[0]["id"])["id"])
    page = visitor.get("/account")
    assert page.status_code == 200 and response.headers["location"] in page.text


def test_autofill_never_fills_bank_details(visitor, app_data):
    sign_up(visitor)
    account = store.account_by_email("asha@example.com")
    vendor_id, _ = submit(app_data, "2")
    store.link_vendor(vendor_id, account["id"])
    earlier = store.latest_submission(vendor_id)["form"]
    html = visitor.get(f"/invite/{invite()['code']}").text
    assert "asha@example.com" in html and earlier.legal_name in html
    assert str(earlier.account_number) not in html


# ---------- staff make and manage invites ----------

def test_staff_make_an_invite_and_see_it(make_client):
    staff = make_client("hospital")
    category = hospital_category()
    made = staff.post("/invites", data={"org_id": "hospital", "company_name": "Ravi Pharma", "email": "r@example.com",
                                        "role": "dealer", "category": category})
    assert made.status_code == 303
    [row] = store.list_invites("hospital")
    assert row["company_name"] == "Ravi Pharma" and row["created_by"] == "hospital"
    assert row["expires_at"] > row["created_at"] and len(row["code"]) == 11
    page = staff.get(made.headers["location"]).text
    assert row["code"] in page and f"/invite/{row['code']}" in page
    assert any(e["what"] == "invite" for e in audit.events(org_id="hospital"))


@pytest.mark.parametrize("change", [{"company_name": ""}, {"email": "nope"}, {"role": "king"},
                                    {"category": "not-a-category"}])
def test_bad_invites_are_refused(make_client, change):
    data = {"org_id": "hospital", "company_name": "Ravi Pharma", "email": "", "role": "dealer",
            "category": hospital_category(), **change}
    assert make_client("hospital").post("/invites", data=data).status_code == 422
    assert store.list_invites(None) == []


def test_staff_cancel_an_invite(make_client, visitor):
    staff = make_client("hospital")
    mine = invite()
    assert staff.post(f"/invites/{mine['id']}/revoke").status_code == 303
    assert store.invite_state(store.find_invite(mine["code"])) == "revoked"
    assert visitor.get(f"/invite/{mine['code']}").status_code == 410
    assert staff.post(f"/invites/{mine['id']}/revoke").status_code == 404  # already cancelled


def test_staff_see_only_their_own_organisations_invites(make_client):
    mine = invite("Mine", org="hospital")
    theirs = invite("Theirs", org="construction", category=store.get_settings("construction").categories[0])
    staff = make_client("hospital")
    page = staff.get("/invites").text
    assert mine["code"] in page and theirs["code"] not in page
    assert staff.post(f"/invites/{theirs['id']}/revoke").status_code == 404
    assert store.invite_state(store.find_invite(theirs["code"])) == "open"
    # nor can they make one for another organisation
    data = {"org_id": "construction", "company_name": "X", "role": "dealer",
            "category": store.get_settings("construction").categories[0]}
    assert staff.post("/invites", data=data).status_code == 404
    assert staff.get("/invites?org=construction").status_code == 404


def test_the_admin_can_choose_the_organisation(make_client):
    admin = make_client("admin")
    theirs = invite("Theirs", org="construction", category=store.get_settings("construction").categories[0])
    assert theirs["code"] in admin.get("/invites?org=construction").text
    assert theirs["code"] not in admin.get("/invites?org=hospital").text


# ---------- open categories: no invite, with protections ----------

def open_category(*names):
    """Opens these hospital categories to anyone; returns the first."""
    settings = store.get_settings("hospital")
    names = names or (settings.categories[0],)
    store.save_settings(settings.model_copy(update={"open_categories": list(names)}).model_dump(exclude_none=True))
    return names[0]


def test_only_open_categories_are_listed_and_reachable_without_an_invite(visitor):
    closed = store.get_settings("hospital").categories[0]
    assert 'href="/open"' not in visitor.get("/").text  # nothing open: no Apply button
    assert visitor.get("/open", follow_redirects=False).status_code == 303
    assert visitor.get(f"/open/hospital/{closed}").status_code == 404
    chosen = open_category()
    assert 'href="/open"' in visitor.get("/").text  # one Apply button, no category names on the home page
    assert f"/open/hospital/{chosen}" not in visitor.get("/").text
    assert f"/open/hospital/{chosen}" in visitor.get("/open").text
    assert "(demo)" not in visitor.get("/open").text
    page = visitor.get(f"/open/hospital/{chosen}")
    assert page.status_code == 200 and f'action="/open/hospital/{chosen}"' in page.text
    other = store.get_settings("hospital").categories[1]
    assert visitor.get(f"/open/hospital/{other}").status_code == 404


def test_an_open_application_needs_no_account_and_fixes_the_category(visitor, app_data):
    chosen = open_category()
    data = application(app_data)
    data["category"] = store.get_settings("hospital").categories[-1]  # the form says another category
    response = visitor.post(f"/open/hospital/{chosen}", data=data)
    assert response.status_code == 303 and response.headers["location"].startswith("/v/")
    vendor = store.vendor_by_token(response.headers["location"][3:])
    finished(store.latest_run(vendor["id"])["id"])
    assert store.latest_submission(vendor["id"])["form"].category == chosen
    assert store.get_vendor(vendor["id"])["entry"] == "open"


def test_an_open_category_cannot_be_used_while_it_is_closed(visitor, app_data):
    closed = store.get_settings("hospital").categories[0]
    assert visitor.post(f"/open/hospital/{closed}", data=application(app_data)).status_code == 404
    assert store.list_vendors() == []


def test_each_address_gets_only_a_few_open_applications_an_hour(visitor, app_data, monkeypatch):
    monkeypatch.setenv("ZAMPA_MAX_OPEN_PER_HOUR", "1")
    limits.open_applications.clear()
    chosen = open_category()
    assert visitor.post(f"/open/hospital/{chosen}", data={"legal_name": ""}).status_code == 422  # mistakes do not count
    assert visitor.post(f"/open/hospital/{chosen}", data=application(app_data)).status_code == 303
    assert visitor.post(f"/open/hospital/{chosen}", data=application(app_data)).status_code == 429
    limits.open_applications.clear()


def test_open_applications_stop_while_too_many_wait_unchecked(visitor, app_data, monkeypatch):
    monkeypatch.setenv("ZAMPA_MAX_OPEN_WAITING", "1")
    limits.open_applications.clear()
    chosen = open_category()
    first = visitor.post(f"/open/hospital/{chosen}", data=application(app_data))
    assert first.status_code == 303
    vendor_id = store.vendor_by_token(first.headers["location"][3:])["id"]
    finished(store.latest_run(vendor_id)["id"])
    store.update_vendor(vendor_id, status="pending")
    assert visitor.post(f"/open/hospital/{chosen}", data=application(app_data)).status_code == 503
    store.update_vendor(vendor_id, status="approved")  # a person has dealt with it
    limits.open_applications.clear()
    assert visitor.post(f"/open/hospital/{chosen}", data=application(app_data)).status_code == 303
    limits.open_applications.clear()


def test_a_huge_open_upload_is_refused_before_it_is_read(visitor):
    chosen = open_category()
    response = visitor.post(f"/open/hospital/{chosen}", data={"legal_name": "x"},
                            headers={"content-length": str(limits.MAX_OPEN_REQUEST_BYTES + 1)})
    assert response.status_code == 413


def test_staff_choose_which_categories_are_open(make_client):
    staff = make_client("hospital")
    first, second = store.get_settings("hospital").categories[:2]
    assert staff.post("/settings/hospital", data={f"open_{first}": "on"}).status_code == 303
    assert store.get_settings("hospital").open_categories == [first]
    assert second not in store.get_settings("hospital").open_categories
    staff.post("/settings/hospital", data={})
    assert store.get_settings("hospital").open_categories == []


def test_a_category_cannot_be_open_unless_it_exists(app_data):
    from app.settings import SettingsError
    settings = store.get_settings("hospital")
    bad = settings.model_copy(update={"open_categories": ["not_a_category"]}).model_dump(exclude_none=True)
    with pytest.raises(SettingsError):
        store.save_settings(bad)
