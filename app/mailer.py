"""Sending email. For now a demo outbox: nothing leaves this computer.

Real sending would be a change to this file only. The record of what was "sent"
is the row in the emails table.
"""

import logging

log = logging.getLogger(__name__)

NOTICE = "Demo outbox: no email leaves this app."


def send(recipient: str, subject: str, body: str) -> None:
    # the address and text are not logged: they are the vendor's details
    log.info("Demo outbox: one email recorded, nothing sent")
