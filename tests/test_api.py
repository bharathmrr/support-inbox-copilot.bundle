"""Dashboard API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from support_inbox_copilot.web.app import create_app


@pytest.fixture(scope="module")
def client(data_settings, pipeline_result):
    with TestClient(create_app(data_settings)) as test_client:
        yield test_client


def test_health_reports_drafts_only(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["auto_send"] is False


def test_summary(client, pipeline_result):
    summary = client.get("/api/summary").json()
    assert summary["totals"]["processed"] == len(pipeline_result.results)


def test_list_is_sorted_by_severity_and_filterable(client):
    items = client.get("/api/emails").json()["items"]
    assert items[0]["status"] == "ESCALATE"
    escalated = client.get("/api/emails", params={"status": "ESCALATE"}).json()
    assert escalated["count"] > 0 and all(i["status"] == "ESCALATE" for i in escalated["items"])
    search = client.get("/api/emails", params={"q": "TKT-10433"}).json()
    assert {i["record_id"] for i in search["items"]} == {"MSG-0004", "MSG-0004-DUP1"}


def test_detail_and_404(client):
    detail = client.get("/api/emails/MSG-0001").json()
    assert detail["ticket_match"]["ticket_id"] == "TKT-10421"
    assert detail["suggested_reply"]["body"]
    assert client.get("/api/emails/NOPE").status_code == 404


def test_downloads(client):
    response = client.get("/api/download/csv")
    assert response.status_code == 200
    assert response.text.startswith("record_id,")
    assert client.get("/api/download/passwords").status_code == 404


def test_dashboard_page_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Support Inbox Copilot" in response.text
    assert client.get("/static/app.js").status_code == 200


def test_there_is_no_send_endpoint(client):
    assert client.post("/api/send", json={}).status_code in (404, 405)
    paths = {route.path for route in client.app.routes}
    assert not any("send" in path for path in paths)


def test_reprocess_regenerates_outputs(client):
    response = client.post("/api/process")
    assert response.status_code == 200
    assert response.json()["reconciliation"]["every_input_has_result"] is True
