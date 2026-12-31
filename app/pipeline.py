"""Runs the 8 stages of PLAN.md section 2 in a background thread and records each one.

The screens only ever read what is recorded here, so the progress shown is real.
"""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from app import audit, engine, mailer, messages, reader, store, writer
from app.audit import AI, SYSTEM, Actor
from app.checks import DOCUMENT_NAMES, document_names, slot_of
from app.decide import deciding_rule
from app.models import Clearance, Decision, ReadDocument, VendorForm

STAGES = [
    "Intake",
    "Read documents",
    "Check: is it there?",
    "Check: is it valid?",
    "Check: does it match?",
    "Check: is it restricted?",
    "Decide",
    "Communicate",
]
# which form values each check looks at, for the audit trail
FORM_FIELDS = {
    "pan_format": ["pan"], "pan_holder_type": ["pan", "company_type"], "gstin_format": ["gstin"],
    "ifsc_format": ["ifsc"], "pan_matches": ["pan"], "gstin_contains_pan": ["pan", "gstin"],
    "gstin_matches": ["gstin"], "bank_details_match": ["account_number", "ifsc"],
    "bank_name_matches": ["legal_name", "owner_name"], "names_match": ["legal_name", "owner_name"],
    "blacklist_pan": ["pan"], "blacklist_link": ["account_number", "directors"],
    "duplicate_vendor": ["pan", "account_number", "directors"], "ownership": ["owners"],
    "staff_relationship": ["staff_relationship"]}
KIND_STAGE = {"there": 3, "valid": 4, "match": 5, "restricted": 6}
PARALLEL_READS = 4

log = logging.getLogger(__name__)
start_lock = threading.Lock()  # so two clicks cannot start two runs for one vendor
threads: dict[int, threading.Thread] = {}


class NotAllowed(Exception):
    """The action cannot be done now. The message is shown to the person."""


# ---------- what a person can ask for ----------

def submit_new(org_id: str, form: VendorForm, document_ids: list[str], sample_id: str | None = None,
               source: Actor = SYSTEM, reference: str = "") -> tuple[int, int]:
    with start_lock:
        replaced = store.archive_sample(org_id, sample_id) if sample_id else []
        vendor_id = store.create_vendor(org_id, form, sample_id, reference)
        for old_id in replaced:
            audit.record("archived", f"Archived: the same demo sample was loaded again as "
                         f"{store.vendor_code(vendor_id)}", source, vendor_id=old_id)
        submission_id = store.add_submission(vendor_id, form, document_ids)
        record_submission(vendor_id, form, document_ids, source, "Application", reference)
        return vendor_id, launch(vendor_id, submission_id, "First submission")


def record_submission(vendor_id: int, form: VendorForm, document_ids: list[str], source: Actor,
                      name: str, reference: str = ""):
    how = f" {source.how}" if source.how else ""
    given = {"form": form.model_dump(), "reference": reference} if reference else {"form": form.model_dump()}
    audit.record("submission", f"{name} from {form.legal_name} received{how}", source,
                 vendor_id=vendor_id, given=given,
                 result={"vendor": store.vendor_code(vendor_id), "files": len(document_ids)})
    names = document_names(store.get_settings(store.get_vendor(vendor_id)["org_id"]))
    for document_id in document_ids:
        document = store.get_document(document_id)
        kind = names.get(document["declared_type"], "another document")
        audit.record("file", f"File received as {kind}: {document['filename']}", source,
                     vendor_id=vendor_id,
                     given={"file name": document["filename"], "uploaded as": kind},
                     result={"sha256": document["sha256"]})


def resubmit(vendor_id: int, form: VendorForm, document_ids: list[str], source: Actor = SYSTEM) -> int:
    with start_lock:
        check_open(vendor_id)
        submission_id = store.add_submission(vendor_id, form, document_ids)
        store.update_vendor(vendor_id, legal_name=form.legal_name, pan=form.pan.strip().upper())
        record_submission(vendor_id, form, document_ids, source, "Corrected application")
        return launch(vendor_id, submission_id, "Vendor resubmitted")


