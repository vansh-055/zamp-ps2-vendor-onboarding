"""The API for organisations that have their own vendor form. Version 1, under /api/v1.

Each request carries the organisation's key: "Authorization: Bearer <key>". The key is
checked in auth.py before anything here runs, and opens only that organisation's vendors.
Submissions go through the same validation, limits and pipeline as the web form.
"""

import json

from fastapi import FastAPI, HTTPException, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from starlette.datastructures import UploadFile

from app import audit, auth, intake, limits, pipeline, store
from app.checks import document_names, is_custom, slot_of
from app.models import DocType, ReadDocument

TEXT_KEYS = intake.TEXT_FIELDS
FLAG_KEYS = ["msme", "handles_data"]
ALLOWED_KEYS = TEXT_KEYS + FLAG_KEYS + ["directors", "owners", "reference", "custom"]


class BadRequest(Exception):
    """Something is wrong with what was sent. `errors` maps a field name to what to fix."""

    def __init__(self, errors: dict[str, str]):
        self.errors = errors


def organisation(request: Request):
    return store.get_settings(request.state.api_org)


def own_vendor(request: Request, vendor_id: int) -> dict:
    vendor = store.get_vendor(vendor_id)
    # another organisation's vendor looks exactly like one that does not exist
    if vendor is None or vendor["org_id"] != request.state.api_org:
        raise HTTPException(404, "There is no such vendor.")
    return vendor


# ---------- reading what was sent ----------

async def read_parts(request: Request) -> tuple[dict, dict]:
    """(the JSON in the `data` part, file part name -> upload)."""
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise BadRequest({"data": "Send multipart/form-data with a `data` part and the files (PDF, JPG or PNG)."})
    added = [document.id for document in organisation(request).custom_documents]
    form = await request.form(max_files=limits.MAX_FILES + len(added), max_fields=5)
    data, files, errors = {}, {}, {}
    for name, part in form.multi_items():
        if name == "data" and isinstance(part, str):
            try:
                data = json.loads(part)
            except ValueError:
                errors["data"] = "This is not valid JSON."
        elif name in [*DocType.__args__, *added] and isinstance(part, UploadFile) and name not in files:
            files[name] = part
        else:
            errors[name] = "Unknown or repeated part. Files are named by document type or added document id."
    if not isinstance(data, dict):
        errors["data"] = "This must be a JSON object."
    if errors:
        raise BadRequest(errors)
    return data, files


def apply_custom(values: dict, sent, settings, errors: dict):
    """The organisation's own boxes: {"custom": {id: value}}. Ids left out keep their value."""
    if not isinstance(sent, dict):
        errors["custom"] = "This must be an object of box id and value."
        return
    ids = [box.id for box in settings.custom_fields]
    for name, value in sent.items():
        if name not in ids:
            errors[f"custom.{name[:60]}"] = "Unknown box."
        elif value is None:
            values["custom"][name] = ""
        elif isinstance(value, bool):
            values["custom"][name] = "yes" if value else "no"
        elif isinstance(value, (str, int, float)):
            values["custom"][name] = str(value).strip()[:200]
        else:
            errors[f"custom.{name}"] = "This must be text, a number or true or false."


def apply_data(values: dict, data: dict, settings) -> dict:
    """Puts the JSON fields into the same shape the web form produces."""
    errors = {name: "Unknown field." for name in data if name not in ALLOWED_KEYS}
    for name in TEXT_KEYS:
        if name in data:
            if data[name] is None or isinstance(data[name], str):
                values[name] = (data[name] or "").strip()[:200]
            else:
                errors[name] = "This must be text."
    for name in FLAG_KEYS:
        if name in data:
            if isinstance(data[name], bool):
                values[name] = data[name]
            else:
                errors[name] = "This must be true or false."
    if "gstin" in data:
        values["no_gst"] = not values["gstin"]
    if "directors" in data and settings.ask_directors:
        names = data["directors"]
        if isinstance(names, list) and all(isinstance(n, str) for n in names):
            values["directors"] = "\n".join(names)[:2000]
        else:
            errors["directors"] = "This must be a list of names."
    if "owners" in data and settings.ask_owners:
        try:
            values["owners"] = [{"name": str(o["name"]).strip(), "country": str(o["country"]),
                                 "percent": str(o["percent"])} for o in data["owners"]]
        except (KeyError, TypeError):
            errors["owners"] = "This must be a list of {name, country, percent}."
    if "custom" in data:
        apply_custom(values, data["custom"], settings, errors)
    if errors:
        raise BadRequest(errors)
    return values


