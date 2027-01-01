"""Load and check the per-organisation YAML files in settings/."""

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.models import CUSTOM_ID, CompanyType, DocType, Role

SETTINGS_DIR = Path(__file__).resolve().parent.parent / "settings"

# Every organisation must ask for these, exactly this way. Dropping one would
# silently switch off the core checks that read it.
BASE_DOCUMENTS = {
    "pan_card": {"always": True},
    "bank_proof": {"always": True},
    "gst_certificate": {"has_gst": True},
}

OPTIONAL_CHECKS = ["certificate_fits_work", "ownership", "staff_relationship"]

MAX_CUSTOM_DOCUMENTS = 10
MAX_CUSTOM_FIELDS = 20
DEFAULT_SECTION = "Additional details"
MAX_CATEGORIES = 20
MAX_SECTOR = 60
MAX_NAME = 80


class SettingsError(ValueError):
    """A settings file is missing or wrong."""


class Strict(BaseModel):
    # forbid: a misspelt key must be an error. strict: "yes" must not turn into True.
    model_config = ConfigDict(extra="forbid", strict=True)


class When(Strict):
    """All the keys that are given must be true for the rule to apply."""

    always: Literal[True] | None = None
    category: list[str] | None = None
    role: list[Role] | None = None
    company_type: list[CompanyType] | None = None
    msme: bool | None = None
    handles_data: bool | None = None
    has_gst: bool | None = None

    @model_validator(mode="after")
    def needs_a_key(self):
        if not self.model_dump(exclude_none=True):
            raise ValueError("'when' needs at least one key")
        return self


class DocumentRule(Strict):
    type: DocType | Literal["bank_proof"]
    when: When
    expiry_warn_days: int | None = Field(default=None, ge=0)
    missing: Literal["fix", "condition"] = "fix"
    condition: str | None = None


class CertificateCheck(Strict):
    enabled: bool = False
    accepted: dict[str, list[str]] = {}  # category -> accepted standards


class OwnershipCheck(Strict):
    enabled: bool = False
    max_percent: float = Field(default=25, ge=0, le=100)
    countries: list[str] = []


class StaffCheck(Strict):
    enabled: bool = False


class Checks(Strict):
    certificate_fits_work: CertificateCheck = CertificateCheck()
    ownership: OwnershipCheck = OwnershipCheck()
    staff_relationship: StaffCheck = StaffCheck()

    @model_validator(mode="before")
    @classmethod
    def only_optional_checks(cls, data):
        for name in data or {}:
            if name not in OPTIONAL_CHECKS:
                raise ValueError(
                    f"'{name}' is not an optional check. Core checks are always on and cannot be "
                    f"disabled or configured here. Optional checks: {', '.join(OPTIONAL_CHECKS)}"
                )
        return data or {}


# What an organisation adds itself in the form builder. check_custom_lists (below) checks them.

class CustomDocument(Strict):
    id: str
    label: str
    required: bool = False


class CustomField(Strict):
    id: str
    label: str
    kind: Literal["text", "number", "date", "yes_no"] = "text"
    required: bool = False
    section: str = DEFAULT_SECTION
    match_document: str | None = None  # the document the value is checked against
    match_label: str | None = None  # what is printed beside the value there


class OrgSettings(Strict):
    id: str
    name: str
    sector: str
    categories: list[str]
    documents: list[DocumentRule]
    checks: Checks = Checks()
    bank_proof_accepts: list[Literal["bank_letter", "cancelled_cheque"]] = ["bank_letter", "cancelled_cheque"]
    custom_documents: list[CustomDocument] = []
    custom_fields: list[CustomField] = []  # in the order they are shown
    ask_directors: bool = True  # "Directors or partners" on the vendor form
    ask_owners: bool = True
    open_categories: list[str] = []  # anyone may apply in these; every other category needs an invite

    @model_validator(mode="after")
    def rules_make_sense(self):
        for category in self.open_categories:
            if category not in self.categories:
                raise ValueError(f"'{category}' cannot be open: it is not one of the categories")
        if not self.bank_proof_accepts or len(set(self.bank_proof_accepts)) != len(self.bank_proof_accepts):
            raise ValueError("choose at least one kind of bank proof, each once")
        check_document_rules(self.documents, self.categories)
        check_optional_checks(self.checks, self.categories)
        check_custom_lists(self)
        if self.checks.ownership.enabled and not self.ask_owners:
            raise ValueError("The ownership check needs the Owners box. Keep Owners on in the form "
                             "builder, or switch the ownership check off in settings.")
        return self


def check_document_rules(rules, categories):
    types = [rule.type for rule in rules]
    if len(types) != len(set(types)):
        raise ValueError("a document type is listed twice")
    for rule in rules:
        if rule.type in ("bank_letter", "cancelled_cheque"):
            raise ValueError("use 'bank_proof' instead of bank_letter or cancelled_cheque")
        for category in rule.when.category or []:
            if category not in categories:
                raise ValueError(f"unknown category '{category}' in the rule for {rule.type}")
    by_type = {rule.type: rule for rule in rules}
    for doc_type, when in BASE_DOCUMENTS.items():
        rule = by_type.get(doc_type)
        if rule is None or rule.when.model_dump(exclude_none=True) != when or rule.missing != "fix":
            raise ValueError(
                f"core document '{doc_type}' must be listed with when: {when} and cannot be optional"
            )


