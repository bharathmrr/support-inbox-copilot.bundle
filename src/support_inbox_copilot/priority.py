"""Priority assessment: an additive, explainable score mapped to four levels.

Score contributions (each one is recorded as a human-readable reason):

* risk flags (security / safety / legal outrank everything)
* explicit urgency language and business impact ("all cameras offline")
* money impact (duplicate or unexpected charges)
* frustration signals (repeat contact, unresolved, negative sentiment)
* category baseline, matched-ticket priority, and ticket age

Thresholds: URGENT >= 80, HIGH >= 40, MEDIUM >= 15, otherwise LOW.
"""

from __future__ import annotations

import re
from datetime import datetime

from .models import (
    Category,
    Classification,
    Email,
    ExtractedInfo,
    Priority,
    PriorityAssessment,
    RiskAssessment,
    TicketMatch,
)

URGENT_THRESHOLD = 80
HIGH_THRESHOLD = 40
MEDIUM_THRESHOLD = 15
STALE_TICKET_DAYS = 7

URGENCY_RE = re.compile(
    r"\burgent(?:ly)?\b|\basap\b|\bimmediately\b|\bas soon as possible\b|\bemergency\b|"
    r"\btoday\b|\bright now\b|\bwithin \d+ hours\b",
    re.IGNORECASE,
)
IMPACT_RULES: list[tuple[re.Pattern[str], int, str]] = [
    (
        re.compile(r"\boutage\b|\bservice unavailable\b", re.IGNORECASE),
        35,
        "possible service outage",
    ),
    (
        re.compile(
            r"\ball (?:\w+ )?(?:of )?(?:my )?(?:\w+ )?(?:cameras|devices|plugs)\b[^.]{0,20}\boffline\b",
            re.IGNORECASE,
        ),
        20,
        "multiple devices offline",
    ),
    (
        re.compile(
            r"\bcan(?:'t|not) see\b|\bcan(?:'t|not) (?:log|sign) in\b|\bcan't get past\b|\blocked out\b|\bcan't sign in\b",
            re.IGNORECASE,
        ),
        20,
        "customer cannot use the service",
    ),
]
MONEY_RE = re.compile(
    r"\bcharged twice\b|\bdouble[- ]charged\b|\bovercharged\b|\bunauthori[sz]ed charge\b|"
    r"\bunexpected\b[^.]{0,20}\bcharge\b|\bnever (?:agreed|signed up)\b|\bwhy was i charged\b",
    re.IGNORECASE,
)
DELAY_RE = re.compile(
    r"\bhasn't moved\b|\bdelayed\b|\bsupposed to (?:arrive|be)\b|\bstill waiting\b|\blate\b",
    re.IGNORECASE,
)

CATEGORY_BASE = {
    Category.COMPLAINT: 15,
    Category.ACCOUNT_ACCESS: 10,
    Category.REFUND: 5,
    Category.BILLING: 5,
    Category.TECHNICAL: 5,
    Category.ORDER_STATUS: 5,
    Category.GENERAL_ENQUIRY: 0,
    Category.OTHER: -10,
}
TICKET_PRIORITY_POINTS = {"urgent": 30, "high": 20, "medium": 10, "low": 0}
RISK_LABELS = {
    "security": "security concern",
    "product_safety": "product safety hazard",
    "legal": "legal threat",
    "financial_dispute": "chargeback / payment dispute threat",
    "privacy_request": "data-protection request with statutory deadline",
    "reputational": "public / reputational threat",
    "staff_complaint": "complaint about staff",
    "churn_risk": "cancellation / churn risk",
}


def _level(score: int) -> Priority:
    if score >= URGENT_THRESHOLD:
        return Priority.URGENT
    if score >= HIGH_THRESHOLD:
        return Priority.HIGH
    if score >= MEDIUM_THRESHOLD:
        return Priority.MEDIUM
    return Priority.LOW


def assess_priority(
    email: Email,
    extracted: ExtractedInfo,
    classification: Classification,
    risk: RiskAssessment,
    match: TicketMatch,
    reference_time: datetime,
) -> PriorityAssessment:
    if classification.is_promotional:
        return PriorityAssessment(Priority.LOW, 0, ["Promotional / unsolicited message"])

    text = f"{email.subject}\n{extracted.new_content}"
    score = 0
    reasons: list[str] = []

    def add(points: int, reason: str) -> None:
        nonlocal score
        if points:
            score += points
            reasons.append(f"{'+' if points > 0 else ''}{points} {reason}")

    for flag in risk.flags:
        add(risk.weight(flag), RISK_LABELS.get(flag.value, flag.value))

    if URGENCY_RE.search(text):
        add(25, "urgency language")
    for pattern, points, label in IMPACT_RULES:
        if pattern.search(text):
            add(points, label)
            break
    if MONEY_RE.search(text):
        add(15, "disputed or unexpected charge")
    if DELAY_RE.search(text):
        add(10, "delay reported")
    if "repeat_contact" in extracted.claims:
        add(15, "repeat contact / long wait")
    if "claims_not_resolved" in extracted.claims:
        add(10, "customer says issue persists")
    if risk.sentiment == "negative":
        add(10, "negative sentiment")
    elif risk.sentiment == "positive":
        add(-5, "positive sentiment")

    add(
        CATEGORY_BASE.get(classification.category, 0),
        f"category baseline ({classification.category.value})",
    )

    ticket = match.ticket if match.identity_verified else None
    if ticket is not None:
        add(
            TICKET_PRIORITY_POINTS.get(ticket.priority or "", 0),
            f"matched ticket priority ({ticket.priority})",
        )
        if ticket.is_open and ticket.created_at:
            age_days = (reference_time - ticket.created_at).days
            if age_days >= STALE_TICKET_DAYS:
                add(10, f"ticket open for {age_days} days")

    score = max(score, 0)
    return PriorityAssessment(_level(score), score, reasons)