def read_again(vendor_id: int, who: str = "") -> int:
    """Same files again. Failed readings are never reused, so they are retried."""
    with start_lock:
        check_open(vendor_id)
        audit.record("run_again", f"{who or 'Somebody'} asked for the checks to be run again",
                     audit.staff(who), vendor_id=vendor_id)
        return launch(vendor_id, store.latest_submission(vendor_id)["id"], "Run again")


def can_clear(result) -> bool:
    # a document_readable hold means our reading failed: there is nothing to approve, only retry
    return (result.status == "failed" and result.outcome == "hold"
            and result.cleared_by is None and result.check_id != "document_readable")


def clear_hold(vendor_id: int, run_id: int, position: int, reason: str, who: str = "") -> int:
    reason = require_reason(reason)
    with start_lock:
        check_open(vendor_id)
        latest = store.latest_run(vendor_id)
        if latest["id"] != run_id or latest["state"] != "done":
            raise NotAllowed("This result is out of date. Look at the latest run and try again.")
        results = store.list_checks(run_id)
        if not 0 <= position < len(results) or not can_clear(results[position]):
            raise NotAllowed("This item cannot be cleared.")
        result = results[position]
        store.add_clearance(vendor_id, Clearance(
            check_id=result.check_id, document=result.document,
            evidence=result.evidence, reason=reason))
        store.add_action(vendor_id, run_id, "Cleared a hold", result.title, reason, who)
        audit.record("cleared", f"{who or 'A reviewer'} cleared the hold \"{result.title}\"",
                     audit.staff(who), vendor_id=vendor_id, run_id=run_id,
                     given={"the problem": result.reason, "compared": result.evidence},
                     result={"reviewer's reason": reason})
        return launch(vendor_id, latest["submission_id"], "Reviewer cleared a hold")


def reject(vendor_id: int, reason: str, who: str = ""):
    reason = require_reason(reason)
    with start_lock:
        vendor = check_open(vendor_id)
        form = store.latest_submission(vendor_id)["form"]
        organisation = store.get_settings(vendor["org_id"]).name
        message = messages.rejection_message(form, organisation)
        run_id = store.latest_run(vendor_id)["id"]
        store.add_action(vendor_id, run_id, "Rejected the vendor", "", reason, who)
        audit.record("rejected", f"{who or 'A reviewer'} rejected the application",
                     audit.staff(who), vendor_id=vendor_id, run_id=run_id,
                     result={"reviewer's reason (internal)": reason})
        save_draft(vendor_id, run_id, form, writer.fixed_email(organisation, message))
        store.update_vendor(vendor_id, status="rejected", needs_vendor=0, needs_reviewer=0,
                            has_conditions=0, summary="Rejected by a reviewer",
                            main_reason=f"Rejected by a reviewer: {reason}", rejection_message=message)


def save_draft(vendor_id: int, run_id: int, form: VendorForm, email):
    store.add_email(vendor_id, run_id, form.contact_email, email.subject, email.body,
                    email.source, email.note)
    record_draft(vendor_id, run_id, email)


def record_draft(vendor_id: int, run_id: int, email):
    call = dict(email.ai_call)
    if call:
        answered = "answer" in call
        accepted = call.get("accepted_by_our_checks")
        title = ("The AI drafted the email and our checks accepted it" if accepted
                 else "The AI drafted the email but our checks refused it" if answered
                 else "The AI could not draft the email")
        asked = {key: call.pop(key) for key in ("purpose", "model", "prompt_version", "sent")}
        audit.record("ai_draft", title, AI, vendor_id=vendor_id, run_id=run_id,
                     given=asked, result={"success": answered, **call})
    written_by = "the AI" if email.source == "ai" else "code, with fixed wording"
    audit.record("draft", f"Email drafted by {written_by}. It waits in the outbox for approval",
                 vendor_id=vendor_id, run_id=run_id,
                 result={"subject": email.subject, "message": email.body, "note": email.note})


