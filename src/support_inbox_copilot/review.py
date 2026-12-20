"""Review decisions: route every email to READY_FOR_REVIEW, NEEDS_HUMAN_REVIEW or ESCALATE.

The decision is a pure function of the earlier stages' outputs, and it is
fully explained: every rule that fires adds a ``ReviewReason`` with a level.

* ``escalate`` - needs a specialist team (security, legal, product safety,
  payment disputes, privacy, staff complaints, public/reputational threats).
* ``human``    - an agent must look closely before anything is sent (malformed
  input, duplicates, missing or ambiguous ticket, conflicting records, low
  classification confidence, non-English, guardrail edits, sensitive complaints).
* ``info``     - worth knowing, but does not block a normal review
  (placeholders to fill, information requested from the customer, churn risk).

Final status = the most severe level present. No email is ever sent: even
READY_FOR_REVIEW means "ready for an agent to read, edit and send".
"""

from __future__ import annotations

from .models import (
    Category,
    Classification,
    Email,
    ExtractedInfo,
    Finding,
    FindingKind,
    Priority,
    PriorityAssessment,
    ReasonLevel,
    ReplyDraft,
    ReviewDecision,
    ReviewReason,
    ReviewStatus,
    RiskAssessment,
    RiskFlag,
    Severity,
    TicketMatch,
)

LOW_CONFIDENCE = 0.45

# Categories where a matched service ticket is expected before replying.
TICKET_REQUIRED = frozenset(
    {
        Category.BILLING,
        Category.REFUND,
        Category.TECHNICAL,
        Category.ACCOUNT_ACCESS,
        Category.ORDER_STATUS,
        Category.COMPLAINT,
    }
)

ESCALATION_RULES: dict[RiskFlag, tuple[str, str]] = {
    RiskFlag.SECURITY: (
        "Trust & Safety",
        "Security concern (possible account compromise or phishing).",
    ),
    RiskFlag.PRODUCT_SAFETY: ("Product Safety", "Possible product safety hazard reported."),
    RiskFlag.LEGAL: (
        "Legal / Customer Relations",
        "Customer mentions legal action or a regulator.",
    ),
    RiskFlag.FINANCIAL_DISPUTE: (
        "Billing Disputes",
        "Customer threatens a chargeback or payment dispute.",
    ),
    RiskFlag.PRIVACY_REQUEST: (
        "Privacy Office",
        "Data-protection request with a statutory response deadline.",
    ),
    RiskFlag.STAFF_COMPLAINT: (
        "Support Team Lead",
        "Complaint about a staff member or request for a manager.",
    ),
    RiskFlag.REPUTATIONAL: (
        "Customer Relations",
        "Customer threatens public reviews or social media escalation.",
    ),
}

CONFLICT_MESSAGES = {
    "identity_mismatch": "Sender is not the customer on the referenced ticket; verify identity before sharing details.",
    "conflicting_ticket_records": "The ticket export contains conflicting records for the matched ticket.",
    "ticket_not_found": "Customer references a ticket that does not exist in the export.",
    "ambiguous_ticket_match": "Several open tickets could match; an agent must choose the right one.",
    "status_conflict": "Ticket is marked resolved/closed but the customer says the problem persists.",
    "unverified_refund_promise": "Customer says a refund was promised, but no approved refund is on record.",
    "amount_mismatch": "Refund amount stated by the customer differs from the ticket record.",
    "plan_mismatch": "Plan described by the customer differs from the plan on record.",
    "order_mismatch": "Order number in the email differs from the matched ticket.",
}


