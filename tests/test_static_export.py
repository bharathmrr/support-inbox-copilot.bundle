"""Static export used for the GitHub Pages live demo."""

from __future__ import annotations

import json

from support_inbox_copilot.cli import main
from support_inbox_copilot.web.static_export import STATIC_MODE_META, export_static_site


def test_export_builds_self_contained_static_site(data_settings, tmp_path):
    site, result = export_static_site(data_settings, tmp_path / "site")

    index = (site / "index.html").read_text()
    assert STATIC_MODE_META in index
    # Relative asset paths so the site works under https://<user>.github.io/<repo>/
    assert 'href="/' not in index and 'src="/' not in index
    for asset in ("static/app.js", "static/styles.css", ".nojekyll"):
        assert (site / asset).exists(), asset

    data = json.loads((site / "data" / "processed_emails.json").read_text())
    summary = json.loads((site / "data" / "processing_summary.json").read_text())
    assert (site / "data" / "processed_emails.csv").exists()
    assert len(data) == len(result.results) == summary["totals"]["processed"]
    assert summary["reconciliation"]["every_input_has_result"] is True


def test_export_replaces_previous_build(data_settings, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "stale.txt").write_text("old")
    export_static_site(data_settings, site)
    assert not (site / "stale.txt").exists()


def test_cli_export_static(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path.parent)  # no .env here
    out = tmp_path / "site"
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    code = main(
        [
            "export-static",
            "--inbox",
            str(root / "data" / "client-inbox.json"),
            "--tickets",
            str(root / "data" / "service-tickets.csv"),
            "--out",
            str(out),
        ]
    )
    assert code == 0
    assert (out / "index.html").exists()
    assert "static site" in capsys.readouterr().out
