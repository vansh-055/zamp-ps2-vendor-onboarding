"""The web screens. Start with:  python -m app.web  (then open http://127.0.0.1:8000)."""

import json
import logging
import os
import re
import sys
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import api, audit, auth, builder, demo, limits, mailer, pipeline, store
from app.intake import (COMPANY_TYPES, FLAGS, MAX_OWNERS, ROLES, TEXT_FIELDS, approved_email,
                        blank_values, build_vendor_form, current_files, items_to_show, read_upload,
                        requirements, status_key, things_to_fix, values_from_vendor_form, waiting_key)
from app.checks import (BANK_TYPES, CHECK_INFO, DOCUMENT_NAMES, TITLES_NAMING_DOCUMENT, Context,
                        clean_code, is_custom, plain, required_rules, same_name, same_value,
                        show_date, slot_of)
from app.decide import for_vendor, open_results
from app.models import CUSTOM_ID, Decision, DocType, ReadDocument, VendorForm
from app import ocr, reader
from app.reader import MAX_BYTES
from app import settings as site_settings
from app.settings import (BASE_DOCUMENTS, OPTIONAL_CHECKS, SettingsError, list_organisations,
                          parse_settings)
from samples import generate
from samples.scenarios import SCENARIOS

HERE = Path(__file__).resolve().parent
STATUS_LABELS = {"approved": "Approved", "conditional": "Approved with conditions",
                 "pending": "Pending", "rejected": "Rejected", "processing": "Processing"}
WAITING_LABELS = {"both": "Vendor and reviewer", "vendor": "Vendor", "reviewer": "Reviewer",
                  "nobody": "Nobody"}
KINDS = [("there", "Is it there?"), ("valid", "Is it valid?"),
         ("match", "Does it match?"), ("restricted", "Is it restricted?")]
# short, so they fit beside the check's title; every one means the check failed, except "Cleared"
OUTCOME_LABELS = {"reject": "Rejects", "hold": "Needs reviewer", "fix": "Vendor to fix",
                  "condition": "Condition"}
EMAIL_LABELS = {"draft": "Email awaiting approval", "sent": "Email sent"}
COUNTRIES = ["India", "Afghanistan", "Australia", "Bangladesh", "Bhutan", "Canada", "China",
             "France", "Germany", "Hong Kong", "Israel", "Italy", "Japan", "Malaysia",
             "Mauritius", "Myanmar", "Nepal", "Netherlands", "Pakistan", "Russia", "Singapore",
             "South Korea", "Sri Lanka", "Switzerland", "Taiwan", "United Arab Emirates",
             "United Kingdom", "United States", "Other"]
# ---------- small helpers used by the templates ----------

def words(value: str) -> str:
    """'private_limited' -> 'Private limited'."""
    special = {"llp": "LLP", "it_support": "IT support", "msme": "MSME", "no_gst": "GST registration",
               "pan": "PAN", "gstin": "GSTIN", "ifsc": "IFSC", "custom": "Added boxes"}
    if value in special:
        return special[value]
    text = str(value).replace("_", " ")
    return text[:1].upper() + text[1:]


def document_name(doc_type: str | None, added: dict | None = None) -> str:
    """added: id -> name of the documents an organisation added itself."""
    if added and doc_type in added:
        return added[doc_type]
    if not doc_type:
        return ""
    if doc_type == "bank_proof":
        return "Bank proof"
    name = DOCUMENT_NAMES.get(doc_type, words(doc_type))
    return name[:1].upper() + name[1:]


def when_text(value: str | None) -> str:
    if not value:
        return ""
    moment = datetime.fromisoformat(value)
    return f"{show_date(moment)}, {moment:%H:%M}"


def duration(start: str | None, end: str | None) -> str:
    if not (start and end):
        return ""
    seconds = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    return "under 0.1 s" if seconds < 0.1 else f"{seconds:.1f} s"


def result_state(result) -> tuple[str, str]:
    """(colour class, words) for one check result."""
    if result.status == "passed":
        return "approved", "Passed"
    if result.status == "skipped":
        return "skipped", "Skipped"
    if result.cleared_by:
        return "cleared", "Cleared"
    colour = {"reject": "rejected", "hold": "pending", "fix": "pending", "condition": "conditional"}
    return colour[result.outcome], OUTCOME_LABELS[result.outcome]


def result_title(result) -> str:
    where = ("" if result.check_id in TITLES_NAMING_DOCUMENT
             else result.document_label or document_name(result.document))
    return f"{result.title}: {where}" if where else result.title


def headline(summary: str, key: str) -> str:
    """The summary without the status word, which the badge beside it already says."""
    label = STATUS_LABELS[key]
    if summary == label:
        return ""
    for start in (f"{label}: ", f"{label} "):
        if summary.startswith(start):
            rest = summary.removeprefix(start)
            return rest[:1].upper() + rest[1:]
    return summary


EVIDENCE_LABELS = {"form_pan": "PAN on the form", "document_pan": "PAN on the document",
                   "form_gstin": "GSTIN on the form", "document_gstin": "GSTIN on the document",
                   "form_account": "Account on the form", "document_account": "Account on the document",
                   "form_ifsc": "IFSC on the form", "document_ifsc": "IFSC on the document",
                   "file_sha256": "File fingerprint", "declaration_files": "Declaration fingerprint",
                   "registration_file": "Registration fingerprint", "box": "Box",
                   "label_on_document": "Label on the document", "typed_value": "Typed on the form",
                   "printed_value": "Printed on the document"}


def evidence_rows(result) -> list[tuple[str, str]]:
    rows = []
    for key, value in result.evidence.items():
        if key.endswith(("sha256", "_file", "_files")):
            value = " ".join(part[:12] for part in value.split())  # file fingerprints are long
        elif key in ("company_type", "category"):
            value = plain(value)
        rows.append((EVIDENCE_LABELS.get(key, words(key)), value or "(empty)"))
    return rows


templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(reads_locally=reader.reads_locally)
templates.env.globals.update(
    words=words, document_name=document_name, when_text=when_text, duration=duration,
    status_key=status_key, waiting_key=waiting_key, result_state=result_state,
    result_title=result_title, evidence_rows=evidence_rows, headline=headline, plain=plain, can_clear=pipeline.can_clear,
    vendor_code=store.vendor_code, STATUS_LABELS=STATUS_LABELS, WAITING_LABELS=WAITING_LABELS,
    KINDS=KINDS)


def page(request: Request, template: str, status_code: int = 200, **context):
    return templates.TemplateResponse(request, template, context, status_code=status_code)


def see_other(url: str):
    return RedirectResponse(url, status_code=303)


# ---------- the application ----------

@asynccontextmanager
async def startup(app: FastAPI):
    store.init()
    demo.load_if_empty()
    pipeline.recover_interrupted()
    yield


# no /docs pages: they load scripts from the internet.
# check_access runs before every page, so a new page is private unless auth.py says otherwise.
app = FastAPI(lifespan=startup, redoc_url=None,  # /docs describes the API (app/api.py)
              dependencies=[Depends(auth.check_access)])
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


def same_origin(request: Request) -> bool:
    """A form on another website must not be able to change anything here."""
    source = request.headers.get("origin") or request.headers.get("referer") or ""
    return urlsplit(source).netloc == request.headers.get("host") and bool(source)


def is_api(request: Request) -> bool:
    return request.url.path.startswith("/api/v1/")


def is_local_request(request: Request) -> bool:
    """For the open demo: this computer only, and not passed on by a proxy or tunnel."""
    client = request.client.host if request.client else ""
    host = urlsplit("//" + request.headers.get("host", "")).hostname
    # "testclient" and "testserver" are what the tests' pretend browser is called
    return (client in [*auth.LOCAL_HOSTS, "testclient"] and host in [*auth.LOCAL_HOSTS, "testserver"]
            and "x-forwarded-for" not in request.headers)


def refusal(request: Request) -> tuple[int, str] | None:
    """Reasons to turn a request away before looking at it."""
    if not auth.login_required() and not is_local_request(request):
        return 403, "Staff passwords are not set, so this app only answers its own computer."
    if request.method not in ("GET", "HEAD"):
        # the API is not used from a browser session: its key is the proof, not a cookie
        if not request.url.path.startswith("/api/v1/") and not same_origin(request):
            return 403, "This change did not come from this application, so it was not made."
        length = request.headers.get("content-length", "0")
        if "transfer-encoding" in request.headers or int(length) > limits.MAX_REQUEST_BYTES:
            return 413, "That is too much to send at once. Upload smaller files."
    return None


@app.middleware("http")
async def protect(request: Request, call_next):
    request.state.user = auth.current_user(request)
    request.state.vendor = auth.current_vendor(request)
    refused = refusal(request)
    if refused and is_api(request):
        response = JSONResponse({"error": refused[1]}, refused[0])
    elif refused:
        response = page(request, "error.html", refused[0], title="Request blocked", message=refused[1])
    else:
        response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    # private links must not be passed to other websites
    response.headers["Referrer-Policy"] = "same-origin"
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    if request.url.path == "/docs":
        # FastAPI's documentation page loads its script from a public CDN and starts it inline
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "img-src 'self' data: https://fastapi.tiangolo.com; frame-ancestors 'none'")
    elif not request.url.path.startswith("/documents/"):  # the browser's PDF viewer needs freedom
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
    return response


@app.exception_handler(auth.LoginNeeded)
async def login_needed(request: Request, error: auth.LoginNeeded):
    return see_other("/login")


