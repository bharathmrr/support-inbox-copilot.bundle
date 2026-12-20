"""Data validation: turn raw records into validated domain objects.

Validation never drops an email. A record that cannot be understood still
becomes an ``Email`` (with a synthetic ``record_id``) carrying ERROR issues,
so the pipeline produces a result for every input record and the review
stage routes it to a human. Tickets are different: a ticket row without a
``ticket_id`` cannot be referenced by anything, so it is excluded from the
repository and reported as an issue in the processing summary.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from .models import (
    KNOWN_REFUND_STATUSES,
    KNOWN_TICKET_STATUSES,
    Email,
    Issue,
    Severity,
    Ticket,
)

EMAIL_ADDRESS_RE = re.compile(
    r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$"
)
NAMED_ADDRESS_RE = re.compile(r"^\s*\"?(?P<name>[^\"<]*?)\"?\s*<(?P<email>[^>]+)>\s*$")
MAX_BODY_CHARS = 20_000

# Fields compared when two ticket rows share a ticket_id.
TICKET_COMPARE_FIELDS = (
    "customer_email",
    "order_id",
    "status",
    "refund_status",
    "refund_amount",
    "updated_at",
    "last_agent_note",
)


def is_valid_email_address(value: str | None) -> bool:
    return bool(value) and bool(EMAIL_ADDRESS_RE.match(value.strip()))


def normalise_email(value: str | None) -> str | None:
    return value.strip().lower() if value and value.strip() else None


def parse_timestamp(value: Any) -> datetime | None:
    """Parse ISO-8601 timestamps. Naive timestamps are assumed to be UTC."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# ---------------------------------------------------------------------------
# Emails
# ---------------------------------------------------------------------------


def _parse_sender(raw: Any, issues: list[Issue]) -> tuple[str | None, str | None]:
    name: str | None = None
    address: str | None = None
    if isinstance(raw, dict):
        name = _clean_str(raw.get("name"))
        address = _clean_str(raw.get("email") or raw.get("address"))
    elif isinstance(raw, str):
        match = NAMED_ADDRESS_RE.match(raw)
        if match:
            name = _clean_str(match.group("name"))
            address = _clean_str(match.group("email"))
        else:
            address = _clean_str(raw)
    if address is None:
        issues.append(
            Issue("missing_sender", "Sender email address is missing.", Severity.ERROR, "from")
        )
        return name, None
    if not is_valid_email_address(address):
        issues.append(
            Issue(
                "invalid_sender_email",
                f"Sender address '{address}' is not a valid email address; the customer cannot be "
                "identified or matched to tickets by email.",
                Severity.ERROR,
                "from",
            )
        )
        return name, address
    return name, normalise_email(address)


