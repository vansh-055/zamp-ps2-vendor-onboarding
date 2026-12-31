"""The outbox, the review screen and the counts in the navigation."""

import pytest
from fastapi.testclient import TestClient

from app import pipeline, store
from app.web import app
from web_helpers import app_data, sample_folder, submit  # noqa: F401

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def client(app_data):
    with TestClient(app, headers=ORIGIN) as test_client:
        yield test_client


def test_counts_follow_the_database(client, app_data):
    assert client.get("/notifications").json() == {"emails": 0, "holds": 0}
    vendor_id, _ = submit(app_data, "4")
    assert client.get("/notifications").json() == {"emails": 1, "holds": 1}
    assert 'data-count="2"' in client.get("/").text
    email = store.latest_email(vendor_id)
    pipeline.send_email(email["id"], vendor_id, email["subject"], email["body"])
    assert client.get("/notifications").json() == {"emails": 0, "holds": 1}
    pipeline.reject(vendor_id, "reason")
    assert client.get("/notifications").json() == {"emails": 1, "holds": 0}


def test_review_from_the_outbox_and_move_through_the_tabs(client, app_data):
    vendor_id, _ = submit(app_data, "4")
    name = store.get_vendor(vendor_id)["legal_name"]
    old = store.latest_email(vendor_id)
    listing = client.get("/outbox").text
    assert name in listing and f"/outbox/{old['id']}" in listing and "production" in listing

    screen = client.get(f"/outbox/{old['id']}").text
    assert "What failed and why" in screen and "Vendor is asked" in screen
    assert "Approve and send" in screen

    again = client.post(f"/vendors/{vendor_id}/draft-again", data={"back": "outbox"})
    new = store.latest_email(vendor_id)
    assert again.url.path == f"/outbox/{new['id']}" and new["id"] != old["id"]
    assert f"/outbox/{old['id']}" in client.get("/outbox?tab=replaced").text
    assert "Approve and send" not in client.get(f"/outbox/{old['id']}").text

    data = {"email_id": new["id"], "subject": new["subject"], "body": new["body"], "back": "outbox"}
    done = client.post(f"/vendors/{vendor_id}/send", data=data)
    assert done.url.path == f"/outbox/{new['id']}" and "no email leaves this app" in done.text
    assert f"/outbox/{new['id']}" in client.get("/outbox?tab=sent").text
    assert f"/outbox/{new['id']}" not in client.get("/outbox").text


def test_looking_at_the_outbox_sends_nothing(client, app_data):
    vendor_id, _ = submit(app_data, "2")
    email = store.latest_email(vendor_id)
    client.get("/outbox")
    client.get(f"/outbox/{email['id']}")
    assert store.get_email(email["id"])["state"] == "draft"
    assert client.get("/outbox/999").status_code == 404
