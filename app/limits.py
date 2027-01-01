"""Limits that stop one visitor using up the server or the AI quota."""

import os
import threading
import time

import pypdfium2

MAX_FILES = 15  # per submission
MAX_REQUEST_BYTES = 40 * 1024 * 1024
MAX_PAGES = 20

MAX_REGISTRATIONS_PER_HOUR = 10  # attempts to register an organisation, from one address

submissions: dict[str, list[float]] = {}  # address -> times in the last hour
registrations: dict[str, list[float]] = {}  # the same, for registering an organisation
open_applications: dict[str, list[float]] = {}  # the same, for applying without an invite
MAX_OPEN_REQUEST_BYTES = 25 * 1024 * 1024  # a smaller request than the invited form takes
code_tries: dict[str, list[float]] = {}  # the same, for typing invite codes
lock = threading.Lock()  # also because the PDF library must not be used by two threads at once


def allow_submission(address: str) -> bool:
    return within_limit(submissions, address,
                        int(os.environ.get("ZAMPA_MAX_SUBMISSIONS_PER_HOUR") or 30))


def open_application_allowed(address: str) -> bool:
    """Open categories need no invite, so each address gets only a few applications an hour.
    Only applications that were accepted count, so typing mistakes do not use up the allowance."""
    with lock:
        recent = [x for x in open_applications.get(address, []) if time.time() - x < 3600]
        return len(recent) < int(os.environ.get("ZAMPA_MAX_OPEN_PER_HOUR") or 5)


def count_open_application(address: str):
    with lock:
        open_applications[address] = [x for x in open_applications.get(address, [])
                                      if time.time() - x < 3600] + [time.time()]


def open_queue_is_full(waiting: int) -> bool:
    """Too many open applications still unchecked: stop taking more until a person catches up."""
    return waiting >= int(os.environ.get("ZAMPA_MAX_OPEN_WAITING") or 50)


def allow_code_try(address: str) -> bool:
    """Typing invite codes: a few mistakes are fine, a hundred guesses are not."""
    return within_limit(code_tries, address, 30)


def allow_registration(address: str) -> bool:
    return within_limit(registrations, address, MAX_REGISTRATIONS_PER_HOUR)


def within_limit(times: dict[str, list[float]], address: str, most: int) -> bool:
    """Counts this one. False once the address has had its share for the hour."""
    with lock:
        recent = [t for t in times.get(address, []) if time.time() - t < 3600]
        allowed = len(recent) < most
        times[address] = recent + [time.time()] if allowed else recent
        return allowed


def page_count(data: bytes) -> int | None:
    """None if the file cannot be opened as a PDF."""
    with lock:
        try:
            document = pypdfium2.PdfDocument(data)
            try:
                return len(document)
            finally:
                document.close()
        except pypdfium2.PdfiumError:
            return None
