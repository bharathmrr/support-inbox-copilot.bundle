"""Prevention of unsupported customer promises and invented information."""

from __future__ import annotations

import re

import pytest

from support_inbox_copilot.classification import classify
from support_inbox_copilot.consistency import find_issues
from support_inbox_copilot.extraction import extract
from support_inbox_copilot.matching import TicketMatcher, TicketRepository
from support_inbox_copilot.models import ReplyDraft, ReviewStatus
from support_inbox_copilot.priority import assess_priority
from support_inbox_copilot.replies import (
    Guardrails,
    LLMError,
    ReplyContext,
    ReplyService,
    VerifiedFacts,
    build_facts,
)
from support_inbox_copilot.review import decide
from support_inbox_copilot.risk import assess_risk

from .conftest import REFERENCE_TIME, make_email, make_ticket

guardrails = Guardrails()


@pytest.mark.parametrize(
    "sentence",
    [
        "Your refund has been processed.",
        "We have issued your refund today.",
        "Your refund has been approved.",
        "We will issue a full refund.",
        "You will receive a full refund.",
        "The issue has been resolved.",
        "We've fixed the problem.",
        "We will get back to you within 24 hours.",
        "We guarantee this won't happen again.",
        "As a goodwill gesture we'll add a free month.",
        "We'll send you a replacement unit.",
        "This was our fault.",
    ],
)
def test_unsupported_promises_are_flagged_without_evidence(sentence):
    assert guardrails.check(sentence, VerifiedFacts()), sentence


def test_refund_statements_allowed_only_with_matching_evidence():
    processed = VerifiedFacts(refund_processed=True)
    approved = VerifiedFacts(refund_approved=True)
    assert not guardrails.check("Your refund has been processed.", processed)
    assert not guardrails.check("Your refund has been approved.", approved)
    assert guardrails.check(
        "Your refund has been processed.", approved
    )  # approved is not processed


def test_resolution_claim_requires_closed_ticket_and_customer_confirmation():
    assert guardrails.check(
        "Your issue has been resolved.", VerifiedFacts(customer_confirms_resolved=True)
    )
    assert not guardrails.check(
        "Your issue has been resolved.", VerifiedFacts(resolution_confirmed=True)
    )


@pytest.mark.parametrize(
    "sentence",
    [
        "No refund decision has been made yet.",
        "I can't confirm that the refund has been processed.",
        "We haven't resolved this yet, I'm sorry.",
    ],
)
def test_negated_statements_are_not_violations(sentence):
    assert not guardrails.check(sentence, VerifiedFacts())


def test_negation_in_another_clause_does_not_hide_a_claim():
    sentence = "We can't change your plan, but your refund has been processed."
    assert guardrails.check(sentence, VerifiedFacts())


def test_invented_ids_amounts_and_dates_are_flagged():
    facts = VerifiedFacts(allowed_tokens={"ORD-12345", "$10.00"})
    assert not guardrails.check("Your order ORD-12345 for $10 is on its way.", facts)
    codes = {
        v.code for v in guardrails.check("Ticket TKT-555 shows $25.00 due on 2026-12-30.", facts)
    }
    assert codes == {"ungrounded_reference"}


def test_enforce_removes_only_the_offending_sentence():
    draft = ReplyDraft(
        subject="Re",
        body="Hi Sam,\n\nThanks for writing. Your refund has been processed. Speak soon.",
        generator="template",
    )
    result = guardrails.enforce(draft, VerifiedFacts())
    assert "refund has been processed" not in result.body
    assert "Thanks for writing. Speak soon." in result.body
    assert result.guardrail_flags and result.guardrail_flags[0].startswith("refund_completed_claim")


# ---------------------------------------------------------------- template drafts


def _context(email, tickets):
    repo = TicketRepository(tickets)
    extracted = extract(email)
    classification = classify(email, extracted)
    match = TicketMatcher(repo).match(email, extracted, classification.category)
    risk = assess_risk(email, extracted)
    findings = find_issues(email, extracted, classification, match, repo)
    ctx = ReplyContext(
        email=email,
        extracted=extracted,
        classification=classification,
        risk=risk,
        match=match,
        findings=findings,
        facts=build_facts(email, extracted, match),
        support_team_name="Support Team",
        company_name="Brightline Home",
    )
    return ctx