@app.exception_handler(pipeline.NotAllowed)
async def not_allowed(request: Request, error: pipeline.NotAllowed):
    if is_api(request):
        return JSONResponse({"error": str(error)}, 409)
    return page(request, "error.html", 409, title="That cannot be done now", message=str(error))


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, error: StarletteHTTPException):
    if is_api(request):
        return JSONResponse({"error": str(error.detail)}, error.status_code)
    message = "There is nothing at this address." if error.status_code == 404 else str(error.detail)
    title = "Page not found" if error.status_code == 404 else "Request refused"
    return page(request, "error.html", error.status_code, title=title, message=message)


@app.exception_handler(api.BadRequest)
async def bad_api_request(request: Request, error: api.BadRequest):
    return JSONResponse({"error": "Some fields need attention.", "errors": error.errors}, 422)


@app.exception_handler(RequestValidationError)
async def invalid_parameters(request: Request, error: RequestValidationError):
    fields = {str(item["loc"][-1]): item["msg"] for item in error.errors()}
    if is_api(request):
        return JSONResponse({"error": "Some fields need attention.", "errors": fields}, 422)
    return page(request, "error.html", 422, title="Request refused",
                message="The request was incomplete.")


@app.exception_handler(Exception)
async def crash(request: Request, error: Exception):
    logging.getLogger(__name__).error("Page failed", exc_info=error)  # console only
    if is_api(request):
        return JSONResponse({"error": "Something went wrong."}, 500)
    return page(request, "error.html", 500, title="Something went wrong",
                message="The page could not be shown. Try again.")


def find_vendor(vendor_id: int) -> dict:
    vendor = store.get_vendor(vendor_id)
    if vendor is None:
        raise HTTPException(404)
    return vendor


def staff_org(request: Request) -> str | None:
    """The one organisation the person may see, or None for all of them."""
    user = request.state.user
    return user["org"] if user else None


def who(request: Request) -> str:
    return request.state.user["name"]


def visible_organisations(request: Request) -> list:
    """This site serves one organisation only."""
    own = staff_org(request)
    only = site_settings.ONLY_ORG
    return [o for o in store.all_settings() if (not only or o.id == only) and (not own or o.id == own)]


def waiting_counts(request: Request) -> dict:
    """What waits for this person: the numbers beside "Outbox" in the navigation."""
    own = staff_org(request)
    return {"emails": len(store.list_emails("draft", own)), "holds": len(store.vendors_with_holds(own))}


templates.env.globals.update(waiting_counts=waiting_counts, external_url=auth.external_url)


@app.get("/notifications")
def notifications(request: Request):
    """Asked for every few seconds, so the numbers change without reloading the page."""
    return waiting_counts(request)


# ---------- outbox ----------

OUTBOX_TABS = {"waiting": ("draft", "Waiting for review"), "sent": ("sent", "Sent"),
               "replaced": ("replaced", "Replaced")}


@app.get("/outbox")
def outbox(request: Request, tab: str = "waiting", org: str = ""):
    if tab not in OUTBOX_TABS:
        tab = "waiting"
    organisations = visible_organisations(request)
    scope = staff_org(request) or org or None
    emails = {key: store.list_emails(state, scope) for key, (state, _) in OUTBOX_TABS.items()}
    return page(request, "outbox.html", tab=tab, tabs=OUTBOX_TABS, emails=emails, org=org,
                organisations=organisations, names={o.id: o.name for o in organisations},
                holds=store.vendors_with_holds(scope))


@app.get("/outbox/{email_id}")
def review_email(request: Request, email_id: int):
    email = store.get_email(email_id)
    if email is None:
        raise HTTPException(404)
    vendor = find_vendor(email["vendor_id"])
    run = store.get_run(email["run_id"])
    decision = Decision.model_validate_json(run["decision_json"]) if run["decision_json"] else None
    failed = [r for r in store.list_checks(run["id"]) if r.status == "failed"]
    return page(request, "review.html", email=email, vendor=vendor, run=run, decision=decision,
                failed=failed, is_latest=run["id"] == store.latest_run(vendor["id"])["id"],
                open_vendor=vendor["status"] not in ("rejected", "processing") and not vendor["archived"],
                organisation=settings_or_404(vendor["org_id"]).name,
                outbox_notice=mailer.NOTICE, back="outbox")


def after_email_action(data, vendor_id: int):
    """Back to where the reviewer was: the outbox review screen or the vendor page."""
    if data.get("back") == "outbox":
        return see_other(f"/outbox/{store.latest_email(vendor_id)['id']}")
    return see_other(f"/vendors/{vendor_id}#message")


# ---------- logging in ----------

@app.get("/login")
def login_form(request: Request):
    if request.state.user:
        return see_other("/")
    return page(request, "login.html", login="", problem="", as_vendor=request.query_params.get("as") == "vendor",
                next=safe_next(request.query_params.get("next", "")))


@app.post("/login")
async def log_in(request: Request):
    data = await request.form(max_files=0, max_fields=5)
    login, password = str(data.get("login", "")).strip().lower()[:100], str(data.get("password", ""))[:200]
    as_vendor = data.get("as") == "vendor"
    after = safe_next(str(data.get("next", "")))
    address = auth.client_address(request)
    if not auth.allow_attempt(address):
        return page(request, "login.html", 429, login=login, as_vendor=as_vendor, next=after,
                    problem="Too many wrong passwords. Wait 15 minutes and try again.")
    if as_vendor:
        account_id = auth.vendor_login(login, password)
        if account_id is None:
            return page(request, "login.html", 401, login=login, as_vendor=True, next=after,
                        problem="Wrong email or password.")
        auth.forget_attempt(address)
        return vendor_logged_in(request, account_id, after or "/account")
    right, org_id = auth.check_password(login, password)
    if site_settings.ONLY_ORG and org_id not in (None, site_settings.ONLY_ORG):
        right = False
    if not right or not auth.login_required():
        return page(request, "login.html", 401, login=login, as_vendor=False, next="",
                    problem="Wrong login name or password.")
    auth.forget_attempt(address)
    return logged_in(request, "/", login, org_id)


def safe_next(url: str) -> str:
    """Where to go after a vendor logs in: only an invite page, never another site."""
    return url if re.fullmatch(r"/invite/[A-Za-z0-9-]{1,20}", url) else ""


def logged_in(request: Request, url: str, login: str, org_id: str | None):
    """Goes to a page with a new session."""
    response = see_other(url)
    response.set_cookie(auth.COOKIE, auth.start_session(login, org_id), max_age=auth.SESSION_SECONDS,
                        httponly=True, samesite="lax", secure=auth.is_https(request))
    return response


@app.post("/logout")
def log_out(request: Request):
    auth.end_session(request.cookies.get(auth.COOKIE))
    auth.end_vendor_session(request.cookies.get(auth.VENDOR_COOKIE))
    response = see_other("/")
    response.delete_cookie(auth.COOKIE)
    response.delete_cookie(auth.VENDOR_COOKIE)
    return response


def vendor_logged_in(request: Request, account_id: int, url: str = "/account"):
    response = see_other(url)
    response.set_cookie(auth.VENDOR_COOKIE, auth.start_vendor_session(account_id),
                        max_age=auth.SESSION_SECONDS, httponly=True, samesite="lax",
                        secure=auth.is_https(request))
    return response


# ---------- the front page, and vendor accounts ----------

@app.get("/signup")
def signup():
    return see_other("/")  # nobody signs up first: vendors apply, and a login is offered once the checks pass


def open_choices() -> list[dict]:
    """The categories anyone may apply in without an invite."""
    only = site_settings.ONLY_ORG
    return [{"org": o.id, "organisation": o.name, "category": c}
            for o in store.all_settings() if not only or o.id == only for c in o.open_categories]


def home_page(request: Request, problem: str = "", status_code: int = 200):
    return page(request, "home.html", status_code, problem=problem, code="", open_choices=open_choices())


@app.get("/open")
def choose_open_category(request: Request):
    """One Apply button on the home page leads here: pick what you supply, then the form."""
    choices = open_choices()
    if not choices:
        return see_other("/")
    return page(request, "apply_choose.html", open_choices=choices,
                multiple_orgs=len({c["org"] for c in choices}) > 1)


@app.get("/find")
def find_invite(request: Request, code: str = ""):
    """Anyone types the invite code an organisation gave them and lands on their form."""
    def fail(problem: str, status_code: int):
        return (account_page(request, problem, status_code) if request.state.vendor
                else home_page(request, problem, status_code))
    if not code.strip():
        return account_page(request) if request.state.vendor else see_other("/")
    if not limits.allow_code_try(auth.client_address(request)):
        return fail("Too many tries. Wait an hour and try again.", 429)
    invite = store.find_invite(code[:40])
    if invite and store.invite_state(invite) == "open":
        return see_other(f"/invite/{invite['code']}")
    return fail("That invite code does not work. It may have been used, have expired or been cancelled. "
                "Ask the organisation for a new one.", 404)


def application_rows(account_id: int) -> list[dict]:
    rows = []
    for vendor in store.vendors_of_account(account_id):
        email = approved_email(vendor)
        key = status_key(vendor)
        state = ("Being checked" if vendor["status"] == "processing"
                 else "Being reviewed" if not email else STATUS_LABELS[key])
        rows.append({"vendor": vendor, "organisation": store.get_settings(vendor["org_id"]).name,
                     "state": state, "colour": key if email else "processing", "email": email,
                     "link": f"/v/{store.vendor_token(vendor['id'])}"})
    return rows


def account_page(request: Request, problem: str = "", status_code: int = 200):
    account = request.state.vendor
    return page(request, "account.html", status_code, account=account, problem=problem,
                applications=application_rows(account["id"]))


@app.get("/account")
def vendor_home(request: Request):
    if not request.state.vendor:
        return see_other("/login?as=vendor")
    return account_page(request)


