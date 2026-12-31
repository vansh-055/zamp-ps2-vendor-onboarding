"""Every test gets its own database folder and starts with no passwords or counts."""

import os

import pytest

from app import auth, limits


@pytest.fixture(autouse=True)
def clean_start(tmp_path, monkeypatch):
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
