"""Reply generation: verified facts, template drafting, optional LLM polish, guardrails."""

from .facts import VerifiedFacts, build_facts
from .generator import ReplyContext, TemplateReplyGenerator
from .guardrails import Guardrails, Violation
from .llm import AnthropicPolisher, DraftPolisher, LLMError
from .service import ReplyService

__all__ = [
    "AnthropicPolisher",
    "DraftPolisher",
    "Guardrails",
    "LLMError",
    "ReplyContext",
    "ReplyService",
    "TemplateReplyGenerator",
    "VerifiedFacts",
    "Violation",
    "build_facts",
]
