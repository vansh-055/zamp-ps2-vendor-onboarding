"""The audit trail: what happened to an application, step by step, in plain words.

Events are only ever added. Each has a sentence a person can read, and the details
behind it as {"input": ..., "output": ...}. Passwords, API keys and private links are
never passed in; account numbers are cut to their last 4 digits here, for every event.
"""

import json
import re
from dataclasses import dataclass

from app import store


@dataclass
class Actor:
    name: str  # shown on the page
    kind: str  # "staff", "vendor", "api", "system" or "ai": what the page can filter by
    how: str = ""  # for submissions: "through the hosted form"


SYSTEM = Actor("System", "system")
AI = Actor("AI", "ai")
KIND_LABELS = {"staff": "Staff", "vendor": "Vendor", "api": "API", "system": "System", "ai": "AI"}

# 9 to 18 digits standing alone, or written in groups of four. Dates and file
# fingerprints do not match.
ACCOUNT_LIKE = re.compile(r"(?<![A-Za-z0-9])(?:\d{9,18}|\d{4}(?:[ -]\d{4}){1,3}(?:[ -]\d{1,4})?)(?![A-Za-z0-9])")


def staff(name: str, how: str = "through the staff form") -> Actor:
    return Actor(name, "staff", how)


def last_four(text: str) -> str:
    digits = re.sub(r"[^A-Za-z0-9]", "", text)
    return f"ending {digits[-4:]}" if digits else ""


def without_account_numbers(value, key: str = ""):
    """A copy of the details that is safe to keep."""
    if isinstance(value, dict):
        return {name: without_account_numbers(item, name) for name, item in value.items()}
    if isinstance(value, list):
        return [without_account_numbers(item, key) for item in value]
    if isinstance(value, str):
        if "account" in key and re.search(r"\d{5}", re.sub(r"[ -]", "", value)) and len(value) <= 30:
            return last_four(value)
        return ACCOUNT_LIKE.sub(lambda found: last_four(found.group()), value)
    if "account" in key and isinstance(value, int) and not isinstance(value, bool):
        return last_four(str(value))
    return value


def record(what: str, title: str, actor: Actor = SYSTEM, *, vendor_id: int | None = None,
           run_id: int | None = None, org_id: str | None = None,
           given=None, result=None):
    """`given` is what went into the step and `result` what came out of it."""
    if vendor_id and not org_id:
        org_id = store.get_vendor(vendor_id)["org_id"]
    details = without_account_numbers({"input": given or {}, "output": result or {}})
    store.add_event(org_id, vendor_id, run_id, actor.name, actor.kind, what,
                    without_account_numbers(title), json.dumps(details, default=str, ensure_ascii=False))


def events(vendor_id: int | None = None, org_id: str | None = None) -> list[dict]:
    """One vendor's events, or an organisation's own (settings, passwords, keys)."""
    rows = store.list_events(vendor_id, org_id)
    for row in rows:
        row.update(json.loads(row.pop("details")))
    return rows
