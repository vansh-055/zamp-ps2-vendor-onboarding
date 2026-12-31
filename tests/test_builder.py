"""The form builder: an organisation's own boxes and documents, and the checks on them."""

import io
import json
import time
from datetime import date

import pytest
from engine_helpers import TODAY, make_doc, make_documents, make_form, one, results
from fastapi.testclient import TestClient
from layouts import sheet
from web_helpers import app_data, as_vendor, fake_ai, sample_folder  # noqa: F401

from app import auth, checks, extract, pipeline, store, web, writer
from app.engine import evaluate
from app.models import DocumentFields, ReadDocument, VendorForm
from app.ocr import Item, Page
from app.settings import SettingsError, load_settings, parse_settings

DOCUMENT = {"id": "custom_fire", "label": "Fire safety certificate", "required": True}
BOX = {"id": "custom_licence", "label": "Licence number", "required": True,
       "match_document": "custom_fire", "match_label": "Licence No."}


def with_lists(boxes=(BOX,), documents=(DOCUMENT,), base="ocr_test", **changes):
    data = load_settings(base).model_dump(exclude_none=True)
    data.update(custom_documents=list(documents), custom_fields=list(boxes), **changes)
    return parse_settings(data)


# ---------- settings ----------

def test_old_settings_and_forms_still_load():
    assert load_settings("hospital").custom_fields == []
    old = make_form().model_dump(exclude={"custom"})
    assert VendorForm.model_validate(old).custom == {}


@pytest.mark.parametrize("boxes, documents, words", [
    ([{**BOX, "id": "custom_fire"}], [DOCUMENT], "its own id"),
    ([{**BOX, "id": "Licence"}], [DOCUMENT], "its own id"),
    ([{**BOX, "label": " "}], [DOCUMENT], "1 to 80"),
    ([BOX, {**BOX, "id": "custom_b", "label": "LICENCE NUMBER"}], [DOCUMENT], "Two boxes"),
    ([{**BOX, "match_label": None}], [DOCUMENT], "choose the document AND type"),
    ([{**BOX, "match_label": "..."}], [DOCUMENT], "at least one letter"),
    ([BOX], [], "does not ask for"),
    ([{**BOX, "match_document": "drug_licence"}], [], "does not ask for"),
    ([{**BOX, "kind": "yes_no"}], [DOCUMENT], "yes/no"),
    ([], [{**DOCUMENT, "id": f"custom_{n}", "label": str(n)} for n in range(11)], "at most 10"),
    ([{"id": f"custom_{n}", "label": str(n)} for n in range(21)], [], "at most 20"),
])
def test_bad_lists_are_refused_in_plain_words(boxes, documents, words):
    with pytest.raises(SettingsError, match=words):
        with_lists(boxes, documents)


def test_the_new_reading_keys_are_not_sent_to_the_ai():
    schema = json.dumps(DocumentFields.model_json_schema())
    assert "labelled" not in schema and "title_seen" not in schema and "title_sought" not in schema


# ---------- finding a label ----------

def page(*lines):
    return [Page(1000, 1000, [Item(text, x, y, 12 * len(text), 24, 0, 0.99)
                              for text, x, y in lines])]


@pytest.mark.parametrize("lines, found", [
    ([("Licence No.: FS-2O/17", 40, 100)], "FS-2O/17"),  # as printed, nothing "corrected"
    ([("Licence No. FS-2017", 40, 100)], "FS-2017"),
    ([("Licence No.", 40, 100), ("FS-2017", 400, 100)], "FS-2017"),
    ([("Licence No.", 40, 100), ("FS-2017", 40, 130)], "FS-2017"),
    ([("Licence No. of the premises", 40, 100)], None),
    ([("Nothing here", 40, 100)], None),
])
def test_label_lookup(lines, found):
    assert extract.find_labelled(page(*lines), "Licence No.") == found


# ---------- the checks ----------

def custom_doc(printed="FS-2017", title_seen=True, readable=True, sha="sha-fire"):
    labelled = {} if printed is None else {"Licence No.": printed}
    fields = DocumentFields(seen_type="other", readable=readable, labelled=labelled,
                            title_sought=DOCUMENT["label"], title_seen=title_seen)
    return ReadDocument(declared_type="custom_fire", filename="fire.pdf", sha256=sha, fields=fields)


