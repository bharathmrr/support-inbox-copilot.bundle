"""Correct ticket matching."""

from __future__ import annotations

import pytest

from support_inbox_copilot.extraction import extract
from support_inbox_copilot.matching import TicketMatcher, TicketRepository
from support_inbox_copilot.models import Category, MatchMethod

from .conftest import make_email, make_ticket


@pytest.fixture
def repo():
    return TicketRepository(
        [
            make_ticket("TKT-100", order_id="ORD-50001", category="technical", status="open"),
            make_ticket(
                "TKT-101",
                order_id=None,
                category="billing",
                status="open",
                product="Brightline Plus Monthly",
            ),
            make_ticket(
                "TKT-200",
                customer_email="other@example.com",
                customer_name="Other Person",
                order_id="ORD-60001",
                category="refund",
                status="in_progress",
            ),
            make_ticket(
                "TKT-300",
                customer_email="closed@example.com",
                order_id="ORD-70001",
                category="order_status",
                status="closed",
            ),
        ]
    )


def _match(repo, email, category):
    return TicketMatcher(repo).match(email, extract(email), category)


def test_explicit_ticket_reference_wins(repo):
    email = make_email(body="Any update on TKT-101? Also my order ORD-50001.", subject="Question")
    match = _match(repo, email, Category.BILLING)
    assert match.ticket.ticket_id == "TKT-101"
    assert match.method is MatchMethod.TICKET_ID
    assert match.identity_verified
    assert match.confidence == 1.0


def test_ticket_reference_is_case_insensitive(repo):
    match = _match(repo, make_email(body="re tkt-100 please"), Category.TECHNICAL)
    assert match.ticket.ticket_id == "TKT-100"


def test_ticket_of_another_customer_is_matched_but_not_verified(repo):
    email = make_email(body="Update on TKT-200 please", sender="stranger@example.com")
    match = _match(repo, email, Category.REFUND)
    assert match.ticket.ticket_id == "TKT-200"
    assert not match.identity_verified
    assert match.confidence < 1.0
    assert any("not the customer" in n for n in match.notes)


def test_unknown_ticket_reference_falls_back_to_sender(repo):
    email = make_email(body="Following up on TKT-99999, my camera is broken")
    match = _match(repo, email, Category.TECHNICAL)
    assert match.ticket.ticket_id == "TKT-100"
    assert match.method is MatchMethod.CUSTOMER_EMAIL
    assert any("TKT-99999" in n for n in match.notes)


def test_order_reference_match(repo):
    match = _match(repo, make_email(body="Where is ORD-50001?"), Category.ORDER_STATUS)
    assert match.ticket.ticket_id == "TKT-100"
    assert match.method is MatchMethod.ORDER_ID
    assert match.identity_verified


def test_order_of_another_customer_is_not_verified(repo):
    match = _match(
        repo, make_email(body="Refund for ORD-60001", sender="me@workmail.example"), Category.REFUND
    )
    assert match.ticket.ticket_id == "TKT-200"
    assert match.method is MatchMethod.ORDER_ID
    assert not match.identity_verified


def test_sender_match_uses_category_compatibility(repo):
    match = _match(repo, make_email(body="I was charged twice"), Category.BILLING)
    assert match.ticket.ticket_id == "TKT-101"
    assert match.method is MatchMethod.CUSTOMER_EMAIL


def test_generic_update_request_with_several_open_tickets_is_ambiguous(repo):
    match = _match(repo, make_email(body="Any update on my case?"), Category.GENERAL_ENQUIRY)
    assert match.ticket is None
    assert match.ambiguous
    assert set(match.candidates) == {"TKT-100", "TKT-101"}


def test_unrelated_closed_ticket_is_not_used(repo):
    email = make_email(
        body="Please cancel my subscription and refund it", sender="closed@example.com"
    )
    match = _match(repo, email, Category.REFUND)
    assert match.ticket is None
    assert match.method is MatchMethod.NONE


def test_unknown_sender_has_no_match(repo):
    match = _match(repo, make_email(body="Hello", sender="new@example.com"), Category.TECHNICAL)
    assert not match.matched
    assert match.method is MatchMethod.NONE
