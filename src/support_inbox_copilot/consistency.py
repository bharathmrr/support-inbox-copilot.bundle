"""Missing and conflicting information detection.

*Missing* findings describe what an agent needs but does not have (no order
number on a delivery question, a pending request the customer has not
answered). Reply drafts turn these into clear questions for the customer.

*Conflict* findings describe disagreements between the email and the records,
or inside the records themselves. They are never "resolved" automatically:
each one routes the email to a human, and the draft avoids stating either
version as fact.
"""

from __future__ import annotations

import re

from .matching import TicketRepository
from .models import (
    CLOSED_TICKET_STATUSES,
    Category,
    Classification,
    Email,
    ExtractedInfo,
    Finding,
    FindingKind,
    TicketMatch,
)

PENDING_REQUEST_RE = re.compile(
    r"\b(?:requested|asked (?:customer )?for|awaiting)\b\s+(?P<item>[^.;]+)", re.IGNORECASE
)
REFUND_CONTEXT_RE = re.compile(
    r"\brefund\b|\bmoney back\b|\bfull amount\b|\bget .{0,15} back\b", re.IGNORECASE
)


def _missing(code: str, message: str) -> Finding:
    return Finding(FindingKind.MISSING, code, message)


def _conflict(code: str, message: str) -> Finding:
    return Finding(FindingKind.CONFLICT, code, message)


def find_issues(
    email: Email,
    extracted: ExtractedInfo,
    classification: Classification,
    match: TicketMatch,
    repository: TicketRepository,
) -> list[Finding]:
    findings: list[Finding] = []
    findings.extend(_ticket_reference_conflicts(extracted, repository))
    ticket = match.ticket

    if ticket is not None:
        if not match.identity_verified:
            findings.append(
                _conflict(
                    "identity_mismatch",
                    f"Sender {email.sender_email or '(unknown)'} does not match the customer email on "
                    f"{ticket.ticket_id}. Verify identity before sharing any ticket details.",
                )
            )
        if ticket.ticket_id in repository.conflicts:
            findings.append(
                _conflict(
                    "conflicting_ticket_records",
                    f"The ticket export has conflicting rows for {ticket.ticket_id}: "
                    + "; ".join(repository.conflicts[ticket.ticket_id]),
                )
            )
        findings.extend(_email_vs_ticket_conflicts(extracted, match))
        findings.extend(_outstanding_requests(email, extracted, match))

    if match.ambiguous:
        findings.append(
            _conflict(
                "ambiguous_ticket_match",
                "Several open tickets could match this email: " + ", ".join(match.candidates),
            )
        )

    findings.extend(_category_requirements(email, extracted, classification, match))
    return findings


def _ticket_reference_conflicts(
    extracted: ExtractedInfo, repository: TicketRepository
) -> list[Finding]:
    return [
        _conflict(
            "ticket_not_found",
            f"Customer references {ticket_id}, which does not exist in the ticket export.",
        )
        for ticket_id in extracted.ticket_ids
        if repository.get(ticket_id) is None
    ]


def _email_vs_ticket_conflicts(extracted: ExtractedInfo, match: TicketMatch) -> list[Finding]:
    ticket = match.ticket
    assert ticket is not None
    findings: list[Finding] = []

    if ticket.order_id and extracted.order_ids and ticket.order_id not in extracted.order_ids:
        findings.append(
            _conflict(
                "order_mismatch",
                f"Email mentions {', '.join(extracted.order_ids)} but {ticket.ticket_id} is for {ticket.order_id}.",
            )
        )

    refund_context = bool(REFUND_CONTEXT_RE.search(extracted.new_content))
    if (
        ticket.refund_amount is not None
        and extracted.amounts
        and refund_context
        and ticket.refund_amount not in extracted.amounts
    ):
        stated = ", ".join(f"${a:.2f}" for a in extracted.amounts)
        findings.append(
            _conflict(
                "amount_mismatch",
                f"Customer expects {stated}; {ticket.ticket_id} records a refund amount of "
                f"${ticket.refund_amount:.2f} ({ticket.refund_status}).",
            )
        )

    if "claims_not_resolved" in extracted.claims and ticket.status in CLOSED_TICKET_STATUSES:
        findings.append(
            _conflict(
                "status_conflict",
                f"{ticket.ticket_id} is marked '{ticket.status}' but the customer says the problem persists.",
            )
        )

    if "claims_refund_promised" in extracted.claims and ticket.refund_status not in {
        "approved",
        "processed",
    }:
        findings.append(
            _conflict(
                "unverified_refund_promise",
                f"Customer says a refund was promised, but {ticket.ticket_id} shows refund status "
                f"'{ticket.refund_status}'. No refund has been approved in the records.",
            )
        )

    product = (ticket.product or "").lower()
    recorded_plan = (
        "annual" if "annual" in product else ("monthly" if "monthly" in product else None)
    )
    if extracted.claimed_plan and recorded_plan and extracted.claimed_plan != recorded_plan:
        findings.append(
            _conflict(
                "plan_mismatch",
                f"Customer says they are on a {extracted.claimed_plan} plan; {ticket.ticket_id} records "
                f"'{ticket.product}'.",
            )
        )
    return findings


def _outstanding_requests(
    email: Email, extracted: ExtractedInfo, match: TicketMatch
) -> list[Finding]:
    ticket = match.ticket
    assert ticket is not None
    if ticket.status != "pending_customer" or not match.identity_verified:
        return []
    supplied = bool(email.attachments) or bool(extracted.invoice_ids)
    if supplied:
        return []
    note = ticket.last_agent_note or ""
    request = PENDING_REQUEST_RE.search(note)
    item = request.group("item").strip() if request else "the information previously requested"
    return [
        _missing(
            "requested_info_outstanding",
            f"{ticket.ticket_id} is waiting on the customer for: {item}. This email does not include it.",
        )
    ]


def _category_requirements(
    email: Email, extracted: ExtractedInfo, classification: Classification, match: TicketMatch
) -> list[Finding]:
    findings: list[Finding] = []
    ticket = match.ticket if match.identity_verified else None
    category = classification.category
    has_order = bool(extracted.order_ids) or bool(ticket and ticket.order_id)
    has_product = bool(extracted.products) or bool(ticket and ticket.product)
    subscription_related = "Brightline Plus" in extracted.products or bool(extracted.plan_mentions)

    if not extracted.new_content.strip():
        findings.append(
            _missing("missing_description", "The email has no body text describing the problem.")
        )
    if category in (Category.ORDER_STATUS,) and not has_order:
        findings.append(
            _missing("missing_order_id", "No order number was provided or found on a ticket.")
        )
    if category is Category.REFUND and not (
        has_order or subscription_related or extracted.invoice_ids
    ):
        findings.append(
            _missing(
                "missing_order_id",
                "Refund request without an order number, invoice or matching ticket.",
            )
        )
    if category in (Category.REFUND, Category.TECHNICAL) and not has_product:
        findings.append(_missing("missing_product", "The product concerned is not identified."))
    sender_unusable = any(
        i.code in ("invalid_sender_email", "missing_sender") for i in email.issues
    )
    if not email.sender_email or sender_unusable:
        findings.append(
            _missing(
                "missing_contact",
                "No valid customer email address; the customer cannot be identified.",
            )
        )
    return findings
