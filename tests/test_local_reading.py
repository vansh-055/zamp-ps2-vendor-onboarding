"""The whole app with the real OCR. The email writer is faked, so nothing uses the network."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from layouts import all_pictures
from web_helpers import app_data, fake_ai, sample_folder, submit  # noqa: F401

from app import pipeline, reader, settings, store, web, writer
from app.audit import events
from samples.scenarios import SCENARIOS
from samples.generate import build_all


@pytest.fixture
def local(tmp_path, monkeypatch):
    """A fresh database, the real local reader and a fake email writer."""
    monkeypatch.delenv("ZAMPA_READER", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(writer, "ask_ai", fake_ai)
    store.init()
    yield TestClient(web.app, base_url="http://127.0.0.1", follow_redirects=False,
                     headers={"Origin": "http://127.0.0.1"})
    for thread in pipeline.threads.values():
        thread.join(60)
    pipeline.threads.clear()


@pytest.fixture(scope="module")
def drawn(tmp_path_factory):
    folder = tmp_path_factory.mktemp("real")
    build_all(folder, date.today())
    return folder


def run_scenario(folder, chosen):
    ids = []
    for sample in chosen.documents(date.today()):
        data = (folder / chosen.id / sample.filename).read_bytes()
        ids.append(store.save_upload(data, sample.doc_type, sample.filename, ".pdf")["id"])
    vendor_id, run_id = pipeline.submit_new(chosen.organisation_id, chosen.form, ids, chosen.id)
    pipeline.wait(run_id, 120)
    return vendor_id, run_id


def test_every_scenario_ends_as_expected_with_real_reading(local, drawn):
    wrong = {}
    for chosen in SCENARIOS:
        vendor_id, run_id = run_scenario(drawn, chosen)
        status = store.get_vendor(vendor_id)["status"]
        failed = {r.check_id for r in store.list_checks(run_id) if r.status == "failed"}
        expected = {chosen.expected_check, *chosen.also_fails} - {None}
        if (status, failed) != (chosen.expected_status, expected):
            wrong[chosen.id] = (status, failed)
    assert wrong == {}


# ---------- the reader setting ----------

@pytest.mark.parametrize("value, locally", [(None, True), ("ocr", True), ("gemini", False),
                                            (" Gemini ", False), ("other", True)])
def test_reader_setting(monkeypatch, value, locally):
    monkeypatch.delenv("ZAMPA_READER", raising=False)
    if value:
        monkeypatch.setenv("ZAMPA_READER", value)
    assert reader.reads_locally() is locally
    assert (reader.model_name() == "OCRia-nano-1.5") is locally
    assert reader.version().startswith("rules-" if locally else "read-")


def test_local_reading_needs_no_key_and_is_not_counted(local, drawn):
    assert reader.read_document(drawn / "1" / "pan_card.pdf", "pan_card").error is None
    assert not store.fetch_all("SELECT * FROM ai_calls WHERE number > 0")


# ---------- photos through the web pages ----------

def form_for_pictures():
    return {"org": "ocr_test", "legal_name": "NAVKIRAN TRADERS", "company_type": "proprietorship",
            "owner_name": "RAVINDRA KUMAR SAHNI", "role": "dealer", "category": "general",
            "pan": "BQKPS4821M", "gstin": "27BQKPS4821M1Z5", "account_number": "914020045671238",
            "ifsc": "DEMO0004521", "contact_name": "Ravindra", "contact_email": "r@example.com",
            "bank_type": "cancelled_cheque"}


def test_three_photos_in_the_reading_test_organisation(local):
    pictures = all_pictures()
    files = {"file_pan_card": ("pan.jpg", pictures["pan old photo"][0]),
             "file_gst_certificate": ("gst.jpeg", pictures["gst"][0]),
             "file_bank_proof": ("cheque.JPG", pictures["cheque photo"][0])}
    response = local.post("/new", data=form_for_pictures(), files=files)
    assert response.status_code == 303
    run_id = int(response.headers["location"].rsplit("/", 1)[1])
    pipeline.wait(run_id, 120)
    vendor_id = store.get_run(run_id)["vendor_id"]
    documents = store.latest_submission(vendor_id)["documents"]
    assert [d["filename"] for d in documents] == ["pan.jpg", "gst.jpeg", "cheque.JPG"] or \
        sorted(d["filename"] for d in documents) == ["cheque.JPG", "gst.jpeg", "pan.jpg"]
    assert all(d["stored_name"].endswith(".pdf") for d in documents)
    assert {r.document for r in store.list_checks(run_id) if r.check_id == "required_documents"} == {
        "pan_card", "gst_certificate", "bank_proof"}

    served = local.get(f"/documents/{documents[0]['id']}")
    assert served.content.startswith(b"%PDF") and ".pdf" in served.headers["content-disposition"]

    page = local.get(f"/vendors/{vendor_id}").text
    for words in ("Text the OCR saw", "Not found", "Kind of document", "OCR read pan.jpg"):
        assert words in page or words in str(events(vendor_id))
    # the raw text is there for staff, and nowhere else
    pan = next(d for d in documents if d["declared_type"] == "pan_card")
    text = local.get(f"/documents/{pan['id']}/text")
    assert text.headers["content-type"].startswith("text/plain") and "MOHAN LAL SAHNI" in text.text
    elsewhere = str(events(vendor_id)) + local.get(f"/v/{store.vendor_token(vendor_id)}").text
    assert "MOHAN LAL SAHNI" not in elsewhere + str(store.latest_email(vendor_id))


def test_the_ocr_text_is_staff_only(local, monkeypatch):
    saved = store.save_upload(b"%PDF-1", "pan_card", "a.pdf", ".pdf")
    monkeypatch.setenv("ZAMPA_ADMIN_PASSWORD", "a-long-password")
    response = local.get(f"/documents/{saved['id']}/text")
    assert response.status_code in (303, 401, 403, 404) and "text/plain" not in response.headers.get(
        "content-type", "")


def test_a_database_made_before_the_new_organisation_shows_it(tmp_path, monkeypatch):
    older = tmp_path / "older"
    older.mkdir()
    for path in settings.SETTINGS_DIR.glob("*.yaml"):
        if path.stem != "ocr_test":
            (older / path.name).write_bytes(path.read_bytes())
    with monkeypatch.context() as before:
        before.setattr(settings.list_organisations, "__defaults__", (older,))
        store.init()
        assert "ocr_test" not in [org.id for org in store.all_settings()]
    store.init()  # the app starting again, on the same database
    assert "ocr_test" in [org.id for org in store.all_settings()]
    assert store.get_settings("ocr_test").name == "Document Reading Test"