def draft_again(vendor_id: int, who: str = ""):
    """A fresh draft for the latest result. The decision itself is not touched."""
    run = store.latest_run(vendor_id)
    vendor = check_open(vendor_id)
    if run is None or not run["decision_json"]:
        raise NotAllowed("There is no result to write about yet. Run the checks again.")
    form = store.get_submission(run["submission_id"])["form"]
    organisation = store.get_settings(vendor["org_id"]).name
    # the AI is asked outside the lock, so other people are not kept waiting
    email = writer.draft_email(form, organisation, Decision.model_validate_json(run["decision_json"]))
    with start_lock:
        check_open(vendor_id)
        if store.latest_run(vendor_id)["id"] != run["id"]:
            raise NotAllowed("A newer run has started. Look at the latest result.")
        audit.record("draft_again", f"{who or 'A reviewer'} asked for a new draft", audit.staff(who),
                     vendor_id=vendor_id, run_id=run["id"])
        save_draft(vendor_id, run["id"], form, email)


def send_email(email_id: int, vendor_id: int, subject: str, body: str, who: str = ""):
    """A reviewer's "Approve and send"."""
    subject = " ".join(subject.split())[:200]  # one line: a subject must not add email headers
    body = body.replace("\r\n", "\n").strip()[:10000]
    if not subject or not body:
        raise NotAllowed("The email needs a subject and a message.")
    email = store.get_email(email_id)
    if email is None or email["vendor_id"] != vendor_id:
        raise NotAllowed("There is no such draft.")
    if store.get_vendor(vendor_id)["archived"]:
        raise NotAllowed("This vendor was archived, so nothing more is sent.")
    if not store.mark_sent(email_id, subject, body):
        if store.get_email(email_id)["state"] == "sent":
            return  # a second click: it has already gone, once
        raise NotAllowed("This draft is out of date. Look at the latest one.")
    mailer.send(email["recipient"], subject, body)
    store.add_action(vendor_id, email["run_id"], "Approved and sent the email", subject, "", who)
    record_sending(email, subject, body, who)


def record_sending(email: dict, subject: str, body: str, who: str):
    ids = {"vendor_id": email["vendor_id"], "run_id": email["run_id"]}
    reviewer = who or "A reviewer"
    if (subject, body) != (email["original_subject"], email["original_body"]):
        audit.record("edited", f"{reviewer} edited the draft before approving it", audit.staff(who),
                     given={"subject": email["original_subject"], "message": email["original_body"]},
                     result={"subject": subject, "message": body}, **ids)
    audit.record("approved", f"{reviewer} approved the email", audit.staff(who), **ids)
    audit.record("sent", "Email recorded as sent. No email left the app (demo outbox)",
                 given={"to": email["recipient"], "subject": subject, "message": body},
                 result={"delivered outside the app": False}, **ids)


def require_reason(reason: str) -> str:
    reason = (reason or "").strip()
    if not reason:
        raise NotAllowed("Write a reason first.")
    return reason[:500]


def check_open(vendor_id: int) -> dict:
    """The vendor exists, is not closed, and has nothing running."""
    vendor = store.get_vendor(vendor_id)
    if vendor is None:
        raise NotAllowed("Vendor not found.")
    if vendor["archived"]:
        raise NotAllowed("This vendor was archived when its demo sample was loaded again.")
    if vendor["status"] == "rejected":
        raise NotAllowed("This vendor was rejected, so the application is closed.")
    latest = store.latest_run(vendor_id)
    if latest and latest["state"] == "running":
        raise NotAllowed("A run is already in progress for this vendor.")
    return vendor


# ---------- running ----------

