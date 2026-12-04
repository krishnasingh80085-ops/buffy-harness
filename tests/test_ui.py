"""Harness UI API contract: the SPA loads and every panel endpoint answers honestly."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from harness.ui.app import create_app


@pytest.fixture()
def client(harness):
    # No `with` block: the harness is injected already, and tests must not start the
    # background proactive service or the initial health sweep.
    return TestClient(create_app(harness))


def test_index_serves_the_spa_shell(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    body = response.text
    for anchor in ("view-proactive", "view-approvals", "view-integrations", "view-governance"):
        assert f'id="{anchor}"' in body


def test_health_reports_ports_and_ok(client):
    payload = client.get("/api/health").json()
    assert payload["ok"] is True
    assert payload["error"] == ""
    assert set(payload["ports"]) == {"hermes", "ui", "gateway"}
    assert "reachable" in payload["hermes"]


def test_overview_reflects_the_registry_size(client):
    payload = client.get("/api/overview").json()
    assert payload["ok"] is True
    assert payload["integrations"]["total"] == 63
    assert payload["approvals"] == {}
    assert "budget" in payload["governance"]


def test_integrations_matrix_lists_every_adapter(client):
    payload = client.get("/api/integrations").json()
    assert payload["ok"] is True
    assert len(payload["rows"]) == 63
    assert payload["summary"]["total"] == 63
    assert payload["summary"]["implemented"] == 63
    row = payload["rows"][0]
    assert {
        "id", "repo", "url", "subsystem", "purpose", "tier", "adapter", "implemented",
        "requires", "default_health", "mcp_tools", "notes", "status", "detail",
        "latency_ms", "checked_at", "breaker",
    } <= set(row)


def test_unknown_integration_returns_a_clean_error(client):
    payload = client.post("/api/integrations/not-a-real-adapter/self-test").json()
    assert payload["ok"] is False
    assert "unknown integration" in payload["error"]


def test_approval_flow_over_http(client, harness):
    proposal = harness.approvals.propose(
        title="Approve nothing",
        rationale="Exercises the one-tap queue",
        action_class="notify",
    )
    listed = client.get("/api/approvals").json()
    assert listed["ok"] is True
    assert [item["id"] for item in listed["proposals"]] == [proposal.id]
    assert listed["counts"] == {"pending": 1}

    decided = client.post(
        f"/api/approvals/{proposal.id}/approve", json={"actor": "tester", "note": "go"}
    ).json()
    assert decided["ok"] is True
    assert decided["proposal"]["status"] == "executed"
    assert decided["counts"] == {"executed": 1}

    assert client.post("/api/approvals/p-missing/reject", json={}).json()["ok"] is False
    bad = client.post(f"/api/approvals/{proposal.id}/nonsense", json={})
    assert bad.status_code == 400


def test_governance_panel_and_kill_switch_over_http(client):
    payload = client.get("/api/governance").json()
    assert payload["ok"] is True
    assert payload["kill_switch"]["paused"] is False
    assert "budget" in payload and "roles" in payload and "trust" in payload
    assert payload["audit"]["chain_ok"] is True

    paused = client.post(
        "/api/governance/pause", json={"paused": True, "reason": "drill", "actor": "tester"}
    ).json()
    assert paused["ok"] is True
    assert paused["kill_switch"]["paused"] is True
    assert client.get("/api/governance").json()["kill_switch"]["paused"] is True

    client.post("/api/governance/pause", json={"paused": False})
    assert client.get("/api/governance").json()["kill_switch"]["paused"] is False


def test_governance_spend_updates_budget(client):
    payload = client.post(
        "/api/governance/spend", json={"amount_usd": 0.25, "label": "unit", "model": "gpt-4o-mini"}
    ).json()
    assert payload["ok"] is True
    assert payload["budget"]["spent_usd"] == pytest.approx(0.25)

    assert client.post("/api/governance/spend", json={"amount_usd": "lots"}).json()["ok"] is False


def test_memory_write_then_search_and_empty_write(client):
    written = client.post(
        "/api/memory", json={"text": "rotate the gateway token weekly", "kind": "note", "tags": ["ops"]}
    ).json()
    assert written["ok"] is True and written["id"] > 0

    found = client.get("/api/memory", params={"q": "gateway"}).json()
    assert found["ok"] is True
    assert [row["id"] for row in found["rows"]] == [written["id"]]
    assert found["stats"]["total"] == 1

    assert client.post("/api/memory", json={"text": "  "}).json()["ok"] is False


def test_audit_endpoint_reports_a_valid_chain(client):
    payload = client.get("/api/audit").json()
    assert payload["ok"] is True
    assert payload["chain_ok"] is True
    assert isinstance(payload["records"], list)


def test_proactive_and_router_endpoints_answer(client):
    proactive = client.get("/api/proactive").json()
    assert proactive["ok"] is True
    assert "events" in proactive

    route = client.get("/api/router/preview").json()
    assert route["ok"] is True
    assert "route" in route and "providers" in route


def test_app_still_answers_when_harness_construction_fails():
    """Tier-0 rule: a broken harness must never take the SPA down."""
    broken = TestClient(create_app(None))  # no lifespan: harness never gets built
    assert broken.get("/").status_code == 200
    payload = broken.get("/api/overview").json()
    assert payload["ok"] is False
    assert payload["error"]
    assert broken.get("/api/integrations").json()["rows"] == []
    assert broken.get("/api/approvals").json()["items"] == []
