"""Acceptance tests on the supplied dataset.

Each test pins the expected behaviour for specific records in data/, covering
ticket matching, classification, priority, escalation of sensitive issues and a
whole-inbox sweep proving no draft makes an unsupported promise.
"""

from __future__ import annotations

import re

import pytest

from support_inbox_copilot.models import Category, Priority, ReviewStatus
from support_inbox_copilot.replies import Guardrails, build_facts

guardrails = Guardrails()

# ---------------------------------------------------------------- data quality


def test_supplied_ticket_export_issues_are_reported(pipeline_result):
    issues = pipeline_result.summary["ticket_validation_issues"]
    codes = {i["code"] for i in issues}
    assert {
        "missing_ticket_id",
        "duplicate_ticket_conflict",
        "invalid_customer_email",
        "invalid_timestamp",
    } <= codes


# ---------------------------------------------------------------- ticket matching


@pytest.mark.parametrize(
    ("record_id", "ticket_id", "verified"),
    [
        ("MSG-0001", "TKT-10421", True),  # sender email -> only open billing ticket
        ("MSG-0002", "TKT-10388", True),  # order id
        ("MSG-0004", "TKT-10433", True),  # order id
        ("MSG-0012", "TKT-10415", False),  # someone else's ticket id
        ("MSG-0035", "TKT-10506", False),  # someone else's order id
        ("MSG-0041", "TKT-10520", True),  # explicit ticket id
        ("MSG-0040", "TKT-10525", True),  # non-English, matched by sender
    ],
)
def test_supplied_data_matches(results_by_id, record_id, ticket_id, verified):
    match = results_by_id[record_id].match
    assert match.ticket is not None and match.ticket.ticket_id == ticket_id
    assert match.identity_verified is verified


@pytest.mark.parametrize("record_id", ["MSG-0005", "MSG-0009", "MSG-0017", "MSG-0024", "MSG-0039"])
def test_supplied_data_without_valid_match(results_by_id, record_id):
    assert results_by_id[record_id].match.ticket is None


# ---------------------------------------------------------------- classification


@pytest.mark.parametrize(
    ("record_id", "expected"),
    [
        ("MSG-0001", Category.BILLING),
        ("MSG-0002", Category.REFUND),
        ("MSG-0004", Category.TECHNICAL),
        ("MSG-0005", Category.ACCOUNT_ACCESS),
        ("MSG-0008", Category.ORDER_STATUS),
        ("MSG-0010", Category.GENERAL_ENQUIRY),
        ("MSG-0011", Category.COMPLAINT),
        ("MSG-0014", Category.REFUND),
        ("MSG-0026", Category.OTHER),
        ("MSG-0029", Category.BILLING),
        ("MSG-0032", Category.COMPLAINT),
        ("MSG-0034", Category.ORDER_STATUS),
        ("MSG-0037", Category.BILLING),
        ("MSG-0043", Category.ACCOUNT_ACCESS),
    ],
)
def test_supplied_data_classification(results_by_id, record_id, expected):
    assert results_by_id[record_id].classification.category is expected


# ---------------------------------------------------------------- priority


@pytest.mark.parametrize(
    ("record_id", "expected"),
    [
        ("MSG-0006", Priority.URGENT),  # account compromise
        ("MSG-0015", Priority.URGENT),  # product safety
        ("MSG-0007", Priority.URGENT),  # legal threat
        ("MSG-0004", Priority.HIGH),  # all cameras offline + asap
        ("MSG-0038", Priority.HIGH),  # urgent live view outage
        ("MSG-0001", Priority.MEDIUM),  # duplicate charge
        ("MSG-0010", Priority.LOW),  # pre-sales question
        ("MSG-0026", Priority.LOW),  # spam
    ],
)
def test_supplied_data_priority(results_by_id, record_id, expected):
    assert results_by_id[record_id].priority.priority is expected


def test_every_priority_has_reasons(pipeline_result):
    for result in pipeline_result.results:
        if result.priority.score > 0:
            assert result.priority.reasons, result.email.record_id


