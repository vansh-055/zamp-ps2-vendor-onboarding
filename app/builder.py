"""The form builder: an organisation's own boxes and documents, as rows of an HTML form.

Works without JavaScript: every button posts the whole form with an `action`, and the
page is drawn again from what was posted. Nothing is checked until Save: that is done
by the settings loader (app/settings.py), the same as for the other settings.
"""

import re

from app import store
from app.checks import DOCUMENT_NAMES
from app.settings import (BASE_DOCUMENTS, DEFAULT_SECTION, MAX_CUSTOM_DOCUMENTS, MAX_CUSTOM_FIELDS,
                          MAX_NAME, MAX_SECTOR, DocumentRule, OrgSettings, SettingsError,
                          check_nothing_uses_removed, list_organisations, load_settings,
                          matchable_documents, parse_settings, read_categories)

KINDS = {"text": "Text", "number": "Number", "date": "Date", "yes_no": "Yes or no"}
MOST = {"box": MAX_CUSTOM_FIELDS, "doc": MAX_CUSTOM_DOCUMENTS}


def blank_box() -> dict:
    return {"id": "", "label": "", "kind": "text", "required": False, "section": DEFAULT_SECTION,
            "match_document": "", "match_label": ""}


def new_start(template_id: str, sector: str, categories_text: str,
              may_copy: bool) -> OrgSettings | None:
    """The first settings of a new organisation. None means "the template file as it is".

    template_id: "blank", a ready-made template, or (for the administrator) one made here.
    Only settings are copied: never vendors, passwords or API keys.
    """
    sector = " ".join(sector.split())
    if len(sector) > MAX_SECTOR:
        raise SettingsError(f"The type of organisation can be at most {MAX_SECTOR} characters.")
    categories = read_categories(categories_text)
    if template_id == "blank":
        if not sector:
            raise SettingsError("Enter the type of organisation.")
        if not categories:
            raise SettingsError("Enter at least one category of work.")
        documents = [{"type": doc_type, "when": BASE_DOCUMENTS[doc_type]}
                     for doc_type in ("pan_card", "gst_certificate", "bank_proof")]
        return parse_settings({"id": "new", "name": "new", "sector": sector,
                               "categories": categories, "documents": documents})
    if template_id in [t.id for t in list_organisations()]:
        if not sector and not categories:
            return None
        source = load_settings(template_id)
    elif may_copy and store.find_custom(template_id):
        source = store.get_settings(template_id)
    else:
        raise SettingsError("Choose a template.")
    if categories:
        check_nothing_uses_removed(source.documents, source.checks, categories)
    data = source.model_dump(exclude_none=True)
    data.update(sector=sector or source.sector, categories=categories or source.categories)
    return parse_settings(data)


def rows_from_settings(settings: OrgSettings) -> tuple[list[dict], list[dict]]:
    boxes = [{**box.model_dump(), "match_document": box.match_document or "",
              "match_label": box.match_label or ""} for box in settings.custom_fields]
    return boxes, [document.model_dump() for document in settings.custom_documents]


def rows_from_request(data) -> tuple[list[dict], list[dict]]:
    """Every row posts every one of its inputs, so the lists line up."""
    def rows(prefix, names):
        columns = [[str(value).strip()[:200] for value in data.getlist(f"{prefix}_{name}")]
                   for name in names]
        return [dict(zip(names, values)) for values in zip(*columns)]

    boxes = rows("box", list(blank_box()))
    documents = rows("doc", ["id", "label", "required"])
    for row in [*boxes, *documents]:
        row["required"] = row["required"] == "yes"
    return boxes, documents


def new_id(label: str, taken: set) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:36] or "item"
    candidate, number = f"custom_{slug}", 2
    while candidate in taken:
        candidate, number = f"custom_{slug}_{number}", number + 1
    return candidate


def give_ids(boxes: list[dict], documents: list[dict], unnamed: bool = False):
    """A row gets its id once, from its first name, and keeps it when the name changes."""
    taken = {row["id"] for row in [*boxes, *documents]}
    for row in [*documents, *boxes]:
        if not row["id"] and (row["label"] or unnamed):
            row["id"] = new_id(row["label"], taken)
            taken.add(row["id"])


