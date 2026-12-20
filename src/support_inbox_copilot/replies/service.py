"""Reply service: template draft -> optional LLM polish -> guardrails."""

from __future__ import annotations

import logging
from dataclasses import replace

from ..models import ReplyDraft
from .generator import ReplyContext, TemplateReplyGenerator
from .guardrails import PLACEHOLDER_RE, Guardrails
from .llm import DraftPolisher, LLMError

logger = logging.getLogger(__name__)


class ReplyService:
    def __init__(self, polisher: DraftPolisher | None = None, guardrails: Guardrails | None = None):
        self.generator = TemplateReplyGenerator()
        self.guardrails = guardrails or Guardrails()
        self.polisher = polisher
        self.llm_attempts = 0
        self.llm_fallbacks = 0

    def draft(self, ctx: ReplyContext) -> ReplyDraft:
        template = self.generator.generate(ctx)
        guarded = self.guardrails.enforce(template, ctx.facts)
        if guarded.guardrail_flags:
            logger.warning(
                "Template draft for %s needed guardrail edits: %s",
                ctx.email.record_id,
                guarded.guardrail_flags,
            )

        if self.polisher is None or not guarded.reply_recommended or not guarded.body:
            return guarded
        return self._polish(guarded, ctx)

    def _polish(self, draft: ReplyDraft, ctx: ReplyContext) -> ReplyDraft:
        self.llm_attempts += 1
        try:
            polished = self.polisher.polish(
                draft.body, f"Subject: {ctx.email.subject}\n\n{ctx.email.body}"
            )
        except LLMError as exc:
            self.llm_fallbacks += 1
            logger.info("LLM unavailable for %s, using template: %s", ctx.email.record_id, exc)
            return replace(
                draft, guardrail_flags=draft.guardrail_flags + [f"llm_unavailable: {exc}"]
            )

        problems = [v.flag() for v in self.guardrails.check(polished, ctx.facts)]
        missing_placeholders = [p for p in draft.placeholders if p not in polished]
        if missing_placeholders:
            problems.append("llm_dropped_placeholder: " + "; ".join(missing_placeholders))
        if problems:
            self.llm_fallbacks += 1
            return replace(
                draft,
                guardrail_flags=draft.guardrail_flags
                + ["llm_draft_rejected"]
                + [f"llm:{p}" for p in problems],
            )
        return replace(
            draft,
            body=polished,
            generator=self.polisher.name,
            placeholders=PLACEHOLDER_RE.findall(polished),
        )