# ---------- dashboard ----------

@app.get("/")
def dashboard(request: Request, org: str = "", status: str = "", waiting: str = "", q: str = ""):
    if request.state.user is None:  # not staff: the front page, or a vendor's own page
        return see_other("/account") if request.state.vendor else home_page(request)
    organisations = visible_organisations(request)
    names = {o.id: o.name for o in organisations}
    everyone = [v for v in store.list_vendors() if v["org_id"] in names]
    for vendor in everyone:
        email = store.latest_email(vendor["id"])
        vendor["email_state"] = EMAIL_LABELS.get(email["state"]) if email else None
        vendor["organisation"] = names.get(vendor["org_id"], vendor["org_id"])
        # comparing organisations is for the administrator only
        vendor["also_elsewhere"] = not staff_org(request) and bool(store.same_pan_elsewhere(vendor))

    in_org = [v for v in everyone if not org or v["org_id"] == org]
    counts = {key: sum(1 for v in in_org if status_key(v) == key) for key in STATUS_LABELS}

    def matches(vendor):
        waits = waiting_key(vendor)
        text = f"{vendor['legal_name']} {vendor['pan']} {store.vendor_code(vendor['id'])}".lower()
        return ((not status or status_key(vendor) == status)
                and (not waiting or waits == waiting or (waits == "both" and waiting != "nobody"))
                and q.strip().lower() in text)

    return page(request, "dashboard.html", vendors=[v for v in in_org if matches(v)],
                total=len(everyone), in_org=len(in_org), counts=counts, organisations=organisations,
                filters={"org": org, "status": status, "waiting": waiting, "q": q},
                processing=any(v["status"] == "processing" for v in everyone))


# ---------- the vendor form ----------

def values_from_request(data) -> dict:
    """What was typed, kept as text so it can be shown again if something is wrong."""
    values = blank_values()
    for name in TEXT_FIELDS:
        values[name] = str(data.get(name, "")).strip()[:200]
    for name in FLAGS:
        values[name] = name in data
    # the organisation's own boxes; the form keeps only those that exist
    values["custom"] = {name: str(value).strip()[:200] for name, value in data.multi_items()
                        if re.fullmatch(CUSTOM_ID, name)}
    values["directors"] = str(data.get("directors", ""))[:2000]
    rows = zip(data.getlist("owner_person"), data.getlist("owner_country"), data.getlist("owner_percent"))
    values["owners"] = [{"name": name.strip()[:200], "country": country, "percent": percent.strip()}
                        for name, country, percent in rows if name.strip() or percent.strip()][:MAX_OWNERS]
    return values


def upload_slots(values: dict, settings, attached: dict) -> list[dict]:
    """Every file box the form could show; the ones that do not apply start hidden."""
    needed = requirements(values, settings)
    slots = [rule.type for rule in settings.documents]
    if settings.checks.ownership.enabled:
        slots += ["ownership_declaration", "competent_authority_registration"]
    added = [document.id for document in settings.custom_documents]
    # a file for a document the organisation has since removed is not shown or kept
    attached = {slot: file for slot, file in attached.items() if not is_custom(slot) or slot in added}
    slots += added + list(attached)
    rows = []
    for slot in dict.fromkeys(slots):  # no repeats, order kept
        state = needed.get(slot, {}).get("state", "extra" if slot in attached else "")
        rows.append({"slot": slot, "state": state, "document": attached.get(slot)})
    return rows


def fields_used_by(settings) -> dict:
    """Questions that only matter to some organisations."""
    return {
        "msme": any(rule.when.msme is not None for rule in settings.documents),
        "handles_data": any(rule.when.handles_data is not None for rule in settings.documents),
        "staff": settings.checks.staff_relationship.enabled,
    }


def added_names(settings) -> dict[str, str]:
    return {document.id: document.label for document in settings.custom_documents}


def show_form(request: Request, settings, values: dict, attached: dict, errors: dict,
              vendor: dict | None = None, sample_id: str = "", status_code: int = 200,
              link: str = "", apply: bool = False, reference: str = "", preview: bool = False,
              invite: dict | None = None, open_category: str = ""):
    """One template for a new vendor and for a resubmission.

    `link` is the vendor's private token, when it is the vendor who is resubmitting.
    `apply` is the organisation's public form: it shows that organisation and nothing else.
    """
    first_slots, first_fields, fix_items, replacement_label = [], [], [], ""
    if vendor:
        first_slots, first_fields, fix_items = things_to_fix(vendor["id"])
        scenario = find_scenario(vendor["sample_id"])
        if scenario and scenario.replacement:
            replacement_label = document_name(scenario.replacement(date.today()).doc_type)
    sections = {}  # the organisation's own boxes, grouped, in the order they were set
    for box in settings.custom_fields:
        sections.setdefault(box.section, []).append(box)
    # what was wrong with a box or added document that has since been removed no longer matters
    ids = [*added_names(settings), *(box.id for box in settings.custom_fields)]
    fix_items = [item for item in fix_items
                 if (not item.custom_field or item.custom_field in ids)
                 and (not is_custom(item.document or "") or item.document in ids)]
    return page(
        request, "form.html", status_code, settings=settings, values=values, errors=errors,
        sections=sections, boxes={box.id: box for box in settings.custom_fields},
        added=added_names(settings), preview=preview,
        slots=upload_slots(values, settings, attached), uses=fields_used_by(settings),
        organisations=[] if apply or link else visible_organisations(request),
        vendor=vendor, sample_id=sample_id, link=link, apply=apply, reference=reference,
        scenarios=SCENARIOS, first_slots=first_slots, first_fields=first_fields,
        fix_items=fix_items, replacement_label=replacement_label, invite=invite,
        open_category=open_category,
        company_types=COMPANY_TYPES, roles=ROLES, countries=COUNTRIES,
        action=resubmit_address(vendor, link) if vendor
        else (f"/invite/{invite['code']}" if invite
              else f"/open/{settings.id}/{open_category}" if open_category
              else f"/apply/{settings.id}" if apply else "/new"))


def resubmit_address(vendor: dict, link: str) -> str:
    return f"/v/{link}/resubmit" if link else f"/vendors/{vendor['id']}/resubmit"


def settings_for_new_vendor(request: Request, org_id: str):
    """Staff register vendors for their own organisation only. Vendors choose any."""
    if staff_org(request) and org_id != staff_org(request):
        raise HTTPException(404)
    return settings_or_404(org_id)


def settings_or_404(org_id: str):
    if site_settings.ONLY_ORG and org_id != site_settings.ONLY_ORG:
        raise HTTPException(404)
    try:
        return store.get_settings(org_id)
    except SettingsError:
        raise HTTPException(404)


@app.get("/new")
def new_vendor(request: Request, org: str = ""):
    settings = settings_for_new_vendor(request, org or staff_org(request) or "hospital")
    values = blank_values()
    values.update(company_type="private_limited", role="dealer", category=settings.categories[0])
    return show_form(request, settings, values, {}, {})


# ---------- invitations: staff give a vendor permission to apply ----------

def invites_view(request: Request, org: str, problem: str = "", typed: dict | None = None,
                 created: int = 0, status_code: int = 200):
    settings = settings_for_new_vendor(request, org or staff_org(request) or visible_organisations(request)[0].id)
    rows = [dict(invite, state=store.invite_state(invite),
                 link=auth.external_url(request, f"/invite/{invite['code']}"))
            for invite in store.list_invites(settings.id)]
    return page(request, "invites.html", status_code, settings=settings, invites=rows, problem=problem,
                typed=typed or {}, created=created, roles=ROLES, days=store.INVITE_DAYS,
                organisations=visible_organisations(request))


@app.get("/invites")
def invites_page(request: Request, org: str = "", created: int = 0):
    return invites_view(request, org, created=created)


@app.post("/invites")
async def create_invite(request: Request):
    data = await request.form(max_files=0, max_fields=10)
    settings = settings_for_new_vendor(request, str(data.get("org_id", "")))
    typed = {"company_name": " ".join(str(data.get("company_name", "")).split())[:100],
             "email": str(data.get("email", "")).strip().lower()[:120],
             "role": str(data.get("role", "")), "category": str(data.get("category", ""))}
    problem = ""
    if not typed["company_name"]:
        problem = "Enter the vendor's company name."
    elif typed["email"] and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", typed["email"]):
        problem = "Enter a valid email address, or leave it empty."
    elif typed["role"] not in ROLES:
        problem = "Choose the vendor's role."
    elif typed["category"] not in settings.categories:
        problem = "Choose the category of work."
    if problem:
        return invites_view(request, settings.id, problem, typed, status_code=422)
    invite = store.create_invite(settings.id, typed["company_name"], typed["email"], typed["role"],
                                 typed["category"], who(request))
    record_for_organisation(request, settings.id, "invite",
                            f"Invited {typed['company_name']} ({typed['category']}, {typed['role']})")
    return see_other(f"/invites?org={settings.id}&created={invite['id']}")


@app.post("/invites/{invite_id}/revoke")
def revoke_invite(request: Request, invite_id: int):
    invite = store.get_invite(invite_id)
    settings_for_new_vendor(request, invite["org_id"] if invite else "")  # staff reach only their own
    if invite is None or not store.revoke_invite(invite_id, invite["org_id"]):
        raise HTTPException(404)
    record_for_organisation(request, invite["org_id"], "invite", f"Cancelled the invite to {invite['company_name']}")
    return see_other(f"/invites?org={invite['org_id']}")


