"""Shared by the store, pipeline and web tests: a throwaway database and a fake reader.

The fake reader recognises a sample file by its fingerprint and returns the values
printed on it, so no test ever touches the network.
"""

import hashlib
from datetime import date
from pathlib import Path

import pytest

from app import pipeline, reader, store, writer
from app.models import ReadDocument
from samples import generate
from samples.scenarios import SCENARIOS

TRUTHS = {}  # sha256 -> what is printed on that file


def build_samples(folder: Path):
    today = date.today()
    generate.build_all(folder, today)
    for scenario in SCENARIOS:
        documents = scenario.documents(today)
        if scenario.replacement:
            documents.append(scenario.replacement(today))
        for sample in documents:
            data = (folder / scenario.id / sample.filename).read_bytes()
            TRUTHS[hashlib.sha256(data).hexdigest()] = sample.truth


def fake_read(path, declared_type) -> ReadDocument:
    data = Path(path).read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    fields = TRUTHS.get(sha256)
    return ReadDocument(declared_type=declared_type, filename=Path(path).name, sha256=sha256,
                        fields=fields, error=None if fields else "The fake reader does not know this file.")


def fake_ai(payload) -> writer.Draft:
    """A well-behaved draft that repeats each request, so tests never need the network."""
    items = [writer.Item(id=item["id"], problem=item["problem"], how_to_fix=item["fix"])
             for item in payload["items"]]
    return writer.Draft(subject="About your registration", opening="A few things need your attention.",
                        items=items, closing="Thank you.")


@pytest.fixture(scope="session")
def sample_folder(tmp_path_factory):
    folder = tmp_path_factory.mktemp("samples")
    build_samples(folder)
    return folder


@pytest.fixture
def app_data(tmp_path, monkeypatch, sample_folder):
    """A fresh database for one test, with the fake reader in place."""
    # the fake stands in for the Gemini reading, so the audit words it that way
    monkeypatch.setenv("ZAMPA_READER", "gemini")
    monkeypatch.setenv("ZAMPA_DB", str(tmp_path / "test.db"))
    monkeypatch.setattr(reader, "read_document", fake_read)
    monkeypatch.setattr(writer, "ask_ai", fake_ai)
    store.init()
    yield sample_folder
    for thread in pipeline.threads.values():
        thread.join(30)
    pipeline.threads.clear()


def scenario(scenario_id):
    return next(s for s in SCENARIOS if s.id == scenario_id)


def upload_sample(folder: Path, scenario_id: str, sample) -> str:
    data = (folder / scenario_id / sample.filename).read_bytes()
    return store.save_upload(data, sample.doc_type, sample.filename, ".pdf")["id"]


def submit(folder: Path, scenario_id: str, skip=()):
    """Submit one sample scenario and wait for it. Returns (vendor_id, run_id)."""
    chosen = scenario(scenario_id)
    ids = [upload_sample(folder, chosen.id, d) for d in chosen.documents(date.today())
           if d.doc_type not in skip]
    vendor_id, run_id = pipeline.submit_new(chosen.organisation_id, chosen.form, ids, chosen.id)
    pipeline.wait(run_id)
    return vendor_id, run_id


def enter_by_hand(folder: Path, scenario_id: str):
    """The same details and files, but not marked as a demo sample."""
    chosen = scenario(scenario_id)
    ids = [upload_sample(folder, chosen.id, d) for d in chosen.documents(date.today())]
    vendor_id, run_id = pipeline.submit_new(chosen.organisation_id, chosen.form, ids)
    pipeline.wait(run_id)
    return vendor_id, run_id


def finished(run_id):
    pipeline.wait(run_id)
    return store.get_run(run_id)


def as_vendor(client, email="tester@example.com"):
    """Logs a test client in as a vendor. Applying with an invite needs a vendor account."""
    from app import auth
    account = store.account_by_email(email)
    account_id = account["id"] if account else store.create_account(email, "Test Vendor", "x")
    client.cookies.set(auth.VENDOR_COOKIE, auth.start_vendor_session(account_id))
    return client
