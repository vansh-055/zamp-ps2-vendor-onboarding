"""Every test gets its own database folder and starts with no passwords or counts."""

import os
from pathlib import Path

import pytest

from app import auth, limits
from app import settings as site_settings


# The tests use the fuller hospital rules (drug licence, incorporation, dealer...) so the checks
# for every kind of document stay tested, though the shipped hospital form asks for fewer.
FULL_SETTINGS = Path(__file__).parent / "settings_full"


@pytest.fixture(autouse=True)
def clean_start(tmp_path, monkeypatch, request):
    # most tests exercise the many-organisation code; test_single_org.py runs with the real lock on
    monkeypatch.setattr(site_settings, "ONLY_ORG", "hospital" if request.module.__name__ == "test_single_org" else None)
    monkeypatch.setattr(site_settings, "SETTINGS_DIR", FULL_SETTINGS)
    monkeypatch.setattr(site_settings.load_settings, "__defaults__", (FULL_SETTINGS,))
    monkeypatch.setattr(site_settings.list_organisations, "__defaults__", (FULL_SETTINGS,))
    monkeypatch.setenv("ZAMPA_DB", str(tmp_path / "test.db"))
    for name in list(os.environ):
        if name.startswith(("ZAMPA_PASSWORD_", "ZAMPA_MAX_", "ZAMPA_PROXY_", "ZAMPA_LOAD_", "ZAMPA_DEMO_")) or name in (
                "ZAMPA_READER", "ZAMPA_ADMIN_PASSWORD", "ZAMPA_INTERVIEWER_PASSWORD", "ZAMPA_TRUST_PROXY"):
            monkeypatch.delenv(name)
    auth.sessions.clear()
    auth.attempts.clear()
    limits.submissions.clear()
    limits.registrations.clear()
    limits.code_tries.clear()
