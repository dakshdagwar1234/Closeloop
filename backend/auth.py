"""JWT authentication, seeded demo users, RBAC, and case ownership guards."""

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Literal, Optional

import bcrypt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict

from backend.config import settings
from backend.db import PostgresStore


RoleName = Literal["requester", "stakeholder", "engineer", "admin"]

_bearer_scheme = HTTPBearer(auto_error=False)


def get_demo_user_specs() -> list[tuple[str, str, str, RoleName, str]]:
    """Return seeded demo user definitions with passwords sourced from environment settings."""
    return [
        ("user-requester-1", "requester1", "Asha Nair", "requester", settings.demo_requester_password),
        ("user-requester-2", "requester2", "Karan Patel", "requester", settings.demo_requester_password),
        ("user-stakeholder-1", "stakeholder1", "Meera Iyer (Finance Lead)", "stakeholder", settings.demo_stakeholder_password),
        ("user-stakeholder-2", "stakeholder2", "Vikram Rao (Ops Lead)", "stakeholder", settings.demo_stakeholder_password),
        ("user-engineer-1", "engineer1", "Dev Sharma (Engineer)", "engineer", settings.demo_engineer_password),
        ("user-admin-1", "admin1", "Admin User", "admin", settings.demo_admin_password),
    ]


class AuthUser(BaseModel):
    """Authenticated user identity resolved from a verified JWT."""

    id: str
    username: str
    display_name: str
    role: RoleName


class LoginRequest(BaseModel):
    """Login request; extra fields like 'role' are strictly forbidden."""

    model_config = ConfigDict(extra="forbid")

    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: AuthUser


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_access_token(user: AuthUser, *, exp_minutes: Optional[int] = None) -> str:
    """Create an HS256-signed JWT containing user id, username, and role."""
    ttl = exp_minutes if exp_minutes is not None else settings.jwt_exp_minutes
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "iat": now,
        "exp": now + ttl * 60,
    }
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(settings.jwt_secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> AuthUser:
    """Verify HS256 signature and expiration and return AuthUser."""
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Invalid token format")

    header_b64, payload_b64, sig_b64 = parts
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(
        settings.jwt_secret.encode("utf-8"), signing_input, hashlib.sha256
    ).digest()
    try:
        actual_sig = _b64url_decode(sig_b64)
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Malformed token") from exc

    if header.get("alg") != "HS256" or not hmac.compare_digest(expected_sig, actual_sig):
        raise HTTPException(status_code=401, detail="Invalid token signature")

    exp = payload.get("exp")
    if not isinstance(exp, int) or int(time.time()) >= exp:
        raise HTTPException(status_code=401, detail="Token expired")

    role = payload.get("role")
    if role not in ("requester", "stakeholder", "engineer", "admin"):
        raise HTTPException(status_code=401, detail="Invalid token role")

    return AuthUser(
        id=str(payload["sub"]),
        username=str(payload["username"]),
        display_name=str(payload.get("display_name") or payload["username"]),
        role=role,
    )


def seed_demo_users(store: PostgresStore) -> list[dict[str, Any]]:
    """Idempotently seed demo users across requester, stakeholder, engineer, and admin roles."""
    seeded: list[dict[str, Any]] = []
    for uid, username, display_name, role, raw_pw in get_demo_user_specs():
        existing = store.get_user_by_username(username)
        if existing is not None and verify_password(raw_pw, existing["password_hash"]) and existing["role"] == role:
            seeded.append(existing)
            continue
        row = store.upsert_user(
            user_id=uid,
            username=username,
            display_name=display_name,
            role=role,
            password_hash=hash_password(raw_pw),
        )
        seeded.append(row)
    return seeded


def authenticate_user(store: PostgresStore, username: str, password: str) -> Optional[AuthUser]:
    """Verify credentials against Postgres user store; role always comes from DB."""
    row = store.get_user_by_username(username.strip())
    if row is None or not verify_password(password, row["password_hash"]):
        return None
    return AuthUser(
        id=row["id"],
        username=row["username"],
        display_name=row["display_name"],
        role=row["role"],
    )


def require_roles(*allowed_roles: RoleName):
    """Build a FastAPI dependency enforcing role membership."""

    def _checker(user: AuthUser = Depends(get_authenticated_user)) -> AuthUser:
        if user.role not in allowed_roles:
            raise HTTPException(
                status_code=403,
                detail=f"Role '{user.role}' is not permitted; required: {', '.join(allowed_roles)}.",
            )
        return user

    return _checker


def get_authenticated_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> AuthUser:
    """FastAPI dependency extracting and validating the Bearer JWT."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return decode_access_token(credentials.credentials)


def assert_case_view_access(case: dict[str, Any], user: AuthUser) -> None:
    """Requesters may only view their own cases; stakeholders, engineers, and admins may view any."""
    if user.role == "requester" and case.get("owner_id") != user.id:
        raise HTTPException(status_code=403, detail="Requesters can only access their own cases.")


def assert_case_message_access(case: dict[str, Any], user: AuthUser) -> None:
    """Requesters may only post to their own cases; stakeholders use PRD feedback endpoints."""
    if user.role == "requester" and case.get("owner_id") != user.id:
        raise HTTPException(status_code=403, detail="Requesters can only message their own cases.")
    if user.role == "stakeholder":
        raise HTTPException(
            status_code=403,
            detail="Stakeholders must submit input via PRD feedback endpoints.",
        )


def assert_requester_confirm_access(case: dict[str, Any], user: AuthUser) -> None:
    """Only the owning requester (or admin owner) may confirm or reopen a case."""
    if user.role != "requester" or case.get("owner_id") != user.id:
        raise HTTPException(
            status_code=403,
            detail="Only the case's owning requester may confirm or reopen this case.",
        )