def launch(vendor_id: int, submission_id: int, trigger: str) -> int:
    run_id = store.create_run(vendor_id, submission_id, trigger, STAGES)
    store.replace_drafts(vendor_id)  # an older draft may no longer be true
    store.update_vendor(vendor_id, status="processing", needs_vendor=0, needs_reviewer=0,
                        has_conditions=0, summary="Processing", main_reason="")
    thread = threading.Thread(target=execute_run, args=(run_id,), daemon=True)
    threads[run_id] = thread
    thread.start()
    return run_id


def wait(run_id: int, seconds: float = 30):
    """For tests: block until a run has finished."""
    if run_id in threads:
        threads[run_id].join(seconds)


def execute_run(run_id: int):
    try:
        run_stages(run_id)
    except Exception:
        # details go to the server console only; a person sees a plain message
        log.exception("Run %s failed", run_id)
        stop_run(run_id, "error", "Something went wrong while processing. A reviewer needs to look, "
                                  "or the run can be started again.")


def stop_run(run_id: int, state: str, message: str):
    """A run that did not finish is never an approval: it waits for a reviewer."""
    for stage in store.list_stages(run_id):
        if stage["status"] == "running":
            store.finish_stage(run_id, stage["number"], message, status="failed")
    vendor_id = store.get_run(run_id)["vendor_id"]
    audit.record("run_failed", message, vendor_id=vendor_id, run_id=run_id,
                 result={"outcome": "Pending: a reviewer has to look"})
    store.record_result(run_id, status="pending", needs_vendor=0, needs_reviewer=1,
                        has_conditions=0, summary="Processing did not finish", main_reason=message)
    store.update_run(run_id, state=state, error=message, finished_at=store.now())


def recover_interrupted():
    """A run still marked running at startup was cut off by a restart."""
    for run in store.running_runs():
        stop_run(run["id"], "interrupted", "Processing was interrupted by a restart. Run it again.")


def run_stages(run_id: int):
    run = store.get_run(run_id)
    vendor = store.get_vendor(run["vendor_id"])

    store.start_stage(run_id, 1)
    submission = store.get_submission(run["submission_id"])
    settings = store.get_settings(vendor["org_id"])
    store.update_run(run_id, settings_json=settings.model_dump_json(exclude_none=True))
    for document in submission["documents"]:
        store.add_run_document(run_id, document["id"])
    audit.record("run_started", f"Checks started ({run['trigger'].lower()}) with the rules of {settings.name}",
                 vendor_id=vendor["id"], run_id=run_id,
                 given={"settings": settings.model_dump(exclude_none=True)})
    store.finish_stage(run_id, 1, f"Form and {plural(len(submission['documents']), 'file')} saved. "
                                  f"Settings for {settings.name} loaded.")

    if submission["form"].category not in settings.categories:
        stop_run(run_id, "error", "The category on this application is no longer offered. "
                                  "Resubmit it with one of the current categories.")
        return

    store.start_stage(run_id, 2)
    readings = read_documents(run_id, vendor["id"], submission["documents"], settings)
    store.finish_stage(run_id, 2, reading_summary(readings))

    arguments = dict(
        form=submission["form"], documents=readings, settings=settings,
        blacklist=store.list_blacklist(),
        existing_vendors=store.existing_vendors(vendor["org_id"], excluding=vendor["id"]),
        clearances=store.list_clearances(vendor["id"]), today=date.today())
    run_the_checks(run_id, arguments)
    record_checks(vendor["id"], run_id, submission["form"], readings)

    store.start_stage(run_id, 7)
    decision = engine.evaluate(**arguments)
    record_decision(vendor["id"], run_id, decision)
    store.finish_stage(run_id, 7, decision.summary)

    store.start_stage(run_id, 8)
    email = writer.draft_email(submission["form"], settings.name, decision)  # never raises
    store.update_run(run_id, decision_json=decision.model_dump_json())
    save_draft(vendor["id"], run_id, submission["form"], email)
    record_outcome(run_id, decision)
    written_by = "the AI" if email.source == "ai" else "code, with fixed wording"
    store.finish_stage(run_id, 8, f"Email drafted by {written_by}. It awaits a reviewer's approval.")
    # last of all: while a run is "running", nothing else can be started for this vendor
    store.update_run(run_id, state="done", finished_at=store.now())