@app.get("/api/requirements")
def api_requirements(org: str, company_type: str = "", role: str = "", category: str = "",
                     msme: bool = False, handles_data: bool = False, no_gst: bool = False):
    values = dict(company_type=company_type, role=role, category=category, msme=msme,
                  handles_data=handles_data, no_gst=no_gst)
    return requirements(values, settings_or_404(org))


def find_scenario(sample_id: str | None):
    return next((s for s in SCENARIOS if s.id == sample_id), None)


def stage_sample_files(scenario, documents) -> dict:
    """Draw the sample files and save them as if they had been uploaded. slot -> document."""
    folder = store.data_dir() / "samples"
    generate.build_all(folder, date.today())
    attached = {}
    for sample in documents:
        data = (folder / scenario.id / sample.filename).read_bytes()
        saved = store.save_upload(data, sample.doc_type, sample.filename, ".pdf")
        attached["bank_proof" if sample.doc_type in BANK_TYPES else sample.doc_type] = saved
    return attached


@app.post("/new/sample")
async def load_sample(request: Request):
    data = await request.form()
    scenario = find_scenario(data.get("sample"))
    if scenario is None:
        return see_other("/new")
    settings = settings_for_new_vendor(request, scenario.organisation_id)
    attached = stage_sample_files(scenario, scenario.documents(date.today()))
    return show_form(request, settings, values_from_vendor_form(scenario.form), attached, {},
                     sample_id=scenario.id)


async def collect_files(data, vendor_id: int | None, settings) -> tuple[dict, dict]:
    """(slot -> document, slot -> error) from new uploads and files already attached."""
    attached, errors = {}, {}
    accepted = settings.bank_proof_accepts
    for slot in [*DocType.__args__, "bank_proof", *added_names(settings)]:
        if slot in BANK_TYPES:
            continue
        kept = store.get_document(data.get(f"doc_{slot}", ""))
        # only our own vendor's files, or ones not yet given to anybody
        if kept and kept["vendor_id"] in (None, vendor_id):
            attached[slot] = kept
        upload = data.get(f"file_{slot}")
        if upload is None or isinstance(upload, str) or not upload.filename:
            continue
        declared_type = slot
        if slot == "bank_proof":
            # a kind the organisation does not accept is kept as it is, and the checks say so
            declared_type = data.get("bank_type") if data.get("bank_type") in BANK_TYPES else accepted[0]
        document, error = await read_upload(upload, declared_type)
        if error:
            errors[slot] = error
        else:
            attached[slot] = document
    most = limits.MAX_FILES + len(settings.custom_documents)
    if len(attached) > most:
        errors[next(iter(attached))] = f"Attach at most {most} files."
    return attached, errors


async def read_vendor_form(request: Request, extra_files: int):
    """The posted form, within the limits on how often and how much."""
    if not limits.allow_submission(auth.client_address(request)):
        raise HTTPException(429, "Too many submissions from your address. Try again in an hour.")
    return await request.form(max_files=limits.MAX_FILES + 5 + extra_files, max_fields=160)


@app.post("/new")
async def submit_vendor(request: Request):
    # which organisation is only known from inside the form, so allow for the one with the most
    most = max(len(o.custom_documents) for o in visible_organisations(request))
    data = await read_vendor_form(request, most)
    settings = settings_for_new_vendor(request, data.get("org", ""))
    return await accept_application(request, data, settings)


# ---------- the invited vendor's form ----------

def open_invite(code: str) -> dict:
    invite = store.find_invite(code[:40])
    if invite is None:
        raise HTTPException(404)
    if store.invite_state(invite) != "open":
        raise HTTPException(410, "This invite has been used, has expired or was cancelled. "
                                 "Ask the organisation for a new one.")
    return invite


@app.get("/invite/{code}")
def invited_form(request: Request, code: str, reference: str = ""):
    invite = open_invite(code)
    settings = settings_or_404(invite["org_id"])
    values = blank_values()
    values.update(company_type="private_limited", legal_name=invite["company_name"],
                  contact_email=invite["email"] or "")
    if request.state.vendor:
        values = autofill(values, request.state.vendor, settings)
    values.update(role=invite["role"], category=invite["category"])  # chosen by the organisation
    return show_form(request, settings, values, {}, {}, apply=True, reference=reference[:100], invite=invite)


def open_settings(org_id: str, category: str):
    settings = settings_or_404(org_id)
    if category not in settings.open_categories:
        raise HTTPException(404)  # this category needs an invite
    return settings


@app.get("/open/{org_id}/{category}")
def open_form(request: Request, org_id: str, category: str):
    settings = open_settings(org_id, category)
    values = blank_values()
    values.update(company_type="private_limited", role="dealer", category=category)
    if request.state.vendor:
        values = autofill(values, request.state.vendor, settings)
        values.update(category=category)
    return show_form(request, settings, values, {}, {}, apply=True, open_category=category)


@app.post("/open/{org_id}/{category}")
async def submit_open(request: Request, org_id: str, category: str):
    settings = open_settings(org_id, category)
    address = auth.client_address(request)
    if int(request.headers.get("content-length") or 0) > limits.MAX_OPEN_REQUEST_BYTES:
        raise HTTPException(413, "Too much to upload at once. Send smaller files.")
    if not limits.open_application_allowed(address):
        raise HTTPException(429, "Too many applications from your address. Try again in an hour.")
    if limits.open_queue_is_full(store.waiting_open_applications()):
        raise HTTPException(503, "We have a lot of applications waiting to be checked. Try again later.")
    data = await read_vendor_form(request, len(settings.custom_documents))
    return await accept_application(request, data, settings, apply=True, open_category=category)


@app.get("/apply/{org_id}")
def staff_preview(request: Request, org_id: str, preview: bool = False):
    """Only an organisation's own staff see its form this way, to check how vendors see it."""
    settings = settings_or_404(org_id)
    values = blank_values()
    values.update(company_type="private_limited", role="dealer", category=settings.categories[0])
    return show_form(request, settings, values, {}, {}, apply=True, preview=True)


def autofill(values: dict, account: dict, settings) -> dict:
    """A logged-in vendor's company details from their last application. Never bank details."""
    values.update(contact_name=account["name"], contact_email=account["email"])
    for vendor in store.vendors_of_account(account["id"]):
        submission = store.latest_submission(vendor["id"])
        if submission:
            earlier = values_from_vendor_form(submission["form"])
            for name in ("account_number", "ifsc", "staff_relationship", "custom"):
                earlier[name] = values[name]  # bank details are typed again each time
            if earlier["category"] not in settings.categories:
                earlier["category"] = values["category"]
            earlier.update(contact_name=account["name"], contact_email=account["email"])
            return earlier
    return values


@app.post("/invite/{code}")
async def submit_invited_application(request: Request, code: str):
    invite = open_invite(code)
    settings = settings_or_404(invite["org_id"])
    data = await read_vendor_form(request, len(settings.custom_documents))
    return await accept_application(request, data, settings, apply=True, invite=invite)


async def accept_application(request: Request, data, settings, apply: bool = False,
                             invite: dict | None = None, open_category: str = ""):
    """A new vendor, from the staff form, from an invite, or from an open category."""
    values = values_from_request(data)
    if invite:
        values.update(role=invite["role"], category=invite["category"])  # the vendor cannot change these
    if open_category:
        values.update(category=open_category)  # fixed by the link the vendor came through
    attached, file_errors = await collect_files(data, None, settings)
    form, errors = build_vendor_form(values, settings)
    errors.update(file_errors)
    sample_id = "" if apply else data.get("sample_id", "")
    reference = str(data.get("reference", ""))[:100] if apply else ""
    if errors:
        return show_form(request, settings, values, attached, errors, sample_id=sample_id,
                         status_code=422, apply=apply, reference=reference, invite=invite,
                         open_category=open_category)
    if invite and not store.use_invite(invite["code"]):  # taken by someone else a moment ago
        raise HTTPException(410, "This invite has been used, has expired or was cancelled. "
                                 "Ask the organisation for a new one.")
    how = (f"through an invite from {invite['created_by']}" if invite
           else "through an open category" if open_category else "through the hosted form")
    source = audit.Actor("Vendor", "vendor", how) if apply else audit.staff(who(request))
    vendor_id, run_id = pipeline.submit_new(settings.id, form, [d["id"] for d in attached.values()],
                                            sample_id or None, source, reference)
    if invite:
        store.attach_invite_vendor(invite["code"], vendor_id)
        store.update_vendor(vendor_id, entry="invite")
    elif open_category:
        store.update_vendor(vendor_id, entry="open")
        limits.count_open_application(auth.client_address(request))
    if apply:
        if request.state.vendor:
            store.link_vendor(vendor_id, request.state.vendor["id"])
        return see_other(f"/v/{store.vendor_token(vendor_id)}")  # the vendor gets their private link
    return see_other(f"/runs/{run_id}")


# ---------- resubmission ----------

@app.get("/vendors/{vendor_id}/resubmit")
def resubmit_form(request: Request, vendor_id: int):
    find_vendor(vendor_id)
    vendor = pipeline.check_open(vendor_id)
    submission = store.latest_submission(vendor_id)
    return show_form(request, settings_or_404(vendor["org_id"]),
                     values_from_vendor_form(submission["form"]), current_files(submission), {}, vendor)


@app.post("/vendors/{vendor_id}/sample-replacement")
def attach_replacement(request: Request, vendor_id: int):
    find_vendor(vendor_id)
    vendor = pipeline.check_open(vendor_id)
    scenario = find_scenario(vendor["sample_id"])
    if scenario is None or scenario.replacement is None:
        raise HTTPException(404)
    submission = store.latest_submission(vendor_id)
    attached = current_files(submission)
    attached.update(stage_sample_files(scenario, [scenario.replacement(date.today())]))
    return show_form(request, settings_or_404(vendor["org_id"]),
                     values_from_vendor_form(submission["form"]), attached, {}, vendor)


