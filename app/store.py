"""Everything the app remembers, in one SQLite file plus a folder of uploaded files.

Pydantic objects are saved as JSON text, so the tables stay small and simple.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from app.models import CheckResult, Clearance, KnownVendor, ReadDocument, VendorForm
from app.settings import (OrgSettings, SettingsError, list_organisations, load_settings,
                          parse_settings)
from samples.scenarios import BLACKLIST

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "app.db"

TABLES = """
CREATE TABLE IF NOT EXISTS vendors (
    id INTEGER PRIMARY KEY, org_id TEXT, legal_name TEXT, pan TEXT, status TEXT,
    needs_vendor INTEGER DEFAULT 0, needs_reviewer INTEGER DEFAULT 0, has_conditions INTEGER DEFAULT 0,
    summary TEXT DEFAULT '', main_reason TEXT DEFAULT '', rejection_message TEXT,
    sample_id TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY, vendor_id INTEGER, form_json TEXT, document_ids TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY, vendor_id INTEGER, declared_type TEXT, filename TEXT,
    stored_name TEXT, sha256 TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, vendor_id INTEGER, submission_id INTEGER, state TEXT, trigger TEXT,
    started_at TEXT, finished_at TEXT, settings_json TEXT, decision_json TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS stages (
    run_id INTEGER, number INTEGER, name TEXT, status TEXT, message TEXT DEFAULT '',
    started_at TEXT, finished_at TEXT, PRIMARY KEY (run_id, number));
CREATE TABLE IF NOT EXISTS run_documents (
    run_id INTEGER, document_id TEXT, status TEXT, message TEXT DEFAULT '', read_json TEXT,
    PRIMARY KEY (run_id, document_id));
CREATE TABLE IF NOT EXISTS check_results (
    run_id INTEGER, position INTEGER, result_json TEXT, PRIMARY KEY (run_id, position));
CREATE TABLE IF NOT EXISTS clearances (
    id INTEGER PRIMARY KEY, vendor_id INTEGER, clearance_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY, vendor_id INTEGER, run_id INTEGER, action TEXT, detail TEXT,
    reason TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS blacklist (vendor_id TEXT PRIMARY KEY, entry_json TEXT);
CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY, vendor_id INTEGER, run_id INTEGER, recipient TEXT, subject TEXT, body TEXT,
    original_subject TEXT, original_body TEXT, source TEXT, note TEXT, state TEXT,
    created_at TEXT, sent_at TEXT);
CREATE TABLE IF NOT EXISTS organisations (org_id TEXT PRIMARY KEY, name TEXT, template_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS vendor_accounts (
    id INTEGER PRIMARY KEY, email TEXT UNIQUE, name TEXT, password_hash TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS invites (
    id INTEGER PRIMARY KEY, code TEXT UNIQUE, org_id TEXT, company_name TEXT, email TEXT,
    role TEXT, category TEXT, created_by TEXT, created_at TEXT, expires_at TEXT,
    used_at TEXT, vendor_id INTEGER, revoked_at TEXT);
CREATE TABLE IF NOT EXISTS ai_calls (day TEXT PRIMARY KEY, number INTEGER);
CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY, at TEXT, org_id TEXT, vendor_id INTEGER, run_id INTEGER, who TEXT,
    who_kind TEXT, what TEXT, title TEXT, details TEXT);
CREATE TRIGGER IF NOT EXISTS audit_events_are_never_changed BEFORE UPDATE ON audit_events
    BEGIN SELECT RAISE(ABORT, 'audit events are never changed'); END;
CREATE TABLE IF NOT EXISTS api_keys (org_id TEXT PRIMARY KEY, key_hash TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS api_requests (
    org_id TEXT, endpoint TEXT, idempotency_key TEXT, response TEXT, created_at TEXT,
    PRIMARY KEY (org_id, endpoint, idempotency_key));
CREATE TABLE IF NOT EXISTS org_settings (org_id TEXT PRIMARY KEY, settings_json TEXT, updated_at TEXT);
"""

TABLE_NAMES = ["vendors", "submissions", "documents", "runs", "stages", "run_documents",
               "check_results", "clearances", "actions", "blacklist", "org_settings", "emails",
               "organisations", "audit_events", "vendor_accounts", "invites",
               "api_keys", "api_requests"]


# ---------- the database itself ----------

def db_path() -> Path:
    return Path(os.environ.get("ZAMPA_DB") or DEFAULT_DB)


def data_dir() -> Path:
    return db_path().parent


def uploads_dir() -> Path:
    return data_dir() / "uploads"


def now() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


@contextmanager
def connect():
    """A fresh connection each time, because SQLite connections must not be shared between threads."""
    db = sqlite3.connect(db_path(), timeout=15)
    db.row_factory = sqlite3.Row
    # safe with WAL, and much faster than forcing the disk after every small write
    db.execute("PRAGMA synchronous=NORMAL")
    try:
        with db:  # commits, or rolls back on an error
            yield db
    finally:
        db.close()


def execute(sql, *values) -> int:
    with connect() as db:
        return db.execute(sql, values).lastrowid


def execute_count(sql, *values) -> int:
    """Like execute, but returns how many rows changed."""
    with connect() as db:
        return db.execute(sql, values).rowcount


def fetch_all(sql, *values) -> list[dict]:
    with connect() as db:
        return [dict(row) for row in db.execute(sql, values).fetchall()]


def fetch_one(sql, *values) -> dict | None:
    rows = fetch_all(sql, *values)
    return rows[0] if rows else None


# Columns added after the first version, so that older databases still open.
NEW_COLUMNS = [("vendors", "token"), ("actions", "who"), ("organisations", "password_hash"),
               ("vendors", "reference"), ("vendors", "archived"), ("organisations", "start_json"),
               ("vendors", "account_id"), ("vendors", "entry")]


keeper = None  # one connection left open, see init


def init():
    global keeper
    uploads_dir().mkdir(parents=True, exist_ok=True)
    with connect() as db:
        db.execute("PRAGMA journal_mode=WAL")  # lets pages be read while a run is writing
        db.executescript(TABLES)
        for table, column in NEW_COLUMNS:
            present = [row["name"] for row in db.execute(f"PRAGMA table_info({table})")]
            if column not in present:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        # finds a vendor's applications fast
        db.execute("CREATE INDEX IF NOT EXISTS vendor_account ON vendors(account_id)")
    # While one connection stays open, SQLite does not tidy up its log file after every
    # small write, which made saving progress about 40 times slower.
    if keeper:
        keeper.close()
    keeper = sqlite3.connect(db_path(), check_same_thread=False)
    keeper.execute("SELECT count(*) FROM vendors").fetchone()
    for entry in BLACKLIST:
        execute("INSERT OR IGNORE INTO blacklist VALUES (?, ?)", entry.vendor_id, entry.model_dump_json())


def reset():
    """Back to an empty demo: no vendors, default settings, the sample blacklist."""
    with connect() as db:
        for table in TABLE_NAMES:
            db.execute(f"DELETE FROM {table}")
    shutil.rmtree(uploads_dir(), ignore_errors=True)
    init()


# ---------- vendors ----------

def create_vendor(org_id: str, form: VendorForm, sample_id: str | None = None,
                  reference: str = "") -> int:
    """`reference` is the other system's own id for this vendor, if it gave one."""
    return execute(
        "INSERT INTO vendors (org_id, legal_name, pan, status, sample_id, reference, created_at, "
        "updated_at) VALUES (?, ?, ?, 'processing', ?, ?, ?, ?)",
        org_id, form.legal_name, form.pan.strip().upper(), sample_id, reference, now(), now())


def update_vendor(vendor_id: int, **changes):
    changes["updated_at"] = now()
    # column names come from our own code, never from a request
    columns = ", ".join(f"{name} = ?" for name in changes)
    execute(f"UPDATE vendors SET {columns} WHERE id = ?", *changes.values(), vendor_id)


def record_result(run_id: int, **changes):
    """Put a run's result on its vendor, unless a newer run exists: old never overwrites new."""
    changes["updated_at"] = now()
    columns = ", ".join(f"{name} = ?" for name in changes)
    execute(f"UPDATE vendors SET {columns} WHERE id = (SELECT vendor_id FROM runs WHERE id = ?) "
            "AND NOT EXISTS (SELECT 1 FROM runs WHERE runs.vendor_id = vendors.id AND runs.id > ?)",
            *changes.values(), run_id, run_id)


# "unsent" is true while the newest email is still a draft: the vendor has not been told anything yet.
SELECT_VENDORS = ("SELECT vendors.*, COALESCE((SELECT state FROM emails WHERE vendor_id = vendors.id "
                  "ORDER BY id DESC LIMIT 1) = 'draft', 0) AS unsent FROM vendors")


def get_vendor(vendor_id: int) -> dict | None:
    return fetch_one(SELECT_VENDORS + " WHERE id = ?", vendor_id)


# An archived vendor is an earlier copy of a demo sample: kept for its audit trail, shown nowhere else.

def list_vendors() -> list[dict]:
    return fetch_all(SELECT_VENDORS + " WHERE archived IS NULL ORDER BY updated_at DESC")


def archive_sample(org_id: str, sample_id: str) -> list[int]:
    """Hides the vendors made earlier from this sample. Returns their ids."""
    rows = fetch_all("SELECT id FROM vendors WHERE org_id = ? AND sample_id = ? AND archived IS NULL",
                     org_id, sample_id)
    for row in rows:
        update_vendor(row["id"], archived=now())
        replace_drafts(row["id"])
    return [row["id"] for row in rows]


def vendor_token(vendor_id: int) -> str:
    """The secret part of the vendor's private link, made the first time it is needed."""
    execute("UPDATE vendors SET token = ? WHERE id = ? AND token IS NULL",
            secrets.token_urlsafe(32), vendor_id)
    return get_vendor(vendor_id)["token"]


def vendor_by_token(token: str) -> dict | None:
    return fetch_one("SELECT * FROM vendors WHERE token = ? AND archived IS NULL", token)


def vendor_code(vendor_id: int) -> str:
    return f"V-{vendor_id:04d}"


def existing_vendors(org_id: str, excluding: int) -> list[KnownVendor]:
    """Other vendors of this organisation that are not rejected, for the duplicate check."""
    rows = fetch_all("SELECT id FROM vendors WHERE org_id = ? AND id != ? AND status != 'rejected' "
                     "AND archived IS NULL",
                     org_id, excluding)
    known = []
    for row in rows:
        submission = latest_submission(row["id"])
        if submission:
            form = submission["form"]
            known.append(KnownVendor(
                vendor_id=vendor_code(row["id"]), legal_name=form.legal_name, pan=form.pan,
                account_number=form.account_number, directors=form.directors))
    return known


def same_pan_elsewhere(vendor: dict) -> list[dict]:
    """The same PAN registered with a different organisation."""
    return fetch_all("SELECT * FROM vendors WHERE pan = ? AND org_id != ? AND pan != '' AND archived IS NULL "
                     "ORDER BY id",
                     vendor["pan"], vendor["org_id"])


# ---------- uploaded files ----------

def save_upload(data: bytes, declared_type: str, filename: str, suffix: str) -> dict:
    """The file gets a name we make up; the uploader's name is kept only for display."""
    document_id = uuid.uuid4().hex
    stored_name = document_id + suffix
    uploads_dir().mkdir(parents=True, exist_ok=True)
    (uploads_dir() / stored_name).write_bytes(data)
    execute("INSERT INTO documents VALUES (?, NULL, ?, ?, ?, ?, ?)",
            document_id, declared_type, filename, stored_name, hashlib.sha256(data).hexdigest(), now())
    return get_document(document_id)


def get_document(document_id: str) -> dict | None:
    return fetch_one("SELECT * FROM documents WHERE id = ?", document_id)


def document_path(document: dict) -> Path:
    return uploads_dir() / document["stored_name"]


def assign_documents(document_ids: list[str], vendor_id: int):
    for document_id in document_ids:
        execute("UPDATE documents SET vendor_id = ? WHERE id = ?", vendor_id, document_id)


# ---------- submissions (one version of the form and its files) ----------

def add_submission(vendor_id: int, form: VendorForm, document_ids: list[str]) -> int:
    assign_documents(document_ids, vendor_id)
    return execute(
        "INSERT INTO submissions (vendor_id, form_json, document_ids, created_at) VALUES (?, ?, ?, ?)",
        vendor_id, form.model_dump_json(), json.dumps(document_ids), now())


def read_submission(row: dict | None) -> dict | None:
    if row is None:
        return None
    row["form"] = VendorForm.model_validate_json(row["form_json"])
    row["documents"] = [get_document(i) for i in json.loads(row["document_ids"])]
    return row


def get_submission(submission_id: int) -> dict | None:
    return read_submission(fetch_one("SELECT * FROM submissions WHERE id = ?", submission_id))


def latest_submission(vendor_id: int) -> dict | None:
    return read_submission(fetch_one(
        "SELECT * FROM submissions WHERE vendor_id = ? ORDER BY id DESC LIMIT 1", vendor_id))


# ---------- runs and their progress ----------

def create_run(vendor_id: int, submission_id: int, trigger: str, stage_names: list[str]) -> int:
    run_id = execute(
        "INSERT INTO runs (vendor_id, submission_id, state, trigger, started_at) "
        "VALUES (?, ?, 'running', ?, ?)", vendor_id, submission_id, trigger, now())
    for number, name in enumerate(stage_names, start=1):
        execute("INSERT INTO stages (run_id, number, name, status) VALUES (?, ?, ?, 'waiting')",
                run_id, number, name)
    return run_id


def update_run(run_id: int, **changes):
    columns = ", ".join(f"{name} = ?" for name in changes)
    execute(f"UPDATE runs SET {columns} WHERE id = ?", *changes.values(), run_id)


def get_run(run_id: int) -> dict | None:
    return fetch_one("SELECT * FROM runs WHERE id = ?", run_id)


def list_runs(vendor_id: int) -> list[dict]:
    return fetch_all("SELECT * FROM runs WHERE vendor_id = ? ORDER BY id DESC", vendor_id)


def latest_run(vendor_id: int) -> dict | None:
    return fetch_one("SELECT * FROM runs WHERE vendor_id = ? ORDER BY id DESC LIMIT 1", vendor_id)


def running_runs() -> list[dict]:
    return fetch_all("SELECT * FROM runs WHERE state = 'running'")


def start_stage(run_id: int, number: int):
    execute("UPDATE stages SET status = 'running', started_at = ? WHERE run_id = ? AND number = ?",
            now(), run_id, number)


def finish_stage(run_id: int, number: int, message: str, status: str = "done"):
    execute("UPDATE stages SET status = ?, message = ?, finished_at = ? WHERE run_id = ? AND number = ?",
            status, message, now(), run_id, number)


def list_stages(run_id: int) -> list[dict]:
    return fetch_all("SELECT * FROM stages WHERE run_id = ? ORDER BY number", run_id)


def add_run_document(run_id: int, document_id: str):
    execute("INSERT INTO run_documents (run_id, document_id, status) VALUES (?, ?, 'waiting')",
            run_id, document_id)


def update_run_document(run_id: int, document_id: str, status: str, message: str = "",
                        reading: ReadDocument | None = None):
    execute("UPDATE run_documents SET status = ?, message = ?, read_json = ? "
            "WHERE run_id = ? AND document_id = ?",
            status, message, reading.model_dump_json() if reading else None, run_id, document_id)


def list_run_documents(run_id: int) -> list[dict]:
    rows = fetch_all(
        "SELECT r.*, d.declared_type, d.filename FROM run_documents r "
        "JOIN documents d ON d.id = r.document_id WHERE r.run_id = ? ORDER BY r.rowid", run_id)
    for row in rows:
        row["reading"] = ReadDocument.model_validate_json(row["read_json"]) if row["read_json"] else None
    return rows


def find_reading(vendor_id: int, sha256: str, declared_type: str, labels=(),
                 title: str | None = None) -> ReadDocument | None:
    """An earlier successful reading of the same file. Failed readings are never returned.

    One that did not look for every label (or document name) asked for now is no use.
    """
    rows = fetch_all(
        "SELECT r.read_json FROM run_documents r JOIN runs ON runs.id = r.run_id "
        "JOIN documents d ON d.id = r.document_id "
        "WHERE runs.vendor_id = ? AND d.sha256 = ? AND d.declared_type = ? AND r.read_json IS NOT NULL "
        "ORDER BY r.run_id DESC", vendor_id, sha256, declared_type)
    for row in rows:
        reading = ReadDocument.model_validate_json(row["read_json"])
        if (reading.error is None and reading.fields is not None
                and set(labels) <= set(reading.fields.labelled)
                and (title is None or reading.fields.title_sought == title)):
            return reading
    return None


def add_check(run_id: int, position: int, result: CheckResult):
    execute("INSERT INTO check_results VALUES (?, ?, ?)", run_id, position, result.model_dump_json())


def list_checks(run_id: int) -> list[CheckResult]:
    rows = fetch_all("SELECT result_json FROM check_results WHERE run_id = ? ORDER BY position", run_id)
    return [CheckResult.model_validate_json(row["result_json"]) for row in rows]


# ---------- reviewer ----------

def add_clearance(vendor_id: int, clearance: Clearance):
    execute("INSERT INTO clearances (vendor_id, clearance_json, created_at) VALUES (?, ?, ?)",
            vendor_id, clearance.model_dump_json(), now())


def list_clearances(vendor_id: int) -> list[Clearance]:
    rows = fetch_all("SELECT clearance_json FROM clearances WHERE vendor_id = ? ORDER BY id", vendor_id)
    return [Clearance.model_validate_json(row["clearance_json"]) for row in rows]


def add_action(vendor_id: int, run_id: int | None, action: str, detail: str, reason: str, who: str = ""):
    execute("INSERT INTO actions (vendor_id, run_id, action, detail, reason, created_at, who) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)", vendor_id, run_id, action, detail, reason, now(), who)


def list_actions(vendor_id: int) -> list[dict]:
    return fetch_all("SELECT * FROM actions WHERE vendor_id = ? ORDER BY id DESC", vendor_id)


def list_blacklist() -> list[KnownVendor]:
    rows = fetch_all("SELECT entry_json FROM blacklist ORDER BY vendor_id")
    return [KnownVendor.model_validate_json(row["entry_json"]) for row in rows]


# ---------- emails to vendors ----------
# States: draft, sent, replaced (a newer run or draft made it out of date).

def replace_drafts(vendor_id: int):
    execute("UPDATE emails SET state = 'replaced' WHERE vendor_id = ? AND state = 'draft'", vendor_id)


def add_email(vendor_id: int, run_id: int, recipient: str, subject: str, body: str,
              source: str, note: str = "") -> int:
    """A new draft. Any earlier draft stops being sendable."""
    replace_drafts(vendor_id)
    return execute(
        "INSERT INTO emails (vendor_id, run_id, recipient, subject, body, original_subject, "
        "original_body, source, note, state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?)",
        vendor_id, run_id, recipient, subject, body, subject, body, source, note, now())


def get_email(email_id: int) -> dict | None:
    return fetch_one("SELECT * FROM emails WHERE id = ?", email_id)


def email_for_run(run_id: int) -> dict | None:
    return fetch_one("SELECT * FROM emails WHERE run_id = ? ORDER BY id DESC LIMIT 1", run_id)


def latest_email(vendor_id: int) -> dict | None:
    return fetch_one("SELECT * FROM emails WHERE vendor_id = ? ORDER BY id DESC LIMIT 1", vendor_id)


def list_emails(state: str, org_id: str | None = None) -> list[dict]:
    """Every organisation's if org_id is empty. Newest first."""
    return fetch_all(
        "SELECT emails.*, vendors.legal_name, vendors.org_id FROM emails "
        "JOIN vendors ON vendors.id = emails.vendor_id "
        "WHERE vendors.archived IS NULL AND emails.state = ? AND (? IS NULL OR vendors.org_id = ?) ORDER BY emails.id DESC",
        state, org_id, org_id)


def vendors_with_holds(org_id: str | None = None) -> list[dict]:
    return fetch_all(
        "SELECT * FROM vendors WHERE needs_reviewer = 1 AND status NOT IN ('rejected', 'processing') "
        "AND archived IS NULL "
        "AND (? IS NULL OR org_id = ?) ORDER BY updated_at DESC", org_id, org_id)


def mark_sent(email_id: int, subject: str, body: str) -> bool:
    """True only for the one request that turns the draft into a sent email.

    Checking and changing in one statement is what stops a double click sending twice.
    """
    with connect() as db:
        changed = db.execute(
            "UPDATE emails SET state = 'sent', subject = ?, body = ?, sent_at = ? "
            "WHERE id = ? AND state = 'draft' "
            "AND NOT EXISTS (SELECT 1 FROM runs WHERE runs.vendor_id = emails.vendor_id "
            "                AND runs.id > emails.run_id)",
            (subject, body, now(), email_id))
        return changed.rowcount == 1


# ---------- the audit trail (app/audit.py) ----------

def add_event(org_id, vendor_id, run_id, who, who_kind, what, title, details: str):
    execute("INSERT INTO audit_events (at, org_id, vendor_id, run_id, who, who_kind, what, title, details) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            now(), org_id, vendor_id, run_id, who, who_kind, what, title, details)


def list_events(vendor_id: int | None = None, org_id: str | None = None) -> list[dict]:
    if vendor_id:
        return fetch_all("SELECT * FROM audit_events WHERE vendor_id = ? ORDER BY id", vendor_id)
    return fetch_all("SELECT * FROM audit_events WHERE org_id = ? AND vendor_id IS NULL ORDER BY id", org_id)


# ---------- API keys and repeated requests ----------

def set_api_key(org_id: str, key_hash: str):
    """One key per organisation: a new one replaces the old. Only the hash is kept."""
    execute("INSERT OR REPLACE INTO api_keys VALUES (?, ?, ?)", org_id, key_hash, now())


def api_key_created(org_id: str) -> str | None:
    row = fetch_one("SELECT created_at FROM api_keys WHERE org_id = ?", org_id)
    return row["created_at"] if row else None


def organisation_of_key(key_hash: str) -> str | None:
    row = fetch_one("SELECT org_id FROM api_keys WHERE key_hash = ?", key_hash)
    return row["org_id"] if row else None


def claim_request(org_id: str, endpoint: str, key: str) -> dict | None:
    """None if this is the first time, and the key is now taken. Otherwise the earlier row."""
    with connect() as db:
        added = db.execute("INSERT OR IGNORE INTO api_requests VALUES (?, ?, ?, NULL, ?)",
                           (org_id, endpoint, key, now())).rowcount
    if added:
        return None
    return fetch_one("SELECT * FROM api_requests WHERE org_id = ? AND endpoint = ? AND idempotency_key = ?",
                     org_id, endpoint, key)


def finish_request(org_id: str, endpoint: str, key: str, response: str):
    execute("UPDATE api_requests SET response = ? WHERE org_id = ? AND endpoint = ? "
            "AND idempotency_key = ?", response, org_id, endpoint, key)


def release_request(org_id: str, endpoint: str, key: str):
    execute("DELETE FROM api_requests WHERE org_id = ? AND endpoint = ? AND idempotency_key = ?",
            org_id, endpoint, key)


# ---------- AI calls ----------

def count_ai_call() -> bool:
    """Counts one call. False once today's limit is used up. Reset does not clear the count."""
    most = int(os.environ.get("ZAMPA_MAX_AI_CALLS_PER_DAY") or 200)
    data_dir().mkdir(parents=True, exist_ok=True)
    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS ai_calls (day TEXT PRIMARY KEY, number INTEGER)")
        db.execute("INSERT OR IGNORE INTO ai_calls VALUES (?, 0)", (now()[:10],))
        changed = db.execute("UPDATE ai_calls SET number = number + 1 WHERE day = ? AND number < ?",
                             (now()[:10], most))
        return changed.rowcount == 1


# ---------- organisations and their settings ----------
# The YAML files are the built-in organisations, and the templates for new ones.
# An organisation added here is a row naming its template. Saved settings win over both.

organisation_lock = threading.Lock()


def find_custom(org_id: str) -> dict | None:
    return fetch_one("SELECT * FROM organisations WHERE org_id = ?", org_id)


def default_settings(org_id: str) -> OrgSettings:
    """The settings before any edit. Raises SettingsError for an unknown or unsafe id."""
    custom = find_custom(org_id)
    if custom is None:
        return load_settings(org_id)
    # start_json: how it began, when that was not simply a settings file (blank, or a copy)
    template = (parse_settings(json.loads(custom["start_json"])) if custom["start_json"]
                else load_settings(custom["template_id"]))
    return template.model_copy(update={"id": org_id, "name": custom["name"]})


def add_organisation(name: str, template_id: str, password_hash: str = "",
                     start: OrgSettings | None = None) -> str:
    """start: its first settings, if they are not the template file as it is.

    Returns the new organisation's id. Raises SettingsError."""
    name = " ".join(name.split())
    if not name:
        raise SettingsError("Enter a name for the organisation.")
    if len(name) > 80:
        raise SettingsError("The name can be at most 80 characters.")
    if start is None and template_id not in [org.id for org in list_organisations()]:
        raise SettingsError("Choose a template.")
    with organisation_lock:  # so two requests cannot both take the same name
        if name.lower() in [org.name.lower() for org in all_settings()]:
            raise SettingsError("There is already an organisation with this name.")
        slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40] or "new"
        org_id, number = f"org_{slug}", 2
        while find_custom(org_id):
            org_id, number = f"org_{slug}_{number}", number + 1
        execute("INSERT INTO organisations (org_id, name, template_id, created_at, password_hash, "
                "start_json) VALUES (?, ?, ?, ?, ?, ?)", org_id, name, template_id, now(),
                password_hash, start.model_dump_json(exclude_none=True) if start else None)
    return org_id


# ---------- invitations: how a vendor gets permission to apply ----------
# Staff make an invite for one vendor. Its code works for one application and runs out.

CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I/L, which are easy to misread
INVITE_DAYS = 14


def clean_code(code: str) -> str:
    return "".join(c for c in code.upper() if c.isalnum())


def create_invite(org_id: str, company_name: str, email: str, role: str, category: str,
                  created_by: str, days: int = INVITE_DAYS) -> dict:
    """A new invite. Its code is long and random, so it cannot be guessed."""
    expires = (datetime.now() + timedelta(days=days)).isoformat(timespec="milliseconds")
    while True:
        raw = "".join(secrets.choice(CODE_LETTERS) for _ in range(10))
        code = f"{raw[:5]}-{raw[5:]}"
        if fetch_one("SELECT 1 FROM invites WHERE code = ?", code) is None:
            break
    execute("INSERT INTO invites (code, org_id, company_name, email, role, category, created_by, "
            "created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            code, org_id, company_name, email, role, category, created_by, now(), expires)
    return find_invite(code)


def find_invite(code: str) -> dict | None:
    """The invite with this code, as typed (dashes, spaces and case do not matter)."""
    wanted = clean_code(code)
    if len(wanted) != 10:
        return None
    return fetch_one("SELECT * FROM invites WHERE code = ?", f"{wanted[:5]}-{wanted[5:]}")


def invite_state(invite: dict) -> str:
    """open, used, revoked or expired."""
    if invite["revoked_at"]:
        return "revoked"
    if invite["used_at"]:
        return "used"
    if invite["expires_at"] <= now():
        return "expired"
    return "open"


def use_invite(code: str) -> bool:
    """Takes the invite, once. False if it was already used, revoked or has run out."""
    changed = execute_count("UPDATE invites SET used_at = ? WHERE code = ? AND used_at IS NULL "
                            "AND revoked_at IS NULL AND expires_at > ?", now(), code, now())
    return changed == 1


def get_invite(invite_id: int) -> dict | None:
    return fetch_one("SELECT * FROM invites WHERE id = ?", invite_id)


def attach_invite_vendor(code: str, vendor_id: int):
    execute("UPDATE invites SET vendor_id = ? WHERE code = ?", vendor_id, code)


def revoke_invite(invite_id: int, org_id: str | None) -> bool:
    """False if it is not this organisation's, or is not open any more. org_id None: any."""
    changed = execute_count("UPDATE invites SET revoked_at = ? WHERE id = ? AND used_at IS NULL "
                            "AND revoked_at IS NULL AND (? IS NULL OR org_id = ?)",
                            now(), invite_id, org_id, org_id)
    return changed == 1


def list_invites(org_id: str | None) -> list[dict]:
    return fetch_all("SELECT * FROM invites WHERE (? IS NULL OR org_id = ?) ORDER BY id DESC",
                     org_id, org_id)


# ---------- vendor accounts ----------

def create_account(email: str, name: str, password_hash: str) -> int:
    """Raises SettingsError if the email is already registered."""
    with organisation_lock:
        if account_by_email(email):
            raise SettingsError("There is already an account with this email. Log in instead.")
        return execute("INSERT INTO vendor_accounts (email, name, password_hash, created_at) "
                       "VALUES (?, ?, ?, ?)", email, name, password_hash, now())


def account_by_email(email: str) -> dict | None:
    return fetch_one("SELECT * FROM vendor_accounts WHERE email = ?", email)


def get_account(account_id: int) -> dict | None:
    return fetch_one("SELECT * FROM vendor_accounts WHERE id = ?", account_id)


def waiting_open_applications() -> int:
    """Applications that came in through an open category and have not been decided yet."""
    row = fetch_one("SELECT count(*) AS n FROM vendors WHERE entry = 'open' "
                    "AND status IN ('processing', 'pending') AND archived IS NULL")
    return row["n"]


def link_vendor(vendor_id: int, account_id: int):
    execute("UPDATE vendors SET account_id = ? WHERE id = ?", str(account_id), vendor_id)


def vendors_of_account(account_id: int) -> list[dict]:
    """Newest first."""
    return fetch_all("SELECT * FROM vendors WHERE account_id = ? AND archived IS NULL ORDER BY id DESC",
                     str(account_id))


def settings_are_edited(org_id: str) -> bool:
    return fetch_one("SELECT 1 FROM org_settings WHERE org_id = ?", org_id) is not None


def get_settings(org_id: str) -> OrgSettings:
    default = default_settings(org_id)  # also rejects an unknown id
    row = fetch_one("SELECT settings_json FROM org_settings WHERE org_id = ?", org_id)
    return parse_settings(json.loads(row["settings_json"])) if row else default


def all_settings() -> list[OrgSettings]:
    """The built-in organisations first, then the added ones, oldest first."""
    ids = [org.id for org in list_organisations()]
    ids += [row["org_id"] for row in fetch_all("SELECT org_id FROM organisations ORDER BY created_at, rowid")]
    return [get_settings(org_id) for org_id in ids]


def save_settings(data: dict) -> OrgSettings:
    """Validated by the same loader as the YAML files. Raises SettingsError."""
    settings = parse_settings(data)
    default_settings(settings.id)  # the organisation must exist
    execute("INSERT OR REPLACE INTO org_settings VALUES (?, ?, ?)",
            settings.id, settings.model_dump_json(exclude_none=True), now())
    return settings


def set_password_hash(org_id: str, password_hash: str):
    execute("UPDATE organisations SET password_hash = ? WHERE org_id = ?", password_hash, org_id)


def restore_settings(org_id: str):
    execute("DELETE FROM org_settings WHERE org_id = ?", org_id)