def record_checks(vendor_id: int, run_id: int, form: VendorForm, readings):
    """One event per check: what was compared and what came of it."""
    for result in store.list_checks(run_id):
        given = {"compared": result.evidence}
        fields = {name: getattr(form, name) for name in FORM_FIELDS.get(result.check_id, [])}
        if fields:
            given["from the form"] = fields
        documents = {r.filename: r.fields.model_dump(mode="json", exclude_none=True)
                     for r in readings if result.document and slot_of(r) == result.document and r.fields}
        if documents:
            given["read from the documents"] = documents
        state = {"passed": "Passed", "skipped": "Not needed", "failed": "Failed"}[result.status]
        if result.cleared_by:
            state = "Cleared by a reviewer"
        where = (f" ({result.document_label or DOCUMENT_NAMES.get(result.document, 'bank proof')})"
                 if result.document else "")
        audit.record("check", f"{state}: {result.title}{where}", vendor_id=vendor_id, run_id=run_id,
                     given=given,
                     result={"result": result.status, "if failed": result.outcome, "why": result.reason,
                             "told to the vendor": result.vendor_problem,
                             "asked of the vendor": result.vendor_request,
                             "cleared because": result.cleared_by})


def record_decision(vendor_id: int, run_id: int, decision: Decision):
    words = {"approved": "Approved", "pending": "Pending", "rejected": "Rejected"}[decision.status]
    if decision.status == "approved" and decision.conditions:
        words = "Approved with conditions"
    title = decision.summary if decision.summary.startswith(words) else f"{words}. {decision.summary}"
    audit.record("decision", f"Decision: {title}", vendor_id=vendor_id, run_id=run_id,
                 given={"checks": len(decision.checks),
                        "failed": [r.title for r in decision.checks if r.status == "failed"]},
                 result={"status": decision.status, "rule applied": deciding_rule(decision.checks),
                         "waiting for the vendor": decision.needs_vendor,
                         "waiting for a reviewer": decision.needs_reviewer,
                         "conditions": decision.conditions})


def plural(number: int, word: str) -> str:
    return f"{number} {word}" if number == 1 else f"{number} {word}s"


def read_documents(run_id: int, vendor_id: int, documents: list[dict], settings):
    if not documents:
        return []
    with ThreadPoolExecutor(max_workers=PARALLEL_READS) as pool:
        # map keeps the order of the documents and re-raises any error here
        return list(pool.map(lambda document: read_one(run_id, vendor_id, document, settings), documents))


def wanted_from(document: dict, settings) -> dict:
    """What to look for on this file because of what the organisation added to its form."""
    slot = slot_of(ReadDocument(declared_type=document["declared_type"], filename="", sha256=""))
    wanted = {}
    labels = [box.match_label for box in settings.custom_fields if box.match_document == slot]
    if labels:
        wanted["labels"] = list(dict.fromkeys(labels))
    for added in settings.custom_documents:
        if added.id == slot:
            wanted["title"] = added.label
    return wanted