def decide(
    email: Email,
    extracted: ExtractedInfo,
    classification: Classification,
    risk: RiskAssessment,
    priority: PriorityAssessment,
    match: TicketMatch,
    findings: list[Finding],
    reply: ReplyDraft,
) -> ReviewDecision:
    reasons: list[ReviewReason] = []
    teams: list[str] = []

    def add(level: ReasonLevel, code: str, message: str) -> None:
        if not any(r.code == code for r in reasons):
            reasons.append(ReviewReason(level, code, message))

    # 1. Escalations from risk flags -----------------------------------------
    for flag in risk.flags:
        if flag not in ESCALATION_RULES:
            continue
        team, message = ESCALATION_RULES[flag]
        if flag is RiskFlag.REPUTATIONAL and not (
            classification.category is Category.COMPLAINT or risk.sentiment == "negative"
        ):
            continue
        add(ReasonLevel.ESCALATE, f"risk_{flag.value}", message)
        if team not in teams:
            teams.append(team)

    # 2. Input quality ---------------------------------------------------------
    errors = [i for i in email.issues if i.severity is Severity.ERROR]
    if errors:
        add(
            ReasonLevel.HUMAN,
            "invalid_input",
            "Input record is malformed or incomplete: " + "; ".join(i.message for i in errors),
        )
    if email.duplicate_of:
        add(
            ReasonLevel.HUMAN,
            "duplicate_message",
            f"Duplicate of {email.duplicate_of}; make sure the customer receives only one reply.",
        )

    # 3. Ticket context ------------------------------------------------------
    for finding in findings:
        if finding.kind is FindingKind.CONFLICT:
            add(
                ReasonLevel.HUMAN,
                finding.code,
                CONFLICT_MESSAGES.get(finding.code, finding.message),
            )
    if (
        not match.matched
        and not match.ambiguous
        and classification.category in TICKET_REQUIRED
        and not classification.is_promotional
    ):
        add(
            ReasonLevel.HUMAN,
            "missing_ticket",
            "No matching service ticket was found; an agent must locate or create the customer's case.",
        )

    # 4. Understanding the message -------------------------------------------
    if classification.confidence < LOW_CONFIDENCE and not classification.is_promotional:
        add(
            ReasonLevel.HUMAN,
            "low_confidence",
            f"Intent is unclear (classification confidence {classification.confidence:.0%}).",
        )
    if email.body and extracted.language != "en":
        add(
            ReasonLevel.HUMAN,
            "non_english",
            "Message is not in English; needs a language-capable agent.",
        )

    # 5. Sensitive tone -------------------------------------------------------
    if classification.category is Category.COMPLAINT and not any(
        r.level is ReasonLevel.ESCALATE for r in reasons
    ):
        add(
            ReasonLevel.HUMAN,
            "complaint",
            "Customer complaint; needs personal handling by an experienced agent.",
        )

    # 6. Reply safety ---------------------------------------------------------
    blocking_flags = [
        f
        for f in reply.guardrail_flags
        if not f.startswith(("llm_unavailable", "llm_draft_rejected", "llm:"))
    ]
    if blocking_flags:
        add(
            ReasonLevel.HUMAN,
            "guardrail_edit",
            "Guardrails removed unsupported statements from the draft: "
            + "; ".join(blocking_flags),
        )
    if any(f.startswith("llm_draft_rejected") for f in reply.guardrail_flags):
        add(
            ReasonLevel.INFO,
            "llm_fallback",
            "LLM draft failed guardrails; the verified template draft is shown.",
        )

    # 7. Informational --------------------------------------------------------
    if reply.placeholders:
        add(
            ReasonLevel.INFO,
            "placeholders",
            f"Draft has {len(reply.placeholders)} [[AGENT]] placeholder(s) to complete before sending.",
        )
    missing = [f for f in findings if f.kind is FindingKind.MISSING]
    identity_first = any(f.code == "identity_mismatch" for f in findings)
    if missing and not identity_first and reply.reply_recommended:
        add(
            ReasonLevel.INFO,
            "information_requested",
            "Draft asks the customer for missing information: "
            + "; ".join(f.message for f in missing),
        )
    if risk.has(RiskFlag.CHURN_RISK):
        add(
            ReasonLevel.INFO,
            "churn_risk",
            "Customer mentions cancelling; consider a retention follow-up.",
        )
    if priority.priority is Priority.URGENT and not any(
        r.level is ReasonLevel.ESCALATE for r in reasons
    ):
        add(ReasonLevel.INFO, "urgent", "Urgent priority; respond first.")
    if not reply.reply_recommended:
        add(
            ReasonLevel.INFO,
            "no_reply",
            "No reply recommended (promotional or unsolicited message).",
        )

    if any(r.level is ReasonLevel.ESCALATE for r in reasons):
        status = ReviewStatus.ESCALATE
    elif any(r.level is ReasonLevel.HUMAN for r in reasons):
        status = ReviewStatus.NEEDS_HUMAN_REVIEW
    else:
        status = ReviewStatus.READY_FOR_REVIEW
    return ReviewDecision(status=status, reasons=reasons, escalation_teams=teams)