@app.post("/vendors/{vendor_id}/resubmit")
async def resubmit_vendor(request: Request, vendor_id: int):
    find_vendor(vendor_id)
    vendor = pipeline.check_open(vendor_id)
    return await accept_resubmission(request, vendor)


async def accept_resubmission(request: Request, vendor: dict, link: str = ""):
    """For staff and for the vendor's private link alike."""
    settings = settings_or_404(vendor["org_id"])
    data = await read_vendor_form(request, len(settings.custom_documents))
    values = values_from_request(data)
    attached, file_errors = await collect_files(data, vendor["id"], settings)
    form, errors = build_vendor_form(values, settings)
    errors.update(file_errors)
    if errors:
        return show_form(request, settings, values, attached, errors, vendor, status_code=422,
                         link=link)
    source = (audit.Actor("Vendor", "vendor", "through the private link") if link
              else audit.staff(who(request)))
    run_id = pipeline.resubmit(vendor["id"], form, [d["id"] for d in attached.values()], source)
    return see_other(f"/v/{link}" if link else f"/runs/{run_id}")


# ---------- the vendor's private page ----------
# Only what a reviewer has approved is shown. No checks, internal notes, actions or drafts.

def vendor_view(token: str) -> dict:
    vendor = store.vendor_by_token(token)
    if vendor is None:
        raise HTTPException(404)
    vendor = store.get_vendor(vendor["id"])
    return {"vendor": vendor, "email": approved_email(vendor), "items": items_to_show(vendor)}


def login_offer(vendor: dict) -> str:
    """The email the vendor may make a login with: only once the checks have passed, and only once."""
    if vendor.get("account_id") or vendor["status"] not in ("approved", "conditional"):
        return ""
    submission = store.latest_submission(vendor["id"])
    return submission["form"].contact_email.strip().lower() if submission else ""


MESSAGE_MAX_CHARS = 1000
MESSAGES_PER_VENDOR = 5


def vendor_messages(vendor_id: int) -> list[dict]:
    """What the vendor wrote to us, oldest first. They are kept in the audit trail."""
    return [{"at": event["at"], "text": event["input"].get("message", "")}
            for event in audit.events(vendor_id) if event["what"] == "vendor_message"]


def can_message(vendor: dict) -> bool:
    """Not while we are still checking, and not once approved: there is nothing to dispute."""
    return vendor["status"] not in ("processing", "approved", "conditional")


def private_view(request: Request, token: str, problem: str = "", status_code: int = 200,
                 message_problem: str = "", message_text: str = ""):
    view = vendor_view(token)
    organisation = settings_or_404(view["vendor"]["org_id"]).name
    offer = login_offer(view["vendor"])
    return page(request, "private.html", status_code, token=token, organisation=organisation,
                offer_email=offer, has_login=bool(offer and store.account_by_email(offer)),
                problem=problem, messages=vendor_messages(view["vendor"]["id"]),
                can_message=can_message(view["vendor"]), message_problem=message_problem,
                message_text=message_text, message_max=MESSAGE_MAX_CHARS, **view)


@app.get("/v/{token}")
def private_page(request: Request, token: str):
    return private_view(request, token)


@app.post("/v/{token}/account")
async def private_account(request: Request, token: str):
    """Once the checks have passed, the vendor makes a login with the email on the application."""
    vendor = vendor_view(token)["vendor"]
    email = login_offer(vendor)
    if not email:
        raise HTTPException(404)
    data = await request.form(max_files=0, max_fields=5)
    password = str(data.get("password", ""))[:200]
    address = auth.client_address(request)
    existing = store.account_by_email(email)
    account_id = None
    if not auth.allow_attempt(address):
        problem = "Too many tries. Wait 15 minutes and try again."
    elif existing:  # the email already has a login: its password adds this application to it
        account_id = auth.vendor_login(email, password)
        problem = "" if account_id else "That is not the password for this email's login."
    elif len(password) < 8:
        problem = "The password needs at least 8 characters."
    else:
        try:
            account_id = store.create_account(email, vendor["legal_name"][:100], auth.hash_password(password))
            problem = ""
        except SettingsError as error:
            problem = str(error)
    if problem:
        return private_view(request, token, problem, 422)
    auth.forget_attempt(address)
    store.link_vendor(vendor["id"], account_id)
    return vendor_logged_in(request, account_id, "/account")


@app.post("/v/{token}/message")
async def private_message(request: Request, token: str):
    """A vendor who disagrees, or wants to explain, writes to us. A person reads it.
    It does not change the decision by itself."""
    vendor = vendor_view(token)["vendor"]
    if not can_message(vendor):
        raise HTTPException(404)
    data = await request.form(max_files=0, max_fields=5)
    text = str(data.get("message", "")).strip()
    problem = ""
    if not text:
        problem = "Write your message first."
    elif len(text) > MESSAGE_MAX_CHARS:
        problem = f"Please keep it under {MESSAGE_MAX_CHARS} characters."
    elif len(vendor_messages(vendor["id"])) >= MESSAGES_PER_VENDOR:
        problem = "You have sent the most messages we accept. Our team will reply here."
    if problem:
        return private_view(request, token, message_problem=problem, message_text=text[:MESSAGE_MAX_CHARS], status_code=422)
    audit.record("vendor_message", f"Message from {vendor['legal_name']}",
                 audit.Actor(vendor["legal_name"], "vendor", "through their private page"),
                 vendor_id=vendor["id"], given={"message": text})
    return see_other(f"/v/{token}#message-title")


@app.get("/v/{token}/resubmit")
def private_resubmit_form(request: Request, token: str):
    view = vendor_view(token)
    if not view["items"]:
        return see_other(f"/v/{token}")
    vendor = view["vendor"]
    submission = store.latest_submission(vendor["id"])
    return show_form(request, settings_or_404(vendor["org_id"]),
                     values_from_vendor_form(submission["form"]), current_files(submission), {},
                     vendor, link=token)


@app.post("/v/{token}/resubmit")
async def private_resubmit(request: Request, token: str):
    view = vendor_view(token)
    if not view["items"]:
        return see_other(f"/v/{token}")
    return await accept_resubmission(request, view["vendor"], link=token)


# ---------- a run and its progress ----------

def group_checks(results) -> list[dict]:
    groups = []
    for kind, label in KINDS:
        items = [(position, r) for position, r in enumerate(results) if r.kind == kind]
        groups.append({"kind": kind, "label": label, "results": items,
                       "failed": sum(1 for _, r in items if r.status == "failed")})
    return groups


def run_context(run_id: int) -> dict:
    run = store.get_run(run_id)
    if run is None:
        raise HTTPException(404)
    vendor = store.get_vendor(run["vendor_id"])
    decision = Decision.model_validate_json(run["decision_json"]) if run["decision_json"] else None
    # the settings this run used, so an added document keeps the name it had then
    settings = (parse_settings(json.loads(run["settings_json"])) if run["settings_json"]
                else store.get_settings(vendor["org_id"]))
    return {"run": run, "vendor": vendor, "stages": store.list_stages(run_id),
            "settings": settings, "added": added_names(settings),
            "documents": store.list_run_documents(run_id),
            "groups": group_checks(store.list_checks(run_id)), "decision": decision}


@app.get("/runs/{run_id}")
def run_page(request: Request, run_id: int):
    return page(request, "run.html", **run_context(run_id))


@app.get("/runs/{run_id}/progress")
def run_progress(request: Request, run_id: int):
    """Only the changing part of the run page, asked for about once a second."""
    return page(request, "_progress.html", **run_context(run_id))


# ---------- the vendor page ----------

def form_value_for(field: str, form: VendorForm) -> str:
    if field == "name" and form.company_type == "proprietorship" and form.owner_name:
        return f"{form.legal_name} (owner {form.owner_name})"
    attribute = "legal_name" if field == "name" else field
    value = getattr(form, attribute, None)
    if field == "owners":
        return "; ".join(f"{o.name}, {o.country}, {o.percent:g}%" for o in value)
    return value or ""


def comparison_note(field: str, seen: str, form: VendorForm) -> str:
    """'Same' or 'Differs', only for values the form also has."""
    if field in ("pan", "gstin", "account_number", "ifsc"):
        return "Same" if clean_code(seen) == clean_code(getattr(form, field)) else "Differs"
    if field == "pan_date":
        return "Same" if str(form.pan_date) == seen else "Differs"
    if field == "name":
        names = [form.legal_name, form.owner_name]
        return "Same" if any(same_name(seen, name) for name in names if name) else "Differs"
    return ""


FIELD_LABELS = {"name": "Name", "pan": "PAN", "gstin": "GSTIN", "account_number": "Account number",
                "ifsc": "IFSC", "document_number": "Document number", "issuer": "Issued by",
                "pan_date": "Date of birth / incorporation", "issue_date": "Issue date", "expiry_date": "Expiry date", "standard": "Standard",
                "stamped": "Stamp", "signed": "Signature", "owners": "Owners", "notes": "Notes"}


def shown_value(kind: str, value: str) -> str:
    """A typed value of an added box, for people."""
    if kind == "yes_no":
        return words(value)
    return show_date(date.fromisoformat(value)) if kind == "date" else value


