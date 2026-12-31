from datetime import date

import pytest

from app import store
from app.models import ReadDocument
from app.settings import SettingsError
from web_helpers import app_data, sample_folder, scenario, submit  # noqa: F401


def test_upload_gets_a_server_name(app_data):
    saved = store.save_upload(b"%PDF-1", "pan_card", "../../evil.pdf", ".pdf")
    path = store.document_path(saved)
    assert path.parent == store.uploads_dir()
    assert path.name == saved["id"] + ".pdf"
    assert path.read_bytes() == b"%PDF-1"


def test_failed_reading_is_never_found_for_reuse(app_data):
    vendor_id, run_id = submit(app_data, "1")
    document = store.latest_submission(vendor_id)["documents"][0]
    failed = ReadDocument(declared_type=document["declared_type"], filename="x",
                          sha256=document["sha256"], error="timeout")
    store.update_run_document(run_id, document["id"], "failed", "timeout", failed)
    assert store.find_reading(vendor_id, document["sha256"], document["declared_type"]) is None


def test_existing_vendors_leave_out_self_other_orgs_and_rejected(app_data):
    first, _ = submit(app_data, "1")
    second, _ = submit(app_data, "10")  # another organisation
    rejected, _ = submit(app_data, "11")
    assert store.existing_vendors("hospital", excluding=first) == []
    assert [v.vendor_id for v in store.existing_vendors("hospital", excluding=second)] == ["V-0001"]


def test_settings_edit_is_validated_and_can_be_restored(app_data):
    data = store.get_settings("hospital").model_dump(exclude_none=True)
    data["checks"]["staff_relationship"]["enabled"] = False
    store.save_settings(data)
    assert store.get_settings("hospital").checks.staff_relationship.enabled is False
    assert store.settings_are_edited("hospital")

    data["documents"] = [r for r in data["documents"] if r["type"] != "pan_card"]
    with pytest.raises(SettingsError):
        store.save_settings(data)

    store.restore_settings("hospital")
    assert store.get_settings("hospital").checks.staff_relationship.enabled is True


def test_reset_empties_everything_and_reseeds_the_blacklist(app_data):
    submit(app_data, "1")
    store.reset()
    assert store.list_vendors() == []
    assert len(store.list_blacklist()) == 2
    assert list(store.uploads_dir().iterdir()) == []
