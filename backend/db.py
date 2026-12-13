"""Postgres persistence layer and LangGraph checkpointer setup."""

from contextlib import contextmanager
import json
from typing import Any, Iterator, Optional
from uuid import uuid4

from langgraph.checkpoint.postgres import PostgresSaver
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS cases (
        id TEXT PRIMARY KEY,
        thread_id TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('open', 'needs_info', 'classified', 'needs_human')),
        turn_count INTEGER NOT NULL DEFAULT 0,
        current_category TEXT,
        current_confidence REAL,
        search_text TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_cases_fts
    ON cases
    USING GIN (to_tsvector('english', coalesce(title, '') || ' ' || coalesce(search_text, '')))
    """,
    """
    CREATE TABLE IF NOT EXISTS messages (
        id BIGSERIAL PRIMARY KEY,
        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
        content TEXT NOT NULL,
        turn_number INTEGER NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_messages_case_turn
    ON messages (case_id, turn_number, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS case_facts (
        id BIGSERIAL PRIMARY KEY,
        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
        fact_key TEXT NOT NULL,
        fact_value TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('known', 'unknown')),
        source_turn INTEGER NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE (case_id, fact_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS classifications (
        id BIGSERIAL PRIMARY KEY,
        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
        category TEXT NOT NULL CHECK (category IN ('bug', 'feature', 'enhancement', 'config_or_operational', 'duplicate')),
        confidence REAL NOT NULL,
        evidence JSONB NOT NULL,
        what_would_change TEXT NOT NULL,
        reasoning TEXT NOT NULL,
        duplicate_of_case_id TEXT REFERENCES cases(id) ON DELETE SET NULL,
        model_used TEXT NOT NULL,
        turn_number INTEGER NOT NULL,
        is_current BOOLEAN NOT NULL DEFAULT TRUE,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_classifications_case_created
    ON classifications (case_id, created_at, id)
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_log (
        id BIGSERIAL PRIMARY KEY,
        case_id TEXT REFERENCES cases(id) ON DELETE CASCADE,
        event_type TEXT NOT NULL,
        actor TEXT NOT NULL,
        model_used TEXT,
        prompt_tokens INTEGER,
        completion_tokens INTEGER,
        total_tokens INTEGER,
        latency_ms REAL,
        details JSONB NOT NULL DEFAULT '{}'::jsonb,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_audit_log_case_created
    ON audit_log (case_id, created_at, id)
    """,
    """
    ALTER TABLE cases DROP CONSTRAINT IF EXISTS cases_status_check
    """,
    """
    ALTER TABLE cases ADD CONSTRAINT cases_status_check
    CHECK (status IN (
        'open', 'needs_info', 'classified', 'resolved',
        'prd_draft', 'approved', 'in_progress', 'ready_for_confirmation',
        'confirmed', 'reopened', 'needs_human'
    ))
    """,
    """
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('requester', 'stakeholder', 'engineer', 'admin')),
        password_hash TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    ALTER TABLE cases ADD COLUMN IF NOT EXISTS owner_id TEXT REFERENCES users(id) ON DELETE SET NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS prd_versions (
        id BIGSERIAL PRIMARY KEY,
        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
        version_number INTEGER NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('draft', 'approved', 'superseded')) DEFAULT 'draft',
        content JSONB NOT NULL,
        diff_from_previous JSONB NOT NULL DEFAULT '{}'::jsonb,
        discovery_questions JSONB NOT NULL DEFAULT '[]'::jsonb,
        existing_capabilities JSONB NOT NULL DEFAULT '[]'::jsonb,
        alternatives JSONB NOT NULL DEFAULT '[]'::jsonb,
        created_by TEXT REFERENCES users(id) ON DELETE SET NULL,
        model_used TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE (case_id, version_number)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS prd_conflicts (
        id BIGSERIAL PRIMARY KEY,
        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
        prd_version_id BIGINT REFERENCES prd_versions(id) ON DELETE SET NULL,
        topic TEXT NOT NULL,
        position_a_author_id TEXT REFERENCES users(id) ON DELETE SET NULL,
        position_a_author_name TEXT NOT NULL,
        position_a_text TEXT NOT NULL,
        position_b_author_id TEXT REFERENCES users(id) ON DELETE SET NULL,
        position_b_author_name TEXT NOT NULL,
        position_b_text TEXT NOT NULL,
        proposed_options JSONB NOT NULL DEFAULT '[]'::jsonb,
        status TEXT NOT NULL CHECK (status IN ('open', 'resolved')) DEFAULT 'open',
        chosen_option TEXT,
        decision TEXT,
        decision_reason TEXT,
        decided_by TEXT REFERENCES users(id) ON DELETE SET NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        resolved_at TIMESTAMPTZ
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS prd_approvals (
        id BIGSERIAL PRIMARY KEY,
        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
        prd_version_id BIGINT NOT NULL REFERENCES prd_versions(id) ON DELETE CASCADE,
        version_number INTEGER NOT NULL,
        approved_by TEXT NOT NULL REFERENCES users(id),
        notes TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE (case_id, prd_version_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tickets (
        id TEXT PRIMARY KEY,
        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
        prd_version_id BIGINT NOT NULL REFERENCES prd_versions(id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        description TEXT NOT NULL,
        requirement_ids JSONB NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('todo', 'in_progress', 'blocked', 'done')) DEFAULT 'todo',
        blocker_reason TEXT,
        assigned_to TEXT REFERENCES users(id) ON DELETE SET NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS notifications (
        id BIGSERIAL PRIMARY KEY,
        recipient_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
        notification_type TEXT NOT NULL,
        message TEXT NOT NULL,
        read BOOLEAN NOT NULL DEFAULT FALSE,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS resolutions (
        id BIGSERIAL PRIMARY KEY,
        case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
        verdict TEXT NOT NULL,
        expected_behavior TEXT NOT NULL,
        actual_behavior TEXT NOT NULL,
        root_cause TEXT NOT NULL,
        cited_evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
        hypotheses JSONB NOT NULL DEFAULT '[]'::jsonb,
        patches JSONB NOT NULL DEFAULT '[]'::jsonb,
        repro_test_path TEXT,
        repro_test_output TEXT,
        verification_test_output TEXT,
        retry_count INTEGER NOT NULL DEFAULT 0,
        demo_wrong_first_patch BOOLEAN NOT NULL DEFAULT FALSE,
        pr_branch TEXT,
        pr_number INTEGER,
        pr_url TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_resolutions_case_created
    ON resolutions (case_id, created_at, id)
    """,
]


class PostgresStore:
    """Repository managing application tables and LangGraph PostgresSaver checkpoints."""

    def __init__(self, database_url: str) -> None:
        if not database_url:
            raise ValueError("DATABASE_URL must be configured for PostgresStore")
        self.database_url = database_url
        self._pool: Optional[ConnectionPool] = None

    def open(self) -> None:
        """Open connection pool and initialize schema + LangGraph checkpointer tables."""
        if self._pool is None:
            self._pool = ConnectionPool(
                conninfo=self.database_url,
                min_size=1,
                max_size=5,
                kwargs={
                    "autocommit": True,
                    "prepare_threshold": 0,
                    "row_factory": dict_row,
                },
                open=True,
            )
        self.setup()

    def close(self) -> None:
        """Close the connection pool."""
        if self._pool is not None:
            self._pool.close()
            self._pool = None

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        """Yield a pooled connection or open a transient connection if pool is closed."""
        if self._pool is not None:
            with self._pool.connection() as conn:
                yield conn
        else:
            with psycopg.connect(
                self.database_url,
                autocommit=True,
                prepare_threshold=0,
                row_factory=dict_row,
            ) as conn:
                yield conn

    @contextmanager
    def checkpointer(self) -> Iterator[PostgresSaver]:
        """Yield a LangGraph PostgresSaver backed by the connection pool."""
        with self.connection() as conn:
            yield PostgresSaver(conn)

    def setup(self) -> None:
        """Create application tables and LangGraph checkpoint tables idempotently."""
        with self.connection() as conn:
            for stmt in SCHEMA_STATEMENTS:
                conn.execute(stmt)
            saver = PostgresSaver(conn)
            saver.setup()

    def create_case(
        self,
        title: str,
        initial_message: str,
        case_id: Optional[str] = None,
        owner_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Create a new case row and return it."""
        cid = case_id or str(uuid4())
        thread_id = cid
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO cases (id, thread_id, title, status, turn_count, search_text, owner_id)
                VALUES (%s, %s, %s, 'open', 0, %s, %s)
                RETURNING *
                """,
                (cid, thread_id, title[:120], initial_message, owner_id),
            ).fetchone()
        assert row is not None
        return dict(row)

    def get_case(self, case_id: str) -> Optional[dict[str, Any]]:
        """Return case row by id or None."""
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM cases WHERE id = %s", (case_id,)).fetchone()
        return dict(row) if row else None

    def update_case(
        self,
        case_id: str,
        *,
        status: Optional[str] = None,
        turn_count: Optional[int] = None,
        title: Optional[str] = None,
        current_category: Optional[str] = None,
        current_confidence: Optional[float] = None,
        append_search_text: Optional[str] = None,
    ) -> dict[str, Any]:
        """Update case fields and search_text."""
        updates: list[str] = ["updated_at = NOW()"]
        params: list[Any] = []
        if status is not None:
            updates.append("status = %s")
            params.append(status)
        if turn_count is not None:
            updates.append("turn_count = %s")
            params.append(turn_count)
        if title is not None:
            updates.append("title = %s")
            params.append(title[:120])
        if current_category is not None:
            updates.append("current_category = %s")
            params.append(current_category)
        if current_confidence is not None:
            updates.append("current_confidence = %s")
            params.append(current_confidence)
        if append_search_text:
            updates.append("search_text = trim(search_text || ' ' || %s)")
            params.append(append_search_text)

        params.append(case_id)
        sql = f"UPDATE cases SET {', '.join(updates)} WHERE id = %s RETURNING *"
        with self.connection() as conn:
            row = conn.execute(sql, params).fetchone()
        if row is None:
            raise KeyError(f"Case {case_id} not found")
        return dict(row)

    def add_message(self, case_id: str, role: str, content: str, turn_number: int) -> dict[str, Any]:
        """Append a message to messages table."""
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO messages (case_id, role, content, turn_number)
                VALUES (%s, %s, %s, %s)
                RETURNING *
                """,
                (case_id, role, content, turn_number),
            ).fetchone()
        assert row is not None
        return dict(row)

    def get_messages(self, case_id: str) -> list[dict[str, Any]]:
        """Return all messages for a case in chronological order."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE case_id = %s ORDER BY turn_number ASC, id ASC",
                (case_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_facts(
        self,
        case_id: str,
        facts: list[tuple[str, str, str]],
        source_turn: int,
    ) -> None:
        """Upsert (fact_key, fact_value, status) rows for a case."""
        if not facts:
            return
        with self.connection() as conn:
            for fact_key, fact_value, status in facts:
                conn.execute(
                    """
                    INSERT INTO case_facts (case_id, fact_key, fact_value, status, source_turn, updated_at)
                    VALUES (%s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (case_id, fact_key) DO UPDATE SET
                        fact_value = EXCLUDED.fact_value,
                        status = EXCLUDED.status,
                        source_turn = EXCLUDED.source_turn,
                        updated_at = NOW()
                    """,
                    (case_id, fact_key[:64], fact_value[:300], status, source_turn),
                )

    def get_facts(self, case_id: str) -> list[dict[str, Any]]:
        """Return all known and unknown facts for a case."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM case_facts WHERE case_id = %s ORDER BY source_turn ASC, id ASC",
                (case_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_classification(
        self,
        case_id: str,
        *,
        category: str,
        confidence: float,
        evidence: list[str],
        what_would_change: str,
        reasoning: str,
        duplicate_of_case_id: Optional[str],
        model_used: str,
        turn_number: int,
    ) -> dict[str, Any]:
        """Insert a new classification row and mark prior classifications non-current."""
        with self.connection() as conn:
            conn.execute(
                "UPDATE classifications SET is_current = FALSE WHERE case_id = %s AND is_current = TRUE",
                (case_id,),
            )
            row = conn.execute(
                """
                INSERT INTO classifications (
                    case_id, category, confidence, evidence, what_would_change,
                    reasoning, duplicate_of_case_id, model_used, turn_number, is_current
                )
                VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, TRUE)
                RETURNING *
                """,
                (
                    case_id,
                    category,
                    confidence,
                    json.dumps(evidence),
                    what_would_change,
                    reasoning,
                    duplicate_of_case_id,
                    model_used,
                    turn_number,
                ),
            ).fetchone()
        assert row is not None
        return dict(row)

    def get_classifications(self, case_id: str) -> list[dict[str, Any]]:
        """Return full classification history for a case."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM classifications WHERE case_id = %s ORDER BY created_at ASC, id ASC",
                (case_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_audit_event(
        self,
        case_id: Optional[str],
        *,
        event_type: str,
        actor: str,
        model_used: Optional[str] = None,
        prompt_tokens: Optional[int] = None,
        completion_tokens: Optional[int] = None,
        total_tokens: Optional[int] = None,
        latency_ms: Optional[float] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Persist an audit log record."""
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO audit_log (
                    case_id, event_type, actor, model_used,
                    prompt_tokens, completion_tokens, total_tokens, latency_ms, details
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                RETURNING *
                """,
                (
                    case_id,
                    event_type,
                    actor,
                    model_used,
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    latency_ms,
                    json.dumps(details or {}),
                ),
            ).fetchone()
        assert row is not None
        return dict(row)

    def get_audit_log(self, case_id: str) -> list[dict[str, Any]]:
        """Return chronological audit events for a case."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_log WHERE case_id = %s ORDER BY created_at ASC, id ASC",
                (case_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_resolution(
        self,
        case_id: str,
        *,
        verdict: str,
        expected_behavior: str,
        actual_behavior: str,
        root_cause: str,
        cited_evidence: list[dict[str, Any]],
        hypotheses: list[str],
        patches: list[dict[str, Any]],
        repro_test_path: Optional[str] = None,
        repro_test_output: Optional[str] = None,
        verification_test_output: Optional[str] = None,
        retry_count: int = 0,
        demo_wrong_first_patch: bool = False,
        pr_branch: Optional[str] = None,
        pr_number: Optional[int] = None,
        pr_url: Optional[str] = None,
    ) -> dict[str, Any]:
        """Persist an investigation & resolution record."""
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO resolutions (
                    case_id, verdict, expected_behavior, actual_behavior, root_cause,
                    cited_evidence, hypotheses, patches, repro_test_path,
                    repro_test_output, verification_test_output, retry_count,
                    demo_wrong_first_patch, pr_branch, pr_number, pr_url
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s::jsonb, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s
                )
                RETURNING *
                """,
                (
                    case_id,
                    verdict,
                    expected_behavior,
                    actual_behavior,
                    root_cause,
                    json.dumps(cited_evidence),
                    json.dumps(hypotheses),
                    json.dumps(patches),
                    repro_test_path,
                    repro_test_output,
                    verification_test_output,
                    retry_count,
                    demo_wrong_first_patch,
                    pr_branch,
                    pr_number,
                    pr_url,
                ),
            ).fetchone()
        assert row is not None
        return dict(row)

    def get_resolutions(self, case_id: str) -> list[dict[str, Any]]:
        """Return chronological investigation/resolution records for a case."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM resolutions WHERE case_id = %s ORDER BY created_at ASC, id ASC",
                (case_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def search_similar_cases_fts(
        self,
        query: str,
        *,
        exclude_case_id: Optional[str] = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Search existing cases using Postgres full-text search."""
        cleaned = (query or "").strip()
        if not cleaned:
            return []

        import re

        stopwords = {
            "the", "and", "for", "with", "that", "this", "from", "are", "was",
            "were", "have", "has", "not", "but", "when", "what", "why", "how",
            "can", "you", "our", "all", "into", "about", "being", "their",
            "they", "them", "getting", "still", "just", "there", "also",
        }
        tokens = [
            t
            for t in re.findall(r"[a-z0-9]+", cleaned.lower())
            if len(t) >= 3 and t not in stopwords
        ][:8]
        or_query = " | ".join(dict.fromkeys(tokens)) if tokens else ""

        exclude_clause = "AND c.id <> %s" if exclude_case_id is not None else ""
        seen: dict[str, dict[str, Any]] = {}

        def _run_fts(tsq_fn: str, tsq_arg: str, row_limit: int) -> list[dict[str, Any]]:
            params: list[Any] = [tsq_arg]
            if exclude_case_id is not None:
                params.append(exclude_case_id)
            params.append(row_limit)
            with self.connection() as conn:
                rows = conn.execute(
                    f"""
                    WITH q AS (
                        SELECT {tsq_fn}('english', %s) AS tsq
                    )
                    SELECT
                        c.id AS case_id,
                        c.title,
                        c.status,
                        c.current_category,
                        c.current_confidence,
                        left(c.search_text, 240) AS snippet,
                        ts_rank_cd(
                            to_tsvector('english', coalesce(c.title, '') || ' ' || coalesce(c.search_text, '')),
                            q.tsq
                        ) AS rank
                    FROM cases c, q
                    WHERE to_tsvector('english', coalesce(c.title, '') || ' ' || coalesce(c.search_text, '')) @@ q.tsq
                      {exclude_clause}
                    ORDER BY rank DESC, c.created_at DESC
                    LIMIT %s
                    """,
                    params,
                ).fetchall()
            return [dict(r) for r in rows]

        # Prefer strict AND matches first; supplement with OR keyword matches for recall.
        for row in _run_fts("plainto_tsquery", cleaned, limit):
            seen[row["case_id"]] = row

        if len(seen) < limit and or_query:
            for row in _run_fts("to_tsquery", or_query, limit * 2):
                if row["case_id"] not in seen:
                    seen[row["case_id"]] = row
                    if len(seen) >= limit:
                        break

        return list(seen.values())[:limit]

    def delete_case(self, case_id: str) -> None:
        """Delete a case (useful for test cleanup)."""
        with self.connection() as conn:
            conn.execute("DELETE FROM cases WHERE id = %s", (case_id,))


    # --- Step 4: Users, PRDs, Conflicts, Approvals, Tickets, Notifications ---

    def upsert_user(
        self,
        *,
        user_id: str,
        username: str,
        display_name: str,
        role: str,
        password_hash: str,
    ) -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO users (id, username, display_name, role, password_hash)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (username) DO UPDATE SET
                    display_name = EXCLUDED.display_name,
                    role = EXCLUDED.role,
                    password_hash = EXCLUDED.password_hash
                RETURNING *
                """,
                (user_id, username, display_name, role, password_hash),
            ).fetchone()
        assert row is not None
        return dict(row)

    def get_user_by_username(self, username: str) -> Optional[dict[str, Any]]:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = %s", (username,)).fetchone()
        return dict(row) if row else None

    def get_user_by_id(self, user_id: str) -> Optional[dict[str, Any]]:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
        return dict(row) if row else None

    def list_users_by_role(self, role: str) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM users WHERE role = %s ORDER BY id", (role,)).fetchall()
        return [dict(r) for r in rows]

    def list_cases(self, *, owner_id: Optional[str] = None) -> list[dict[str, Any]]:
        with self.connection() as conn:
            if owner_id is not None:
                rows = conn.execute(
                    "SELECT * FROM cases WHERE owner_id = %s ORDER BY created_at DESC",
                    (owner_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM cases ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def create_prd_version(
        self,
        case_id: str,
        *,
        content: dict[str, Any],
        diff_from_previous: dict[str, Any],
        discovery_questions: list[str],
        existing_capabilities: list[str],
        alternatives: list[dict[str, Any]],
        created_by: Optional[str],
        model_used: Optional[str],
    ) -> dict[str, Any]:
        with self.connection() as conn:
            latest = conn.execute(
                "SELECT COALESCE(MAX(version_number), 0) AS max_ver FROM prd_versions WHERE case_id = %s",
                (case_id,),
            ).fetchone()
            next_ver = int(latest["max_ver"]) + 1 if latest else 1
            if next_ver > 1:
                conn.execute(
                    "UPDATE prd_versions SET status = 'superseded' WHERE case_id = %s AND status = 'draft'",
                    (case_id,),
                )
            row = conn.execute(
                """
                INSERT INTO prd_versions (
                    case_id, version_number, status, content, diff_from_previous,
                    discovery_questions, existing_capabilities, alternatives, created_by, model_used
                )
                VALUES (%s, %s, 'draft', %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s)
                RETURNING *
                """,
                (
                    case_id,
                    next_ver,
                    json.dumps(content),
                    json.dumps(diff_from_previous),
                    json.dumps(discovery_questions),
                    json.dumps(existing_capabilities),
                    json.dumps(alternatives),
                    created_by,
                    model_used,
                ),
            ).fetchone()
        assert row is not None
        return dict(row)

    def get_prd_versions(self, case_id: str) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM prd_versions WHERE case_id = %s ORDER BY version_number ASC",
                (case_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_prd_version(self, case_id: str, version_number: int) -> Optional[dict[str, Any]]:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM prd_versions WHERE case_id = %s AND version_number = %s",
                (case_id, version_number),
            ).fetchone()
        return dict(row) if row else None

    def create_conflict(
        self,
        case_id: str,
        *,
        prd_version_id: Optional[int],
        topic: str,
        position_a_author_id: Optional[str],
        position_a_author_name: str,
        position_a_text: str,
        position_b_author_id: Optional[str],
        position_b_author_name: str,
        position_b_text: str,
        proposed_options: list[dict[str, Any]],
    ) -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO prd_conflicts (
                    case_id, prd_version_id, topic,
                    position_a_author_id, position_a_author_name, position_a_text,
                    position_b_author_id, position_b_author_name, position_b_text,
                    proposed_options, status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, 'open')
                RETURNING *
                """,
                (
                    case_id,
                    prd_version_id,
                    topic,
                    position_a_author_id,
                    position_a_author_name,
                    position_a_text,
                    position_b_author_id,
                    position_b_author_name,
                    position_b_text,
                    json.dumps(proposed_options),
                ),
            ).fetchone()
        assert row is not None
        return dict(row)

    def get_conflicts(self, case_id: str, *, status: Optional[str] = None) -> list[dict[str, Any]]:
        with self.connection() as conn:
            if status is not None:
                rows = conn.execute(
                    "SELECT * FROM prd_conflicts WHERE case_id = %s AND status = %s ORDER BY id ASC",
                    (case_id, status),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM prd_conflicts WHERE case_id = %s ORDER BY id ASC",
                    (case_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    def resolve_conflict(
        self,
        case_id: str,
        conflict_id: int,
        *,
        chosen_option: str,
        decision: str,
        reason: str,
        decided_by: str,
    ) -> Optional[dict[str, Any]]:
        with self.connection() as conn:
            row = conn.execute(
                """
                UPDATE prd_conflicts
                SET status = 'resolved',
                    chosen_option = %s,
                    decision = %s,
                    decision_reason = %s,
                    decided_by = %s,
                    resolved_at = NOW()
                WHERE id = %s AND case_id = %s
                RETURNING *
                """,
                (chosen_option, decision, reason, decided_by, conflict_id, case_id),
            ).fetchone()
        return dict(row) if row else None

    def get_approval_for_version(self, case_id: str, prd_version_id: int) -> Optional[dict[str, Any]]:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM prd_approvals WHERE case_id = %s AND prd_version_id = %s",
                (case_id, prd_version_id),
            ).fetchone()
        return dict(row) if row else None

    def record_approval(
        self,
        case_id: str,
        *,
        prd_version_id: int,
        version_number: int,
        approved_by: str,
        notes: Optional[str] = None,
    ) -> dict[str, Any]:
        with self.connection() as conn:
            conn.execute(
                "UPDATE prd_versions SET status = 'approved' WHERE id = %s",
                (prd_version_id,),
            )
            row = conn.execute(
                """
                INSERT INTO prd_approvals (case_id, prd_version_id, version_number, approved_by, notes)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (case_id, prd_version_id) DO NOTHING
                RETURNING *
                """,
                (case_id, prd_version_id, version_number, approved_by, notes),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT * FROM prd_approvals WHERE case_id = %s AND prd_version_id = %s",
                    (case_id, prd_version_id),
                ).fetchone()
        assert row is not None
        return dict(row)

    def get_approvals(self, case_id: str) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM prd_approvals WHERE case_id = %s ORDER BY id ASC",
                (case_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def create_ticket(
        self,
        *,
        ticket_id: str,
        case_id: str,
        prd_version_id: int,
        title: str,
        description: str,
        requirement_ids: list[str],
        assigned_to: Optional[str] = None,
    ) -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO tickets (
                    id, case_id, prd_version_id, title, description, requirement_ids, assigned_to
                )
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
                ON CONFLICT (id) DO NOTHING
                RETURNING *
                """,
                (ticket_id, case_id, prd_version_id, title, description, json.dumps(requirement_ids), assigned_to),
            ).fetchone()
            if row is None:
                row = conn.execute("SELECT * FROM tickets WHERE id = %s", (ticket_id,)).fetchone()
        assert row is not None
        return dict(row)

    def get_tickets_for_case(self, case_id: str) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM tickets WHERE case_id = %s ORDER BY id ASC",
                (case_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_tickets_for_version(self, case_id: str, prd_version_id: int) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM tickets WHERE case_id = %s AND prd_version_id = %s ORDER BY id ASC",
                (case_id, prd_version_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_ticket(self, ticket_id: str) -> Optional[dict[str, Any]]:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM tickets WHERE id = %s", (ticket_id,)).fetchone()
        return dict(row) if row else None

    def update_ticket(
        self,
        ticket_id: str,
        *,
        status: Optional[str] = None,
        blocker_reason: Optional[str] = None,
        assigned_to: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        updates: list[str] = ["updated_at = NOW()"]
        params: list[Any] = []
        if status is not None:
            updates.append("status = %s")
            params.append(status)
            if status != "blocked" and blocker_reason is None:
                updates.append("blocker_reason = NULL")
        if blocker_reason is not None:
            updates.append("blocker_reason = %s")
            params.append(blocker_reason)
        if assigned_to is not None:
            updates.append("assigned_to = %s")
            params.append(assigned_to)
        params.append(ticket_id)
        with self.connection() as conn:
            row = conn.execute(
                f"UPDATE tickets SET {', '.join(updates)} WHERE id = %s RETURNING *",
                params,
            ).fetchone()
        return dict(row) if row else None

    def create_notification(
        self,
        *,
        recipient_id: str,
        case_id: str,
        notification_type: str,
        message: str,
    ) -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO notifications (recipient_id, case_id, notification_type, message)
                VALUES (%s, %s, %s, %s)
                RETURNING *
                """,
                (recipient_id, case_id, notification_type, message),
            ).fetchone()
        assert row is not None
        return dict(row)

    def get_notifications(self, recipient_id: Optional[str] = None) -> list[dict[str, Any]]:
        with self.connection() as conn:
            if recipient_id is not None:
                rows = conn.execute(
                    "SELECT * FROM notifications WHERE recipient_id = %s ORDER BY created_at DESC, id DESC",
                    (recipient_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM notifications ORDER BY created_at DESC, id DESC"
                ).fetchall()
        return [dict(r) for r in rows]
