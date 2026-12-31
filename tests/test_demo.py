"""Loading a sample again, the demo snapshot, and the pages a host needs."""

import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app import audit, auth, demo, pipeline, store
from app.web import app
from web_helpers import app_data, enter_by_hand, sample_folder, submit  # noqa: F401

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def client(app_data):
    with TestClient(app, headers=ORIGIN) as test_client:
        yield test_client


def failed(run_id):
    return {r.check_id for r in store.list_checks(run_id) if r.status == "failed"}


# ---------- loading a sample again ----------

def test_loading_a_sample_again_archives_the_earlier_one(client, app_data):
    old, _ = submit(app_data, "4")
    link = f"/v/{store.vendor_token(old)}"
    email = store.latest_email(old)
    new, run_id = submit(app_data, "4")

    assert failed(run_id) == {"bank_name_matches"}  # no duplicate hold
    assert [v["id"] for v in store.list_vendors()] == [new]
    assert client.get("/notifications").json() == {"emails": 1, "holds": 1}
    assert f"/outbox/{email['id']}" not in client.get("/outbox?tab=replaced").text
    assert client.get(link).status_code == 404
    data = {"email_id": email["id"], "subject": "s", "body": "b"}
    assert client.post(f"/vendors/{old}/send", data=data).status_code == 409
    assert client.post(f"/vendors/{old}/read-again").status_code == 409

    assert audit.events(old)[-1]["what"] == "archived"
    assert client.get(f"/vendors/{old}/audit").status_code == 200
    assert "Archived" in client.get(f"/vendors/{old}").text


def test_only_the_same_sample_in_the_same_organisation_is_archived(client, app_data):
    by_hand, _ = enter_by_hand(app_data, "6a")
    hospital, _ = submit(app_data, "6a")
    defence, _ = submit(app_data, "6b")
    submit(app_data, "6a")
    listed = {v["id"] for v in store.list_vendors()}
    assert {by_hand, defence} <= listed and hospital not in listed
    assert f"compare/{defence}?other={hospital}" not in client.get(f"/vendors/{defence}").text


# ---------- the demo snapshot ----------

@pytest.fixture
def snapshot(app_data, tmp_path, monkeypatch):
    """A database with two vendors and every kind of secret, saved to a folder."""
    monkeypatch.setenv("ZAMPA_DEMO_DIR", str(tmp_path / "demo_data"))
    first, _ = submit(app_data, "1")
    submit(app_data, "4")
    token = store.vendor_token(first)
    org_id = store.add_organisation("Sunrise Clinic", "hospital", auth.hash_password("secret-pass-1"))
    key = auth.new_api_key(org_id)
    store.claim_request(org_id, "create", "idempotency-value-1")
    store.finish_request(org_id, "create", "idempotency-value-1", token)
    store.count_ai_call()
    store.save_upload(b"%PDF-1 never submitted", "pan_card", "loose.pdf", ".pdf")
    account = store.create_account("secret.vendor@example.com", "Secret Vendor", "account-hash-value")
    store.link_vendor(first, account)
    invite = store.create_invite("hospital", "Invited Co", "", "dealer",
                                 store.get_settings("hospital").categories[0], "staff")
    demo.save(demo.folder())
    return {"folder": demo.folder(), "token": token, "vendor_id": first, "org_id": org_id, "key": key,
            "invite": invite["code"]}


def test_the_snapshot_holds_no_secrets(snapshot):
    contents = (snapshot["folder"] / "app.db").read_bytes()
    stored_hash = store.find_custom(snapshot["org_id"])["password_hash"]
    for secret in [snapshot["token"], stored_hash, "idempotency-value-1", "loose.pdf", snapshot["invite"],
                   "secret.vendor@example.com", "account-hash-value"]:
        assert secret.encode() not in contents, secret
    with closing(sqlite3.connect(snapshot["folder"] / "app.db")) as db:
        for table in ["api_keys", "api_requests", "ai_calls", "invites", "vendor_accounts"]:
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    files = list((snapshot["folder"] / "uploads").iterdir())
    assert files and len(files) == len(store.fetch_all("SELECT id FROM documents WHERE vendor_id IS NOT NULL"))
    # saving must not touch the database it copied from
    assert store.vendor_by_token(snapshot["token"])


def test_startup_loads_only_into_an_empty_database(snapshot, monkeypatch):
    store.reset()
    assert not demo.load_if_empty()  # not asked for
    monkeypatch.setenv("ZAMPA_LOAD_DEMO", "1")
    assert demo.load_if_empty()
    assert len(store.list_vendors()) == 2
    assert store.get_vendor(snapshot["vendor_id"])["token"] not in (None, snapshot["token"])
    assert store.api_key_created(snapshot["org_id"]) is None
    assert store.find_invite(snapshot["invite"]) is None  # their codes are gone...
    [demo_invite] = store.list_invites("hospital")  # ...and there is one ready-made invite
    assert store.invite_state(demo_invite) == "open"
    for document in store.latest_submission(snapshot["vendor_id"])["documents"]:
        assert store.document_path(document).is_file()
    assert store.latest_email(snapshot["vendor_id"]) and audit.events(snapshot["vendor_id"])
    assert not demo.load_if_empty()  # there are vendors now


def test_reset_returns_to_the_demo_state(snapshot, app_data, monkeypatch):
    monkeypatch.setenv("ZAMPA_LOAD_DEMO", "1")
    for _ in range(3):
        store.count_ai_call()
    used = store.fetch_one("SELECT number FROM ai_calls")["number"]
    extra, _ = submit(app_data, "7")
    with TestClient(app, headers=ORIGIN) as client:
        assert "prepared demo vendors" in client.get("/reset").text
        client.post("/reset", data={"confirm": "yes"})
        names = client.get("/").text
    assert len(store.list_vendors()) == 2 and "Hollowbrook" not in names
    assert store.fetch_one("SELECT number FROM ai_calls")["number"] == used
    # and a new submission still works on the loaded database
    submit(app_data, "7")
    assert len(store.list_vendors()) == 3


def test_no_snapshot_means_an_ordinary_empty_start(app_data, tmp_path, monkeypatch):
    monkeypatch.setenv("ZAMPA_LOAD_DEMO", "1")
    monkeypatch.setenv("ZAMPA_DEMO_DIR", str(tmp_path / "nothing"))
    assert not demo.load_if_empty()


# ---------- hosting ----------

def test_health_needs_no_login(client, monkeypatch):
    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", "admin-test-pass")
    assert client.get("/health").json() == {"ok": True}
    assert client.get("/address", follow_redirects=False).status_code == 303


@pytest.mark.parametrize("hops, expected", [(None, "3.3.3.3"), ("2", "2.2.2.2"), ("3", "1.1.1.1"),
                                            ("9", "1.1.1.1")])
def test_the_visitors_address_is_counted_from_the_right(client, monkeypatch, hops, expected):
    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", "admin-test-pass")
    monkeypatch.setenv("ZAMPA_TRUST_PROXY", "1")
    if hops:
        monkeypatch.setenv("ZAMPA_PROXY_HOPS", hops)
    client.post("/login", data={"login": "admin", "password": "admin-test-pass"}, follow_redirects=False)
    token = auth.start_session("admin", None)
    client.cookies.set(auth.COOKIE, token)
    headers = {"x-forwarded-for": "1.1.1.1, 2.2.2.2, 3.3.3.3"}
    assert client.get("/address", headers=headers).json()["address_used"] == expected
