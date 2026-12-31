"""The vendor's email. Written by rules, with fixed wording, and no AI.

messages.py words each problem, code lays the letter out, and a person reads and approves
it before anything is sent. Nothing here changes a decision.
"""

import logging
from dataclasses import dataclass

from app import messages
from app.models import Decision, VendorForm

log = logging.getLogger(__name__)


@dataclass
class Email:
    subject: str
    body: str
    source: str = "fixed"  # how it was written; kept so older emails still show correctly
    note: str = ""  # tells the reviewer anything they should know about this draft


def fixed_email(organisation: str, body: str, note: str = "") -> Email:
    return Email(messages.subject(organisation), body, "fixed", note)


def draft_email(form: VendorForm, organisation: str, decision: Decision) -> Email:
    """The email for this result."""
    return fixed_email(organisation, decision.vendor_message)
