"""FastAPI application: JSON API plus the static review dashboard.

The dashboard reads the same ``processed_emails.json`` / ``processing_summary.json``
files the pipeline writes, so what reviewers see is exactly what was exported.
There is intentionally no endpoint that sends email.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..config import Settings
from ..loaders import DataLoadError
from ..models import Priority
from ..output import CSV_NAME, JSON_NAME, SUMMARY_NAME
from ..pipeline import run_pipeline

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"
DOWNLOADS = {"json": JSON_NAME, "csv": CSV_NAME, "summary": SUMMARY_NAME}
STATUS_ORDER = {"ESCALATE": 0, "NEEDS_HUMAN_REVIEW": 1, "READY_FOR_REVIEW": 2}


class ResultStore:
    """Thread-safe holder for the latest processed results."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self.emails: list[dict[str, Any]] = []
        self.summary: dict[str, Any] = {}

    @property
    def json_path(self) -> Path:
        return self.settings.output_dir / JSON_NAME

    @property
    def summary_path(self) -> Path:
        return self.settings.output_dir / SUMMARY_NAME

    def load(self) -> None:
        if not (self.json_path.exists() and self.summary_path.exists()):
            self.reprocess()
            return
        with self._lock:
            self.emails = json.loads(self.json_path.read_text(encoding="utf-8"))
            self.summary = json.loads(self.summary_path.read_text(encoding="utf-8"))

    def reprocess(self) -> dict[str, Any]:
        result = run_pipeline(self.settings, write=True)
        with self._lock:
            self.emails = [r.to_dict() for r in result.results]
            self.summary = result.summary
        return self.summary

    def get(self, record_id: str) -> dict[str, Any] | None:
        return next((e for e in self.emails if e["record_id"] == record_id), None)


def _row(email: dict[str, Any]) -> dict[str, Any]:
    return {
        "record_id": email["record_id"],
        "received_at": email["received_at"],
        "sender": email["sender"],
        "subject": email["subject"],
        "category": email["classification"]["category"],
        "category_label": email["classification"]["category_label"],
        "priority": email["priority"]["priority"],
        "status": email["review"]["status"],
        "ticket_id": email["ticket_match"]["ticket_id"],
        "risk_flags": email["risk"]["flags"],
        "has_issues": bool(email["validation_issues"]),
    }


def _matches_query(email: dict[str, Any], q: str) -> bool:
    haystack = " ".join(
        str(v or "")
        for v in (
            email["record_id"],
            email["subject"],
            email["body"],
            email["sender"].get("name"),
            email["sender"].get("email"),
            email["ticket_match"]["ticket_id"],
        )
    ).lower()
    return q.lower() in haystack


def create_app(settings: Settings | None = None, store: ResultStore | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = store or ResultStore(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if not store.emails:
            store.load()
        yield

    app = FastAPI(
        title="Support Inbox Copilot",
        description="AI-assisted support triage. Drafts only; nothing is ever sent.",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.store = store

    def ensure_loaded() -> None:
        if not store.emails:
            try:
                store.load()
            except DataLoadError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "emails_loaded": len(store.emails), "auto_send": False}

    @app.get("/api/summary")
    def summary() -> dict[str, Any]:
        ensure_loaded()
        return store.summary

    @app.get("/api/emails")
    def list_emails(
        status: str | None = None,
        category: str | None = None,
        priority: str | None = None,
        q: str | None = Query(default=None, max_length=200),
    ) -> dict[str, Any]:
        ensure_loaded()
        items = store.emails
        if status:
            items = [e for e in items if e["review"]["status"] == status]
        if category:
            items = [e for e in items if e["classification"]["category"] == category]
        if priority:
            items = [e for e in items if e["priority"]["priority"] == priority]
        if q:
            items = [e for e in items if _matches_query(e, q)]
        items = sorted(
            items,
            key=lambda e: (
                STATUS_ORDER.get(e["review"]["status"], 9),
                Priority(e["priority"]["priority"]).rank,
                e["position"],
            ),
        )
        return {"count": len(items), "items": [_row(e) for e in items]}

    @app.get("/api/emails/{record_id}")
    def get_email(record_id: str) -> dict[str, Any]:
        ensure_loaded()
        email = store.get(record_id)
        if email is None:
            raise HTTPException(status_code=404, detail=f"No processed email with id {record_id}")
        return email

    @app.post("/api/process")
    def reprocess() -> dict[str, Any]:
        try:
            return store.reprocess()
        except DataLoadError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/download/{name}")
    def download(name: str) -> FileResponse:
        ensure_loaded()
        filename = DOWNLOADS.get(name)
        if filename is None:
            raise HTTPException(status_code=404, detail="Unknown download")
        path = settings.output_dir / filename
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"{filename} has not been generated yet")
        return FileResponse(path, filename=filename)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