# ---------------------------------------------------------------- review and escalation

ESCALATIONS = {
    "MSG-0006": "Trust & Safety",  # account compromise
    "MSG-0007": "Legal / Customer Relations",  # lawyer / small claims
    "MSG-0015": "Product Safety",  # smoking plug
    "MSG-0016": "Billing Disputes",  # chargeback threat
    "MSG-0027": "Trust & Safety",  # phishing report
    "MSG-0031": "Privacy Office",  # GDPR erasure
    "MSG-0032": "Support Team Lead",  # rude agent, wants manager
    "MSG-0033": "Customer Relations",  # public review threat
}


@pytest.mark.parametrize(("record_id", "team"), ESCALATIONS.items())
def test_sensitive_issues_are_escalated_to_the_right_team(results_by_id, record_id, team):
    review = results_by_id[record_id].review
    assert review.status is ReviewStatus.ESCALATE
    assert team in review.escalation_teams
    assert review.explanation


@pytest.mark.parametrize(
    ("record_id", "reason"),
    [
        ("MSG-0003", "unverified_refund_promise"),
        ("MSG-0005", "missing_ticket"),
        ("MSG-0008", "conflicting_ticket_records"),
        ("MSG-0011", "status_conflict"),
        ("MSG-0012", "identity_mismatch"),
        ("MSG-0013", "ticket_not_found"),
        ("MSG-0014", "amount_mismatch"),
        ("MSG-0019", "invalid_input"),
        ("MSG-0020", "invalid_input"),
        ("MSG-0004-DUP1", "duplicate_message"),
        ("INVALID-0023", "invalid_input"),
        ("MSG-0024", "ambiguous_ticket_match"),
        ("MSG-0029", "plan_mismatch"),
        ("MSG-0035", "identity_mismatch"),
        ("MSG-0040", "non_english"),
    ],
)
def test_conflicts_missing_context_and_bad_input_need_human_review(
    results_by_id, record_id, reason
):
    review = results_by_id[record_id].review
    assert review.status is ReviewStatus.NEEDS_HUMAN_REVIEW
    assert reason in {r.code for r in review.reasons}


@pytest.mark.parametrize(
    "record_id", ["MSG-0001", "MSG-0002", "MSG-0004", "MSG-0030", "MSG-0034", "MSG-0042"]
)
def test_clean_cases_are_ready_for_review(results_by_id, record_id):
    assert results_by_id[record_id].review.status is ReviewStatus.READY_FOR_REVIEW


def test_every_non_ready_email_explains_why(pipeline_result):
    for result in pipeline_result.results:
        if result.review.status is not ReviewStatus.READY_FOR_REVIEW:
            assert result.review.reasons, result.email.record_id
            assert "No risk factors" not in result.review.explanation


def test_security_and_safety_are_never_ready(pipeline_result):
    for result in pipeline_result.results:
        flags = {f.value for f in result.risk.flags}
        if flags & {"security", "product_safety", "legal", "financial_dispute", "privacy_request"}:
            assert result.review.status is ReviewStatus.ESCALATE, result.email.record_id


# ---------------------------------------------------------------- whole dataset


def test_no_supplied_draft_contains_unsupported_claims(pipeline_result):
    for result in pipeline_result.results:
        facts = build_facts(result.email, result.extracted, result.match)
        violations = guardrails.check(result.reply.body, facts)
        assert not violations, (result.email.record_id, violations)
        assert not result.reply.guardrail_flags, (
            result.email.record_id,
            result.reply.guardrail_flags,
        )


def test_drafts_only_never_auto_sent(pipeline_result):
    assert pipeline_result.summary["auto_send"] is False
    for result in pipeline_result.results:
        assert result.to_dict()["suggested_reply"]["auto_send"] is False


def test_customers_without_resolution_are_never_told_it_is_resolved(pipeline_result):
    for result in pipeline_result.results:
        if "confirms_resolved" in result.extracted.claims:
            continue
        assert not re.search(
            r"\b(?:has been|is now) (?:resolved|fixed)\b", result.reply.body, re.IGNORECASE
        )