def added_rows(reading: ReadDocument, form: VendorForm, settings) -> list[dict]:
    """The organisation's own boxes that are checked against this document."""
    rows = []
    for box in settings.custom_fields:
        if box.match_document != slot_of(reading):
            continue
        printed = reading.fields.labelled.get(box.match_label)
        typed = form.custom.get(box.id, "")
        note = ""
        if typed and printed is not None:
            note = "Same" if same_value(box.kind, typed, printed) else "Different"
        rows.append({"label": f"{box.label} (printed as {box.match_label})",
                     "seen": printed if printed is not None else "Not found",
                     "typed": shown_value(box.kind, typed) if typed else "", "note": note})
    return rows


def reading_rows(reading: ReadDocument, form: VendorForm, settings) -> list[dict]:
    """What was read on the document next to what the form says. Blanks are shown too."""
    if reading.fields is None:
        return []
    if is_custom(reading.declared_type):
        # the built-in values mean nothing for a document the organisation added
        name = added_names(settings).get(reading.declared_type, "Its name")
        title = {"label": f"'{name}' printed on it", "typed": "", "note": "",
                 "seen": "Yes" if reading.fields.title_seen else "Not found"}
        return [title] + added_rows(reading, form, settings)
    seen_type = reading.fields.seen_type
    kind = "Not recognised" if seen_type == "other" else document_name(seen_type)
    rows = [{"label": "Kind of document", "seen": kind, "typed": "", "note": ""}]
    for field, label in FIELD_LABELS.items():
        if field == "pan_date" and seen_type != "pan_card":
            continue  # only a PAN card has this line
        seen = getattr(reading.fields, field)
        if field == "owners":
            seen = "; ".join(f"{o.name}, {o.country}, {o.percent:g}%" for o in seen)
        if isinstance(seen, bool):
            seen = "Seen" if seen else "Not seen"
        if seen in (None, ""):
            empty = "Not sure" if field in ("stamped", "signed") else "Not found"
            rows.append({"label": label, "seen": empty, "typed": "", "note": ""})
            continue
        typed = form_value_for(field, form) if field in ("name", "pan", "gstin", "account_number",
                                                           "ifsc", "owners") else ""
        if field == "pan_date":
            typed = show_date(form.pan_date) if form.pan_date else ""
        shown = show_date(seen) if field in ("pan_date", "issue_date", "expiry_date") else str(seen)
        rows.append({"label": label, "seen": shown, "typed": typed,
                     "note": comparison_note(field, str(seen), form) if typed else ""})
    return rows + added_rows(reading, form, settings)


def next_steps(vendor: dict, decision) -> list[str]:
    """What happens next, in a few plain lines. Sending the email always comes first."""
    steps = steps_for_result(vendor, decision)
    if not vendor.get("unsent"):
        return steps
    # "Nothing." would be untrue while there is still an email to send
    return ["Review and send the email."] + [s for s in steps if not s.startswith("Nothing")]


def steps_for_result(vendor: dict, decision) -> list[str]:
    if vendor["status"] == "processing":
        return ["The checks are running."]
    if vendor["status"] == "rejected":
        return ["Nothing. The application is closed."]
    if decision is None or vendor["summary"] == "Processing did not finish":
        return ["A reviewer should look at the problem, then run the checks again."]
    steps = []
    if decision.needs_vendor:
        steps.append("The vendor must correct the listed items and resubmit.")
    holds = open_results(decision.checks, "hold")
    if decision.needs_reviewer and holds and all(hold.vendor_request for hold in holds):
        steps.append("A reviewer can instead clear a held item below if it is acceptable.")
    elif decision.needs_reviewer:
        steps.append("A reviewer must clear or reject the held items below.")
    steps += [f"Condition: {condition}" for condition in decision.conditions]
    return steps or ["Nothing. The vendor is approved."]


@app.get("/vendors/{vendor_id}")
def vendor_page(request: Request, vendor_id: int, run: int = 0):
    vendor = find_vendor(vendor_id)
    runs = store.list_runs(vendor_id)
    shown_id = run if any(r["id"] == run for r in runs) else runs[0]["id"]
    context = run_context(shown_id)
    form = store.get_submission(context["run"]["submission_id"])["form"]
    for document in context["documents"]:
        document["rows"] = (reading_rows(document["reading"], form, context["settings"])
                            if document["reading"] else [])
    answers = [(box.label, shown_value(box.kind, form.custom[box.id]) if box.id in form.custom else "")
               for box in context["settings"].custom_fields]

    is_latest = shown_id == runs[0]["id"]
    results = store.list_checks(shown_id)
    open_vendor = vendor["status"] not in ("rejected", "processing") and not vendor["archived"]
    holds = [(p, r) for p, r in enumerate(results) if pipeline.can_clear(r)] if is_latest else []
    fixes = things_to_fix(vendor_id)[2] if is_latest else []
    decision = context["decision"]
    others = [] if staff_org(request) else store.same_pan_elsewhere(vendor)
    organisations = {o.id: o.name for o in store.all_settings()}
    for other in others:
        other["organisation"] = organisations.get(other["org_id"], other["org_id"])

    return page(
        request, "vendor.html", vendor=vendor, run=context["run"], documents=context["documents"],
        groups=context["groups"], decision=decision, form=form, is_latest=is_latest, runs=runs,
        added=context["added"], answers=answers,
        organisation=organisations.get(vendor["org_id"], vendor["org_id"]),
        next_steps=next_steps(vendor, decision), holds=holds, fixes=fixes, open_vendor=open_vendor,
        failed_reading=any(d["status"] == "failed" for d in context["documents"]),
        actions=store.list_actions(vendor_id), others=others, outbox_notice=mailer.NOTICE,
        vendor_notes=vendor_messages(vendor_id),
        email=store.email_for_run(shown_id), private_link=f"/v/{store.vendor_token(vendor_id)}",
        back="vendor", message=vendor["rejection_message"] if is_latest and vendor["rejection_message"]
        else (decision.vendor_message if decision else ""))


@app.post("/vendors/{vendor_id}/read-again")
def read_again(request: Request, vendor_id: int):
    find_vendor(vendor_id)
    return see_other(f"/runs/{pipeline.read_again(vendor_id, who(request))}")


@app.post("/vendors/{vendor_id}/clear")
async def clear(request: Request, vendor_id: int):
    find_vendor(vendor_id)
    data = await request.form()
    try:
        run_id, position = int(data.get("run_id", "")), int(data.get("position", ""))
    except ValueError:
        raise HTTPException(400, "The request was incomplete.")
    return see_other(f"/runs/{pipeline.clear_hold(vendor_id, run_id, position, data.get('reason', ''), who(request))}")


@app.post("/vendors/{vendor_id}/send")
async def send_email(request: Request, vendor_id: int):
    find_vendor(vendor_id)
    data = await request.form()
    try:
        email_id = int(data.get("email_id", ""))
    except ValueError:
        raise HTTPException(400, "The request was incomplete.")
    pipeline.send_email(email_id, vendor_id, data.get("subject", ""), data.get("body", ""),
                        who(request))
    return after_email_action(data, vendor_id)


@app.post("/vendors/{vendor_id}/draft-again")
async def draft_again(request: Request, vendor_id: int):
    find_vendor(vendor_id)
    data = await request.form()
    # in a thread: asking the AI takes a while and must not hold up other people
    await run_in_threadpool(pipeline.draft_again, vendor_id, who(request))
    return after_email_action(data, vendor_id)


@app.post("/vendors/{vendor_id}/reject")
async def reject(request: Request, vendor_id: int):
    find_vendor(vendor_id)
    data = await request.form()
    pipeline.reject(vendor_id, data.get("reason", ""), who(request))
    return see_other(f"/vendors/{vendor_id}")


@app.get("/documents/{document_id}")
def document_file(document_id: str):
    # the path comes from our database, never from the address, so it cannot wander
    document = store.get_document(document_id)
    if document is None or not store.document_path(document).is_file():
        raise HTTPException(404)
    path = store.document_path(document)
    name = document["filename"]
    if not name.lower().endswith(".pdf"):
        name += ".pdf"  # an uploaded photo is kept as a PDF
    return FileResponse(path, media_type="application/pdf",
                        filename=name, content_disposition_type="inline")


@app.get("/documents/{document_id}/text")
def document_text(document_id: str):
    """What the OCR sees on a document, for staff. Read again each time and never saved."""
    document = store.get_document(document_id)
    if document is None or not reader.reads_locally() or not store.document_path(document).is_file():
        raise HTTPException(404)
    try:
        pages = ocr.read_pages(store.document_path(document))
    except ocr.OcrProblem as problem:
        return PlainTextResponse(str(problem))
    text = "\n\n".join("\n".join(item.text for item in page.items) for page in pages)
    return PlainTextResponse(text or "No text was found.")


# ---------- audit trail ----------

def readable(value) -> str:
    """A value from the audit details, without brackets and quotes."""
    if value is None or value == "" or value == {} or value == []:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict):
        return "; ".join(f"{words(k)}: {readable(v)}" for k, v in value.items())
    if isinstance(value, list):
        return ", ".join(readable(v) for v in value)
    return str(value)


templates.env.globals.update(readable=readable, KIND_LABELS=audit.KIND_LABELS)
templates.env.filters["pretty"] = lambda value: json.dumps(value, indent=2, ensure_ascii=False)


def timeline(events: list[dict]) -> list[dict]:
    """Neighbouring checks are folded into one step, or they would drown everything else."""
    steps = []
    for event in events:
        if event["what"] != "check":
            steps.append({"event": event, "checks": None})
        elif steps and steps[-1]["checks"] is not None:
            steps[-1]["checks"].append(event)
        else:
            steps.append({"event": event, "checks": [event]})
    for step in steps:
        if step["checks"] is not None:
            step["failed"] = sum(1 for e in step["checks"] if e["output"]["result"] == "failed")
    return steps


