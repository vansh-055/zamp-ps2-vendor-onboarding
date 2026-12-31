"""The message to the vendor and the note for the reviewer."""

from app.checks import check_label
from app.decide import Verdict, for_vendor, open_results
from app.models import CheckResult, VendorForm
from app.settings import OrgSettings

# The same words for every kind of hold, so the vendor cannot tell which check raised it.
VERIFYING = "Some of your details are being reviewed by our team. We will contact you if we need anything."


def problems_and_fixes(results: list[CheckResult]) -> list[str]:
    """A numbered list: what we found, and under it what to do."""
    lines = []
    for number, result in enumerate(results, start=1):
        if result.vendor_problem:
            lines += [f"{number}. {result.vendor_problem}", f"   How to fix: {result.vendor_request}"]
        else:  # a result saved before the problem was kept separately
            lines.append(f"{number}. {result.vendor_request}")
    return lines


def subject(organisation: str) -> str:
    return f"Your vendor registration with {organisation}"


def status_sentence(legal_name: str, organisation: str, status: str, has_conditions: bool) -> str:
    """Always written by code, so nothing else can ever tell a vendor they are approved."""
    if status == "rejected":
        return f"We are unable to register {legal_name} as a vendor of {organisation}."
    if status == "approved" and has_conditions:
        return f"{legal_name} is approved as a vendor of {organisation}, with the conditions below."
    if status == "approved":
        return f"{legal_name} is approved as a vendor of {organisation}."
    return f"The registration of {legal_name} with {organisation} is pending."


def under_review(needs_reviewer: bool, results: list[CheckResult]) -> bool:
    """Is a person looking at something we are not going to describe to the vendor?"""
    holds = open_results(results, "hold")
    return needs_reviewer and (not holds or any(not hold.vendor_request for hold in holds))


def letter(contact_name: str, organisation: str, paragraphs: list[list[str]]) -> str:
    lines = [f"Dear {contact_name},"]
    for paragraph in paragraphs:
        lines += [""] + paragraph
    lines += ["", "Regards,", organisation]
    return "\n".join(lines)


def rejection_message(form: VendorForm, organisation: str) -> str:
    # deliberately says nothing about why
    sentence = status_sentence(form.legal_name, organisation, "rejected", False)
    return letter(form.contact_name, organisation, [[sentence]])


def vendor_message(form: VendorForm, settings: OrgSettings, verdict: Verdict,
                   results: list[CheckResult]) -> str:
    """The fixed wording. Built only from the texts meant for the vendor, never from internal reasons."""
    if verdict.status == "rejected":
        return rejection_message(form, settings.name)
    paragraphs = [[status_sentence(form.legal_name, settings.name, verdict.status, bool(verdict.conditions))]]
    fixes = for_vendor(results)
    if fixes:
        paragraphs.append(["Please correct the following and resubmit:"] + problems_and_fixes(fixes))
    conditions = open_results(results, "condition")
    if conditions:
        paragraphs.append(["Conditions:"] + problems_and_fixes(conditions))
    if under_review(verdict.needs_reviewer, results):
        paragraphs.append([VERIFYING])
    return letter(form.contact_name, settings.name, paragraphs)


def describe(result: CheckResult) -> str:
    return f"- {check_label(result)}: {result.reason}"


def internal_note(form: VendorForm, verdict: Verdict, results: list[CheckResult]) -> str:
    lines = [f"{form.legal_name}: {verdict.summary}"]
    sections = [
        ("Reject", open_results(results, "reject")),
        ("Needs a reviewer", open_results(results, "hold")),
        ("Vendor to correct", open_results(results, "fix")),
        ("Conditions", open_results(results, "condition")),
    ]
    for heading, items in sections:
        if items:
            lines += ["", f"{heading}:"] + [describe(r) for r in items]
    cleared = [r for r in results if r.cleared_by]
    if cleared:
        lines += ["", "Cleared by a reviewer:"]
        lines += [f"{describe(r)} (reviewer: {r.cleared_by})" for r in cleared]
    not_run = [r for r in results if r.status == "skipped"]
    if not_run:
        lines += ["", "Skipped (not checked):"] + [describe(r) for r in not_run]
    return "\n".join(lines)