def test_refund_under_review_is_not_promised_even_if_customer_says_it_was():
    email = make_email(
        subject="Refund",
        body="Your agent promised me a full refund of $149 for ORD-11111. When will I get it?",
    )
    ticket = make_ticket(category="refund", refund_status="under_review", refund_amount="149.00")
    ctx = _context(email, [ticket])
    draft = ReplyService().draft(ctx)
    text = draft.body.lower()
    assert "no decision has been made" in text
    assert not re.search(r"refund (?:has been|was) (?:approved|processed|issued)", text)
    assert "you will receive" not in text
    assert not draft.guardrail_flags


def test_processed_refund_is_stated_with_recorded_amount_and_date():
    email = make_email(subject="Refund", body="Has my refund for ORD-11111 been issued?")
    ticket = make_ticket(
        category="refund",
        status="resolved",
        refund_status="processed",
        refund_amount="129.00",
        last_agent_note="Refund of $129.00 processed on 2026-12-12.",
    )
    draft = ReplyService().draft(_context(email, [ticket]))
    assert "$129.00 was processed" in draft.body
    assert "2026-12-12" in draft.body


def test_other_customers_ticket_details_never_leak_into_draft():
    email = make_email(
        body="Update on TKT-1 please, did the refund go through?",
        sender="stranger@example.com",
        name="Stranger",
    )
    ticket = make_ticket(
        "TKT-1",
        category="refund",
        refund_status="processed",
        refund_amount="129.00",
        order_id="ORD-99999",
        product="Brightline Doorbell Pro",
    )
    draft = ReplyService().draft(_context(email, [ticket]))
    for secret in ("ORD-99999", "129.00", "Doorbell", "Casey", "processed"):
        assert secret not in draft.body
    assert "registered" in draft.body


class _FakePolisher:
    name = "llm:fake"

    def __init__(self, output=None, error=None):
        self.output, self.error = output, error

    def polish(self, draft_body, customer_email):
        if self.error:
            raise self.error
        return self.output(draft_body) if callable(self.output) else self.output


def _simple_ctx():
    email = make_email(subject="Camera offline", body="My Cam 2 from ORD-11111 is offline.")
    return _context(email, [make_ticket()])


def test_llm_draft_that_adds_a_promise_is_rejected():
    service = ReplyService(
        polisher=_FakePolisher(lambda body: body + "\n\nWe will issue a full refund within 3 days.")
    )
    draft = service.draft(_simple_ctx())
    assert draft.generator == "template"
    assert "full refund" not in draft.body
    assert "llm_draft_rejected" in draft.guardrail_flags
    assert service.llm_fallbacks == 1


def test_llm_failure_falls_back_to_template():
    service = ReplyService(polisher=_FakePolisher(error=LLMError("timeout")))
    draft = service.draft(_simple_ctx())
    assert draft.generator == "template" and draft.body
    assert any(f.startswith("llm_unavailable") for f in draft.guardrail_flags)


def test_safe_llm_draft_is_used():
    service = ReplyService(
        polisher=_FakePolisher(
            lambda body: body.replace(
                "Thank you for getting in touch", "Thanks so much for reaching out"
            )
        )
    )
    draft = service.draft(_simple_ctx())
    assert draft.generator == "llm:fake"
    assert "Thanks so much" in draft.body


def test_llm_fallback_does_not_block_review_but_template_edit_does():
    ctx = _simple_ctx()
    priority = assess_priority(
        ctx.email, ctx.extracted, ctx.classification, ctx.risk, ctx.match, REFERENCE_TIME
    )
    llm_rejected = ReplyDraft("Re", "Hi", "template", guardrail_flags=["llm_draft_rejected"])
    edited = ReplyDraft(
        "Re", "Hi", "template", guardrail_flags=["refund_promise: We will issue a refund."]
    )
    ok = decide(
        ctx.email,
        ctx.extracted,
        ctx.classification,
        ctx.risk,
        priority,
        ctx.match,
        ctx.findings,
        llm_rejected,
    )
    blocked = decide(
        ctx.email,
        ctx.extracted,
        ctx.classification,
        ctx.risk,
        priority,
        ctx.match,
        ctx.findings,
        edited,
    )
    assert ok.status is ReviewStatus.READY_FOR_REVIEW
    assert blocked.status is ReviewStatus.NEEDS_HUMAN_REVIEW
