"""Domain model shared by every pipeline stage.

The objects here are plain dataclasses with no behaviour beyond small derived
properties, so each stage (loading, validation, matching, classification,
priority, reply generation, review, output) can be developed and tested in
isolation and communicates only through these types.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class Category(StrEnum):
    BILLING = "billing"
    REFUND = "refund"
    TECHNICAL = "technical"
    ACCOUNT_ACCESS = "account_access"
    ORDER_STATUS = "order_status"
    GENERAL_ENQUIRY = "general_enquiry"
    COMPLAINT = "complaint"
    OTHER = "other"

    @property
    def label(self) -> str:
        return CATEGORY_LABELS[self]


CATEGORY_LABELS: dict[Category, str] = {
    Category.BILLING: "Billing and payments",
    Category.REFUND: "Refund requests",
    Category.TECHNICAL: "Technical problems",
    Category.ACCOUNT_ACCESS: "Account access",
    Category.ORDER_STATUS: "Order or service status",
    Category.GENERAL_ENQUIRY: "General enquiries",
    Category.COMPLAINT: "Complaints",
    Category.OTHER: "Other",
}


class Priority(StrEnum):
    URGENT = "URGENT"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"

    @property
    def rank(self) -> int:
        return {"URGENT": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}[self.value]


class ReviewStatus(StrEnum):
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    ESCALATE = "ESCALATE"


class RiskFlag(StrEnum):
    SECURITY = "security"
    LEGAL = "legal"
    PRIVACY_REQUEST = "privacy_request"
    PRODUCT_SAFETY = "product_safety"
    FINANCIAL_DISPUTE = "financial_dispute"
    REPUTATIONAL = "reputational"
    STAFF_COMPLAINT = "staff_complaint"
    CHURN_RISK = "churn_risk"


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class MatchMethod(StrEnum):
    TICKET_ID = "ticket_id"
    ORDER_ID = "order_id"
    CUSTOMER_EMAIL = "customer_email"
    NONE = "none"


class FindingKind(StrEnum):
    MISSING = "missing"
    CONFLICT = "conflict"


class ReasonLevel(StrEnum):
    ESCALATE = "escalate"
    HUMAN = "human"
    INFO = "info"


OPEN_TICKET_STATUSES = frozenset({"open", "in_progress", "pending_customer", "escalated"})
CLOSED_TICKET_STATUSES = frozenset({"resolved", "closed"})
KNOWN_TICKET_STATUSES = OPEN_TICKET_STATUSES | CLOSED_TICKET_STATUSES
KNOWN_REFUND_STATUSES = frozenset(
    {"none", "requested", "under_review", "approved", "processed", "rejected"}
)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Issue:
    """A data-quality problem found while loading or validating input."""

    code: str
    message: str
    severity: Severity
    field: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity.value,
            "field": self.field,
        }


@dataclass
class Email:
    position: int  # 1-based position in the source inbox
    record_id: str  # unique id for this processing result
    message_id: str | None
    thread_id: str | None
    received_at: datetime | None
    received_at_raw: str | None
    sender_name: str | None
    sender_email: str | None
    to: str | None
    subject: str
    body: str
    attachments: list[str] = field(default_factory=list)
    duplicate_of: str | None = None
    issues: list[Issue] = field(default_factory=list)

    @property
    def has_errors(self) -> bool:
        return any(i.severity is Severity.ERROR for i in self.issues)

    @property
    def sender_first_name(self) -> str | None:
        if not self.sender_name:
            return None
        first = self.sender_name.strip().split()[0].strip(".,")
        # Initials such as "J." are not a usable first name.
        if len(first) <= 1 or not first.isalpha() and not first.replace("'", "").isalpha():
            return None
        return first


@dataclass
class Ticket:
    ticket_id: str
    customer_name: str | None
    customer_email: str | None
    order_id: str | None
    product: str | None
    category: str | None
    status: str
    priority: str | None
    subject: str | None
    created_at: datetime | None
    updated_at: datetime | None
    assigned_team: str | None
    refund_status: str
    refund_amount: Decimal | None
    last_agent_note: str | None
    source_row: int

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_TICKET_STATUSES

    @property
    def customer_first_name(self) -> str | None:
        if not self.customer_name:
            return None
        return self.customer_name.split()[0]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "customer_name": self.customer_name,
            "customer_email": self.customer_email,
            "order_id": self.order_id,
            "product": self.product,
            "category": self.category,
            "status": self.status,
            "priority": self.priority,
            "subject": self.subject,
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
            "assigned_team": self.assigned_team,
            "refund_status": self.refund_status,
            "refund_amount": _money(self.refund_amount),
            "last_agent_note": self.last_agent_note,
            "source_row": self.source_row,
        }


# ---------------------------------------------------------------------------
# Stage outputs
# ---------------------------------------------------------------------------


@dataclass
class ExtractedInfo:
    new_content: str  # body with quoted history and signatures removed
    ticket_ids: list[str] = field(default_factory=list)
    order_ids: list[str] = field(default_factory=list)
    invoice_ids: list[str] = field(default_factory=list)
    amounts: list[Decimal] = field(default_factory=list)
    error_codes: list[str] = field(default_factory=list)
    firmware_versions: list[str] = field(default_factory=list)
    serial_numbers: list[str] = field(default_factory=list)
    products: list[str] = field(default_factory=list)
    mentioned_emails: list[str] = field(default_factory=list)
    plan_mentions: list[str] = field(default_factory=list)
    claimed_plan: str | None = None  # the plan the customer says they are on
    claims: list[str] = field(default_factory=list)
    language: str = "en"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_ids": self.ticket_ids,
            "order_ids": self.order_ids,
            "invoice_ids": self.invoice_ids,
            "amounts": [_money(a) for a in self.amounts],
            "error_codes": self.error_codes,
            "firmware_versions": self.firmware_versions,
            "serial_numbers": self.serial_numbers,
            "products": self.products,
            "mentioned_emails": self.mentioned_emails,
            "plan_mentions": self.plan_mentions,
            "claimed_plan": self.claimed_plan,
            "claims": self.claims,
            "language": self.language,
        }


@dataclass
class TicketMatch:
    ticket: Ticket | None
    method: MatchMethod
    confidence: float
    identity_verified: bool = False
    candidates: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def matched(self) -> bool:
        return self.ticket is not None

    @property
    def ambiguous(self) -> bool:
        return self.ticket is None and len(self.candidates) > 1

    def to_dict(self, include_ticket: bool = True) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket.ticket_id if self.ticket else None,
            "method": self.method.value,
            "confidence": round(self.confidence, 2),
            "identity_verified": self.identity_verified,
            "candidates": self.candidates,
            "notes": self.notes,
            "ticket": self.ticket.to_dict() if (self.ticket and include_ticket) else None,
        }


@dataclass
class Classification:
    category: Category
    confidence: float
    secondary: list[Category] = field(default_factory=list)
    scores: dict[str, float] = field(default_factory=dict)
    signals: list[str] = field(default_factory=list)
    is_promotional: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category.value,
            "category_label": self.category.label,
            "confidence": round(self.confidence, 2),
            "secondary": [c.value for c in self.secondary],
            "scores": {k: round(v, 2) for k, v in self.scores.items()},
            "signals": self.signals,
            "is_promotional": self.is_promotional,
        }


@dataclass(frozen=True)
class RiskSignal:
    flag: RiskFlag
    weight: int
    evidence: str

    def to_dict(self) -> dict[str, Any]:
        return {"flag": self.flag.value, "weight": self.weight, "evidence": self.evidence}


@dataclass
class RiskAssessment:
    signals: list[RiskSignal] = field(default_factory=list)
    sentiment: str = "neutral"  # negative | neutral | positive

    @property
    def flags(self) -> list[RiskFlag]:
        seen: list[RiskFlag] = []
        for s in self.signals:
            if s.flag not in seen:
                seen.append(s.flag)
        return seen

    def has(self, flag: RiskFlag) -> bool:
        return any(s.flag is flag for s in self.signals)

    def weight(self, flag: RiskFlag) -> int:
        return max((s.weight for s in self.signals if s.flag is flag), default=0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "flags": [f.value for f in self.flags],
            "sentiment": self.sentiment,
            "signals": [s.to_dict() for s in self.signals],
        }


@dataclass
class PriorityAssessment:
    priority: Priority
    score: int
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"priority": self.priority.value, "score": self.score, "reasons": self.reasons}


@dataclass(frozen=True)
class Finding:
    kind: FindingKind
    code: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind.value, "code": self.code, "message": self.message}


@dataclass
class ReplyDraft:
    subject: str
    body: str
    generator: str  # "template" or "llm:<provider>"
    reply_recommended: bool = True
    placeholders: list[str] = field(default_factory=list)
    guardrail_flags: list[str] = field(default_factory=list)
    facts_used: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "body": self.body,
            "generator": self.generator,
            "reply_recommended": self.reply_recommended,
            "placeholders": self.placeholders,
            "guardrail_flags": self.guardrail_flags,
            "facts_used": self.facts_used,
            "auto_send": False,
        }


@dataclass(frozen=True)
class ReviewReason:
    level: ReasonLevel
    code: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"level": self.level.value, "code": self.code, "message": self.message}


@dataclass
class ReviewDecision:
    status: ReviewStatus
    reasons: list[ReviewReason] = field(default_factory=list)
    escalation_teams: list[str] = field(default_factory=list)

    @property
    def explanation(self) -> str:
        blocking = [r for r in self.reasons if r.level is not ReasonLevel.INFO]
        if not blocking:
            return "No risk factors detected. Draft is ready for a standard agent review before sending."
        return " ".join(r.message for r in blocking)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "explanation": self.explanation,
            "escalation_teams": self.escalation_teams,
            "reasons": [r.to_dict() for r in self.reasons],
        }


@dataclass
class ProcessedEmail:
    email: Email
    extracted: ExtractedInfo
    match: TicketMatch
    classification: Classification
    risk: RiskAssessment
    priority: PriorityAssessment
    findings: list[Finding]
    reply: ReplyDraft
    review: ReviewDecision
    processing_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        e = self.email
        return {
            "record_id": e.record_id,
            "position": e.position,
            "message_id": e.message_id,
            "thread_id": e.thread_id,
            "received_at": _iso(e.received_at) or e.received_at_raw,
            "sender": {"name": e.sender_name, "email": e.sender_email},
            "subject": e.subject,
            "body": e.body,
            "attachments": e.attachments,
            "duplicate_of": e.duplicate_of,
            "validation_issues": [i.to_dict() for i in e.issues],
            "extracted": self.extracted.to_dict(),
            "classification": self.classification.to_dict(),
            "risk": self.risk.to_dict(),
            "priority": self.priority.to_dict(),
            "ticket_match": self.match.to_dict(),
            "findings": [f.to_dict() for f in self.findings],
            "suggested_reply": self.reply.to_dict(),
            "review": self.review.to_dict(),
            "processing_error": self.processing_error,
        }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _money(value: Decimal | None) -> str | None:
    return f"{value:.2f}" if value is not None else None
