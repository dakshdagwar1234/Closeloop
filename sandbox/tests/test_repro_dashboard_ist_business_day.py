"""Test that dashboard collections respect IST business day boundaries and only count successful payments.

The documented behavior (see docs/dashboard_metrics.md) requires:
- Only payments with status='success' are counted.
- The business day is defined in IST (UTC+05:30) as 18:30 UTC of the previous day up to 18:29:59 UTC of the given day.

The seeded data contains several payments around the date 2026-12-10. The expected totals are calculated manually
and should be:
    agent 1 (Aarav Mehta)   -> 1,000.00 (success on 2026-12-10T09:00:00Z)
    agent 2 (Priya Sharma) -> 2,000.00 (success on 2026-12-10T14:00:00Z)
    agent 3 (Rohan Verma)   -> 1,500.00 (success on 2026-12-09T20:00:00Z, which falls into the IST business day for 2026-12-10)
    total_collected         -> 4,500.00

The current implementation incorrectly includes reversed payments and uses DATE(p.paid_at) = ?, which does not apply the IST window.
This test will therefore fail until the implementation is corrected.
"""

from pathlib import Path
import sqlite3
import pytest
from fastapi.testclient import TestClient

from sandbox.main import app, get_config
from sandbox.config import SandboxConfig
from sandbox.seed import seed_database


@pytest.fixture()
def sandbox_env(tmp_path: Path):
    """Create an isolated, seeded database and override the config for the FastAPI app."""
    db_path = tmp_path / "collections.db"
    log_path = tmp_path / "collections.log"
    # deterministic seed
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
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_dashboard_ist_business_day_counts_success_only(sandbox_env: TestClient) -> None:
    client = sandbox_env
    # Query the business day for 2026-12-10 (IST)
    response = client.get("/dashboard/collections", params={"date": "2026-12-10"})
    assert response.status_code == 200, f"Unexpected status: {response.status_code}\n{response.text}"
    data = response.json()

    # Basic shape checks
    assert data["date"] == "2026-12-10"
    assert data["timezone"] == "IST"
    assert isinstance(data["total_collected"], float)
    assert isinstance(data["agents"], list)
    assert len(data["agents"]) == 3

    # Expected per‑agent totals (hand‑calculated)
    expected_totals = {
        1: 1000.0,  # Aarav Mehta
        2: 2000.0,  # Priya Sharma
        3: 1500.0,  # Rohan Verma
    }

    # Verify each agent's total and compute the sum
    computed_sum = 0.0
    for agent in data["agents"]:
        aid = agent["agent_id"]
        assert aid in expected_totals, f"Unexpected agent_id {aid} in response"
        expected = expected_totals[aid]
        actual = round(agent["total_collected"], 2)
        assert actual == expected, f"Agent {aid} total_collected {actual} != expected {expected}"
        computed_sum += actual

    # Verify the overall total matches the sum of agents and the hand‑calculated total
    computed_sum = round(computed_sum, 2)
    assert data["total_collected"] == computed_sum == 4500.0
