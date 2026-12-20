"""Verified facts: the only ticket information a reply draft may state.

Facts come exclusively from a ticket whose customer email matches the
sender (identity verified) plus what the customer wrote themselves. Each
boolean answers one question a draft might want to assert, for example
"may I say the refund was processed?". The guardrails use the same object,
so the generator and the checker cannot disagree about what is supported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from ..models import CLOSED_TICKET_STATUSES, Email, ExtractedInfo, Ticket, TicketMatch

ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
PENDING_ITEM_RE = re.compile(
    r"\b(?:requested|asked (?:customer )?for)\s+(?P<item>[^.;]+)", re.IGNORECASE
)
SHIPPED_RE = re.compile(r"\bshipped (?:on )?(?P<date>\d{4}-\d{2}-\d{2})", re.IGNORECASE)


@dataclass
class VerifiedFacts:
    ticket: Ticket | None = None
    refund_processed: bool = False
    refund_processed_date: str | None = None
    refund_approved: bool = False
    refund_approved_date: str | None = None
    refund_pending_decision: bool = False
    refund_rejected: bool = False
    refund_amount: Decimal | None = None
    resolution_confirmed: bool = False
    customer_confirms_resolved: bool = False
    known_issue: bool = False
    no_eta: bool = False
    shipping_delay: bool = False
    shipped_date: str | None = None
    tracking_sent: bool = False
    packed_awaiting_carrier: bool = False
    escalated_specialist: bool = False
    verification_sent: bool = False
    outstanding_request: str | None = None
    allowed_tokens: set[str] = field(default_factory=set)
    used: list[str] = field(default_factory=list)

    def use(self, fact: str) -> None:
        if fact not in self.used:
            self.used.append(fact)


def money_token(value: Decimal) -> str:
    return f"${value:.2f}"


def _note_date(note: str, keyword: str) -> str | None:
    match = re.search(rf"\b{keyword}\b[^.]*?(\d{{4}}-\d{{2}}-\d{{2}})", note, re.IGNORECASE)
    return match.group(1) if match else None


def build_facts(email: Email, extracted: ExtractedInfo, match: TicketMatch) -> VerifiedFacts:
    facts = VerifiedFacts()
    facts.customer_confirms_resolved = "confirms_resolved" in extracted.claims

    # Anything the customer wrote may be repeated back to them.
    tokens: set[str] = (
        set(extracted.ticket_ids) | set(extracted.order_ids) | set(extracted.invoice_ids)
    )
    tokens |= {money_token(a) for a in extracted.amounts}
    tokens |= set(ISO_DATE_RE.findall(email.body))
    facts.allowed_tokens = tokens

    if match.ticket is None or not match.identity_verified:
        return facts

    ticket = match.ticket
    facts.ticket = ticket
    note = ticket.last_agent_note or ""
    tokens.add(ticket.ticket_id)
    if ticket.order_id:
        tokens.add(ticket.order_id)
    tokens |= set(ISO_DATE_RE.findall(note))
    tokens |= {f"${m}" for m in re.findall(r"\$(\d+(?:\.\d{2})?)", note)}
    if ticket.refund_amount is not None:
        tokens.add(money_token(ticket.refund_amount))
        facts.refund_amount = ticket.refund_amount

    facts.refund_processed = ticket.refund_status == "processed"
    facts.refund_processed_date = _note_date(note, "processed") if facts.refund_processed else None
    facts.refund_approved = ticket.refund_status == "approved"
    facts.refund_approved_date = _note_date(note, "approved") if facts.refund_approved else None
    facts.refund_pending_decision = ticket.refund_status in {"requested", "under_review"}
    facts.refund_rejected = ticket.refund_status == "rejected"
    facts.resolution_confirmed = (
        ticket.status in CLOSED_TICKET_STATUSES and facts.customer_confirms_resolved
    )

    lowered = note.lower()
    facts.known_issue = "known issue" in lowered
    facts.no_eta = bool(
        re.search(r"no fix (?:date|eta)|not yet provided|no (?:new )?(?:eta|estimate)", lowered)
    )
    facts.shipping_delay = "delay" in lowered and "carrier" in lowered
    shipped = SHIPPED_RE.search(note)
    facts.shipped_date = shipped.group("date") if shipped else None
    facts.tracking_sent = "tracking" in lowered and ("emailed" in lowered or "sent" in lowered)
    facts.packed_awaiting_carrier = "packed" in lowered and "carrier" in lowered
    facts.escalated_specialist = "tier 2" in lowered or "escalated to" in lowered
    facts.verification_sent = "verification email sent" in lowered
    if ticket.status == "pending_customer":
        pending = PENDING_ITEM_RE.search(note)
        item = pending.group("item").strip() if pending else "the information we requested"
        # Internal notes explain *why* ("... to verify ownership before 2FA reset"); keep only *what*.
        facts.outstanding_request = re.split(r"\s+(?:to|before|so|for)\s+", item, maxsplit=1)[0]
    return facts
