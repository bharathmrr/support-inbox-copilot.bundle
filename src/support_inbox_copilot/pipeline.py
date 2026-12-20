"""Pipeline orchestration: wires the stages together for every email.

    load -> validate -> extract -> classify -> match -> (re-classify with ticket hint)
         -> assess risk -> find missing/conflicting info -> assess priority
         -> draft reply (+guardrails) -> review decision -> write outputs

Each email is processed inside its own error boundary. If any stage raises
unexpectedly, that email still gets a result (NEEDS_HUMAN_REVIEW with the
error recorded) and the rest of the inbox carries on.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .classification import classify
from .config import Settings
from .consistency import find_issues
from .extraction import extract
from .loaders import load_inbox, load_tickets
from .matching import TicketMatcher, TicketRepository
from .models import (
    Category,
    Classification,
    Email,
    ExtractedInfo,
    MatchMethod,
    Priority,
    PriorityAssessment,
    ProcessedEmail,
    ReasonLevel,
    ReplyDraft,
    ReviewDecision,
    ReviewReason,
    ReviewStatus,
    RiskAssessment,
    TicketMatch,
)
from .output import build_summary, write_outputs
from .priority import assess_priority
from .replies import AnthropicPolisher, ReplyContext, ReplyService, build_facts
from .review import decide
from .risk import assess_risk
from .validation import validate_inbox, validate_tickets

logger = logging.getLogger(__name__)

RECLASSIFY_BELOW = 0.6


@dataclass
class PipelineResult:
    results: list[ProcessedEmail]
    summary: dict[str, Any]
    output_paths: dict[str, Path] = field(default_factory=dict)


class EmailProcessor:
    """Processes a single validated email against a ticket repository."""

    def __init__(
        self,
        repository: TicketRepository,
        reply_service: ReplyService,
        settings: Settings,
        reference_time: datetime,
    ):
        self.repository = repository
        self.matcher = TicketMatcher(repository)
        self.reply_service = reply_service
        self.settings = settings
        self.reference_time = reference_time

    def process(self, email: Email) -> ProcessedEmail:
        try:
            return self._process(email)
        except Exception as exc:  # noqa: BLE001 - error boundary per email by design
            logger.exception("Failed to process %s", email.record_id)
            return self._failed(email, exc)

    def _process(self, email: Email) -> ProcessedEmail:
        extracted = extract(email)
        classification = classify(email, extracted)
        match = self.matcher.match(email, extracted, classification.category)

        explicit = (
            match.method in (MatchMethod.TICKET_ID, MatchMethod.ORDER_ID)
            and match.identity_verified
        )
        if (
            explicit
            and classification.confidence < RECLASSIFY_BELOW
            and not classification.is_promotional
        ):
            classification = classify(email, extracted, ticket_hint=match.ticket)

        risk = assess_risk(email, extracted)
        findings = find_issues(email, extracted, classification, match, self.repository)
        priority = assess_priority(
            email, extracted, classification, risk, match, self.reference_time
        )

        facts = build_facts(email, extracted, match)
        reply = self.reply_service.draft(
            ReplyContext(
                email=email,
                extracted=extracted,
                classification=classification,
                risk=risk,
                match=match,
                findings=findings,
                facts=facts,
                support_team_name=self.settings.support_team_name,
                company_name=self.settings.company_name,
            )
        )
        review = decide(email, extracted, classification, risk, priority, match, findings, reply)
        return ProcessedEmail(
            email, extracted, match, classification, risk, priority, findings, reply, review
        )

    def _failed(self, email: Email, exc: Exception) -> ProcessedEmail:
        message = f"{type(exc).__name__}: {exc}"
        return ProcessedEmail(
            email=email,
            extracted=ExtractedInfo(new_content=email.body),
            match=TicketMatch(
                None, MatchMethod.NONE, 0.0, notes=["Not attempted: processing error."]
            ),
            classification=Classification(Category.OTHER, 0.0, signals=["processing error"]),
            risk=RiskAssessment(),
            priority=PriorityAssessment(
                Priority.MEDIUM, 0, ["Processing error; manual triage required"]
            ),
            findings=[],
            reply=ReplyDraft(subject="", body="", generator="none", reply_recommended=False),
            review=ReviewDecision(
                ReviewStatus.NEEDS_HUMAN_REVIEW,
                [
                    ReviewReason(
                        ReasonLevel.HUMAN,
                        "processing_error",
                        f"Automatic processing failed ({message}).",
                    )
                ],
            ),
            processing_error=message,
        )


def _reference_time(settings: Settings, emails: list[Email]) -> datetime:
    """Pinned time if configured; else the newest email timestamp (deterministic); else now."""
    if settings.reference_time:
        return settings.reference_time
    stamps = [e.received_at for e in emails if e.received_at]
    return max(stamps) if stamps else datetime.now(UTC)


def build_reply_service(settings: Settings) -> tuple[ReplyService, dict[str, Any]]:
    if settings.llm_provider not in ("none", ""):
        if settings.llm_enabled:
            polisher = AnthropicPolisher(
                settings.anthropic_api_key or "", settings.llm_model, settings.llm_timeout_seconds
            )
            return ReplyService(polisher=polisher), {
                "provider": "anthropic",
                "model": settings.llm_model,
                "enabled": True,
            }
        logger.warning(
            "SIC_LLM_PROVIDER=%s but no usable API key; using template drafts only.",
            settings.llm_provider,
        )
        return ReplyService(), {
            "provider": settings.llm_provider,
            "enabled": False,
            "reason": "missing API key",
        }
    return ReplyService(), {"provider": "none", "enabled": False}


def run_pipeline(settings: Settings, write: bool = True) -> PipelineResult:
    inbox = load_inbox(settings.inbox_path)
    tickets_raw = load_tickets(settings.tickets_path)

    emails = validate_inbox(inbox.records)
    ticket_validation = validate_tickets(tickets_raw.records)
    repository = TicketRepository(ticket_validation.tickets, ticket_validation.conflicts)
    reference_time = _reference_time(settings, emails)

    reply_service, llm_info = build_reply_service(settings)
    processor = EmailProcessor(repository, reply_service, settings, reference_time)
    results = [processor.process(email) for email in emails]

    llm_info = {
        **llm_info,
        "attempts": reply_service.llm_attempts,
        "fallbacks": reply_service.llm_fallbacks,
    }
    summary = build_summary(
        results,
        input_record_count=len(inbox.records),
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        reference_time=reference_time.isoformat(),
        inputs={
            "inbox_path": str(settings.inbox_path),
            "inbox_sha256": inbox.sha256,
            "inbox_metadata": inbox.metadata,
            "tickets_path": str(settings.tickets_path),
            "tickets_sha256": tickets_raw.sha256,
            "ticket_rows_read": ticket_validation.rows_read,
            "tickets_loaded": len(repository),
        },
        ticket_issues=ticket_validation.issues,
        llm=llm_info,
    )
    paths = write_outputs(results, summary, settings.output_dir) if write else {}
    logger.info("Processed %d emails: %s", len(results), summary["by_status"])
    return PipelineResult(results, summary, paths)