def show_audit(request: Request, events: list[dict], who_kind: str, **context):
    kinds = [k for k in audit.KIND_LABELS if any(e["who_kind"] == k for e in events)]
    shown = [e for e in events if not who_kind or e["who_kind"] == who_kind]
    return page(request, "audit.html", steps=timeline(shown), kinds=kinds, chosen=who_kind, **context)


@app.get("/vendors/{vendor_id}/audit")
def vendor_audit(request: Request, vendor_id: int, who: str = ""):
    vendor = find_vendor(vendor_id)
    return show_audit(request, audit.events(vendor_id), who, vendor=vendor, org_id=vendor["org_id"],
                      here=f"/vendors/{vendor_id}/audit")


@app.get("/vendors/{vendor_id}/audit.json")
def vendor_audit_download(vendor_id: int):
    vendor = find_vendor(vendor_id)
    name = f"audit-{store.vendor_code(vendor_id)}.json"
    body = {"vendor": store.vendor_code(vendor_id), "name": vendor["legal_name"],
            "events": audit.events(vendor_id)}
    return JSONResponse(body, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/settings/{org_id}/audit")
def organisation_audit(request: Request, org_id: str, who: str = ""):
    organisation = settings_or_404(org_id)
    return show_audit(request, audit.events(org_id=org_id), who, vendor=None, org_id=org_id,
                      organisation=organisation.name, here=f"/settings/{org_id}/audit")


# ---------- the same vendor in two organisations ----------

def comparison_side(vendor: dict) -> dict:
    finished = next((r for r in store.list_runs(vendor["id"]) if r["decision_json"]), None)
    submission = store.latest_submission(vendor["id"])
    decision = Decision.model_validate_json(finished["decision_json"]) if finished else None
    return {"vendor": vendor, "run": finished, "decision": decision, "form": submission["form"],
            "files": sorted(d["sha256"] for d in submission["documents"]),
            "organisation": store.get_settings(vendor["org_id"]).name,
            # the title too: several added boxes can be checked against one document
            "results": {(r.check_id, r.document, r.title): r for r in decision.checks} if decision else {}}


def compare_rows(left: dict, right: dict) -> dict[str, list]:
    """Sorts every check into: one side failed, checked by one side only, or the same."""
    order = list(CHECK_INFO)
    keys = sorted(left["results"].keys() | right["results"].keys(),
                  key=lambda key: (order.index(key[0]), key[1] or "", key[2]))
    groups = {"differs": [], "one_side": [], "same": []}
    for key in keys:
        pair = [left["results"].get(key), right["results"].get(key)]
        states = [result_state(r)[1] if r else "Not checked" for r in pair]
        title = result_title(next(r for r in pair if r))
        row = {"title": title, "cells": pair}
        if states[0] == states[1]:
            groups["same"].append(row)
        elif any(r and r.status == "failed" for r in pair):
            groups["differs"].append(row)
        else:
            groups["one_side"].append(row)
    return groups


@app.get("/compare/{vendor_id}")
def compare(request: Request, vendor_id: int, other: int = 0):
    vendor = find_vendor(vendor_id)
    candidates = store.same_pan_elsewhere(vendor)
    if not candidates:
        return page(request, "error.html", 404, title="Nothing to compare",
                    message="This PAN is not registered with any other organisation.")
    partner = next((c for c in candidates if c["id"] == other), candidates[-1])
    # keep the older application on the left, whichever one you came from
    first, second = sorted([vendor, partner], key=lambda v: v["id"])
    left, right = comparison_side(first), comparison_side(second)
    typed = [values_from_vendor_form(side["form"]) for side in (left, right)]
    form_differences = [name for name in typed[0] if typed[0][name] != typed[1][name]]
    return page(request, "compare.html", sides=[left, right], groups=compare_rows(left, right),
                same_files=left["files"] == right["files"], form_differences=form_differences,
                vendor=vendor, candidates=candidates)


# ---------- organisation settings and blacklist ----------

def describe_when(when: dict) -> str:
    parts = []
    for key, value in when.items():
        if key == "always":
            parts.append("Always")
        elif key == "has_gst":
            parts.append("If registered for GST" if value else "If not registered for GST")
        elif key == "msme":
            parts.append("If MSME is claimed" if value else "If MSME is not claimed")
        elif key == "handles_data":
            parts.append("If the vendor handles data" if value else "If no data is handled")
        else:
            parts.append(f"{words(key)}: {', '.join(plain(v) for v in value)}")
    return "; ".join(parts)


def document_rows(settings, categories: list | None = None) -> list[dict]:
    """One row per document type: in use now, or available to switch on."""
    current = {r.type: r.model_dump(exclude_none=True) for r in settings.documents}
    default = {r.type: r.model_dump(exclude_none=True) for r in store.default_settings(settings.id).documents}
    types = [*current, *default, *(t for t in DocType.__args__ if t not in BANK_TYPES)]
    rows = []
    for doc_type in dict.fromkeys(types):
        rule = current.get(doc_type) or default.get(doc_type) or {"type": doc_type, "when": {"always": True}}
        # a rule from the template may name a category this organisation no longer has
        named = rule["when"].get("category")
        kept = [c for c in named or [] if c in (categories or settings.categories)]
        if named and kept != named and doc_type not in current:
            when = {key: value for key, value in rule["when"].items() if key != "category"}
            rule = {**rule, "when": {**when, "category": kept} if kept else when or {"always": True}}
        rows.append({"type": doc_type, "enabled": doc_type in current, "core": doc_type in BASE_DOCUMENTS,
                     "extra": doc_type not in current and doc_type not in default, "rule": rule,
                     "when": describe_when(rule["when"])})
    return rows


def split_list(text: str) -> list[str]:
    return [part.strip() for part in text.replace("\n", ",").split(",") if part.strip()]


def as_number(text: str):
    """The text as a number, or unchanged so the settings loader can complain about it."""
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() else number


def settings_from_request(data, settings) -> dict:
    documents = []
    for row in document_rows(settings):
        doc_type, rule = row["type"], dict(row["rule"])
        if row["core"]:
            documents.append(rule)
            continue
        if f"ask_{doc_type}" not in data:
            continue
        rule["missing"] = data.get(f"missing_{doc_type}", "fix")
        rule.pop("condition", None)
        rule.pop("expiry_warn_days", None)
        if rule["missing"] == "condition" and data.get(f"condition_{doc_type}", "").strip():
            rule["condition"] = data[f"condition_{doc_type}"].strip()
        if data.get(f"warn_{doc_type}", "").strip():
            rule["expiry_warn_days"] = as_number(data[f"warn_{doc_type}"].strip())
        documents.append(rule)

    accepted = {category: split_list(data.get(f"accepted_{category}", ""))
                for category in settings.categories}
    return {
        # the hidden field tells "both boxes unticked" apart from a form without the boxes
        "bank_proof_accepts": ([kind for kind in BANK_TYPES if f"accept_{kind}" in data]
                               if "bank_choice" in data else settings.bank_proof_accepts),
        "id": settings.id, "name": settings.name, "sector": settings.sector,
        "categories": settings.categories, "documents": documents,
        # these are edited in the form builder; saving here must not lose them
        "custom_documents": [d.model_dump(exclude_none=True) for d in settings.custom_documents],
        "custom_fields": [f.model_dump(exclude_none=True) for f in settings.custom_fields],
        "ask_directors": settings.ask_directors, "ask_owners": settings.ask_owners,
        "open_categories": [c for c in settings.categories if f"open_{c}" in data],
        "checks": {
            "certificate_fits_work": {"enabled": "cert_enabled" in data,
                                      "accepted": {c: s for c, s in accepted.items() if s}},
            "ownership": {"enabled": "own_enabled" in data,
                          "max_percent": as_number(data.get("own_max", "25").strip()),
                          "countries": split_list(data.get("own_countries", ""))},
            "staff_relationship": {"enabled": "staff_enabled" in data},
        },
    }


def settings_problems(error: SettingsError) -> list[str]:
    """Pydantic's messages, shortened to something a person can act on."""
    cause = error.__cause__
    if cause is None or not hasattr(cause, "errors"):
        return [str(error)]
    problems = []
    for item in cause.errors():
        where = " ".join(str(part) for part in item["loc"] if isinstance(part, str))
        message = item["msg"].removeprefix("Value error, ")
        problems.append(f"{words(where)}: {message}" if where else message)
    return problems


def show_settings(request: Request, org_id: str, problems=(), saved=False, status_code=200,
                  created=False, new_key=""):
    settings = settings_or_404(org_id)
    core = [(title, dict(KINDS)[kind]) for check_id, (title, kind) in CHECK_INFO.items()
            if check_id not in [*OPTIONAL_CHECKS, "custom_field_matches"]]
    return page(request, "settings.html", status_code, settings=settings, rows=document_rows(settings),
                core_checks=core, edited=store.settings_are_edited(org_id),
                problems=problems, saved=saved, created=created,
                custom=store.find_custom(org_id) is not None, new_key=new_key,
                key_created=store.api_key_created(org_id),
                organisations=visible_organisations(request))


def may_copy(request: Request) -> bool:
    """Only the administrator may start from an organisation made here."""
    return bool(request.state.user) and request.state.user["role"] == "admin"


def show_new_organisation(request: Request, typed: dict | None = None, problem: str = "",
                          status_code: int = 200):
    if site_settings.ONLY_ORG:  # this site has one organisation and no sign-up for more
        raise HTTPException(404)
    ready = sorted(list_organisations(), key=lambda t: t.id != "ocr_test")  # the basic one first
    built_in = [t.id for t in ready]
    own = [o for o in store.all_settings() if o.id not in built_in] if may_copy(request) else []
    return page(request, "organisation_new.html", status_code=status_code, typed=typed or {},
                problem=problem, templates_list=ready, own_templates=own,
                registering=request.state.user is None)


@app.get("/organisations/new")
def new_organisation(request: Request):
    return show_new_organisation(request)


@app.get("/register")
def register(request: Request):
    """An organisation signs itself up. Whoever is logged in already is sent to their own page."""
    if request.state.user:
        return see_other("/" if staff_org(request) else "/organisations/new")
    return show_new_organisation(request)


@app.post("/register")
async def register_organisation(request: Request):
    if site_settings.ONLY_ORG:
        raise HTTPException(404)
    if request.state.user:
        return see_other("/register")
    if not limits.allow_registration(auth.client_address(request)):
        return show_new_organisation(request, problem="Too many tries. Wait an hour and try again.",
                                     status_code=429)
    return await create_organisation(request)


@app.post("/organisations/new")
async def create_organisation(request: Request):
    if site_settings.ONLY_ORG:
        raise HTTPException(404)
    data = await request.form(max_files=0, max_fields=10)
    name, template_id = data.get("name", ""), data.get("template", "")
    typed = {"name": name, "template": template_id, "sector": str(data.get("sector", ""))[:200],
             "categories": str(data.get("categories", ""))[:2000]}
    password = str(data.get("password", ""))[:200]
    try:
        # the password is never put back into the page, logged or stored as typed
        registering = request.state.user is None
        interviewer = not registering and request.state.user["role"] == "interviewer"
        if interviewer and password:
            raise SettingsError("The interviewer login cannot set passwords. Leave that box empty.")
        if (password or (auth.login_required() and not interviewer)) and len(password) < 8:
            raise SettingsError("The staff password needs at least 8 characters.")
        start = builder.new_start(template_id, typed["sector"], typed["categories"], may_copy(request))
        org_id = store.add_organisation(name, template_id,
                                        auth.hash_password(password) if password else "", start)
    except SettingsError as error:
        return show_new_organisation(request, typed, str(error), status_code=422)
    if registering:  # they are this organisation's staff from here on
        request.state.user = {"name": org_id, "org": org_id, "role": "staff"}
    record_for_organisation(request, org_id, "organisation",
                            "Organisation registered" if registering else "Organisation created",
                            given={"name": name, "template": template_id})
    builder_url = f"/settings/{org_id}/form?created=true"
    return logged_in(request, builder_url, org_id, org_id) if registering else see_other(builder_url)


def record_for_organisation(request: Request, org_id: str, what: str, title: str, **details):
    name = who(request)
    audit.record(what, f"{title} by {name}", audit.staff(name), org_id=org_id, **details)


def record_settings_change(request: Request, before, after, title: str):
    old, new = before.model_dump(exclude_none=True), after.model_dump(exclude_none=True)
    changed = [key for key in new if old.get(key) != new[key]]
    record_for_organisation(request, after.id, "settings", title,
                            given={"before": old}, result={"changed": changed, "after": new})


@app.get("/settings")
def settings_home(request: Request):
    return see_other(f"/settings/{staff_org(request) or 'hospital'}")


@app.get("/settings/{org_id}")
def settings_page(request: Request, org_id: str, saved: bool = False, created: bool = False):
    return show_settings(request, org_id, saved=saved, created=created)


@app.post("/settings/{org_id}")
async def save_settings(request: Request, org_id: str):
    settings = settings_or_404(org_id)
    data = await request.form()
    try:
        saved = store.save_settings(settings_from_request(data, settings))
    except SettingsError as error:
        return show_settings(request, org_id, problems=settings_problems(error), status_code=422)
    record_settings_change(request, settings, saved, "Settings changed")
    return see_other(f"/settings/{org_id}?saved=true")


# ---------- the form builder ----------

def show_builder(request: Request, settings, boxes: list, documents: list, problems=(),
                 saved=False, created=False, status_code=200, new_document="", categories_text=None):
    if categories_text is None:
        categories_text = "\n".join(c.replace("_", " ") for c in settings.categories)
    custom = store.find_custom(settings.id)
    return page(request, "builder.html", status_code, settings=settings, boxes=boxes,
                documents=documents, choices=builder.document_choices(settings, documents),
                box_kinds=builder.KINDS, problems=problems, saved=saved, created=created,
                new_document=new_document, categories_text=categories_text,
                rows=document_rows(settings), blank=bool(custom and custom["template_id"] == "blank"))


@app.get("/settings/{org_id}/form")
def builder_page(request: Request, org_id: str, saved: bool = False, created: bool = False):
    settings = settings_or_404(org_id)
    return show_builder(request, settings, *builder.rows_from_settings(settings), saved=saved,
                        created=created)


@app.post("/settings/{org_id}/form")
async def save_form(request: Request, org_id: str):
    settings = settings_or_404(org_id)
    data = await request.form(max_files=0, max_fields=300)
    action = str(data.get("action", ""))
    # the settings as the top of the page now has them; saved only by Save
    template, template_problem = builder.template_from_request(data, settings, document_rows)
    typed_categories = str(data["categories"])[:2000] if "categories" in data else None
    boxes, documents = builder.rows_from_request(data)
    builder.give_ids(boxes, documents)  # so a new document can be chosen at once
    typed_name = str(data.get("new_document", "")).strip()[:80]
    saving = action in ("save", "preview")
    if not saving or typed_name:  # a name typed but not yet added is added by Save too
        problem = builder.act("add_document" if saving else action, data, boxes, documents)
        builder.give_ids(boxes, documents)
        if not saving or problem:
            return show_builder(request, template, boxes, documents, [problem] if problem else [],
                                new_document="" if action == "add_document" else typed_name,
                                categories_text=typed_categories)
    try:
        if template_problem:
            raise SettingsError(template_problem)
        saved = store.save_settings(builder.to_settings(template, boxes, documents))
    except SettingsError as error:
        return show_builder(request, template, boxes, documents, settings_problems(error),
                            status_code=422, categories_text=typed_categories)
    record_settings_change(request, settings, saved, "Vendor form changed")
    if action == "preview":
        return see_other(f"/apply/{org_id}?preview=true")
    return see_other(f"/settings/{org_id}/form?saved=true")


@app.post("/settings/{org_id}/restore")
def restore_settings(request: Request, org_id: str):
    before = settings_or_404(org_id)
    store.restore_settings(org_id)
    record_settings_change(request, before, store.get_settings(org_id),
                           "Settings restored to the template")
    return see_other(f"/settings/{org_id}?saved=true")


@app.post("/settings/{org_id}/password")
async def set_password(request: Request, org_id: str):
    """For organisations added in the app. The built-in ones use environment variables."""
    if store.find_custom(org_id) is None:
        raise HTTPException(404)
    data = await request.form()
    password = str(data.get("password", ""))[:200]
    if len(password) < 8:
        return show_settings(request, org_id, ["The staff password needs at least 8 characters."],
                             status_code=422)
    store.set_password_hash(org_id, auth.hash_password(password))
    auth.end_organisation_sessions(org_id)  # whoever knew the old one is logged out
    record_for_organisation(request, org_id, "password", "Staff password set")
    return see_other(f"/settings/{org_id}?saved=true")


@app.post("/settings/{org_id}/api-key")
def create_api_key(request: Request, org_id: str):
    settings_or_404(org_id)
    replaced = store.api_key_created(org_id) is not None
    key = auth.new_api_key(org_id)
    record_for_organisation(request, org_id, "api_key", "API key replaced" if replaced else "API key created")
    # shown on this page only: it is not stored, so it can never be shown again
    return show_settings(request, org_id, new_key=key)


@app.get("/health")
def health():
    """For the host's check that the app is up. Says nothing else."""
    return {"ok": True}


@app.get("/address")
def address(request: Request):
    """For checking a new host: which address the limits treat as yours (see README)."""
    return {"address_used": auth.client_address(request),
            "x_forwarded_for": request.headers.get("x-forwarded-for"),
            "connection_from": request.client.host if request.client else None}


@app.get("/blacklist")
def blacklist(request: Request):
    return page(request, "blacklist.html", entries=store.list_blacklist())


@app.get("/reset")
def confirm_reset(request: Request):
    return page(request, "reset.html", count=len(store.list_vendors()), demo=demo.wanted())


@app.post("/reset")
async def reset(request: Request):
    data = await request.form()
    if data.get("confirm") != "yes":
        return see_other("/reset")
    with pipeline.start_lock:
        if store.running_runs():
            raise pipeline.NotAllowed("A run is in progress. Wait for it to finish, then reset.")
        store.reset()
        demo.load_if_empty()  # on a demo host, "reset" means back to the demo vendors
    # a reset empties the audit trail with everything else, so it says that it happened
    for organisation in store.all_settings():
        record_for_organisation(request, organisation.id, "reset", "Demo data reset")
    return see_other("/")


api.add_routes(app)


def load_env_file(path: str = ".env"):
    """Reads NAME=value lines from a .env file (kept out of git) into the environment.
    A name that is already set, and not blank, wins. Values are never printed."""
    try:
        lines = open(path, encoding="utf-8-sig").read().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name, value = name.strip(), value.strip().strip("\"'")
        if name and value and not os.environ.get(name):
            os.environ[name] = value


def main():
    load_env_file()
    # 127.0.0.1 means only this computer can open the app
    host = os.environ.get("HOST", "127.0.0.1")
    problem = auth.unsafe_to_start(host)
    if problem:
        sys.exit(problem)
    # no access log: it would record the vendors' private links.
    # proxy_headers off: auth.py decides when to believe them.
    uvicorn.run(app, host=host, port=int(os.environ.get("PORT", "8000")),
                access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
