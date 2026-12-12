"""SQLite schema and connection helpers for the sandbox collections service."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Iterator


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS agents (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    team TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    agent_id INTEGER NOT NULL REFERENCES agents(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    agent_id INTEGER NOT NULL REFERENCES agents(id),
    amount REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('success', 'reversed', 'failed')),
    paid_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS call_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    agent_id INTEGER NOT NULL REFERENCES agents(id),
    status TEXT NOT NULL CHECK (status IN ('initiated', 'blocked')),
    reason TEXT,
    notes TEXT,
    attempted_at TEXT NOT NULL,
    ist_time TEXT NOT NULL
);
"""


def init_db(db_path: Path) -> None:
    """Create the SQLite database file and schema if they do not exist."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.commit()


@contextmanager
def get_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Yield a SQLite connection with row access by column name."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
    finally:
        conn.close()
