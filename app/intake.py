"""What a vendor sends in, and what a vendor may be told. Shared by the web pages and the API."""

from datetime import date
from pathlib import Path

from starlette.concurrency import run_in_threadpool

from app import limits, pictures, store
from app.checks import Context, as_number, required_rules, slot_of
from app.decide import for_vendor, open_results
from app.models import ReadDocument, VendorForm
from app.reader import MAX_BYTES

TEXT_FIELDS = ["legal_name", "owner_name", "company_type", "role", "category", "pan", "pan_date", "gstin",
               "account_number", "ifsc", "contact_name", "contact_email", "staff_relationship"]
FLAGS = ["no_gst", "msme", "handles_data"]
# which form fields the vendor may have to correct when a check fails
CHECK_FIELDS = {"pan_format": ["pan"], "pan_holder_type": ["pan", "company_type"],
                "gstin_format": ["gstin"], "ifsc_format": ["ifsc"], "pan_matches": ["pan", "pan_date"],
                "gstin_contains_pan": ["pan", "gstin"], "gstin_matches": ["gstin"],
                "bank_details_match": ["account_number", "ifsc"], "names_match": ["legal_name"],
                "ownership": ["owners"]}
COMPANY_TYPES = ["proprietorship", "partnership", "llp", "private_limited", "public_limited"]
ROLES = ["manufacturer", "dealer", "service_provider", "subcontractor"]
MAX_OWNERS = 8


def waiting_key(vendor: dict) -> str:
    """Who has to act next. An email that is not sent yet is always the reviewer's job."""
    if vendor.get("unsent"):
        return "reviewer"
    if vendor["needs_vendor"] and vendor["needs_reviewer"]:
        return "both"
    if vendor["needs_vendor"]:
        return "vendor"
    return "reviewer" if vendor["needs_reviewer"] else "nobody"


def status_key(vendor: dict) -> str:
    if vendor["status"] == "approved" and vendor["has_conditions"]:
        return "conditional"
    return vendor["status"]


def blank_values() -> dict:
    values = {name: "" for name in TEXT_FIELDS}
    values.update({name: False for name in FLAGS})
    values.update(directors="", owners=[], custom={})
    return values


def values_from_vendor_form(form: VendorForm) -> dict:
    values = blank_values()
    for name in TEXT_FIELDS:
        value = getattr(form, name) or ""
        values[name] = value.isoformat() if isinstance(value, date) else value
    values.update(no_gst=form.gstin is None, msme=form.msme, handles_data=form.handles_data,
                  directors="\n".join(form.directors), custom=dict(form.custom),
                  owners=[{"name": o.name, "country": o.country, "percent": f"{o.percent:g}"}
                          for o in form.owners])
    return values


def read_owners(rows: list[dict], errors: dict) -> list[dict]:
    owners = []
    for row in rows:
        try:
            percent = float(row["percent"])
        except ValueError:
            percent = -1
        if not row["name"] or not row["country"] or not 0 <= percent <= 100:
            errors["owners"] = "Each owner needs a name, a country and a percentage from 0 to 100."
        else:
            owners.append({"name": row["name"], "country": row["country"], "percent": percent})
    return owners


def read_custom(typed: dict, settings, errors: dict) -> dict:
    """The organisation's own boxes, tidied: id -> value. Empty ones are left out."""
    found = {}
    for box in settings.custom_fields:
        value = typed.get(box.id, "").strip()[:200]
        if not value:
            if box.required:
                errors[box.id] = f"Fill in {box.label}."
            continue
        found[box.id] = value
        if box.kind == "number":
            if as_number(value) is None:
                errors[box.id] = "Enter a number."
        elif box.kind == "date":
            try:
                found[box.id] = date.fromisoformat(value).isoformat()
            except ValueError:
                errors[box.id] = "Enter a date as YYYY-MM-DD."
        elif box.kind == "yes_no" and value not in ("yes", "no"):
            errors[box.id] = "Choose yes or no."
    return found


