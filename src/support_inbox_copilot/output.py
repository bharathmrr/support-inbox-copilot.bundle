"""Output generation: processed_emails.json, processed_emails.csv, processing_summary.json.

Files are written atomically (temp file + rename) so the dashboard never
reads a half-written file while a reprocess is running.
"""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from .models import Category, Priority, ProcessedEmail, ReviewStatus

JSON_NAME = "processed_emails.json"
CSV_NAME = "processed_emails.csv"
SUMMARY_NAME = "processing_summary.json"

CSV_COLUMNS = [
    "record_id",
    "position",
    "message_id",
    "received_at",
    "sender_name",
    "sender_email",
    "subject",
    "category",
    "secondary_categories",
    "classification_confidence",
    "priority",
    "priority_score",
    "review_status",
    "review_explanation",
    "escalation_teams",
    "risk_flags",
    "sentiment",
    "matched_ticket_id",
    "match_method",
    "match_confidence",
    "identity_verified",
    "missing_information",
    "conflicts",
    "validation_issues",
    "reply_generator",
    "reply_recommended",
    "reply_placeholders",
    "guardrail_flags",
    "suggested_reply_subject",
    "suggested_reply",
]


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def to_csv_row(result: ProcessedEmail) -> dict[str, Any]:
    e = result.email
    return {
        "record_id": e.record_id,
        "position": e.position,
        "message_id": e.message_id or "",
        "received_at": e.received_at.isoformat() if e.received_at else (e.received_at_raw or ""),
        "sender_name": e.sender_name or "",
        "sender_email": e.sender_email or "",
        "subject": e.subject,
        "category": result.classification.category.value,
        "secondary_categories": "; ".join(c.value for c in result.classification.secondary),
        "classification_confidence": f"{result.classification.confidence:.2f}",
        "priority": result.priority.priority.value,
        "priority_score": result.priority.score,
        "review_status": result.review.status.value,
        "review_explanation": result.review.explanation,
        "escalation_teams": "; ".join(result.review.escalation_teams),
        "risk_flags": "; ".join(f.value for f in result.risk.flags),
        "sentiment": result.risk.sentiment,
        "matched_ticket_id": result.match.ticket.ticket_id if result.match.ticket else "",
        "match_method": result.match.method.value,
        "match_confidence": f"{result.match.confidence:.2f}",
        "identity_verified": str(result.match.identity_verified).lower(),
        "missing_information": "; ".join(
            f.message for f in result.findings if f.kind.value == "missing"
        ),
        "conflicts": "; ".join(f.message for f in result.findings if f.kind.value == "conflict"),
        "validation_issues": "; ".join(f"{i.severity.value}:{i.code}" for i in e.issues),
        "reply_generator": result.reply.generator,
        "reply_recommended": str(result.reply.reply_recommended).lower(),
        "reply_placeholders": len(result.reply.placeholders),
        "guardrail_flags": "; ".join(result.reply.guardrail_flags),
        "suggested_reply_subject": result.reply.subject,
        "suggested_reply": result.reply.body,
    }


def render_csv(results: list[ProcessedEmail]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, quoting=csv.QUOTE_MINIMAL)
    writer.writeheader()
    for result in results:
        writer.writerow(to_csv_row(result))
    return buffer.getvalue()


def build_summary(
    results: list[ProcessedEmail],
    *,
    input_record_count: int,
    generated_at: str,
    reference_time: str,
    inputs: dict[str, Any],
    ticket_issues: list[dict[str, Any]],
    llm: dict[str, Any],
) -> dict[str, Any]:
    status_counts = Counter(r.review.status.value for r in results)
    category_counts = Counter(r.classification.category.value for r in results)
    priority_counts = Counter(r.priority.priority.value for r in results)
    risk_counts = Counter(f.value for r in results for f in r.risk.flags)
    team_counts = Counter(t for r in results for t in r.review.escalation_teams)
    match_counts = Counter(r.match.method.value for r in results)
    reason_counts = Counter(reason.code for r in results for reason in r.review.reasons)
    issue_counts = Counter(i.code for r in results for i in r.email.issues)
    finding_counts = Counter(f.code for r in results for f in r.findings)

    output_positions = sorted(r.email.position for r in results)
    expected = list(range(1, input_record_count + 1))
    missing_positions = sorted(set(expected) - set(output_positions))
    record_ids = [r.email.record_id for r in results]

    return {
        "generated_at": generated_at,
        "reference_time": reference_time,
        "auto_send": False,
        "note": "Drafts only. No email was sent by this system.",
        "inputs": inputs,
        "totals": {
            "input_records": input_record_count,
            "processed": len(results),
            "ready_for_review": status_counts.get(ReviewStatus.READY_FOR_REVIEW.value, 0),
            "needs_human_review": status_counts.get(ReviewStatus.NEEDS_HUMAN_REVIEW.value, 0),
            "escalate": status_counts.get(ReviewStatus.ESCALATE.value, 0),
            "with_matched_ticket": sum(1 for r in results if r.match.matched),
            "replies_recommended": sum(1 for r in results if r.reply.reply_recommended),
        },
        "by_status": {s.value: status_counts.get(s.value, 0) for s in ReviewStatus},
        "by_category": {c.value: category_counts.get(c.value, 0) for c in Category},
        "category_labels": {c.value: c.label for c in Category},
        "by_priority": {p.value: priority_counts.get(p.value, 0) for p in Priority},
        "by_match_method": dict(match_counts),
        "risk_flags": dict(risk_counts),
        "escalation_teams": dict(team_counts),
        "review_reason_counts": dict(reason_counts.most_common()),
        "finding_counts": dict(finding_counts.most_common()),
        "email_validation_issue_counts": dict(issue_counts.most_common()),
        "ticket_validation_issues": ticket_issues,
        "guardrails": {
            "drafts_with_guardrail_edits": sum(
                1 for r in results if any(not f.startswith("llm") for f in r.reply.guardrail_flags)
            ),
            "drafts_with_placeholders": sum(1 for r in results if r.reply.placeholders),
        },
        "llm": llm,
        "processing_errors": [
            {"record_id": r.email.record_id, "error": r.processing_error}
            for r in results
            if r.processing_error
        ],
        "reconciliation": {
            "every_input_has_result": not missing_positions and len(results) == input_record_count,
            "missing_input_positions": missing_positions,
            "unique_record_ids": len(set(record_ids)) == len(record_ids),
        },
    }


def write_outputs(
    results: list[ProcessedEmail], summary: dict[str, Any], output_dir: Path
) -> dict[str, Path]:
    output_dir = Path(output_dir)
    paths = {
        "json": output_dir / JSON_NAME,
        "csv": output_dir / CSV_NAME,
        "summary": output_dir / SUMMARY_NAME,
    }
    _atomic_write(
        paths["json"],
        json.dumps([r.to_dict() for r in results], indent=2, ensure_ascii=False) + "\n",
    )
    _atomic_write(paths["csv"], render_csv(results))
    _atomic_write(paths["summary"], json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    return paths