def decide(typed="fs 2017", doc=None, box=BOX, send=True):
    settings = with_lists([{**box, "required": False}], base="ocr_test", categories=["general"])
    form = make_form(category="general", custom={box["id"]: typed} if typed else {})
    documents = make_documents(form, "ocr_test", skip=["bank_letter"]) + [make_doc("cancelled_cheque", form)]
    documents += [doc or custom_doc()] if send else []
    return evaluate(form, documents, settings, [], [], [], TODAY)


def outcome(decision):
    result = one(decision, "custom_field_matches")
    return result.status, result.outcome


def test_each_outcome_of_a_matched_box():
    same = decide()
    assert outcome(same) == ("passed", None) and same.status == "approved"

    wrong = decide("FS-9999")
    assert outcome(wrong) == ("failed", "fix") and wrong.status == "pending"
    result = one(wrong, "custom_field_matches")
    assert "Licence number" in result.vendor_problem and "Fire safety certificate" in result.vendor_problem
    assert result.evidence["typed_value"] == "FS-9999" and result.evidence["printed_value"] == "FS-2017"

    for held in (decide(doc=custom_doc(None)), decide(doc=custom_doc(readable=False))):
        assert outcome(held) == ("failed", "hold")
        assert one(held, "custom_field_matches").vendor_request is None
    assert outcome(decide(typed="")) == ("skipped", None)
    assert outcome(decide(send=False)) == ("skipped", None)
    assert {r.status for r in results(same, "custom_field_matches")} != {"reject"}


def test_a_missing_document_and_a_title_not_found():
    missing = decide(send=False)
    needed = [r for r in missing.checks if r.check_id == "required_documents" and r.document == "custom_fire"]
    assert needed[0].outcome == "fix" and needed[0].document_label == "Fire safety certificate"

    unsure = decide(doc=custom_doc(title_seen=False))
    title = [r for r in unsure.checks if r.check_id == "document_right_type" and r.document == "custom_fire"]
    assert title[0].outcome == "hold" and title[0].vendor_request is None
    assert outcome(unsure) == ("passed", None) and unsure.status == "pending"
    assert "Fire safety certificate" in unsure.internal_note
    assert "Fire safety" not in unsure.vendor_message


@pytest.mark.parametrize("kind, typed, printed, same", [
    ("text", "AB-12 c", "ab12C", True), ("text", "AB12", "AB13", False),
    ("number", "120000", "Rs. 1,20,000/-", True), ("number", "5", "5.00", True),
    ("number", "5", "six", None), ("date", "2027-03-01", "1 March 2027", True),
    ("date", "2027-03-01", "03/01/2027", False), ("date", "2027-03-01", "soon", None),
])
def test_values_are_compared_by_kind(kind, typed, printed, same):
    assert checks.same_value(kind, typed, printed) is same


# ---------- the screens ----------

@pytest.fixture
def client(app_data):
    with TestClient(web.app, headers={"origin": "http://testserver"},
                    follow_redirects=False) as test_client:
        yield test_client


def new_organisation(client, name="Sunrise Clinic"):
    response = client.post("/organisations/new", data={"name": name, "template": "ocr_test"})
    assert response.headers["location"].endswith("/form?created=true")
    return "org_" + name.lower().replace(" ", "_")


def box_rows(*labels):
    n = len(labels)
    return {"box_id": [""] * n, "box_label": list(labels), "box_kind": ["text"] * n,
            "box_section": ["Extra"] * n, "box_required": ["no"] * n,
            "box_match_document": [""] * n, "box_match_label": [""] * n}