def act(action: str, data, boxes: list[dict], documents: list[dict]) -> str:
    """Add, move or remove one row. Returns what is wrong, or ""."""
    if action in ("add_box", "add_document"):
        kind, rows = ("box", boxes) if action == "add_box" else ("doc", documents)
        if len(rows) >= MOST[kind]:
            return f"You can add at most {MOST[kind]} {'boxes' if kind == 'box' else 'documents'}."
        if kind == "box":
            rows.append(blank_box())
        else:
            label = str(data.get("new_document", "")).strip()[:80]
            rows.append({"id": "", "label": label, "required": True})
        return ""
    found = re.fullmatch(r"(up|down|remove)_(box|doc)_(\d{1,3})", action)
    if not found:
        return ""
    move, kind, number = found.group(1), found.group(2), int(found.group(3))
    rows = boxes if kind == "box" else documents
    if number >= len(rows):
        return ""
    if move == "remove":
        del rows[number]
        return ""
    other = number - 1 if move == "up" else number + 1
    if 0 <= other < len(rows):
        rows[number], rows[other] = rows[other], rows[number]
    return ""


def document_choices(settings: OrgSettings, documents: list[dict]) -> dict[str, str]:
    """id -> name of everything a box can be checked against."""
    choices = {}
    for doc_type in matchable_documents(settings):
        name = "bank proof" if doc_type == "bank_proof" else DOCUMENT_NAMES[doc_type]
        choices[doc_type] = name[:1].upper() + name[1:]
    choices.update({row["id"]: row["label"] for row in documents if row["id"] and row["label"]})
    return choices


def template_from_request(data, settings: OrgSettings, document_rows) -> tuple[OrgSettings, str]:
    """(the settings with what the top of the builder says, what is wrong with it).

    Not yet checked as a whole: it is also used to draw the page again. document_rows is
    web.document_rows, which keeps each document's rule and its detailed options.
    """
    if "template_details" not in data:  # a post without the top of the page keeps it as it is
        return settings, ""
    problem = ""
    # the id, login name and links stay; only the name people see changes
    name = " ".join(str(data.get("name", settings.name)).split())
    if not name or len(name) > MAX_NAME:
        problem = f"Enter the organisation's name, in at most {MAX_NAME} characters."
    elif name.lower() in [o.name.lower() for o in store.all_settings() if o.id != settings.id]:
        problem = "There is already an organisation with this name."
    sector = " ".join(str(data.get("sector", "")).split())
    if not sector or len(sector) > MAX_SECTOR:
        problem = problem or f"Enter the type of organisation, in at most {MAX_SECTOR} characters."
    try:
        categories = read_categories(str(data.get("categories", ""))[:2000])
        if not categories:
            raise SettingsError("Enter at least one category of work.")
    except SettingsError as error:
        categories, problem = settings.categories, problem or str(error)
    rules = [DocumentRule.model_validate(row["rule"]) for row in document_rows(settings, categories)
             if row["core"] or f"ask_{row['type']}" in data]
    try:
        check_nothing_uses_removed(rules, settings.checks, categories)
    except SettingsError as error:
        problem = problem or str(error)
    changes = {"name": name, "sector": sector, "categories": categories, "documents": rules,
               "ask_directors": "ask_directors" in data, "ask_owners": "ask_owners" in data,
               "open_categories": [c for c in settings.open_categories if c in categories]}
    return settings.model_copy(update=changes), problem


def to_settings(settings: OrgSettings, boxes: list[dict], documents: list[dict]) -> dict:
    """The organisation's settings with these lists, ready for store.save_settings.

    Rows that were added and never filled in are left out.
    """
    def untouched(row):
        return not (row["id"] or row["label"] or row.get("match_document") or row.get("match_label"))

    boxes = [dict(row) for row in boxes if not untouched(row)]
    documents = [dict(row) for row in documents if not untouched(row)]
    give_ids(boxes, documents, unnamed=True)  # copies, so a failed save leaves the page as typed
    for box in boxes:
        box["section"] = box["section"] or DEFAULT_SECTION
        box["match_document"] = box["match_document"] or None
        box["match_label"] = box["match_label"] or None
    data = settings.model_dump(exclude_none=True)
    data.update(custom_documents=documents, custom_fields=boxes)
    return data
