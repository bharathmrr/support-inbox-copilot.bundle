"""End-to-end processing of the supplied inbox and output files."""

from __future__ import annotations

import csv
import json
from dataclasses import replace

import pytest

from support_inbox_copilot import pipeline as pipeline_module
from support_inbox_copilot.loaders import DataLoadError, load_inbox
from support_inbox_copilot.models import ReviewStatus
from support_inbox_copilot.output import CSV_COLUMNS
from support_inbox_copilot.pipeline import run_pipeline


def test_every_inbox_record_has_exactly_one_result(pipeline_result, data_settings):
    records = load_inbox(data_settings.inbox_path).records
    results = pipeline_result.results
    assert len(results) == len(records)
    assert [r.email.position for r in results] == list(range(1, len(records) + 1))
    assert len({r.email.record_id for r in results}) == len(results)
    recon = pipeline_result.summary["reconciliation"]
    assert recon["every_input_has_result"] and recon["unique_record_ids"]
    assert recon["missing_input_positions"] == []


def test_output_files_are_written_and_consistent(pipeline_result, data_settings):
    out = data_settings.output_dir
    data = json.loads((out / "processed_emails.json").read_text())
    summary = json.loads((out / "processing_summary.json").read_text())
    with (out / "processed_emails.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    assert len(data) == len(rows) == summary["totals"]["processed"] == len(pipeline_result.results)
    assert list(rows[0].keys()) == CSV_COLUMNS
    assert [d["record_id"] for d in data] == [r["record_id"] for r in rows]
    assert sum(summary["by_status"].values()) == len(data)
    assert sum(summary["by_category"].values()) == len(data)
    assert sum(summary["by_priority"].values()) == len(data)
    for item in data:
        assert item["review"]["status"] in {s.value for s in ReviewStatus}
        assert item["suggested_reply"]["auto_send"] is False


def test_csv_round_trips_multiline_replies(data_settings):
    with (data_settings.output_dir / "processed_emails.csv").open(
        newline="", encoding="utf-8"
    ) as handle:
        rows = {r["record_id"]: r for r in csv.DictReader(handle)}
    assert rows["MSG-0001"]["suggested_reply"].startswith("Hi Priya,\n\n")


def test_processing_is_deterministic(data_settings, tmp_path):
    first = run_pipeline(replace(data_settings, output_dir=tmp_path / "a"))
    second = run_pipeline(replace(data_settings, output_dir=tmp_path / "b"))
    assert [r.to_dict() for r in first.results] == [r.to_dict() for r in second.results]


def test_one_failing_email_does_not_stop_the_batch(data_settings, tmp_path, monkeypatch):
    real_classify = pipeline_module.classify

    def flaky(email, extracted, ticket_hint=None):
        if email.record_id == "MSG-0010":
            raise RuntimeError("boom")
        return real_classify(email, extracted, ticket_hint)

    monkeypatch.setattr(pipeline_module, "classify", flaky)
    result = run_pipeline(replace(data_settings, output_dir=tmp_path))
    failed = {r.email.record_id: r for r in result.results}["MSG-0010"]
    assert failed.processing_error == "RuntimeError: boom"
    assert failed.review.status is ReviewStatus.NEEDS_HUMAN_REVIEW
    assert len(result.results) == result.summary["totals"]["input_records"]
    assert result.summary["processing_errors"] == [
        {"record_id": "MSG-0010", "error": "RuntimeError: boom"}
    ]


def test_missing_ticket_file_fails_fast(data_settings, tmp_path):
    with pytest.raises(DataLoadError):
        run_pipeline(
            replace(data_settings, tickets_path=tmp_path / "missing.csv", output_dir=tmp_path)
        )


def test_llm_provider_without_key_falls_back_to_templates(data_settings, tmp_path):
    settings = replace(
        data_settings, output_dir=tmp_path, llm_provider="anthropic", anthropic_api_key=None
    )
    result = run_pipeline(settings)
    assert result.summary["llm"]["enabled"] is False
    assert {r.reply.generator for r in result.results if r.reply.body} == {"template"}
