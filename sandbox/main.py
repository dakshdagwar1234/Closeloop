"""FastAPI application for the sandbox collections service."""

from contextlib import asynccontextmanager
from datetime import date, datetime, time, timezone, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from sandbox.config import SandboxConfig, load_config
from sandbox.db import get_connection, init_db
from sandbox.logging_config import get_logger


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Ensure SQLite schema exists on service startup."""
    cfg = load_config()
    init_db(cfg.db_path)
    yield


app = FastAPI(
    title="Collections Sandbox API",
    version="0.1.0",
    description="Loan collections dashboard and outbound calling service.",
    lifespan=lifespan,
)


class AgentCollectionSummary(BaseModel):
    agent_id: int
    agent_name: str
    team: str
    total_collected: float


class DashboardCollectionsResponse(BaseModel):
    date: str
    timezone: str
    total_collected: float
    agents: list[AgentCollectionSummary]


class StartCallRequest(BaseModel):
    agent_id: int
    customer_id: int
    notes: Optional[str] = None


def get_config() -> SandboxConfig:
    """Return current sandbox configuration."""
    return load_config()


def get_current_utc() -> datetime:
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc)


def _is_within_blocked_window(current_time: time, start: time, end: time) -> bool:
    """Return True if current_time falls inside the [start, end) blocked window."""
    if start > end:
        return current_time >= start or current_time < end
    return start <= current_time < end


@app.get("/health")
def health() -> dict[str, str]:
    """Return service health status."""
    return {"status": "ok", "service": "collections-sandbox"}


@app.get("/dashboard/collections", response_model=DashboardCollectionsResponse)
def get_dashboard_collections(
    date: date = Query(..., description="Business day date in YYYY-MM-DD format"),
    cfg: SandboxConfig = Depends(get_config),
) -> DashboardCollectionsResponse:
    """Return total and per-agent collections for the requested business day."""
    init_db(cfg.db_path)
    target_date_str = date.isoformat()

    with get_connection(cfg.db_path) as conn:
        # Compute IST business day window in UTC: 18:30 UTC of previous day to 18:30 UTC of the given day
        start_utc = datetime.combine(date, time(18, 30), tzinfo=timezone.utc) - timedelta(days=1)
        end_utc = datetime.combine(date, time(18, 30), tzinfo=timezone.utc)
        start_iso = start_utc.isoformat(timespec='seconds')
        end_iso = end_utc.isoformat(timespec='seconds')
        rows = conn.execute(
            """
            SELECT
                a.id AS agent_id,
                a.name AS agent_name,
                a.team AS team,
                COALESCE(SUM(p.amount), 0.0) AS total_collected
            FROM agents a
            LEFT JOIN payments p
                ON p.agent_id = a.id
                AND p.paid_at >= ?
                AND p.paid_at < ?
                AND p.status = 'success'
            GROUP BY a.id, a.name, a.team
            ORDER BY a.id ASC
            """,
            (start_iso, end_iso),
        ).fetchall()

    agents = [
        AgentCollectionSummary(
            agent_id=row["agent_id"],
            agent_name=row["agent_name"],
            team=row["team"],
            total_collected=round(float(row["total_collected"]), 2),
        )
        for row in rows
    ]
    total_collected = round(sum(item.total_collected for item in agents), 2)

    logger = get_logger(cfg.log_file_path, cfg.log_level)
    logger.info(
        "Dashboard collections queried",
        extra={
            "event": "dashboard_collections_queried",
            "date": target_date_str,
            "total_collected": total_collected,
            "agent_count": len(agents),
        },
    )

    return DashboardCollectionsResponse(
        date=target_date_str,
        timezone="IST",
        total_collected=total_collected,
        agents=agents,
    )


@app.post("/calls", status_code=201)
def start_call(
    payload: StartCallRequest,
    cfg: SandboxConfig = Depends(get_config),
    now_utc: datetime = Depends(get_current_utc),
) -> JSONResponse:
    """Start an outbound collection call if permitted by the calling window."""
    init_db(cfg.db_path)
    logger = get_logger(cfg.log_file_path, cfg.log_level)

    with get_connection(cfg.db_path) as conn:
        agent_row = conn.execute(
            "SELECT id, name FROM agents WHERE id = ?",
            (payload.agent_id,),
        ).fetchone()
        if agent_row is None:
            raise HTTPException(status_code=404, detail=f"Agent {payload.agent_id} not found")

        customer_row = conn.execute(
            "SELECT id, name FROM customers WHERE id = ?",
            (payload.customer_id,),
        ).fetchone()
        if customer_row is None:
            raise HTTPException(
                status_code=404, detail=f"Customer {payload.customer_id} not found"
            )

        utc_dt = now_utc.astimezone(timezone.utc)
        tz = ZoneInfo(cfg.calling_window.timezone)
        local_dt = utc_dt.astimezone(tz)
        local_clock = local_dt.timetz().replace(tzinfo=None)

        utc_iso = utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        ist_iso = local_dt.isoformat(timespec="seconds")
        window_label = (
            f"{cfg.calling_window.blocked_start.strftime('%H:%M')}-"
            f"{cfg.calling_window.blocked_end.strftime('%H:%M')} IST"
        )

        is_blocked = _is_within_blocked_window(
            local_clock,
            cfg.calling_window.blocked_start,
            cfg.calling_window.blocked_end,
        )

        if is_blocked:
            reason = cfg.calling_window.reason
            cursor = conn.execute(
                """
                INSERT INTO call_attempts (
                    customer_id, agent_id, status, reason, notes, attempted_at, ist_time
                ) VALUES (?, ?, 'blocked', ?, ?, ?, ?)
                """,
                (
                    payload.customer_id,
                    payload.agent_id,
                    reason,
                    payload.notes,
                    utc_iso,
                    ist_iso,
                ),
            )
            conn.commit()
            attempt_id = cursor.lastrowid

            logger.warning(
                "Outbound call blocked by calling window",
                extra={
                    "event": "call_blocked",
                    "call_attempt_id": attempt_id,
                    "agent_id": payload.agent_id,
                    "customer_id": payload.customer_id,
                    "reason": reason,
                    "blocked_window": window_label,
                    "attempted_at_utc": utc_iso,
                    "attempted_at_ist": ist_iso,
                },
            )

            return JSONResponse(
                status_code=403,
                content={
                    "status": "blocked",
                    "call_attempt_id": attempt_id,
                    "agent_id": payload.agent_id,
                    "customer_id": payload.customer_id,
                    "reason": reason,
                    "blocked_window": window_label,
                    "attempted_at_ist": ist_iso,
                },
            )

        cursor = conn.execute(
            """
            INSERT INTO call_attempts (
                customer_id, agent_id, status, reason, notes, attempted_at, ist_time
            ) VALUES (?, ?, 'initiated', NULL, ?, ?, ?)
            """,
            (
                payload.customer_id,
                payload.agent_id,
                payload.notes,
                utc_iso,
                ist_iso,
            ),
        )
        conn.commit()
        attempt_id = cursor.lastrowid

        logger.info(
            "Outbound call initiated",
            extra={
                "event": "call_initiated",
                "call_attempt_id": attempt_id,
                "agent_id": payload.agent_id,
                "customer_id": payload.customer_id,
                "attempted_at_utc": utc_iso,
                "attempted_at_ist": ist_iso,
            },
        )

        return JSONResponse(
            status_code=201,
            content={
                "status": "initiated",
                "call_attempt_id": attempt_id,
                "agent_id": payload.agent_id,
                "customer_id": payload.customer_id,
                "attempted_at_ist": ist_iso,
            },
        )
