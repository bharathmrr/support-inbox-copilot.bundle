"""Shared fixtures and small builders for domain objects."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from support_inbox_copilot.config import Settings
from support_inbox_copilot.models import Email, Ticket

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
REFERENCE_TIME = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def make_email(
    body: str = "",
    subject: str = "",
    sender: str | None = "customer@example.com",
    name: str | None = "Casey Customer",
    record_id: str = "MSG-T1",
    attachments: list[str] | None = None,
) -> Email:
    return Email(
        position=1,
        record_id=record_id,
        message_id=record_id,
        thread_id=None,
        received_at=REFERENCE_TIME,
        received_at_raw=REFERENCE_TIME.isoformat(),
        sender_name=name,
        sender_email=sender,
        to="support@brightline-home.example",
        subject=subject,
        body=body,
        attachments=attachments or [],
    )


def make_ticket(ticket_id: str = "TKT-1", **overrides) -> Ticket:
    base = Ticket(
        ticket_id=ticket_id,
        customer_name="Casey Customer",
        customer_email="customer@example.com",
        order_id="ORD-11111",
        product="Brightline Cam 2",
        category="technical",
        status="open",
        priority="medium",
        subject="Test ticket",
        created_at=datetime(2026, 12, 10, tzinfo=UTC),
        updated_at=datetime(2026, 12, 15, tzinfo=UTC),
        assigned_team="technical_support",
        refund_status="none",
        refund_amount=None,
        last_agent_note=None,
        source_row=2,
    )
    if "refund_amount" in overrides and overrides["refund_amount"] is not None:
        overrides["refund_amount"] = Decimal(str(overrides["refund_amount"]))
    return replace(base, **overrides)


@pytest.fixture(scope="session")
def data_settings(tmp_path_factory) -> Settings:
    """Settings pointing at the real supplied data files, writing to a temp dir."""
    return Settings(
        inbox_path=DATA_DIR / "client-inbox.json",
        tickets_path=DATA_DIR / "service-tickets.csv",
        output_dir=tmp_path_factory.mktemp("output"),
        reference_time=REFERENCE_TIME,
    )


@pytest.fixture(scope="session")
def pipeline_result(data_settings):
    from support_inbox_copilot.pipeline import (
        run_pipeline,  # imported lazily: unit tests don't need it
    )

    return run_pipeline(data_settings, write=True)


@pytest.fixture(scope="session")
def results_by_id(pipeline_result):
    return {r.email.record_id: r for r in pipeline_result.results}
