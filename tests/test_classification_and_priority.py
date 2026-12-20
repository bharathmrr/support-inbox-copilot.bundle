"""Classification accuracy for representative cases, risk detection and priority."""

from __future__ import annotations

import pytest

from support_inbox_copilot.classification import classify
from support_inbox_copilot.extraction import extract, strip_quoted_text
from support_inbox_copilot.models import Category, MatchMethod, Priority, RiskFlag, TicketMatch
from support_inbox_copilot.priority import assess_priority
from support_inbox_copilot.risk import assess_risk

from .conftest import REFERENCE_TIME, make_email


def _classify(subject: str, body: str):
    email = make_email(subject=subject, body=body)
    return classify(email, extract(email))


@pytest.mark.parametrize(
    ("subject", "body", "expected"),
    [
        (
            "Charged twice",
            "I was charged $9.99 twice this month for my subscription.",
            Category.BILLING,
        ),
        ("Refund please", "I returned the camera, when will my refund arrive?", Category.REFUND),
        (
            "Hub offline",
            "My hub shows error E104 and is offline after the firmware update.",
            Category.TECHNICAL,
        ),
        (
            "Can't log in",
            "I can't log in, the password reset email never arrives.",
            Category.ACCOUNT_ACCESS,
        ),
        ("Where is my order", "Tracking hasn't moved. When will it arrive?", Category.ORDER_STATUS),
        (
            "Question",
            "I'm thinking about buying the thermostat. Does it work with HomeKit?",
            Category.GENERAL_ENQUIRY,
        ),
        (
            "Formal complaint",
            "This is unacceptable. I want to make a formal complaint about your service.",
            Category.COMPLAINT,
        ),
    ],
)
def test_representative_categories(subject, body, expected):
    assert _classify(subject, body).category is expected


def test_promotional_email_is_other_and_flagged():
    result = _classify(
        "Boost traffic",
        "Dear Website Owner, our SEO agency offers a free audit. Unsubscribe anytime.",
    )
    assert result.category is Category.OTHER
    assert result.is_promotional


def test_complaint_tone_outranks_topic_and_keeps_topic_as_secondary():
    result = _classify(
        "Doorbell NOT fixed",
        "Third time contacting you. Absolutely unacceptable. The doorbell still disconnects from wi-fi.",
    )
    assert result.category is Category.COMPLAINT
    assert Category.TECHNICAL in result.secondary


def test_empty_message_has_low_confidence():
    assert _classify("", "").confidence < 0.45


def test_quoted_agent_text_is_ignored():
    body = "Still broken.\n\nOn 10 Dec 2026, Support wrote:\n> We have processed your refund."
    assert "refund" not in strip_quoted_text(body)


# ---------------------------------------------------------------- risk


@pytest.mark.parametrize(
    ("body", "flag"),
    [
        ("Someone logged into my account and changed my password.", RiskFlag.SECURITY),
        ("I got a phishing email pretending to be you.", RiskFlag.SECURITY),
        ("I will be contacting my lawyer.", RiskFlag.LEGAL),
        ("The plug started smoking.", RiskFlag.PRODUCT_SAFETY),
        ("I will file a chargeback with my bank.", RiskFlag.FINANCIAL_DISPUTE),
        ("Under GDPR please delete my personal data.", RiskFlag.PRIVACY_REQUEST),
        ("Your agent was rude and hung up on me.", RiskFlag.STAFF_COMPLAINT),
        ("I'll leave 1-star reviews on Twitter.", RiskFlag.REPUTATIONAL),
    ],
)
def test_risk_flags_detected(body, flag):
    email = make_email(body=body)
    assert assess_risk(email, extract(email)).has(flag)


def test_unauthorised_charge_is_not_a_security_incident():
    email = make_email(
        subject="Unauthorised charge", body="I see an unauthorised charge of $99.99 on my card."
    )
    assert not assess_risk(email, extract(email)).has(RiskFlag.SECURITY)


# ---------------------------------------------------------------- priority


def _priority(subject: str, body: str):
    email = make_email(subject=subject, body=body)
    extracted = extract(email)
    classification = classify(email, extracted)
    risk = assess_risk(email, extracted)
    match = TicketMatch(None, MatchMethod.NONE, 0.0)
    return assess_priority(email, extracted, classification, risk, match, REFERENCE_TIME)


def test_security_incident_is_urgent_with_reasons():
    result = _priority("Hacked", "Someone logged into my account and changed my password.")
    assert result.priority is Priority.URGENT
    assert any("security" in r for r in result.reasons)


def test_urgency_and_impact_raise_priority():
    calm = _priority("Camera", "My camera is not working.")
    urgent = _priority("Camera", "URGENT: all four of my cameras are offline, please fix ASAP.")
    assert urgent.score > calm.score
    assert urgent.priority.rank < calm.priority.rank


def test_promotional_mail_is_low():
    result = _priority("Offer", "Dear Website Owner, SEO special pricing, unsubscribe any time.")
    assert result.priority is Priority.LOW
