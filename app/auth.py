"""Staff logins, and who may open what. Vendors never log in: they have a private link instead.

Logins are on when ZAMPA_ADMIN_PASSWORD is set. Without it the app is an open demo
that only answers this computer. Passwords are never written in the code or logged.
"""

import hashlib
import hmac
import os
import secrets
import threading
import time

from fastapi import HTTPException, Request

from app import store

COOKIE = "zampa_session"
VENDOR_COOKIE = "zampa_vendor"  # a vendor account is never a member of staff
SESSION_SECONDS = 8 * 60 * 60
MAX_WRONG = 5
WRONG_WINDOW_SECONDS = 15 * 60
LOCAL_HOSTS = ["127.0.0.1", "localhost", "::1"]

# Pages anyone may open. Every other page needs a login, including ones added later.
PUBLIC_PAGES = {"/", "/health", "/login", "/logout", "/signup", "/register", "/find",
                "/account", "/invite/{code}", "/open", "/open/{org_id}/{category}", "/api/requirements", "/v/{token}",
                "/v/{token}/resubmit", "/v/{token}/account", "/v/{token}/message"}
# Pages any member of staff may open; each one shows only their own organisation.
STAFF_PAGES = {"/", "/settings", "/new", "/new/sample", "/outbox", "/notifications", "/invites",
               "/invites/{invite_id}/revoke"}
# Pages about one thing, which must belong to the person's organisation.
# Anything not listed here (blacklist, compare, reset, new organisation) is for the administrator.
OWNED_PAGES = ("/vendors/{vendor_id}", "/runs/{run_id}", "/documents/{document_id}",
               "/documents/{document_id}/text",
               "/settings/{org_id}", "/outbox/{email_id}", "/apply/{org_id}")
# Only the administrator may set passwords.
ADMIN_ONLY_PAGES = {"/settings/{org_id}/password"}
# The interviewer sees everything and can use the demo, but not these.
NOT_FOR_INTERVIEWER = ADMIN_ONLY_PAGES | {"/reset", "/blacklist/change", "/settings/{org_id}/api-key"}

# Kept in memory, so a restart logs everybody out.
sessions: dict[str, tuple[str, str | None, float]] = {}  # token -> (login name, organisation id, expiry)
attempts: dict[str, list[float]] = {}  # address -> times of recent password attempts
lock = threading.Lock()


class LoginNeeded(Exception):
    pass


def login_required() -> bool:
    return bool(os.environ.get("ZAMPA_ADMIN_PASSWORD"))


def trust_proxy() -> bool:
    """Only when told to: otherwise any visitor could forge the proxy's headers."""
    return os.environ.get("ZAMPA_TRUST_PROXY") == "1"


