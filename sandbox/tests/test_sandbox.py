"""Baseline tests for the sandbox collections service."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import pytest

from sandbox.config import SandboxConfig
from sandbox.db import init_db
from sandbox.main import app, get_config, get_current_utc
from sandbox.seed import seed_database


@pytest.fixture()
def sandbox_env(tmp_path: Path):
    """Provide an isolated, deterministically seeded database and log file."""
    db_path = tmp_path / "collections.db"
    log_path = tmp_path / "collections.log"
    seed_database(db_path=db_path, log_file_path=log_path)

    base_cfg = get_config()
    test_cfg = SandboxConfig(
        calling_window=base_cfg.calling_window,
        log_file_path=log_path,
        log_level=base_cfg.log_level,
        db_path=db_path,
    )
    app.dependency_overrides[get_config] = lambda: test_cfg
    try:
        yield test_cfg, TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_health(sandbox_env) -> None:
    _, client = sandbox_env
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "collections-sandbox"}


def test_dashboard_collections_response_shape(sandbox_env) -> None:
    _, client = sandbox_env
    response = client.get("/dashboard/collections", params={"date": "2026-12-10"})
    assert response.status_code == 200

    body = response.json()
    assert body["date"] == "2026-12-10"
    assert body["timezone"] == "IST"
    assert isinstance(body["total_collected"], float)
    assert len(body["agents"]) == 3

    agent_sum = round(sum(a["total_collected"] for a in body["agents"]), 2)
    assert body["total_collected"] == agent_sum


def test_dashboard_excludes_failed_payments(tmp_path: Path) -> None:
    db_path = tmp_path / "failed_check.db"
    log_path = tmp_path / "failed_check.log"
    init_db(db_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO agents (id, name, team, created_at) VALUES (1, 'Aarav Mehta', 'North', '2026-12-01T04:00:00Z')"
        )
        conn.execute(
            "INSERT INTO customers (id, name, phone, agent_id, created_at) VALUES (1, 'Ananya Iyer', '+919800000001', 1, '2026-12-01T04:30:00Z')"
        )
        conn.execute(
            "INSERT INTO payments (id, customer_id, agent_id, amount, status, paid_at) VALUES (1, 1, 1, 1000.0, 'success', '2026-12-15T09:00:00Z')"
        )
        conn.execute(
            "INSERT INTO payments (id, customer_id, agent_id, amount, status, paid_at) VALUES (2, 1, 1, 500.0, 'failed', '2026-12-15T10:00:00Z')"
        )
        conn.commit()

    base_cfg = get_config()
    test_cfg = SandboxConfig(
        calling_window=base_cfg.calling_window,
        log_file_path=log_path,
        log_level=base_cfg.log_level,
        db_path=db_path,
    )
    app.dependency_overrides[get_config] = lambda: test_cfg
    try:
        client = TestClient(app)
        response = client.get("/dashboard/collections", params={"date": "2026-12-15"})
        assert response.status_code == 200
        assert response.json()["total_collected"] == 1000.0
    finally:
        app.dependency_overrides.clear()


def test_dashboard_requires_valid_date(sandbox_env) -> None:
    _, client = sandbox_env
    assert client.get("/dashboard/collections").status_code == 422
    assert (
        client.get("/dashboard/collections", params={"date": "not-a-date"}).status_code
        == 422
    )


def test_start_call_allowed_during_business_hours(sandbox_env) -> None:
    cfg, client = sandbox_env
    # 05:00 UTC == 10:30 IST (within 08:00-19:00 IST allowed window)
    app.dependency_overrides[get_current_utc] = lambda: datetime(
        2026, 12, 10, 5, 0, 0, tzinfo=timezone.utc
    )
    response = client.post(
        "/calls",
        json={"agent_id": 1, "customer_id": 1, "notes": "Morning follow-up"},
    )
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "initiated"
    assert data["agent_id"] == 1
    assert data["customer_id"] == 1
    assert "+05:30" in data["attempted_at_ist"]

    log_lines = [
        json.loads(line)
        for line in cfg.log_file_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(entry.get("event") == "call_initiated" for entry in log_lines)


def test_start_call_blocked_during_restricted_hours(sandbox_env) -> None:
    cfg, client = sandbox_env
    # 14:30 UTC == 20:00 IST (inside 19:00-08:00 IST blocked window)
    app.dependency_overrides[get_current_utc] = lambda: datetime(
        2026, 12, 10, 14, 30, 0, tzinfo=timezone.utc
    )
    evening_resp = client.post(
        "/calls",
        json={"agent_id": 2, "customer_id": 3, "notes": "Evening attempt"},
    )
    assert evening_resp.status_code == 403
    evening_data = evening_resp.json()
    assert evening_data["status"] == "blocked"
    assert evening_data["blocked_window"] == "19:00-08:00 IST"
    assert "19:00" in evening_data["reason"]

    # 02:00 UTC == 07:30 IST (inside 19:00-08:00 IST blocked window)
    app.dependency_overrides[get_current_utc] = lambda: datetime(
        2026, 12, 11, 2, 0, 0, tzinfo=timezone.utc
    )
    morning_resp = client.post(
        "/calls",
        json={"agent_id": 2, "customer_id": 3, "notes": "Early morning attempt"},
    )
    assert morning_resp.status_code == 403
    assert morning_resp.json()["status"] == "blocked"

    log_lines = [
        json.loads(line)
        for line in cfg.log_file_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    blocked_events = [e for e in log_lines if e.get("event") == "call_blocked"]
    assert len(blocked_events) == 2
    assert blocked_events[0]["reason"] == cfg.calling_window.reason


def test_start_call_missing_entities_returns_404(sandbox_env) -> None:
    _, client = sandbox_env
    app.dependency_overrides[get_current_utc] = lambda: datetime(
        2026, 12, 10, 5, 0, 0, tzinfo=timezone.utc
    )
    missing_agent = client.post("/calls", json={"agent_id": 999, "customer_id": 1})
    assert missing_agent.status_code == 404

    missing_customer = client.post("/calls", json={"agent_id": 1, "customer_id": 999})
    assert missing_customer.status_code == 404


def test_seed_is_deterministic(tmp_path: Path) -> None:
    db_one = tmp_path / "one.db"
    db_two = tmp_path / "two.db"
    log_path = tmp_path / "seed.log"

    seed_database(db_path=db_one, log_file_path=log_path)
    seed_database(db_path=db_two, log_file_path=log_path)

    with sqlite3.connect(db_one) as c1, sqlite3.connect(db_two) as c2:
        for table in ("agents", "customers", "payments", "call_attempts"):
            rows1 = c1.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            rows2 = c2.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            assert rows1 == rows2
