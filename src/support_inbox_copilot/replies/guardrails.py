"""Reply guardrails: block unsupported promises and invented details.

Every draft, template or LLM, passes through ``Guardrails`` before it is
stored. Two families of checks run:

1. **Promise rules**: sentences that claim a refund was issued or approved,
   promise a refund, claim the issue is resolved, give deadlines or
   guarantees, offer compensation, or admit liability. Each rule names the
   verified fact that would permit it (if any).
2. **Grounding**: every ticket, order or invoice id, money amount and ISO date
   in the draft must come from the customer's own email or from the
   identity-verified ticket.

Negated sentences ("no refund decision has been made") are not violations.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation

from ..models import ReplyDraft
from .facts import VerifiedFacts, money_token

NEGATION_RE = re.compile(
    r"\b(?:not|no|never|cannot|can't|unable|isn't|hasn't|haven't|won't|don't|doesn't|yet to)\b",
    re.IGNORECASE,
)
TOKEN_RE = re.compile(
    r"\b(?:TKT|ORD|INV)-\d+\b|\$\d+(?:,\d{3})*(?:\.\d{1,2})?|\b\d{4}-\d{2}-\d{2}\b"
)
PLACEHOLDER_RE = re.compile(r"\[\[AGENT:[^\]]*\]\]")


@dataclass(frozen=True)
class PromiseRule:
    code: str
    description: str
    pattern: re.Pattern[str]
    allowed: Callable[[VerifiedFacts], bool]


def _never(_: VerifiedFacts) -> bool:
    return False


PROMISE_RULES: list[PromiseRule] = [
    PromiseRule(
        "refund_completed_claim",
        "Claims a refund was issued/processed",
        re.compile(
            r"\b(?:refund|money)\b[^.!?]{0,50}\b(?:has been|was|have been|is being)\s+(?:issued|processed|sent|completed|credited|paid)\b"
            r"|\bwe(?:'ve| have)\s+(?:issued|processed|sent|refunded)\b|\bhas been refunded\b",
            re.IGNORECASE,
        ),
        lambda f: f.refund_processed,
    ),
    PromiseRule(
        "refund_approval_claim",
        "Claims a refund was approved",
        re.compile(
            r"\brefund\b[^.!?]{0,50}\b(?:has been|was|is)\s+(?:approved|confirmed|authori[sz]ed|agreed)\b",
            re.IGNORECASE,
        ),
        lambda f: f.refund_approved or f.refund_processed,
    ),
    PromiseRule(
        "refund_promise",
        "Promises a future refund",
        re.compile(
            r"\bwe(?:'ll| will| shall)\s+(?:issue|process|send|give|arrange)\s+(?:you\s+)?(?:a\s+|your\s+|the\s+)?(?:full\s+)?refund\b"
            r"|\byou(?:'ll| will)\s+(?:receive|get)\s+(?:a\s+|your\s+|the\s+)?(?:full\s+)?(?:refund|money back)\b"
            r"|\b(?:you are|you're) entitled to a (?:full )?refund\b",
            re.IGNORECASE,
        ),
        lambda f: f.refund_approved or f.refund_processed,
    ),
    PromiseRule(
        "resolution_claim",
        "Claims the issue is resolved/fixed",
        re.compile(
            r"\b(?:has|have) been (?:resolved|fixed|solved|sorted)\b|\bis (?:now )?(?:resolved|fixed)\b"
            r"|\bwe(?:'ve| have) (?:resolved|fixed|solved)\b|\bproblem solved\b|\bissue is closed\b",
            re.IGNORECASE,
        ),
        lambda f: f.resolution_confirmed,
    ),
    PromiseRule(
        "deadline_commitment",
        "Commits to a deadline or turnaround time",
        re.compile(
            r"\bwithin \d+\s*(?:hours?|days?|business days|working days|weeks?)\b|\bguarantee\w*\b"
            r"|\bby (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|end of (?:the )?(?:day|week))\b",
            re.IGNORECASE,
        ),
        _never,
    ),
    PromiseRule(
        "compensation_offer",
        "Offers compensation, credit or discounts",
        re.compile(
            r"\bcompensat\w+\b|\bcredit (?:to )?your account\b|\bfree (?:month|replacement|upgrade)\b|\bdiscount\b|\bvoucher\b|\bgoodwill\b",
            re.IGNORECASE,
        ),
        _never,
    ),
    PromiseRule(
        "replacement_promise",
        "Promises a replacement or repair",
        re.compile(
            r"\bwe(?:'ll| will) (?:send|ship|post) (?:you )?(?:a )?(?:new|replacement)\b",
            re.IGNORECASE,
        ),
        _never,
    ),
    PromiseRule(
        "liability_admission",
        "Admits fault or liability",
        re.compile(
            r"\bour fault\b|\bwe are liable\b|\bwe admit\b|\bnegligen\w+\b|\blegally responsible\b",
            re.IGNORECASE,
        ),
        _never,
    ),
]


@dataclass(frozen=True)
class Violation:
    code: str
    description: str
    sentence: str

    def flag(self) -> str:
        return f"{self.code}: {self.sentence.strip()[:140]}"


def split_sentences(paragraph: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", paragraph.strip())
    return [p for p in parts if p]


def _normalise_token(token: str) -> str:
    if token.startswith("$"):
        try:
            return money_token(Decimal(token[1:].replace(",", "")))
        except InvalidOperation:
            return token
    return token.upper()


CLAUSE_BREAK_RE = re.compile(r"[,;:]|\bbut\b|\bhowever\b|\balthough\b|\band\b", re.IGNORECASE)


def _negated(sentence: str, start: int) -> bool:
    """True when a negation appears in the same clause, before the matched claim.

    "No refund has been processed" is negated; "We can't change the plan, but your
    refund has been processed" is not, because the negation is in another clause.
    """
    prefix = sentence[:start]
    breaks = [m.end() for m in CLAUSE_BREAK_RE.finditer(prefix)]
    clause = prefix[breaks[-1] :] if breaks else prefix
    return bool(NEGATION_RE.search(clause))


def _sentence_violations(sentence: str, facts: VerifiedFacts) -> list[Violation]:
    violations: list[Violation] = []
    if PLACEHOLDER_RE.fullmatch(sentence.strip()):
        return violations
    for rule in PROMISE_RULES:
        match = rule.pattern.search(sentence)
        if not match or rule.allowed(facts):
            continue
        if _negated(sentence, match.start()) or NEGATION_RE.search(match.group(0)):
            continue
        violations.append(Violation(rule.code, rule.description, sentence))
    allowed = {_normalise_token(t) for t in facts.allowed_tokens}
    for token in TOKEN_RE.findall(sentence):
        if _normalise_token(token) not in allowed:
            violations.append(
                Violation(
                    "ungrounded_reference",
                    f"'{token}' is not in the email or verified ticket",
                    sentence,
                )
            )
    return violations


class Guardrails:
    def check(self, text: str, facts: VerifiedFacts) -> list[Violation]:
        violations: list[Violation] = []
        for paragraph in text.split("\n"):
            for sentence in split_sentences(paragraph):
                violations.extend(_sentence_violations(sentence, facts))
        return violations

    def enforce(self, draft: ReplyDraft, facts: VerifiedFacts) -> ReplyDraft:
        """Remove violating sentences from a draft and record what was removed."""
        if not draft.body:
            return draft
        flags = list(draft.guardrail_flags)
        kept_lines: list[str] = []
        for line in draft.body.split("\n"):
            sentences = split_sentences(line)
            if not sentences:
                kept_lines.append(line)
                continue
            kept = []
            for sentence in sentences:
                found = _sentence_violations(sentence, facts)
                if found:
                    flags.extend(v.flag() for v in found)
                else:
                    kept.append(sentence)
            if kept:
                kept_lines.append(" ".join(kept))
        body = re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip()
        return replace(draft, body=body, guardrail_flags=flags)
