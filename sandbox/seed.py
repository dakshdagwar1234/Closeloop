"""Deterministic seed script for the sandbox collections SQLite database."""

from pathlib import Path
import sqlite3

from sandbox.config import load_config
from sandbox.db import init_db
from sandbox.logging_config import get_logger


SEED_AGENTS = [
    (1, "Aarav Mehta", "North", "2026-12-01T04:00:00Z"),
    (2, "Priya Sharma", "West", "2026-12-01T04:00:00Z"),
    (3, "Rohan Verma", "South", "2026-12-01T04:00:00Z"),
]

SEED_CUSTOMERS = [
    (1, "Ananya Iyer", "+919800000001", 1, "2026-12-01T04:30:00Z"),
    (2, "Vikram Nair", "+919800000002", 1, "2026-12-01T04:30:00Z"),
    (3, "Neha Kulkarni", "+919800000003", 2, "2026-12-01T04:30:00Z"),
    (4, "Siddharth Rao", "+919800000004", 2, "2026-12-01T04:30:00Z"),
    (5, "Kavita Joshi", "+919800000005", 3, "2026-12-01T04:30:00Z"),
    (6, "Arjun Patel", "+919800000006", 3, "2026-12-01T04:30:00Z"),
]

SEED_PAYMENTS = [
    (1, 1, 1, 2000.0, "success", "2026-12-08T07:00:00Z"),
    (2, 2, 1, 500.0, "reversed", "2026-12-08T10:00:00Z"),
    (3, 3, 2, 300.0, "failed", "2026-12-08T11:00:00Z"),
    (4, 5, 3, 1500.0, "success", "2026-12-09T20:00:00Z"),
    (5, 1, 1, 1000.0, "success", "2026-12-10T09:00:00Z"),
    (6, 2, 1, 400.0, "reversed", "2026-12-10T11:00:00Z"),
    (7, 3, 2, 750.0, "failed", "2026-12-10T12:00:00Z"),
    (8, 3, 2, 2000.0, "success", "2026-12-10T14:00:00Z"),
    (9, 4, 2, 3000.0, "success", "2026-12-10T19:30:00Z"),
    (10, 6, 3, 800.0, "success", "2026-12-11T05:00:00Z"),
    (11, 6, 3, 500.0, "reversed", "2026-12-11T08:00:00Z"),
    (12, 1, 1, 600.0, "reversed", "2026-12-11T20:00:00Z"),
    (13, 2, 1, 1200.0, "success", "2026-12-12T06:00:00Z"),
]

SEED_CALL_ATTEMPTS = [
    (
        1,
        1,
        1,
        "initiated",
        None,
        "Payment reminder follow-up",
        "2026-12-10T05:00:00Z",
        "2026-12-10T10:30:00+05:30",
    ),
    (
        2,
        3,
        2,
        "blocked",
        "Outbound collection calls are restricted between 19:00 and 08:00 IST per compliance policy.",
        "Evening callback attempt",
        "2026-12-10T14:45:00Z",
        "2026-12-10T20:15:00+05:30",
    ),
]


def seed_database(db_path: Path | None = None, log_file_path: Path | None = None) -> Path:
    """Initialize and deterministically populate the sandbox SQLite database."""
    cfg = load_config()
    target_db = db_path or cfg.db_path
    target_log = log_file_path or cfg.log_file_path

    init_db(target_db)
    with sqlite3.connect(target_db) as conn:
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.execute("DELETE FROM call_attempts;")
        conn.execute("DELETE FROM payments;")
        conn.execute("DELETE FROM customers;")
        conn.execute("DELETE FROM agents;")
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'call_attempts';")
        conn.execute("PRAGMA foreign_keys = ON;")

        conn.executemany(
            "INSERT INTO agents (id, name, team, created_at) VALUES (?, ?, ?, ?);",
            SEED_AGENTS,
        )
        conn.executemany(
            "INSERT INTO customers (id, name, phone, agent_id, created_at) VALUES (?, ?, ?, ?, ?);",
            SEED_CUSTOMERS,
        )
        conn.executemany(
            "INSERT INTO payments (id, customer_id, agent_id, amount, status, paid_at) VALUES (?, ?, ?, ?, ?, ?);",
            SEED_PAYMENTS,
        )
        conn.executemany(
            """
            INSERT INTO call_attempts (
                id, customer_id, agent_id, status, reason, notes, attempted_at, ist_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            SEED_CALL_ATTEMPTS,
        )
        conn.commit()

    logger = get_logger(target_log, cfg.log_level)
    logger.info(
        "Database seeded deterministically",
        extra={
            "event": "database_seeded",
            "db_path": str(target_db),
            "agents": len(SEED_AGENTS),
            "customers": len(SEED_CUSTOMERS),
            "payments": len(SEED_PAYMENTS),
            "call_attempts": len(SEED_CALL_ATTEMPTS),
        },
    )
    return target_db


if __name__ == "__main__":
    seeded_path = seed_database()
    print(f"Seeded sandbox database at {seeded_path}")