def test_add_move_remove_and_save_without_javascript(client):
    org = new_organisation(client)
    url = f"/settings/{org}/form"
    assert client.get("/organisations/new").text.index("Basic form") < \
        client.get("/organisations/new").text.index("(like ")
    page_ = client.post(url, data={"action": "add_document", "new_document": "Fire safety certificate"})
    assert 'value="custom_fire_safety_certificate">Fire safety certificate' not in page_.text  # no box yet
    assert 'value="custom_fire_safety_certificate"' in page_.text
    added = {"doc_id": "custom_fire_safety_certificate", "doc_label": "Fire safety certificate",
             "doc_required": "yes"}
    page_ = client.post(url, data={"action": "add_box", **added})
    assert ">Fire safety certificate</option>" in page_.text
    assert store.get_settings(org).custom_documents == []  # nothing saved yet

    two = {**added, **box_rows("First", "Second")}
    moved = client.post(url, data={"action": "down_box_0", **two}).text
    assert moved.index('value="Second"') < moved.index('value="First"')
    removed = client.post(url, data={"action": "remove_box_0", **two}).text
    assert 'value="First"' not in removed and 'value="Second"' in removed

    bad = {**two, "box_match_document": ["custom_fire_safety_certificate", ""]}
    refused = client.post(url, data={"action": "save", **bad})
    assert refused.status_code == 422 and "label printed there" in refused.text
    assert 'value="First"' in refused.text and 'value="Fire safety certificate"' in refused.text

    saved = client.post(url, data={"action": "save", **two})
    assert saved.headers["location"] == f"{url}?saved=true"
    settings = store.get_settings(org)
    assert [b.id for b in settings.custom_fields] == ["custom_first", "custom_second"]
    renamed = {**two, "box_id": ["custom_first", "custom_second"], "box_label": ["Renamed", "Second"]}
    assert client.post(url, data={"action": "preview", **renamed}).headers["location"] == \
        f"/apply/{org}?preview=true"
    assert store.get_settings(org).custom_fields[0].id == "custom_first"
    preview = client.get(f"/apply/{org}?preview=true").text
    assert preview.count(f'href="/settings/{org}/form"') == 2  # a way back at the top and the bottom
    assert "Submit and run checks" not in preview
    invite = store.create_invite(org, "Acme", "", "dealer", store.get_settings(org).categories[0], "test")
    assert "Submit and run checks" in as_vendor(client).get(f"/invite/{invite['code']}").text
    assert "Vendor form changed" in client.get(f"/settings/{org}/audit").text

    # the other settings page keeps both lists
    assert client.post(f"/settings/{org}", data={"own_max": "25"}).status_code == 303
    assert len(store.get_settings(org).custom_fields) == 2
    assert store.get_settings(org).custom_documents[0].label == "Fire safety certificate"


def test_a_checked_document_cannot_be_switched_off(client):
    data = load_settings("hospital").model_dump(exclude_none=True)
    data["custom_fields"] = [{**BOX, "match_document": "drug_licence"}]
    store.save_settings(data)
    response = client.post("/settings/hospital", data={"own_max": "25"})
    assert response.status_code == 422 and "does not ask for" in response.text
    assert store.get_settings("hospital").custom_fields


def test_who_may_use_the_builder(client, monkeypatch):
    org = new_organisation(client)
    new_organisation(client, "Other Clinic")
    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", "a-long-password")
    store.set_password_hash(org, auth.hash_password("sunrise-pass"))
    assert client.get(f"/settings/{org}/form").headers["location"] == "/login"
    client.post("/login", data={"login": org, "password": "sunrise-pass"})
    assert client.get(f"/settings/{org}/form").status_code == 200
    other = "/settings/org_other_clinic/form"
    assert client.get(other).status_code == 404
    assert client.post(other, data={"action": "save"}).status_code == 404
    response = client.post(f"/settings/{org}/form", data={"action": "save"},
                           headers={"origin": "http://elsewhere.example"})
    assert response.status_code == 403


def test_typed_text_is_escaped(client):
    org = new_organisation(client)
    nasty = "<script>x</script>"
    client.post(f"/settings/{org}/form", data={"action": "save", **box_rows(nasty)})
    for address in (f"/settings/{org}/form", f"/apply/{org}"):
        assert nasty not in client.get(address).text


# ---------- submit to result, with the real OCR ----------

