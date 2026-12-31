"""The decision rules (PLAN.md section 2)."""

from dataclasses import dataclass

from app.models import CheckResult


@dataclass
class Verdict:
    status: str  # "approved", "pending" or "rejected"
    needs_vendor: bool
    needs_reviewer: bool
    conditions: list[str]
    summary: str


def open_results(results: list[CheckResult], outcome: str) -> list[CheckResult]:
    """Failed checks with this outcome that a reviewer has not cleared."""
    return [r for r in results
            if r.status == "failed" and r.outcome == outcome and r.cleared_by is None]


def for_vendor(results: list[CheckResult]) -> list[CheckResult]:
    """Open problems the vendor can act on: every fix, and each hold that asks them for something.

    Secret holds (blacklist links, duplicates, staff, our own failed reading) never have a request.
    """
    holds = [r for r in open_results(results, "hold") if r.vendor_request]
    return open_results(results, "fix") + holds


def items(number: int) -> str:
    return "1 item" if number == 1 else f"{number} items"


def decide(results: list[CheckResult]) -> Verdict:
    if open_results(results, "reject"):
        return Verdict("rejected", False, False, [], "Rejected")

    holds = open_results(results, "hold")
    fixes = for_vendor(results)  # includes holds the vendor can put right
    conditions = [r.vendor_request for r in open_results(results, "condition")]

    # Second line of defence: a required document that was uploaded but cannot be
    # used must never end in approval, even if no open hold or fix is left.
    unusable = [r for r in results
                if r.check_id == "required_documents" and r.status == "skipped"]
    if unusable and not (holds or fixes):
        return Verdict("pending", False, True, conditions, "Pending: a required document cannot be used")

    if holds or fixes:
        parts = []
        if fixes:
            parts.append(f"{items(len(fixes))} for the vendor to correct")
        if holds:
            parts.append(f"{items(len(holds))} for a reviewer")
        return Verdict("pending", bool(fixes), bool(holds), conditions, "Pending: " + " and ".join(parts))

    if conditions:
        return Verdict("approved", False, False, conditions, "Approved with conditions")
    return Verdict("approved", False, False, [], "Approved")


def deciding_rule(results: list[CheckResult]) -> str:
    """Which of the rules above settled it, in words, for the audit trail."""
    def titles(found):
        return ", ".join(dict.fromkeys(r.title for r in found))

    rejecting = open_results(results, "reject")
    if rejecting:
        return f"A check whose failure means rejection failed: {titles(rejecting)}."
    open_problems = open_results(results, "hold") + open_results(results, "fix")
    if open_problems:
        return f"A problem is still open, so it cannot be approved: {titles(open_problems)}."
    if any(r.check_id == "required_documents" and r.status == "skipped" for r in results):
        return "A required document cannot be used, so it cannot be approved."
    conditions = open_results(results, "condition")
    if conditions:
        return f"Nothing blocks approval, but conditions remain: {titles(conditions)}."
    return "Every check passed, was not needed, or was cleared by a reviewer, so it is approved."
