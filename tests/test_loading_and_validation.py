"""Missing or malformed input data."""

from __future__ import annotations

import json

import pytest

from support_inbox_copilot.loaders import DataLoadError, load_inbox, load_tickets
from support_inbox_copilot.models import Severity
from support_inbox_copilot.validation import parse_email_record, validate_inbox, validate_tickets

# ---------------------------------------------------------------- loaders


def test_missing_inbox_file_raises_clear_error(tmp_path):
    with pytest.raises(DataLoadError, match="not found"):
        load_inbox(tmp_path / "nope.json")


def test_empty_file_raises(tmp_path):
    path = tmp_path / "inbox.json"
    path.write_text("   ")
    with pytest.raises(DataLoadError, match="empty"):
        load_inbox(path)


def test_invalid_json_raises(tmp_path):
    path = tmp_path / "inbox.json"
    path.write_text('{"messages": [ {"message_id": "x", } ]')
    with pytest.raises(DataLoadError, match="not valid JSON"):
        load_inbox(path)


def test_json_object_without_record_list_raises(tmp_path):
    path = tmp_path / "inbox.json"
    path.write_text(json.dumps({"mailbox": "x", "count": 3}))
    with pytest.raises(DataLoadError, match="no record list"):
        load_inbox(path)


def test_inbox_accepts_bare_list_and_wrapped_object(tmp_path):
    bare = tmp_path / "bare.json"
    bare.write_text(json.dumps([{"message_id": "A"}]))
    wrapped = tmp_path / "wrapped.json"
    wrapped.write_text(json.dumps({"exported_at": "now", "emails": [{"message_id": "A"}]}))
    assert len(load_inbox(bare).records) == 1
    loaded = load_inbox(wrapped)
    assert len(loaded.records) == 1
    assert loaded.metadata == {"exported_at": "now"}


def test_ticket_csv_without_ticket_id_column_raises(tmp_path):
    path = tmp_path / "tickets.csv"
    path.write_text("id,email\n1,a@example.com\n")
    with pytest.raises(DataLoadError, match="ticket_id"):
        load_tickets(path)


def test_ticket_unsupported_format_raises(tmp_path):
    path = tmp_path / "tickets.xlsx"
    path.write_text("binary-ish")
    with pytest.raises(DataLoadError, match="unsupported"):
        load_tickets(path)


def test_ticket_json_export_supported(tmp_path):
    path = tmp_path / "tickets.json"
    path.write_text(
        json.dumps(
            {
                "tickets": [
                    {"ticket_id": "TKT-1", "customer_email": "a@example.com", "status": "open"}
                ]
            }
        )
    )
    result = validate_tickets(load_tickets(path).records)
    assert [t.ticket_id for t in result.tickets] == ["TKT-1"]


def test_ticket_csv_with_multiline_note(tmp_path):
    path = tmp_path / "tickets.csv"
    path.write_text(
        'ticket_id,customer_email,status,last_agent_note\nTKT-1,a@example.com,open,"line one\nline two"\n'
    )
    result = validate_tickets(load_tickets(path).records)
    assert result.tickets[0].last_agent_note == "line one\nline two"


# ---------------------------------------------------------------- email validation


def _codes(email):
    return {i.code for i in email.issues}


def test_non_object_record_still_produces_email_with_error():
    email = parse_email_record(None, position=7)
    assert email.record_id == "INVALID-0007"
    assert "invalid_record" in _codes(email)
    assert email.has_errors


def test_invalid_sender_address_is_an_error():
    email = parse_email_record(
        {"message_id": "M1", "from": "bob@@example", "subject": "s", "body": "b"}, 1
    )
    assert "invalid_sender_email" in _codes(email)
    assert email.has_errors


def test_named_sender_string_is_parsed():
    email = parse_email_record(
        {
            "message_id": "M1",
            "from": "Olivia Brown <Olivia.Brown@Example.org>",
            "subject": "s",
            "body": "b",
            "received_at": "2026-12-01T10:00:00Z",
        },
        1,
    )
    assert email.sender_name == "Olivia Brown"
    assert email.sender_email == "olivia.brown@example.org"
    assert email.issues == []


def test_empty_body_is_error_and_bad_timestamp_is_warning():
    email = parse_email_record(
        {
            "message_id": "M1",
            "from": "a@example.com",
            "subject": "Camera",
            "body": "",
            "received_at": "18/12/2026 9am",
        },
        1,
    )
    severities = {i.code: i.severity for i in email.issues}
    assert severities["empty_body"] is Severity.ERROR
    assert severities["invalid_timestamp"] is Severity.WARNING
    assert email.received_at is None


def test_missing_message_id_gets_synthetic_id():
    email = parse_email_record({"from": "a@example.com", "subject": "s", "body": "hello"}, 3)
    assert email.record_id == "INVALID-0003"
    assert "missing_message_id" in _codes(email)


def test_duplicate_message_ids_get_unique_record_ids():
    record = {
        "message_id": "M1",
        "from": "a@example.com",
        "subject": "s",
        "body": "hello",
        "received_at": "2026-12-01T00:00:00Z",
    }
    emails = validate_inbox([record, dict(record), dict(record)])
    assert [e.record_id for e in emails] == ["M1", "M1-DUP1", "M1-DUP2"]
    assert emails[1].duplicate_of == "M1"
    assert "duplicate_message_id" in _codes(emails[2])


# ---------------------------------------------------------------- ticket validation


def test_ticket_rows_missing_id_or_with_bad_fields():
    rows = [
        {"ticket_id": "", "customer_email": "a@example.com", "status": "open"},
        {
            "ticket_id": "TKT-2",
            "customer_email": "not-an-email",
            "status": "open",
            "created_at": "yesterday",
        },
        {
            "ticket_id": "TKT-3",
            "customer_email": "c@example.com",
            "status": "open",
            "refund_amount": "abc",
        },
    ]
    result = validate_tickets(rows)
    assert [t.ticket_id for t in result.tickets] == ["TKT-2", "TKT-3"]
    codes = {i["code"] for i in result.issues}
    assert {
        "missing_ticket_id",
        "invalid_customer_email",
        "invalid_timestamp",
        "invalid_refund_amount",
    } <= codes
    assert result.tickets[0].customer_email is None


def test_conflicting_duplicate_ticket_rows_are_recorded():
    rows = [
        {"ticket_id": "TKT-1", "customer_email": "a@example.com", "status": "in_progress"},
        {"ticket_id": "TKT-1", "customer_email": "a@example.com", "status": "resolved"},
    ]
    result = validate_tickets(rows)
    assert len(result.tickets) == 1
    assert result.tickets[0].status == "in_progress"  # first row wins, conflict is surfaced
    assert "TKT-1" in result.conflicts
    assert any("status" in c for c in result.conflicts["TKT-1"])