def picture(*lines) -> bytes:
    out = io.BytesIO()
    sheet(1000, 700, [(60, 60 + 80 * n, text, 34) for n, text in enumerate(lines)],
          background=(255, 255, 255)).save(out, "PDF")
    return out.getvalue()


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.delenv("ZAMPA_READER", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(writer, "ask_ai", fake_ai)
    store.init()
    yield TestClient(web.app, base_url="http://127.0.0.1", follow_redirects=False,
                     headers={"Origin": "http://127.0.0.1"})
    for thread in pipeline.threads.values():
        thread.join(60)
    pipeline.threads.clear()


def vendor_fields(licence):
    return {"legal_name": "NAVKIRAN TRADERS", "company_type": "private_limited", "role": "dealer",
            "category": "general", "pan": "AAFCM4821M", "no_gst": "yes",
            "account_number": "914020045671238", "ifsc": "DEMO0004521", "contact_name": "Ravi",
            "contact_email": "r@example.com", "custom_licence": licence}


def invite_to(org, fields):
    """Vendors can only apply with an invite: one invite, one application."""
    return store.create_invite(org, fields["legal_name"], "", fields["role"], fields["category"], "test")["code"]


def apply(local, org, licence, data):
    fields = vendor_fields(licence)
    as_vendor(local)
    response = local.post(f"/invite/{invite_to(org, fields)}", data=fields,
                          files={"file_custom_fire": ("fire.pdf", data)})
    assert response.status_code == 303, response.text
    vendor = store.vendor_by_token(response.headers["location"].rsplit("/", 1)[1])
    run = store.latest_run(vendor["id"])
    pipeline.wait(run["id"], 60)
    return vendor["id"], run["id"]


def test_submit_match_mismatch_and_read_again_for_a_new_label(local):
    org = store.add_organisation("Sunrise Clinic", "ocr_test")
    settings = with_lists()
    store.save_settings({**settings.model_dump(exclude_none=True), "id": org, "name": "Sunrise Clinic"})
    certificate = picture("FIRE SAFETY CERTIFICATE", "Licence No.: FS-2017/88", "Valid Zone: North 4")

    as_vendor(local)
    empty = local.post(f"/invite/{invite_to(org, vendor_fields(''))}", data=vendor_fields(""))
    assert empty.status_code == 422 and "Fill in Licence number" in empty.text

    good_vendor, good = apply(local, org, "fs 2017 88", certificate)
    found = [r for r in store.list_checks(good) if r.check_id == "custom_field_matches"]
    assert found[0].status == "passed", found[0]
    _, bad = apply(local, org, "FS-1111", certificate)
    found = [r for r in store.list_checks(bad) if r.check_id == "custom_field_matches"]
    assert found[0].outcome == "fix", found[0]
    page_ = local.get(f"/vendors/{good_vendor}").text
    assert "Fire safety certificate" in page_ and "Licence number (printed as Licence No.)" in page_

    # the same file again: reused until a box asks for a label that was not looked for
    def read_again():
        run = pipeline.read_again(good_vendor)
        pipeline.wait(run, 60)
        return next(d["reading"] for d in store.list_run_documents(run)
                    if d["declared_type"] == "custom_fire")

    assert read_again().reused
    data = store.get_settings(org).model_dump(exclude_none=True)
    data["custom_fields"].append({"id": "custom_zone", "label": "Zone", "match_document": "custom_fire",
                                  "match_label": "Valid Zone"})
    store.save_settings(data)
    reading = read_again()
    assert not reading.reused and reading.fields.labelled["Valid Zone"] == "North 4"
    # the earlier run still shows the name it had then
    data["custom_documents"][0]["label"] = "Renamed paper"
    store.save_settings(data)
    assert "Renamed paper" not in local.get(f"/runs/{good}").text


# ---------- a template of the organisation's own ----------

def create(client, name, **fields):
    data = {"name": name, "template": "blank", "sector": "Bakery", "categories": "Flour\nPacking material",
            **fields}
    return client.post("/organisations/new", data=data)


def top(documents=(), categories="flour\npacking material", **more):
    """What the top of the builder posts."""
    return {"action": "save", "template_details": "yes", "sector": "Bakery", "categories": categories,
            **{f"ask_{name}": "on" for name in documents}, **more}


def test_a_blank_organisation_and_its_categories(client):
    assert 'value="blank">Blank' in client.get("/organisations/new").text
    assert create(client, "Test Bakery").headers["location"] == "/settings/org_test_bakery/form?created=true"
    settings = store.get_settings("org_test_bakery")
    assert settings.categories == ["flour", "packing_material"] and settings.sector == "Bakery"
    assert [r.type for r in settings.documents] == ["pan_card", "gst_certificate", "bank_proof"]
    assert settings.bank_proof_accepts == ["bank_letter", "cancelled_cheque"]
    assert not settings.checks.ownership.enabled and not settings.custom_fields

    assert "at least one category" in create(client, "B", categories="").text
    assert "needs some letters" in create(client, "B", categories="???").text
    refused = create(client, "B", template="hospital", categories="Flour")
    assert refused.status_code == 422 and "is used by" in refused.text

    url = "/settings/org_test_bakery/form"
    assert client.post(url, data=top(categories="Eggs", name="New Bakery")).status_code == 303
    changed = store.get_settings("org_test_bakery")
    assert changed.categories == ["eggs"] and changed.name == "New Bakery" and changed.id == settings.id
    client.post("/settings/org_test_bakery/restore")
    assert store.get_settings("org_test_bakery") == settings

    # a category a rule names cannot be removed, and names stay unique
    client.post("/organisations/new", data={"name": "Clinic", "template": "hospital"})
    response = client.post("/settings/org_clinic/form", data=top(["drug_licence"], categories="Flour"))
    assert response.status_code == 422 and "drug licence rule" in response.text
    assert "already an organisation" in client.post(url, data=top(name="clinic")).text


def test_directors_and_owners_off(client):
    create(client, "Test Bakery")
    org = "org_test_bakery"
    assert client.post(f"/settings/{org}/form", data=top()).status_code == 303
    settings = store.get_settings(org)
    assert not settings.ask_directors and not settings.ask_owners
    form_page = client.get(f"/apply/{org}").text
    assert 'name="directors"' not in form_page and 'name="owner_person"' not in form_page
    key = {"authorization": "Bearer " + auth.new_api_key(org)}
    asks = client.get("/api/v1/requirements?company_type=llp&role=dealer&category=flour",
                      headers=key).json()["asks"]
    assert asks == {"directors": False, "owners": False}

    fields = {**vendor_fields("x"), "category": "flour", "owner_person": "A", "owner_country": "India",
              "owner_percent": "not a number", "directors": "Somebody"}
    vendor_id, run_id = submitted(client, org, fields)
    assert store.get_run(run_id)["state"] == "done"
    form = store.latest_submission(vendor_id)["form"]
    assert form.directors == [] and form.owners == []

    client.post("/organisations/new", data={"name": "Defender", "template": "defence"})
    refused = client.post("/settings/org_defender/form",
                          data=top(categories="\n".join(load_settings("defence").categories)))
    assert refused.status_code == 422 and "ownership check needs" in refused.text


def submitted(client, org, fields):
    as_vendor(client)
    response = client.post(f"/invite/{invite_to(org, fields)}", data=fields)
    assert response.status_code == 303, response.text
    vendor = store.vendor_by_token(response.headers["location"].rsplit("/", 1)[1])
    run = store.latest_run(vendor["id"])
    pipeline.wait(run["id"])
    return vendor["id"], run["id"]


def test_editing_the_template_under_a_vendor_in_progress(client):
    create(client, "Test Bakery")
    org = "org_test_bakery"
    url = f"/settings/{org}/form"
    boxes = {**box_rows("Old box", "Kept box"), "box_id": ["custom_old", "custom_kept"]}
    client.post(url, data={"action": "save", **boxes})
    fields = {**vendor_fields("x"), "category": "flour", "custom_old": "1", "custom_kept": "2"}
    vendor_id, first = submitted(client, org, fields)

    # remove one box, rename one, add a required one
    edited = {**box_rows("Renamed box", "New box"), "box_id": ["custom_kept", ""],
              "box_required": ["no", "yes"]}
    assert client.post(url, data={"action": "save", **edited}).status_code == 303
    address = f"/vendors/{vendor_id}/resubmit"
    drawn = client.get(address).text
    assert "Renamed box" in drawn and 'name="custom_new_box"' in drawn and "Old box" not in drawn
    missing = client.post(address, data=fields)
    assert missing.status_code == 422 and "Fill in New box" in missing.text
    response = client.post(address, data={**fields, "custom_new_box": "3"})
    assert response.status_code == 303, response.text
    run = store.latest_run(vendor_id)
    pipeline.wait(run["id"])
    assert store.get_run(run["id"])["state"] == "done"
    assert store.latest_submission(vendor_id)["form"].custom == {"custom_kept": "2", "custom_new_box": "3"}
    # the first run still shows what it was asked then
    assert "Old box" in client.get(f"/vendors/{vendor_id}?run={first}").text


def test_ticking_standard_documents(client):
    client.post("/organisations/new", data={"name": "Clinic", "template": "hospital"})
    url = "/settings/org_clinic/form"
    categories = "\n".join(load_settings("hospital").categories)
    ticked = top(["drug_licence", "insurance"], categories)
    drawn = client.post(url, data={**ticked, "action": "add_box"})
    assert '<option value="insurance"' in drawn.text  # can be checked against before saving
    client.post(url, data=ticked)
    rules = {r.type: r for r in store.get_settings("org_clinic").documents}
    assert rules["drug_licence"].expiry_warn_days == 30 and rules["drug_licence"].when.category == ["medicines"]
    assert rules["insurance"].when.always and "udyam_certificate" not in rules


def test_copying_an_organisation_made_here(client, monkeypatch):
    create(client, "Test Bakery", password="bakery-password")
    client.post("/settings/org_test_bakery/form", data=top(["insurance"]))
    auth.new_api_key("org_test_bakery")
    assert "Your templates" in client.get("/organisations/new").text
    client.post("/organisations/new", data={"name": "Second", "template": "org_test_bakery"})
    copy = store.get_settings("org_second")
    assert copy.documents == store.get_settings("org_test_bakery").documents and not copy.ask_owners
    assert not store.find_custom("org_second")["password_hash"] and not store.api_key_created("org_second")
    client.post("/settings/org_second/form", data=top())
    assert len(store.get_settings("org_test_bakery").documents) == 4

    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", "a-long-password")
    monkeypatch.setenv("ZAMPA_INTERVIEWER_PASSWORD", "another-password")
    client.post("/login", data={"login": "interviewer", "password": "another-password"})
    assert "Your templates" not in client.get("/organisations/new").text
    data = {"name": "Third", "template": "org_test_bakery"}
    assert client.post("/organisations/new", data=data).status_code == 422
    client.post("/login", data={"login": "org_test_bakery", "password": "bakery-password"})
    assert client.get("/organisations/new").status_code == 404


# ---------- the API ----------

def test_api(client, app_data):
    org = new_organisation(client)
    data = store.get_settings(org).model_dump(exclude_none=True)
    data.update(custom_documents=[DOCUMENT], custom_fields=[BOX])
    store.save_settings(data)
    key = {"authorization": "Bearer " + auth.new_api_key(org)}

    answer = client.get("/api/v1/requirements?company_type=llp&role=dealer&category=general",
                        headers=key).json()
    assert answer["boxes"][0]["id"] == "custom_licence"
    assert {"file_part_names": ["custom_fire"], "name": "Fire safety certificate",
            "state": "fix"} in answer["documents"]

    fields = {k: v for k, v in vendor_fields("x").items() if k not in ("no_gst", "custom_licence")}

    def send(custom):
        files = {"data": (None, json.dumps({**fields, "custom": custom})),
                 "custom_fire": ("fire.pdf", b"%PDF-1")}
        return client.post("/api/v1/vendors", headers=key, files=files)

    unknown = send({"custom_nope": "1"})
    assert unknown.status_code == 422 and "custom.custom_nope" in unknown.json()["errors"]
    made = send({"custom_licence": "FS-1"})
    assert made.status_code == 202, made.text
    vendor_id = made.json()["id"]
    pipeline.wait(store.latest_run(vendor_id)["id"])
    submission = store.latest_submission(vendor_id)
    assert submission["form"].custom == {"custom_licence": "FS-1"}
    assert [d["declared_type"] for d in submission["documents"]] == ["custom_fire"]
