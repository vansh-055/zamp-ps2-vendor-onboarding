import copy

import pytest
import yaml

from app.settings import SETTINGS_DIR, SettingsError, list_organisations, load_settings, parse_settings

GOOD = yaml.safe_load((SETTINGS_DIR / "defence.yaml").read_text(encoding="utf-8"))


def test_all_built_in_organisations_load():
    assert [o.id for o in list_organisations()] == [
        "construction", "defence", "hospital", "it_services", "manufacturer", "ocr_test"]


def test_defence_countries():
    assert load_settings("defence").checks.ownership.countries == [
        "Afghanistan", "Bangladesh", "Bhutan", "China", "Myanmar", "Nepal", "Pakistan"]


def broken(change):
    data = copy.deepcopy(GOOD)
    change(data)
    return data


@pytest.mark.parametrize("change", [
    lambda d: d.update(colour="red"),
    lambda d: d["documents"][0].update(expiry=3),
    lambda d: d["documents"].append({"type": "passport", "when": {"always": True}}),
    lambda d: d["documents"].append({"type": "bank_letter", "when": {"always": True}}),
    lambda d: d["documents"].append(d["documents"][0]),
    lambda d: d["documents"].pop(0),  # no PAN card
    lambda d: d["documents"][0].update(missing="condition"),
    lambda d: d["documents"][-1].update(when={}),
    lambda d: d["documents"][-1].update(when={"category": ["unknown"]}),
    lambda d: d["documents"][-1].update(when={"role": ["king"]}),
    lambda d: d["documents"][-1].update(when={"msme": "yes"}),
    lambda d: d["documents"][-1].update(expiry_warn_days=-1),
    lambda d: d["checks"].update(pan_matches={"enabled": False}),
    lambda d: d["checks"].update(document_expiry={"enabled": False}),
    lambda d: d["checks"].update(made_up={"enabled": True}),
    lambda d: d["checks"]["ownership"].update(countries="China"),
    lambda d: d["checks"]["ownership"].update(countries=[1, 2]),
    lambda d: d["checks"]["ownership"].update(countries=[]),
    lambda d: d["checks"]["ownership"].update(max_percent=200),
    lambda d: d["checks"]["certificate_fits_work"].update(accepted={"unknown": ["X"]}),
])
def test_bad_settings_are_refused(change):
    with pytest.raises(SettingsError):
        parse_settings(broken(change))


def test_core_check_error_says_why():
    with pytest.raises(SettingsError, match="Core checks are always on"):
        parse_settings(broken(lambda d: d["checks"].update(blacklist_pan={"enabled": False})))


def test_bad_or_unknown_organisation_id():
    for org_id in ("nobody", "../PLAN"):
        with pytest.raises(SettingsError):
            load_settings(org_id)


def test_id_must_match_file_name(tmp_path):
    (tmp_path / "other.yaml").write_text(yaml.safe_dump(GOOD), encoding="utf-8")
    with pytest.raises(SettingsError, match="other.yaml"):
        load_settings("other", tmp_path)