def read_one(run_id: int, vendor_id: int, document: dict, settings):
    wanted = wanted_from(document, settings)
    earlier = store.find_reading(vendor_id, document["sha256"], document["declared_type"], **wanted)
    if earlier:
        reading = earlier.model_copy(update={"filename": document["filename"], "reused": True})
        saved = "not read again" if reader.reads_locally() else "no AI call"
        audit.record("reading_reused", f"{document['filename']} is unchanged, so its earlier reading "
                     f"was used ({saved})", vendor_id=vendor_id, run_id=run_id,
                     given={"sha256": document["sha256"]})
        store.update_run_document(run_id, document["id"], "done",
                                  "Unchanged, earlier reading used", reading)
        return reading

    store.update_run_document(run_id, document["id"], "reading", "Reading")
    reader.tell_when_retrying(
        lambda message: store.update_run_document(run_id, document["id"], "reading", message))
    started = time.monotonic()
    reading = reader.read_document(store.document_path(document), document["declared_type"], **wanted)
    seconds = round(time.monotonic() - started, 1)
    # show the name the person uploaded, not the one we made up on disk
    reading = reading.model_copy(update={"filename": document["filename"], "sha256": document["sha256"]})
    record_reading(vendor_id, run_id, document, reading, seconds,
                   document_names(settings).get(document["declared_type"], "another document"))
    if reading.error:
        store.update_run_document(run_id, document["id"], "failed", reading.error, reading)
    else:
        store.update_run_document(run_id, document["id"], "done", "Read", reading)
    return reading


def record_reading(vendor_id: int, run_id: int, document: dict, reading, seconds: float,
                   kind: str):
    name = document["filename"]
    who = "OCR" if reader.reads_locally() else "The AI"
    title = f"{who} could not read {name}" if reading.error else f"{who} read {name}"
    output = {"success": not reading.error, "seconds": seconds}
    if reading.error:
        output["error"] = reading.error
    if reading.fields:
        output["read"] = reading.fields.model_dump(mode="json", exclude_none=True)
    audit.record("ai_read", title, AI, vendor_id=vendor_id, run_id=run_id,
                 given={"purpose": "read one document", "model": reader.model_name(),
                        "rules_version" if reader.reads_locally() else "prompt_version": reader.version(),
                        "file": name,
                        "sha256": document["sha256"],
                        "uploaded as": kind},
                 result=output)


def reading_summary(readings) -> str:
    reused = sum(1 for r in readings if r.reused)
    failed = sum(1 for r in readings if r.error)
    parts = [f"{plural(len(readings) - reused - failed, 'document')} read"]
    if reused:
        parts.append(f"{reused} reused")
    if failed:
        parts.append(f"{failed} could not be read")
    return ", ".join(parts) + "."


def run_the_checks(run_id: int, arguments: dict):
    """Stages 3 to 6: save each result as the engine produces it."""
    number = 3
    store.start_stage(run_id, number)
    in_stage = []
    for position, result in enumerate(engine.run_checks(**arguments)):
        while KIND_STAGE[result.kind] > number:
            store.finish_stage(run_id, number, check_summary(in_stage))
            number, in_stage = number + 1, []
            store.start_stage(run_id, number)
        store.add_check(run_id, position, result)
        in_stage.append(result)
    store.finish_stage(run_id, number, check_summary(in_stage))


def check_summary(results) -> str:
    counts = {status: sum(1 for r in results if r.status == status)
              for status in ("passed", "failed", "skipped")}
    return ", ".join(f"{count} {status}" for status, count in counts.items() if count) or "Nothing to check."


def main_reason(decision: Decision) -> str:
    """The most serious open problem, for the dashboard."""
    for outcome in ("reject", "hold", "fix", "condition"):
        for result in decision.checks:
            if result.status == "failed" and result.outcome == outcome and result.cleared_by is None:
                if result.check_id == "required_documents":
                    return f"Missing: {result.document_label or DOCUMENT_NAMES[result.document]}"
                return f"{result.title}: {result.reason}"
    return ""


def record_outcome(run_id: int, decision: Decision):
    store.record_result(
        run_id, status=decision.status, needs_vendor=int(decision.needs_vendor),
        needs_reviewer=int(decision.needs_reviewer), has_conditions=int(bool(decision.conditions)),
        summary=decision.summary, main_reason=main_reason(decision))