async def check_all(values: dict, settings, files: dict, attached: dict):
    """Validates the fields and saves the files, reporting everything wrong at once."""
    form, errors = intake.build_vendor_form(values, settings)
    if "bank_letter" in files and "cancelled_cheque" in files:
        errors["cancelled_cheque"] = "Send one bank proof, not both kinds."
    for name, upload in files.items():
        document, error = await intake.read_upload(upload, name)
        if error:
            errors[name] = error
        else:
            attached[slot_of(ReadDocument(declared_type=name, filename="", sha256=""))] = document
    if errors:
        raise BadRequest(errors)
    return form, attached


# ---------- answering ----------

def source(request: Request) -> audit.Actor:
    return audit.Actor(f"API key of {organisation(request).name}", "api", "through the API")


def accepted(request: Request, vendor_id: int) -> dict:
    vendor = store.get_vendor(vendor_id)
    return {"id": vendor_id, "reference": vendor["reference"] or None,
            "status_url": auth.external_url(request, f"/api/v1/vendors/{vendor_id}"),
            "private_link": auth.external_url(request, f"/v/{store.vendor_token(vendor_id)}")}


async def once(request: Request, endpoint: str, act):
    """With an Idempotency-Key header, the same request sent twice acts only once."""
    if not limits.allow_submission(auth.client_address(request)):
        raise HTTPException(429, "Too many submissions from your address. Try again in an hour.")
    key = request.headers.get("idempotency-key", "").strip()
    if not key:
        return JSONResponse(await act(), status_code=202)
    if len(key) > 200:
        raise BadRequest({"Idempotency-Key": "At most 200 characters."})
    org_id = request.state.api_org
    earlier = store.claim_request(org_id, endpoint, key)
    if earlier is not None:
        if earlier["response"] is None:
            raise HTTPException(409, "The first request with this Idempotency-Key is still being handled.")
        return JSONResponse(json.loads(earlier["response"]), status_code=202)
    try:
        answer = await act()
    except BaseException:
        store.release_request(org_id, endpoint, key)  # nothing was made, so it may be tried again
        raise
    store.finish_request(org_id, endpoint, key, json.dumps(answer))
    return JSONResponse(answer, status_code=202)


# ---------- the four routes ----------

async def create_vendor(request: Request):
    """Submit a new vendor. The checks run in the background."""
    async def act():
        settings = organisation(request)
        data, files = await read_parts(request)
        values = intake.blank_values()
        values["no_gst"] = True
        apply_data(values, data, settings)
        reference = str(data.get("reference") or "")[:100]
        form, attached = await check_all(values, settings, files, {})
        vendor_id, _ = pipeline.submit_new(settings.id, form, [d["id"] for d in attached.values()],
                                           source=source(request), reference=reference)
        return accepted(request, vendor_id)

    return await once(request, "create", act)


async def resubmit_vendor(request: Request, vendor_id: int):
    """Send corrections. Fields and files you leave out are kept from the last submission."""
    own_vendor(request, vendor_id)

    async def act():
        vendor = own_vendor(request, vendor_id)
        # as on the vendor's private page: nothing to answer until the email is approved
        if vendor["status"] == "rejected" or not intake.approved_email(vendor):
            raise HTTPException(409, "This application cannot be resubmitted now.")
        settings = organisation(request)
        data, files = await read_parts(request)
        submission = store.latest_submission(vendor_id)
        values = apply_data(intake.values_from_vendor_form(submission["form"]), data, settings)
        added = [document.id for document in settings.custom_documents]
        kept = {slot: file for slot, file in intake.current_files(submission).items()
                if not is_custom(slot) or slot in added}  # not for documents since removed
        form, attached = await check_all(values, settings, files, kept)
        pipeline.resubmit(vendor_id, form, [d["id"] for d in attached.values()], source(request))
        return accepted(request, vendor_id)

    return await once(request, f"resubmit {vendor_id}", act)