def client_address(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if trust_proxy() and forwarded:
        # Each proxy adds an entry on the right, so count from that end: anything further
        # left was typed by the visitor. ZAMPA_PROXY_HOPS is how many proxies the host has.
        entries = [entry.strip() for entry in forwarded.split(",")]
        hops = max(1, int(os.environ.get("ZAMPA_PROXY_HOPS") or 1))
        return entries[-min(hops, len(entries))]
    return request.client.host if request.client else ""


def is_https(request: Request) -> bool:
    return request.url.scheme == "https" or (
        trust_proxy() and request.headers.get("x-forwarded-proto") == "https")


def unsafe_to_start(host: str) -> str:
    """Why the app must not start like this, or "" if it may."""
    if login_required():
        return ""
    if any(name.startswith("ZAMPA_PASSWORD_") or name == "ZAMPA_INTERVIEWER_PASSWORD"
           for name in os.environ):
        return "Staff or interviewer passwords are set but ZAMPA_ADMIN_PASSWORD is not. Set it too."
    if host not in LOCAL_HOSTS or trust_proxy():
        return "Without ZAMPA_ADMIN_PASSWORD the app only runs on 127.0.0.1 with no proxy."
    return ""


def external_url(request: Request, path: str) -> str:
    """The full address of a page, for somebody else's system or an email."""
    scheme = "https" if is_https(request) else "http"
    return f"{scheme}://{request.headers.get('host', '')}{path}"


# ---------- API keys ----------
# 32 random bytes. Only the SHA-256 is stored and looked up, so the database never holds a key.

def new_api_key(org_id: str) -> str:
    key = "zk_" + secrets.token_urlsafe(32)
    store.set_api_key(org_id, hashlib.sha256(key.encode()).hexdigest())
    return key


def organisation_of_request(request: Request) -> str | None:
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not key:
        return None
    return store.organisation_of_key(hashlib.sha256(key.strip().encode()).hexdigest())


# ---------- passwords ----------

def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def password_matches(password: str, stored: str) -> bool:
    salt = bytes.fromhex(stored.split(":")[0])
    return hmac.compare_digest(hash_password(password, salt), stored)


def check_password(login: str, password: str) -> tuple[bool, str | None]:
    """(right password, organisation id). Admin and interviewer have no organisation: None."""
    if login in ("admin", "interviewer"):
        org_id, variable = None, f"ZAMPA_{login.upper()}_PASSWORD"
    else:
        org_id, variable = login, f"ZAMPA_PASSWORD_{login.upper()}"
    known = []
    if os.environ.get(variable):
        known.append(hash_password(os.environ[variable]))
    added = store.find_custom(login)
    if added and added["password_hash"]:
        known.append(added["password_hash"])
    if not known:
        hash_password(password)  # takes as long as a real check, so login names cannot be guessed
    return any([password_matches(password, stored) for stored in known]), org_id


def allow_attempt(address: str) -> bool:
    """Counts this attempt. False once there have been too many wrong ones."""
    with lock:
        recent = [t for t in attempts.get(address, []) if time.time() - t < WRONG_WINDOW_SECONDS]
        allowed = len(recent) < MAX_WRONG
        attempts[address] = recent + [time.time()] if allowed else recent
        return allowed


def forget_attempt(address: str):
    """A right password does not count. Earlier wrong ones still do: otherwise anybody could register
    an organisation and log in to it between guesses at somebody else's password."""
    with lock:
        if attempts.get(address):
            attempts[address].pop()


# ---------- sessions ----------

def start_session(login: str, org_id: str | None) -> str:
    token = secrets.token_urlsafe(32)
    with lock:
        sessions[token] = (login, org_id, time.time() + SESSION_SECONDS)
    return token


vendor_sessions: dict[str, tuple[int, float]] = {}  # token -> (account id, expiry)


def start_vendor_session(account_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with lock:
        vendor_sessions[token] = (account_id, time.time() + SESSION_SECONDS)
    return token


def end_vendor_session(token: str | None):
    vendor_sessions.pop(token or "", None)


def current_vendor(request: Request) -> dict | None:
    """The vendor account logged in on this browser, or None. Its password hash is left out."""
    token = request.cookies.get(VENDOR_COOKIE, "")
    account_id, expires = vendor_sessions.get(token, (0, 0))
    if time.time() >= expires:
        end_vendor_session(token)
        return None
    account = store.get_account(account_id)
    return {"id": account["id"], "email": account["email"], "name": account["name"]} if account else None


def vendor_login(email: str, password: str) -> int | None:
    """The account id if the password is right."""
    account = store.account_by_email(email)
    if account is None:
        hash_password(password)  # takes as long as a real check, so emails cannot be guessed
        return None
    return account["id"] if password_matches(password, account["password_hash"]) else None


def end_session(token: str | None):
    sessions.pop(token or "", None)


def end_organisation_sessions(org_id: str):
    """Logs out everybody of one organisation, for when its password changes."""
    with lock:
        for token in [t for t, session in sessions.items() if session[1] == org_id]:
            del sessions[token]


def current_user(request: Request) -> dict | None:
    """{"name": who, "org": their organisation or None for all, "role": ...}, or None."""
    if not login_required():
        return {"name": "local user", "org": None, "role": "admin"}
    token = request.cookies.get(COOKIE, "")
    login, org_id, expires = sessions.get(token, ("", None, 0))
    if time.time() >= expires:
        end_session(token)
        return None
    role = "staff" if org_id else login  # "admin" or "interviewer"
    return {"name": login, "org": org_id, "role": role}


# ---------- who may open what ----------

def owner_of(path: str, params: dict, user: dict) -> str | None:
    """The organisation the thing in the address belongs to."""
    if "org_id" in params:
        return params["org_id"]
    if "email_id" in params:
        try:
            email = store.get_email(int(params["email_id"]))
        except (ValueError, OverflowError):
            return None
        params = {"vendor_id": email["vendor_id"] if email else 0}
    if "document_id" in params:
        document = store.get_document(params["document_id"])
        if document is None:
            return None
        if document["vendor_id"] is None:  # just uploaded, not yet part of any application
            return user["org"]
        vendor_id = document["vendor_id"]
    else:
        try:
            if "run_id" in params:
                run = store.get_run(int(params["run_id"]))
                vendor_id = run["vendor_id"] if run else 0
            else:
                vendor_id = int(params["vendor_id"])
        except (KeyError, ValueError, OverflowError):
            return None
    vendor = store.get_vendor(vendor_id)
    return vendor["org_id"] if vendor else None


def check_access(request: Request):
    """Runs before every page. Refuses unless a rule above allows it."""
    path = request.scope["route"].path
    if path.startswith("/api/v1/"):  # the API goes by its key, never by a login cookie
        request.state.api_org = organisation_of_request(request)
        if request.state.api_org is None:
            raise HTTPException(401, "Send a valid API key as: Authorization: Bearer <key>")
        return
    if path in PUBLIC_PAGES:
        return
    user = request.state.user
    if user is None:
        raise LoginNeeded
    if user["role"] == "interviewer" and path in NOT_FOR_INTERVIEWER:
        raise HTTPException(403, "The interviewer login cannot reset data or change passwords or API keys.")
    if path in ADMIN_ONLY_PAGES and user["role"] != "admin":
        raise HTTPException(404)
    if user["org"] is None or path in STAFF_PAGES:
        return
    owned = any(path == start or path.startswith(start + "/") for start in OWNED_PAGES)
    # "not found" rather than "not yours", so nobody learns what other organisations have
    if not owned or owner_of(path, request.path_params, user) != user["org"]:
        raise HTTPException(404)