def build_vendor_form(values: dict, settings) -> tuple[VendorForm | None, dict]:
    """Checks the form is filled in. Whether the values are right is the engine's job."""
    errors = {}
    required = {"legal_name": "Enter the legal name.", "pan": "Enter the PAN.",
                "account_number": "Enter the bank account number.", "ifsc": "Enter the IFSC.",
                "contact_name": "Enter a contact name.", "contact_email": "Enter a contact email."}
    for name, message in required.items():
        if not values[name]:
            errors[name] = message
    choices = {"company_type": COMPANY_TYPES, "role": ROLES, "category": settings.categories}
    for name, allowed in choices.items():
        if values[name] not in allowed:
            errors[name] = "Choose one from the list."
    if values["pan_date"]:
        try:
            date.fromisoformat(values["pan_date"])
        except ValueError:
            errors["pan_date"] = "Enter a date."
    if values["contact_email"] and "@" not in values["contact_email"]:
        errors["contact_email"] = "Enter an email address."
    if values["company_type"] == "proprietorship" and not values["owner_name"]:
        errors["owner_name"] = "Enter the proprietor's name."
    if not values["no_gst"] and not values["gstin"]:
        errors["gstin"] = "Enter the GSTIN, or tick that the vendor is not registered for GST."
    # a box the organisation switched off is neither checked nor kept
    owners = read_owners(values["owners"], errors) if settings.ask_owners else []
    custom = read_custom(values["custom"], settings, errors)
    if errors:
        return None, errors

    data = {name: values[name] for name in TEXT_FIELDS}
    data.update(
        custom=custom,
        owner_name=values["owner_name"] or None,
        pan_date=values["pan_date"] or None,
        gstin=None if values["no_gst"] else values["gstin"],
        staff_relationship=values["staff_relationship"] or None,
        msme=values["msme"], handles_data=values["handles_data"], owners=owners,
        directors=[line.strip() for line in values["directors"].splitlines()
                   if line.strip() and settings.ask_directors])
    return VendorForm.model_validate(data), {}


def requirements(values: dict, settings) -> dict[str, dict]:
    """Which files this vendor is asked for, using the engine's own rule logic."""
    draft = VendorForm.model_construct(
        company_type=values["company_type"], role=values["role"], category=values["category"],
        msme=values["msme"], handles_data=values["handles_data"],
        gstin=None if values["no_gst"] else "registered")
    context = Context(draft, [], settings, [], [], date.today())
    needed = {rule.type: {"state": rule.missing} for rule in required_rules(context)}
    if settings.checks.ownership.enabled:
        needed.setdefault("ownership_declaration", {"state": "optional"})
        needed.setdefault("competent_authority_registration", {"state": "optional"})
    for added in settings.custom_documents:
        needed[added.id] = {"state": "fix" if added.required else "optional"}
    return needed


async def read_upload(upload, declared_type: str) -> tuple[dict | None, str]:
    """Saves one file if it is a PDF, JPG or PNG. A picture is kept as a one-page PDF.

    Returns (document, error).
    """
    filename = Path(upload.filename.replace("\\", "/")).name[:120]
    data = await upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return None, f"{filename} is larger than 10 MB. Upload a smaller file."
    # the name proves nothing, so the first bytes decide what the file is
    if pictures.is_picture(data):
        try:
            # in a thread: decoding a large photo takes a moment
            data = await run_in_threadpool(pictures.to_pdf, data)
        except pictures.PictureProblem as problem:
            return None, f"{filename}: {problem}"
    elif not data.startswith(pictures.PDF_START):
        return None, f"{filename} cannot be used. {pictures.ASK_FOR}"
    pages = limits.page_count(data)
    # a file that cannot be opened at all is left for the reading step to report
    if pages is not None and pages > limits.MAX_PAGES:
        return None, f"{filename} has {pages} pages. At most {limits.MAX_PAGES} are accepted."
    return store.save_upload(data, declared_type, filename, ".pdf"), ""


def things_to_fix(vendor_id: int) -> tuple[list[str], list[str], list]:
    """(file slots, form fields, results) the vendor has to act on."""
    run = store.latest_run(vendor_id)
    results = store.list_checks(run["id"]) if run else []
    items = for_vendor(results) + open_results(results, "condition")
    slots, fields = [], []
    for result in items:
        fields += CHECK_FIELDS.get(result.check_id, [])
        if result.custom_field:
            fields.append(result.custom_field)
        if result.check_id == "ownership":
            slots += ["ownership_declaration", "competent_authority_registration"]
        elif result.document:
            slots.append(result.document)
    return list(dict.fromkeys(slots)), list(dict.fromkeys(fields)), items


def current_files(submission: dict) -> dict:
    return {slot_of(ReadDocument(declared_type=d["declared_type"], filename="", sha256="")): d
            for d in submission["documents"]}


def approved_email(vendor: dict) -> dict | None:
    """The email about the latest run, once a reviewer has approved it. Until then the
    vendor is told nothing: an unsent draft only means "being reviewed"."""
    if vendor["status"] == "processing":
        return None
    email = store.email_for_run(store.latest_run(vendor["id"])["id"])
    return email if email and email["state"] == "sent" else None


def items_to_show(vendor: dict) -> list:
    """What the vendor is asked to do, shown as soon as the checks are done (the email waits for
    a reviewer, this list does not). Nothing while checking and nothing once rejected."""
    if vendor["status"] in ("rejected", "processing"):
        return []
    return things_to_fix(vendor["id"])[2]
