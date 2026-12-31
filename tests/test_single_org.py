"""The live site serves one organisation: the hospital. (conftest leaves the lock on for this file.)"""

import pytest
from fastapi.testclient import TestClient

from app import auth, store
from app.web import app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", "admin-pass-12")
    monkeypatch.setenv("ZAMPA_PASSWORD_HOSPITAL", "hospital-pass-12")
    monkeypatch.setenv("ZAMPA_PASSWORD_MANUFACTURER", "maker-pass-12")
    with TestClient(app, headers={"origin": "http://testserver"}, follow_redirects=False) as opened:
        yield opened


def log_in(client, name, password):
    return client.post("/login", data={"login": name, "password": password})


def test_organisation_sign_up_does_not_exist(client):
    for path in ("/register", "/organisations/new"):
        assert client.get(path).status_code in (404, 303)
    assert client.post("/register", data={"name": "X"}).status_code == 404
    home = client.get("/").text
    assert "Register your organisation" not in home and "/register\"" not in home


def test_only_the_hospital_can_log_in_as_staff(client):
    assert log_in(client, "manufacturer", "maker-pass-12").status_code == 401
    assert log_in(client, "hospital", "hospital-pass-12").status_code == 303


def test_other_organisations_are_not_reachable(client):
    log_in(client, "admin", "admin-pass-12")
    assert client.get("/settings/manufacturer").status_code == 404
    assert client.get("/settings/hospital").status_code == 200
    page = client.get("/settings/hospital").text
    assert "New organisation" not in page and "/organisations/new" not in page
    assert "Manufacturer" not in client.get("/").text
    assert "Manufacturer" not in client.get("/outbox").text
