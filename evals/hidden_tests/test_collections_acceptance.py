"""Hidden acceptance tests for the sandbox collections dashboard."""

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from sandbox.config import SandboxConfig
from sandbox.main import app, get_config
from sandbox.seed import seed_database


@pytest.fixture()
def seeded_client(tmp_path: Path):
    """Provide a TestClient backed by an isolated seeded SQLite database."""
    db_path = tmp_path / "eval_collections.db"
    log_path = tmp_path / "eval_collections.log"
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


def _agent_totals_map(payload: dict) -> dict[str, float]:
    return {agent["agent_name"]: agent["total_collected"] for agent in payload["agents"]}


def test_dashboard_excludes_reversed_payments(seeded_client: TestClient) -> None:
    """Only payments with status='success' may count toward collections.

    Hand-calculated expected values for IST business day 2026-12-08
    (all seeded payments on 2026-12-08 are midday UTC/IST):
      - Payment 1: Aarav Mehta, 2000.0, success  (2026-12-08T07:00:00Z -> 12:30 IST) -> counted
      - Payment 2: Aarav Mehta,  500.0, reversed (2026-12-08T10:00:00Z -> 15:30 IST) -> excluded
      - Payment 3: Priya Sharma, 300.0, failed   (2026-12-08T11:00:00Z -> 16:30 IST) -> excluded
    Expected total: 2000.0; Aarav Mehta: 2000.0, Priya Sharma: 0.0, Rohan Verma: 0.0.
    """
    resp = seeded_client.get("/dashboard/collections", params={"date": "2026-12-08"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_collected"] == 2000.0
    assert _agent_totals_map(data) == {
        "Aarav Mehta": 2000.0,
        "Priya Sharma": 0.0,
        "Rohan Verma": 0.0,
    }


def test_dashboard_groups_by_ist_business_day(seeded_client: TestClient) -> None:
    """Collections must be grouped by IST (UTC+05:30) business day boundaries.

    Hand-calculated expected values:
    1) 2026-12-09 IST (2026-12-08 18:30:00Z .. 2026-12-09 18:29:59Z):
       - Payment 4 at 2026-12-09T20:00:00Z is 2026-12-10 01:30:00 IST -> belongs to 2026-12-10.
       Expected total for 2026-12-09: 0.0.

    2) 2026-12-10 IST (2026-12-09 18:30:00Z .. 2026-12-10 18:29:59Z):
       - Payment 4: Rohan Verma, 1500.0, success  (2026-12-09T20:00:00Z -> 2026-12-10 01:30 IST) -> counted
       - Payment 5: Aarav Mehta, 1000.0, success  (2026-12-10T09:00:00Z -> 2026-12-10 14:30 IST) -> counted
       - Payment 6: Aarav Mehta,  400.0, reversed (2026-12-10T11:00:00Z -> 2026-12-10 16:30 IST) -> excluded
       - Payment 7: Priya Sharma, 750.0, failed   (2026-12-10T12:00:00Z -> 2026-12-10 17:30 IST) -> excluded
       - Payment 8: Priya Sharma,2000.0, success  (2026-12-10T14:00:00Z -> 2026-12-10 19:30 IST) -> counted
       - Payment 9: Priya Sharma,3000.0, success  (2026-12-10T19:30:00Z -> 2026-12-11 01:00 IST) -> belongs to 2026-12-11
       Expected total for 2026-12-10: 4500.0 (Aarav: 1000.0, Priya: 2000.0, Rohan: 1500.0).

    3) 2026-12-11 IST (2026-12-10 18:30:00Z .. 2026-12-11 18:29:59Z):
       - Payment 9:  Priya Sharma, 3000.0, success  (2026-12-10T19:30:00Z -> 2026-12-11 01:00 IST) -> counted
       - Payment 10: Rohan Verma,   800.0, success  (2026-12-11T05:00:00Z -> 2026-12-11 10:30 IST) -> counted
       - Payment 11: Rohan Verma,   500.0, reversed (2026-12-11T08:00:00Z -> 2026-12-11 13:30 IST) -> excluded
       - Payment 12: Aarav Mehta,   600.0, reversed (2026-12-11T20:00:00Z -> 2026-12-12 01:30 IST) -> excluded & 2026-12-12 IST
       Expected total for 2026-12-11: 3800.0 (Aarav: 0.0, Priya: 3000.0, Rohan: 800.0).
    """
    resp_09 = seeded_client.get("/dashboard/collections", params={"date": "2026-12-09"})
    assert resp_09.status_code == 200
    assert resp_09.json()["total_collected"] == 0.0
    assert _agent_totals_map(resp_09.json()) == {
        "Aarav Mehta": 0.0,
        "Priya Sharma": 0.0,
        "Rohan Verma": 0.0,
    }

    resp_10 = seeded_client.get("/dashboard/collections", params={"date": "2026-12-10"})
    assert resp_10.status_code == 200
    assert resp_10.json()["total_collected"] == 4500.0
    assert _agent_totals_map(resp_10.json()) == {
        "Aarav Mehta": 1000.0,
        "Priya Sharma": 2000.0,
        "Rohan Verma": 1500.0,
    }

    resp_11 = seeded_client.get("/dashboard/collections", params={"date": "2026-12-11"})
    assert resp_11.status_code == 200
    assert resp_11.json()["total_collected"] == 3800.0
    assert _agent_totals_map(resp_11.json()) == {
        "Aarav Mehta": 0.0,
        "Priya Sharma": 3000.0,
        "Rohan Verma": 800.0,
    }
