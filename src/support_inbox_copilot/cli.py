"""Command line entry point.

support-inbox-copilot process   # process inbox, write output/ files
support-inbox-copilot serve     # dashboard over existing output (processes first if missing)
support-inbox-copilot run       # process, then serve (the one-command path)
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import replace
from pathlib import Path

from .config import Settings
from .loaders import DataLoadError
from .pipeline import run_pipeline


def _settings_from_args(args: argparse.Namespace) -> Settings:
    settings = Settings.from_env()
    overrides = {}
    if args.inbox:
        overrides["inbox_path"] = Path(args.inbox)
    if args.tickets:
        overrides["tickets_path"] = Path(args.tickets)
    if args.output:
        overrides["output_dir"] = Path(args.output)
    if getattr(args, "port", None):
        overrides["port"] = args.port
    if getattr(args, "host", None):
        overrides["host"] = args.host
    return replace(settings, **overrides) if overrides else settings


def _print_summary(summary: dict) -> None:
    totals = summary["totals"]
    print("\nSupport Inbox Copilot - processing complete")
    print(f"  emails processed     : {totals['processed']} / {totals['input_records']}")
    print(f"  READY_FOR_REVIEW     : {totals['ready_for_review']}")
    print(f"  NEEDS_HUMAN_REVIEW   : {totals['needs_human_review']}")
    print(f"  ESCALATE             : {totals['escalate']}")
    print(f"  matched to a ticket  : {totals['with_matched_ticket']}")
    print(
        "  priority             : "
        + ", ".join(f"{k} {v}" for k, v in summary["by_priority"].items())
    )
    ok = summary["reconciliation"]["every_input_has_result"]
    print(f"  every email has a result: {'yes' if ok else 'NO - see processing_summary.json'}")
    print("  emails sent          : 0 (drafts only)\n")


def _process(settings: Settings) -> int:
    try:
        result = run_pipeline(settings)
    except DataLoadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _print_summary(result.summary)
    for name, path in result.output_paths.items():
        print(f"  wrote {name:<8}: {path}")
    return 0


def _serve(settings: Settings) -> int:
    import uvicorn

    from .web.app import create_app

    app = create_app(settings)
    print(f"\nDashboard: http://{settings.host}:{settings.port}  (Ctrl+C to stop)\n")
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")
    return 0


def _export_static(settings: Settings, out: str) -> int:
    from .web.static_export import export_static_site

    try:
        site, result = export_static_site(settings, out)
    except DataLoadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _print_summary(result.summary)
    print(f"  static site    : {site}/index.html")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="support-inbox-copilot", description=__doc__.splitlines()[0]
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command")
    for name in ("process", "serve", "run", "export-static"):
        p = sub.add_parser(name)
        p.add_argument("--inbox", help="path to the inbox JSON export")
        p.add_argument("--tickets", help="path to the ticket export (.csv or .json)")
        p.add_argument("--output", help="output directory")
        if name in ("serve", "run"):
            p.add_argument("--host")
            p.add_argument("--port", type=int)
        if name == "export-static":
            p.add_argument(
                "--out", default="site", help="directory for the static site (default: site)"
            )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    command = args.command or "run"
    if args.command is None:
        args = parser.parse_args(["run", *(argv or [])])
    settings = _settings_from_args(args)

    if command == "process":
        return _process(settings)
    if command == "serve":
        return _serve(settings)
    if command == "export-static":
        return _export_static(settings, args.out)
    code = _process(settings)
    return code if code else _serve(settings)


if __name__ == "__main__":
    raise SystemExit(main())
