"""Data shapes shared by every part of the app (PLAN.md section 6)."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

CompanyType = Literal["proprietorship", "partnership", "llp", "private_limited", "public_limited"]
Role = Literal["manufacturer", "dealer", "service_provider", "subcontractor"]
DocType = Literal[
    "pan_card", "gst_certificate", "bank_letter", "cancelled_cheque",
    "incorporation_certificate", "partnership_deed", "udyam_certificate", "drug_licence",
    "dealer_authorisation", "factory_licence", "quality_certificate", "ownership_declaration",
    "competent_authority_registration", "nda", "contract", "security_certificate",
    "pf_registration", "esi_registration", "labour_licence", "insurance",
]
# In settings, "bank_proof" means bank_letter or cancelled_cheque.

# The id of a box or document an organisation added itself (app/settings.py).
CUSTOM_ID = r"^custom_[a-z0-9_]{1,40}$"
CustomId = Annotated[str, Field(pattern=CUSTOM_ID)]


class Owner(BaseModel):
    name: str
    country: str
    percent: float


class VendorForm(BaseModel):
    legal_name: str
    owner_name: str | None = None  # owner_name: proprietorships
    company_type: CompanyType
    role: Role
    category: str
    pan: str
    gstin: str | None = None  # None = declares no GST
    account_number: str
    ifsc: str
    pan_date: date | None = None  # date of birth (a person) or incorporation (a firm), as on the PAN card
    contact_name: str
    contact_email: str
    directors: list[str] = []
    owners: list[Owner] = []
    msme: bool = False
    handles_data: bool = False
    staff_relationship: str | None = None
    custom: dict[str, str] = {}  # the organisation's own boxes: id -> typed value


class DocumentFields(BaseModel):
    """What the AI returns, one shape for all documents."""

    seen_type: DocType | Literal["other"]
    readable: bool
    name: str | None = None  # holder, vendor or account holder
    pan: str | None = None
    gstin: str | None = None
    account_number: str | None = None
    ifsc: str | None = None
    document_number: str | None = None
    issuer: str | None = None
    issue_date: date | None = None
    pan_date: date | None = None  # PAN cards only: date of birth, or of incorporation for a firm
    expiry_date: date | None = None
    standard: str | None = None  # e.g. "AS9100"
    stamped: bool | None = None
    signed: bool | None = None
    owners: list[Owner] = []
    notes: str | None = None  # anything unclear
    # Filled by the local rules only. SkipJsonSchema keeps them out of the schema sent to the AI.
    labelled: SkipJsonSchema[dict[str, str | None]] = {}  # printed label -> value found
    title_sought: SkipJsonSchema[str | None] = None  # an added document's own name
    title_seen: SkipJsonSchema[bool | None] = None  # was that name found in its text?


class ReadDocument(BaseModel):
    declared_type: DocType | CustomId
    filename: str
    sha256: str
    fields: DocumentFields | None = None
    error: str | None = None  # exactly one is set
    reused: bool = False


class KnownVendor(BaseModel):
    """Blacklist entry or existing vendor."""

    vendor_id: str
    legal_name: str
    pan: str
    account_number: str | None = None
    directors: list[str] = []
    reason: str | None = None


class CheckResult(BaseModel):
    check_id: str
    title: str
    kind: Literal["there", "valid", "match", "restricted"]
    status: Literal["passed", "failed", "skipped"]
    outcome: Literal["reject", "hold", "fix", "condition"] | None = None  # only when failed
    reason: str  # internal, specific, says what was compared
    vendor_problem: str | None = None  # what we found, in words the vendor may read
    vendor_request: str | None = None  # what the vendor should do about it
    document: DocType | Literal["bank_proof"] | CustomId | None = None
    document_label: str | None = None  # the name of a document the organisation added
    custom_field: str | None = None  # the id of the added box this is about
    evidence: dict[str, str] = {}
    cleared_by: str | None = None  # reviewer's reason


class Clearance(BaseModel):
    check_id: str
    document: str | None
    evidence: dict[str, str]
    reason: str


class Decision(BaseModel):
    status: Literal["approved", "pending", "rejected"]
    needs_vendor: bool
    needs_reviewer: bool
    conditions: list[str]
    summary: str
    vendor_message: str
    internal_note: str
    checks: list[CheckResult]