def parse_email_record(record: Any, position: int) -> Email:
    """Validate one raw inbox record. Never raises; problems become ``Issue`` objects."""
    issues: list[Issue] = []
    fallback_id = f"INVALID-{position:04d}"

    if not isinstance(record, dict):
        issues.append(
            Issue(
                "invalid_record",
                f"Inbox entry #{position} is not an email object (found {type(record).__name__}).",
                Severity.ERROR,
            )
        )
        return Email(
            position=position,
            record_id=fallback_id,
            message_id=None,
            thread_id=None,
            received_at=None,
            received_at_raw=None,
            sender_name=None,
            sender_email=None,
            to=None,
            subject="",
            body="",
            issues=issues,
        )

    message_id = _clean_str(record.get("message_id") or record.get("id"))
    if message_id is None:
        issues.append(
            Issue(
                "missing_message_id",
                f"No message_id; assigned synthetic id {fallback_id}.",
                Severity.WARNING,
                "message_id",
            )
        )

    sender_name, sender_email = _parse_sender(record.get("from", record.get("sender")), issues)

    subject = _clean_str(record.get("subject")) or ""
    if not subject:
        issues.append(
            Issue("missing_subject", "Subject line is empty.", Severity.WARNING, "subject")
        )

    raw_body = record.get("body", record.get("text"))
    body = raw_body.strip() if isinstance(raw_body, str) else ""
    if raw_body is not None and not isinstance(raw_body, str):
        issues.append(Issue("invalid_body", "Body is not text.", Severity.ERROR, "body"))
    elif not body:
        issues.append(
            Issue(
                "empty_body",
                "Email body is empty; intent can only be guessed from the subject line.",
                Severity.ERROR,
                "body",
            )
        )
    if len(body) > MAX_BODY_CHARS:
        issues.append(
            Issue(
                "body_truncated",
                f"Body longer than {MAX_BODY_CHARS} characters; analysis used the first part only.",
                Severity.WARNING,
                "body",
            )
        )
        body = body[:MAX_BODY_CHARS]

    received_raw = record.get("received_at", record.get("date"))
    received_at = parse_timestamp(received_raw)
    if received_at is None:
        issues.append(
            Issue(
                "invalid_timestamp",
                f"received_at value {received_raw!r} is not an ISO-8601 timestamp.",
                Severity.WARNING,
                "received_at",
            )
        )

    attachments_raw = record.get("attachments", [])
    if attachments_raw is None:
        attachments: list[str] = []
    elif isinstance(attachments_raw, list):
        attachments = [str(a) for a in attachments_raw if a]
    else:
        attachments = [str(attachments_raw)]
        issues.append(
            Issue(
                "invalid_attachments",
                "attachments should be a list.",
                Severity.WARNING,
                "attachments",
            )
        )

    return Email(
        position=position,
        record_id=message_id or fallback_id,
        message_id=message_id,
        thread_id=_clean_str(record.get("thread_id")),
        received_at=received_at,
        received_at_raw=received_raw if isinstance(received_raw, str) else None,
        sender_name=sender_name,
        sender_email=sender_email,
        to=_clean_str(record.get("to")),
        subject=subject,
        body=body,
        attachments=attachments,
        issues=issues,
    )


def validate_inbox(records: list[Any]) -> list[Email]:
    """Validate every inbox record and flag duplicate message ids.

    The first occurrence keeps its message_id as record_id; later occurrences
    get ``<message_id>-DUP<n>`` so every processing result has a unique key.
    """
    emails = [parse_email_record(record, i) for i, record in enumerate(records, start=1)]
    first_seen: dict[str, Email] = {}
    dup_counts: dict[str, int] = {}
    for email in emails:
        if not email.message_id:
            continue
        original = first_seen.get(email.message_id)
        if original is None:
            first_seen[email.message_id] = email
            continue
        dup_counts[email.message_id] = dup_counts.get(email.message_id, 0) + 1
        email.record_id = f"{email.message_id}-DUP{dup_counts[email.message_id]}"
        email.duplicate_of = original.record_id
        same_content = (email.subject, email.body, email.sender_email) == (
            original.subject,
            original.body,
            original.sender_email,
        )
        detail = "identical content (likely re-delivery)" if same_content else "different content"
        email.issues.append(
            Issue(
                "duplicate_message_id",
                f"message_id {email.message_id} already seen at inbox position "
                f"{original.position}; {detail}.",
                Severity.WARNING,
                "message_id",
            )
        )
    return emails


# ---------------------------------------------------------------------------
# Tickets
# ---------------------------------------------------------------------------


@dataclass
class TicketValidationResult:
    tickets: list[Ticket] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    # ticket_id -> human readable descriptions of fields that disagree between duplicate rows
    conflicts: dict[str, list[str]] = field(default_factory=dict)
    rows_read: int = 0


def _parse_amount(value: Any) -> Decimal | None:
    text = _clean_str(value)
    if text is None:
        return None
    return Decimal(text.replace("$", "").replace(",", ""))