def vendor_status(request: Request, vendor_id: int):
    """Where an application stands: only what the vendor may be told, plus needs_reviewer."""
    vendor = own_vendor(request, vendor_id)
    approved = intake.approved_email(vendor)
    if vendor["status"] == "processing":
        status, waiting = "processing", "nobody"
    elif not approved:
        status, waiting = "being_reviewed", "reviewer"
    else:
        status = intake.status_key(vendor).replace("conditional", "approved_with_conditions")
        waiting = intake.waiting_key(vendor)
    items = intake.items_to_show(vendor)
    return {
        "id": vendor_id,
        "reference": vendor["reference"] or None,
        "legal_name": vendor["legal_name"],
        "status": status,
        "waiting_on": waiting,
        "needs_reviewer": bool(vendor["needs_reviewer"] or vendor["unsent"]),
        "to_fix": [{"document": r.document, "problem": r.vendor_problem, "fix": r.vendor_request}
                   for r in items if r.outcome != "condition"],
        "conditions": [r.vendor_request for r in items if r.outcome == "condition"],
    }


def requirements(request: Request, company_type: str, role: str, category: str,
                 msme: bool = False, handles_data: bool = False, gst: bool = True):
    """The documents to ask a vendor for, so another site can build its own form."""
    settings = organisation(request)
    choices = {"company_type": (company_type, intake.COMPANY_TYPES), "role": (role, intake.ROLES),
               "category": (category, settings.categories)}
    errors = {name: f"Use one of: {', '.join(allowed)}." for name, (value, allowed) in choices.items()
              if value not in allowed}
    if errors:
        raise BadRequest(errors)
    values = dict(company_type=company_type, role=role, category=category, msme=msme,
                  handles_data=handles_data, no_gst=not gst)
    documents, names = [], document_names(settings)
    for slot, rule in intake.requirements(values, settings).items():
        types = settings.bank_proof_accepts if slot == "bank_proof" else [slot]
        documents.append({"file_part_names": types, "name": names[slot], "state": rule["state"]})
    boxes = [box.model_dump(include={"id", "label", "kind", "required", "section"})
             for box in settings.custom_fields]
    return {"organisation": settings.name, "documents": documents, "boxes": boxes,
            "asks": {"directors": settings.ask_directors, "owners": settings.ask_owners},
            "categories": settings.categories, "company_types": intake.COMPANY_TYPES,
            "roles": intake.ROLES}


# ---------- adding the routes and their documentation ----------

FILE_PARTS = {"content": {"multipart/form-data": {"schema": {"type": "object", "properties": {
    "data": {"type": "string", "description":
             "JSON object. Fields: " + ", ".join(ALLOWED_KEYS) + ". Leave gstin out if not registered. "
             "directors is a list of names; owners a list of {name, country, percent}; "
             "custom maps a box id (see /api/v1/requirements) to its value."},
    **{kind: {"type": "string", "format": "binary", "description": "PDF, JPG or PNG"} for kind in DocType.__args__},
}}}}}
IDEMPOTENCY = {"name": "Idempotency-Key", "in": "header", "required": False, "schema": {"type": "string"},
               "description": "Send the same value to retry safely: the first answer is returned."}


def add_routes(app: FastAPI):
    posting = {"requestBody": FILE_PARTS, "parameters": [IDEMPOTENCY]}
    app.add_api_route("/api/v1/vendors", create_vendor, methods=["POST"], status_code=202,
                      openapi_extra=posting)
    app.add_api_route("/api/v1/vendors/{vendor_id}", vendor_status, methods=["GET"])
    app.add_api_route("/api/v1/vendors/{vendor_id}/resubmit", resubmit_vendor, methods=["POST"],
                      status_code=202, openapi_extra=posting)
    app.add_api_route("/api/v1/requirements", requirements, methods=["GET"])

    def documentation() -> dict:
        """Only the /api/v1 routes: the web pages are not for other programs."""
        routes = [r for r in app.routes if getattr(r, "path", "").startswith("/api/v1/")]
        schema = get_openapi(title="Vendor onboarding API", version="1", routes=routes,
                             description="Send your organisation's key as `Authorization: Bearer <key>`.")
        schema.setdefault("components", {})["securitySchemes"] = {
            "key": {"type": "http", "scheme": "bearer"}}
        schema["security"] = [{"key": []}]
        return schema

    app.openapi = documentation
