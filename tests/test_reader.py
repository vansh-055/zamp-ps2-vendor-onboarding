"""Tests for app/reader.py. No network: the Gemini client is replaced by a fake."""

from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors

from app import reader

FAKE_KEY = "fake-secret-key-123456"
GOOD_ANSWER = '{"seen_type": "pan_card", "readable": true, "name": "A Ltd", "pan": "AAACA1234A"}'


class FakeClient:
    """Gives back the prepared answers in order. An exception in the list is raised."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []
        self.models = self

    def generate_content(self, **request):
        self.calls.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(text=answer)


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setenv("ZAMPA_READER", "gemini")  # these tests are about the Gemini way
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)


@pytest.fixture(autouse=True)
def waits(monkeypatch) -> list:
    """Records the pauses between retries instead of really sleeping."""
    recorded = []
    monkeypatch.setattr(reader.time, "sleep", recorded.append)
    return recorded


@pytest.fixture
def pdf(tmp_path):
    path = tmp_path / "scan.pdf"
    path.write_bytes(b"%PDF-1.4 test")
    return path


def use_fake(monkeypatch, *answers) -> FakeClient:
    client = FakeClient(*answers)
    monkeypatch.setattr(reader, "_make_client", lambda key: client)
    return client


def api_error(code):
    error_class = errors.ServerError if code >= 500 else errors.ClientError
    # The key is inside the library's message, to prove that message is never passed on.
    return error_class(code, {"error": {"message": f"bad key {FAKE_KEY}", "code": code}})


def rate_limit(quota_id, retry_delay=None):
    """A 429 shaped like the real one."""
    details = [{"violations": [{"quotaId": quota_id}]}]
    if retry_delay:
        details.append({"retryDelay": retry_delay})
    return errors.ClientError(429, {"error": {"code": 429, "message": f"key {FAKE_KEY}",
                                              "details": details}})


PER_MINUTE = "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
PER_DAY = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"


def test_success(monkeypatch, pdf):
    client = use_fake(monkeypatch, GOOD_ANSWER)
    result = reader.read_document(pdf, "pan_card")
    assert result.error is None
    assert result.fields.pan == "AAACA1234A"
    assert result.fields.gstin is None
    assert (result.declared_type, result.filename, len(result.sha256)) == ("pan_card", "scan.pdf", 64)
    assert client.calls[0]["model"] == reader.DEFAULT_MODEL


def test_model_can_be_changed(monkeypatch, pdf):
    monkeypatch.setenv("GEMINI_MODEL", "another-model")
    client = use_fake(monkeypatch, GOOD_ANSWER)
    reader.read_document(pdf, "pan_card")
    assert client.calls[0]["model"] == "another-model"


def test_ai_is_not_told_the_declared_type_or_filename(monkeypatch, pdf):
    client = use_fake(monkeypatch, GOOD_ANSWER, GOOD_ANSWER)
    reader.read_document(pdf, "pan_card")
    reader.read_document(pdf, "insurance")
    first, second = client.calls
    assert first == second
    assert "scan.pdf" not in str(first)


@pytest.mark.parametrize("answer", ["not json", '{"readable": true}', None])
def test_bad_answer(monkeypatch, pdf, answer):
    use_fake(monkeypatch, answer)
    result = reader.read_document(pdf, "pan_card")
    assert result.fields is None
    assert "expected form" in result.error


def test_timeout_every_time(monkeypatch, pdf):
    client = use_fake(monkeypatch, *[httpx.ReadTimeout("slow")] * 4)
    result = reader.read_document(pdf, "pan_card")
    assert "too long" in result.error
    assert len(client.calls) == 4


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("slow"), api_error(503), api_error(429)])
def test_temporary_failure_is_retried(monkeypatch, pdf, failure):
    client = use_fake(monkeypatch, failure, GOOD_ANSWER)
    result = reader.read_document(pdf, "pan_card")
    assert result.error is None
    assert len(client.calls) == 2


def test_permanent_failure_is_not_retried(monkeypatch, pdf):
    client = use_fake(monkeypatch, api_error(400))
    result = reader.read_document(pdf, "pan_card")
    assert "400" in result.error
    assert len(client.calls) == 1


@pytest.mark.parametrize("retry_delay, expected_wait", [
    (None, 20), ("7s", 7), ("12.5s", 12.5), ("300s", 60)])
def test_per_minute_limit_waits_then_succeeds(monkeypatch, pdf, waits, retry_delay,
                                              expected_wait):
    client = use_fake(monkeypatch, rate_limit(PER_MINUTE, retry_delay), GOOD_ANSWER)
    result = reader.read_document(pdf, "pan_card")
    assert result.error is None
    assert len(client.calls) == 2
    assert waits == [expected_wait]


def test_per_minute_limit_gives_up_after_two_retries(monkeypatch, pdf, waits):
    client = use_fake(monkeypatch, *[rate_limit(PER_MINUTE) for _ in range(3)])
    result = reader.read_document(pdf, "pan_card")
    assert result.error == reader.QUOTA_MESSAGE
    assert len(client.calls) == 3
    assert waits == [20, 40]
    assert FAKE_KEY not in result.model_dump_json()


def test_daily_limit_fails_at_once(monkeypatch, pdf, waits):
    client = use_fake(monkeypatch, rate_limit(PER_DAY, "84369s"))
    result = reader.read_document(pdf, "pan_card")
    assert result.error == "The AI service's daily limit is used up."
    assert len(client.calls) == 1
    assert waits == []
    assert FAKE_KEY not in result.model_dump_json()


def test_a_busy_service_is_tried_three_more_times(monkeypatch, pdf, waits):
    client = use_fake(monkeypatch, *[api_error(503)] * 3, GOOD_ANSWER)
    said = []
    reader.tell_when_retrying(said.append)
    result = reader.read_document(pdf, "pan_card")
    reader.tell_when_retrying(None)
    assert result.error is None
    assert len(client.calls) == 4
    assert waits == [3, 8, 20]
    assert [message.endswith(f"(try {number}).") for number, message in enumerate(said, start=2)] == [True] * 3


def test_a_busy_service_is_given_up_after_four_tries(monkeypatch, pdf, waits):
    client = use_fake(monkeypatch, *[api_error(503)] * 4)
    assert "busy or down" in reader.read_document(pdf, "pan_card").error
    assert len(client.calls) == 4
    assert waits == [3, 8, 20]


def test_each_try_counts_toward_the_daily_cap(monkeypatch, pdf, waits):
    monkeypatch.setenv("ZAMPA_MAX_AI_CALLS_PER_DAY", "2")
    client = use_fake(monkeypatch, *[api_error(503)] * 4)
    assert "Today's limit" in reader.read_document(pdf, "pan_card").error
    assert len(client.calls) == 2


def test_no_new_try_once_a_document_has_taken_too_long(monkeypatch, pdf, waits):
    # each look at the clock is 100 seconds after the one before
    ticks = iter(range(0, 1000, 100))
    monkeypatch.setattr(reader.time, "monotonic", lambda: next(ticks))
    client = use_fake(monkeypatch, *[api_error(503)] * 4)
    assert reader.read_document(pdf, "pan_card").error
    assert len(client.calls) == 2
    assert waits == [3]


@pytest.mark.parametrize("failure", [
    api_error(400), api_error(503), api_error(429), RuntimeError(FAKE_KEY)])
def test_key_never_appears_in_errors(monkeypatch, pdf, failure):
    use_fake(monkeypatch, failure, failure, failure)
    result = reader.read_document(pdf, "pan_card")
    assert result.error
    assert FAKE_KEY not in result.model_dump_json()


def test_client_setup_failure_is_safe(monkeypatch, pdf):
    def broken(key):
        raise RuntimeError(f"cannot use {key}")

    monkeypatch.setattr(reader, "_make_client", broken)
    result = reader.read_document(pdf, "pan_card")
    assert result.error
    assert FAKE_KEY not in result.error


def test_missing_key(monkeypatch, pdf):
    monkeypatch.delenv("GEMINI_API_KEY")
    client = use_fake(monkeypatch, GOOD_ANSWER)
    result = reader.read_document(pdf, "pan_card")
    assert "GEMINI_API_KEY" in result.error
    assert client.calls == []


def test_oversized_file(monkeypatch, tmp_path):
    path = tmp_path / "big.pdf"
    path.write_bytes(b"%PDF-" + b"0" * reader.MAX_BYTES)
    client = use_fake(monkeypatch, GOOD_ANSWER)
    result = reader.read_document(path, "pan_card")
    assert "10 MB" in result.error
    assert client.calls == []


@pytest.mark.parametrize("filename, content, message", [
    ("letter.docx", b"PK", "not a PDF"),
    ("photo.png", b"\x89PNG", "not a PDF"),
    ("photo.jpg", b"\xff\xd8\xff", "not a PDF"),
    ("renamed_photo.pdf", b"\x89PNG", "not a PDF"),
    ("fake.pdf", b"hello", "not a PDF"),
    ("missing.pdf", None, "not found"),
])
def test_files_that_are_not_sent(monkeypatch, tmp_path, filename, content, message):
    path = tmp_path / filename
    if content is not None:
        path.write_bytes(content)
    client = use_fake(monkeypatch, GOOD_ANSWER)
    result = reader.read_document(path, "pan_card")
    assert message in result.error
    assert client.calls == []
