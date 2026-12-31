"""Run all the checks, decide, and write the messages. Pure: `today` is passed in."""

from collections.abc import Iterator
from datetime import date

from app.checks import CHECKS, Context
from app.decide import decide
from app.messages import internal_note, vendor_message
from app.models import CheckResult, Clearance, Decision, KnownVendor, ReadDocument, VendorForm
from app.settings import OrgSettings


def apply_clearance(result: CheckResult, clearances: list[Clearance]) -> CheckResult:
    """Only a hold can be cleared, and only while its evidence is exactly the same."""
    # a document nobody has read cannot be waved through; it has to be read again
    if result.check_id == "document_readable":
        return result
    if result.status != "failed" or result.outcome != "hold":
        return result
    for clearance in clearances:
        same = (clearance.check_id == result.check_id
                and clearance.document == result.document
                and clearance.evidence == result.evidence)
        if same and clearance.reason.strip():
            return result.model_copy(update={"cleared_by": clearance.reason})
    return result


def run_checks(form: VendorForm, documents: list[ReadDocument], settings: OrgSettings,
               blacklist: list[KnownVendor], existing_vendors: list[KnownVendor],
               clearances: list[Clearance], today: date) -> Iterator[CheckResult]:
    """Yield results one by one.

    existing_vendors must not include the vendor being evaluated, or it will be
    reported as a duplicate of itself. The caller is responsible for that.

    Raises ValueError (on the first result) if the category is not one of the
    organisation's, because the rules for that category would silently not apply.
    """
    if form.category not in settings.categories:
        raise ValueError(f"unknown category '{form.category}' for {settings.id}; "
                         f"expected one of: {', '.join(settings.categories)}")
    context = Context(form, documents, settings, blacklist, existing_vendors, today)
    for check in CHECKS:
        for result in check(context):
            yield apply_clearance(result, clearances)


def evaluate(form: VendorForm, documents: list[ReadDocument], settings: OrgSettings,
             blacklist: list[KnownVendor], existing_vendors: list[KnownVendor],
             clearances: list[Clearance], today: date) -> Decision:
    results = list(run_checks(form, documents, settings, blacklist, existing_vendors, clearances, today))
    verdict = decide(results)
    return Decision(
        status=verdict.status,
        needs_vendor=verdict.needs_vendor,
        needs_reviewer=verdict.needs_reviewer,
        conditions=verdict.conditions,
        summary=verdict.summary,
        vendor_message=vendor_message(form, settings, verdict, results),
        internal_note=internal_note(form, verdict, results),
        checks=results,
    )