def parse_ticket_row(row: Any, row_number: int) -> tuple[Ticket | None, list[Issue]]:
    issues: list[Issue] = []
    if not isinstance(row, dict):
        return None, [Issue("invalid_row", "Ticket row is not an object.", Severity.ERROR)]

    ticket_id = _clean_str(row.get("ticket_id"))
    if ticket_id is None:
        return None, [
            Issue(
                "missing_ticket_id",
                "Row has no ticket_id and was excluded.",
                Severity.ERROR,
                "ticket_id",
            )
        ]
    ticket_id = ticket_id.upper()

    customer_email = _clean_str(row.get("customer_email"))
    if customer_email and not is_valid_email_address(customer_email):
        issues.append(
            Issue(
                "invalid_customer_email",
                f"customer_email '{customer_email}' is invalid; ticket cannot be matched by email.",
                Severity.WARNING,
                "customer_email",
            )
        )
        customer_email = None
    else:
        customer_email = normalise_email(customer_email)

    timestamps: dict[str, datetime | None] = {}
    for name in ("created_at", "updated_at"):
        raw = row.get(name)
        timestamps[name] = parse_timestamp(raw)
        if _clean_str(raw) and timestamps[name] is None:
            issues.append(
                Issue(
                    "invalid_timestamp",
                    f"{name} value {raw!r} is not ISO-8601.",
                    Severity.WARNING,
                    name,
                )
            )

    status = (_clean_str(row.get("status")) or "unknown").lower()
    if status not in KNOWN_TICKET_STATUSES:
        issues.append(
            Issue(
                "unknown_status", f"Unknown ticket status '{status}'.", Severity.WARNING, "status"
            )
        )

    refund_status = (_clean_str(row.get("refund_status")) or "none").lower()
    if refund_status not in KNOWN_REFUND_STATUSES:
        issues.append(
            Issue(
                "unknown_refund_status",
                f"Unknown refund_status '{refund_status}'; treated as unverified.",
                Severity.WARNING,
                "refund_status",
            )
        )

    try:
        refund_amount = _parse_amount(row.get("refund_amount"))
    except InvalidOperation:
        issues.append(
            Issue(
                "invalid_refund_amount",
                f"refund_amount {row.get('refund_amount')!r} is not a number.",
                Severity.WARNING,
                "refund_amount",
            )
        )
        refund_amount = None

    order_id = _clean_str(row.get("order_id"))
    ticket = Ticket(
        ticket_id=ticket_id,
        customer_name=_clean_str(row.get("customer_name")),
        customer_email=customer_email,
        order_id=order_id.upper() if order_id else None,
        product=_clean_str(row.get("product")),
        category=(_clean_str(row.get("category")) or "").lower() or None,
        status=status,
        priority=(_clean_str(row.get("priority")) or "").lower() or None,
        subject=_clean_str(row.get("subject")),
        created_at=timestamps["created_at"],
        updated_at=timestamps["updated_at"],
        assigned_team=_clean_str(row.get("assigned_team")),
        refund_status=refund_status,
        refund_amount=refund_amount,
        last_agent_note=_clean_str(row.get("last_agent_note")),
        source_row=row_number,
    )
    return ticket, issues


def validate_tickets(rows: list[Any]) -> TicketValidationResult:
    result = TicketValidationResult(rows_read=len(rows))
    by_id: dict[str, Ticket] = {}
    # CSV row numbers count the header as row 1.
    for row_number, row in enumerate(rows, start=2):
        ticket, issues = parse_ticket_row(row, row_number)
        for issue in issues:
            result.issues.append(
                {
                    "row": row_number,
                    "ticket_id": ticket.ticket_id if ticket else None,
                    **issue.to_dict(),
                }
            )
        if ticket is None:
            continue
        existing = by_id.get(ticket.ticket_id)
        if existing is None:
            by_id[ticket.ticket_id] = ticket
            result.tickets.append(ticket)
            continue
        differences = []
        for name in TICKET_COMPARE_FIELDS:
            a, b = getattr(existing, name), getattr(ticket, name)
            if a != b:
                differences.append(
                    f"{name}: '{a}' (row {existing.source_row}) vs '{b}' (row {row_number})"
                )
        if differences:
            result.conflicts.setdefault(ticket.ticket_id, []).extend(differences)
            result.issues.append(
                {
                    "row": row_number,
                    "ticket_id": ticket.ticket_id,
                    "code": "duplicate_ticket_conflict",
                    "message": f"Duplicate ticket_id {ticket.ticket_id} with conflicting data: "
                    + "; ".join(differences),
                    "severity": Severity.WARNING.value,
                    "field": "ticket_id",
                }
            )
        else:
            result.issues.append(
                {
                    "row": row_number,
                    "ticket_id": ticket.ticket_id,
                    "code": "duplicate_ticket",
                    "message": f"Exact duplicate of ticket {ticket.ticket_id}; ignored.",
                    "severity": Severity.WARNING.value,
                    "field": "ticket_id",
                }
            )
    return result