def check_optional_checks(checks, categories):
    for category in checks.certificate_fits_work.accepted:
        if category not in categories:
            raise ValueError(f"unknown category '{category}' in certificate_fits_work")
    if checks.certificate_fits_work.enabled and not checks.certificate_fits_work.accepted:
        raise ValueError("certificate_fits_work is enabled but 'accepted' is empty")
    if checks.ownership.enabled and not checks.ownership.countries:
        raise ValueError("ownership is enabled but 'countries' is empty")


def read_categories(text: str) -> list[str]:
    """One category per line, as typed -> the id style: 'Bread & cakes' -> 'bread_cakes'."""
    categories = []
    for line in filter(None, (line.strip() for line in text.splitlines())):
        category = re.sub(r"[^a-z0-9]+", "_", line.lower()).strip("_")[:40]
        if not category:
            raise SettingsError(f"The category '{line[:40]}' needs some letters (a to z) or digits.")
        if category in categories:
            raise SettingsError(f"The category '{line[:40]}' is listed twice.")
        categories.append(category)
    if len(categories) > MAX_CATEGORIES:
        raise SettingsError(f"At most {MAX_CATEGORIES} categories.")
    return categories


def check_nothing_uses_removed(rules: list[DocumentRule], checks: Checks, categories: list[str]):
    """A category cannot be removed while a document rule or a check still names it."""
    used = {}  # category -> what uses it
    for rule in rules:
        for category in rule.when.category or []:
            used.setdefault(category, []).append(f"the {rule.type.replace('_', ' ')} rule")
    for category in checks.certificate_fits_work.accepted:
        used.setdefault(category, []).append("the certificate check")
    problems = [f"'{category.replace('_', ' ')}' is used by {' and '.join(what)}"
                for category, what in used.items() if category not in categories]
    if problems:
        raise SettingsError(f"These categories cannot be left out: {'; '.join(problems)}.")


def matchable_documents(settings) -> list[str]:
    """The standard documents this organisation asks for, which a box can be checked against."""
    types = [rule.type for rule in settings.documents]
    if settings.checks.ownership.enabled:
        types += ["ownership_declaration", "competent_authority_registration"]
    return list(dict.fromkeys(types))


def check_custom_lists(settings):
    documents, boxes = settings.custom_documents, settings.custom_fields
    if len(documents) > MAX_CUSTOM_DOCUMENTS:
        raise ValueError(f"You can add at most {MAX_CUSTOM_DOCUMENTS} documents.")
    if len(boxes) > MAX_CUSTOM_FIELDS:
        raise ValueError(f"You can add at most {MAX_CUSTOM_FIELDS} boxes.")
    ids = [item.id for item in [*documents, *boxes]]
    if len(ids) != len(set(ids)) or not all(re.fullmatch(CUSTOM_ID, i) for i in ids):
        raise ValueError("Every added box and document needs its own id.")
    for kind, items in (("document", documents), ("box", boxes)):
        seen = set()
        for number, item in enumerate(items, start=1):
            if not item.label.strip() or len(item.label) > 80:
                raise ValueError(f"Give {kind} {number} a name of 1 to 80 characters.")
            if item.label.strip().casefold() in seen:
                raise ValueError(f"Two {'documents' if kind == 'document' else 'boxes'} are called "
                                 f"'{item.label}'. Give each its own name.")
            seen.add(item.label.strip().casefold())
    allowed = matchable_documents(settings) + [document.id for document in documents]
    for box in boxes:
        name = f"Box '{box.label}'"
        if not box.section.strip() or len(box.section) > 60:
            raise ValueError(f"{name}: the section needs 1 to 60 characters.")
        if (box.match_document is None) != (box.match_label is None):
            raise ValueError(f"{name}: to check it against a document, choose the document AND type "
                             "the label printed there. Otherwise leave both empty.")
        if box.match_document is None:
            continue
        if box.kind == "yes_no":
            raise ValueError(f"{name}: a yes/no box cannot be checked against a document.")
        if len(box.match_label) > 80 or not any(c.isalnum() for c in box.match_label):
            raise ValueError(f"{name}: the printed label needs 1 to 80 characters, "
                             "with at least one letter or digit.")
        if box.match_document not in allowed:
            raise ValueError(f"{name} is checked against a document this organisation does not ask for "
                             f"({box.match_document.replace('_', ' ')}). Ask for that document, or change "
                             "the box in the form builder.")


def parse_settings(data) -> OrgSettings:
    try:
        return OrgSettings.model_validate(data)
    except ValidationError as error:
        raise SettingsError(str(error)) from error


def load_settings(org_id: str, folder: Path = SETTINGS_DIR) -> OrgSettings:
    # the id comes from a web request later, so it must not be able to name other files
    if not re.fullmatch(r"[a-z0-9_]+", org_id):
        raise SettingsError(f"bad organisation id: {org_id!r}")
    path = Path(folder) / f"{org_id}.yaml"
    if not path.exists():
        raise SettingsError(f"no settings file for organisation '{org_id}'")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        settings = parse_settings(data)
    except (yaml.YAMLError, SettingsError) as error:
        raise SettingsError(f"{path.name}: {error}") from error
    if settings.id != org_id:
        raise SettingsError(f"{path.name}: id is '{settings.id}' but the file is named '{org_id}'")
    return settings


def list_organisations(folder: Path = SETTINGS_DIR) -> list[OrgSettings]:
    return [load_settings(path.stem, folder) for path in sorted(Path(folder).glob("*.yaml"))]


ONLY_ORG: str | None = "hospital"  # this site serves this one organisation only (None: any, for tests)
