"""Organisations added from a template."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import pipeline, store
from app.settings import SettingsError
from app.web import app
from web_helpers import app_data, finished, sample_folder, scenario, submit, upload_sample  # noqa: F401

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def client(app_data):
    with TestClient(app, headers=ORIGIN) as test_client:
        yield test_client


def test_create_edit_submit_and_compare(client, app_data):
    response = client.post("/organisations/new",
                           data={"name": "Sunrise Clinic", "template": "hospital"})
    org_id = "org_sunrise_clinic"
    assert response.url.path == f"/settings/{org_id}/form" and "created from the template" in response.text
    assert "Sunrise Clinic" in client.get(f"/new?org={org_id}").text
    template = store.get_settings("hospital")
    assert store.get_settings(org_id).documents == template.documents

    data = {"ask_contract": "on", "missing_contract": "condition", "condition_contract": "Sign first",
            "own_max": "25"}
    assert client.post(f"/settings/{org_id}", data=data).status_code == 200
    assert store.settings_are_edited(org_id)
    assert store.get_settings("hospital").documents == template.documents  # the template is untouched

    chosen = scenario("1")
    ids = [upload_sample(app_data, "1", d) for d in chosen.documents(date.today())]
    vendor_id, run_id = pipeline.submit_new(org_id, chosen.form, ids)
    assert finished(run_id)["state"] == "done"
    assert store.get_vendor(vendor_id)["has_conditions"]
    assert "Sunrise Clinic" in store.latest_email(vendor_id)["body"]

    hospital_vendor, _ = submit(app_data, "1")
    assert "Sunrise Clinic" in client.get(f"/compare/{hospital_vendor}").text
    assert "Sunrise Clinic" in client.get("/").text

    client.post(f"/settings/{org_id}/restore")
    assert store.get_settings(org_id).documents == template.documents


@pytest.mark.parametrize("name, template", [("", "hospital"), ("x" * 81, "hospital"),
                                            ("Sunrise Clinic", "../hospital"),
                                            ("Sunrise Clinic", "no_such")])
def test_bad_new_organisation_is_refused(client, name, template):
    response = client.post("/organisations/new", data={"name": name, "template": template})
    assert response.status_code == 422 and "Not created" in response.text


def test_names_are_unique_and_ids_are_safe(app_data):
    existing = store.get_settings("hospital").name
    with pytest.raises(SettingsError):
        store.add_organisation(existing.upper(), "hospital")
    assert store.add_organisation("A/B  Works", "construction") == "org_a_b_works"
    assert store.add_organisation("A B Works", "construction") == "org_a_b_works_2"
    assert store.add_organisation("???", "construction") == "org_new"


def test_reset_removes_added_organisations(client):
    client.post("/organisations/new", data={"name": "Sunrise Clinic", "template": "hospital"})
    client.post("/reset", data={"confirm": "yes"})
    assert client.get("/settings/org_sunrise_clinic").status_code == 404
