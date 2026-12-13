"""Per-user sliding-window rate limiter for LLM-invoking endpoints."""

from collections import defaultdict, deque
import time
from typing import Callable

from fastapi import Depends, HTTPException, Request

from backend.auth import AuthUser, get_authenticated_user
from backend.config import settings


class SlidingWindowRateLimiter:
    """In-memory per-key 60-second sliding-window rate limiter."""

    def __init__(
        self,
        *,
        max_per_minute: int = 20,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_per_minute = max_per_minute
        self._clock = clock_fn
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def reset(self) -> None:
        self._hits.clear()

    def check(self, key: str, limit: int | None = None) -> None:
        cap = limit if limit is not None else self.max_per_minute
        if cap <= 0:
            return
        now = self._clock()
        bucket = self._hits[key]
        while bucket and (now - bucket[0]) >= 60.0:
            bucket.popleft()
        if len(bucket) >= cap:
            retry_after = max(1, int(60.0 - (now - bucket[0])) + 1)
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded for LLM endpoints ({cap}/min). Retry in {retry_after}s.",
                headers={"Retry-After": str(retry_after)},
            )
        bucket.append(now)


llm_rate_limiter = SlidingWindowRateLimiter(max_per_minute=settings.llm_rate_limit_per_minute)


def enforce_llm_rate_limit(
    request: Request,
    user: AuthUser = Depends(get_authenticated_user),
) -> AuthUser:
    """FastAPI dependency rate-limiting LLM-backed endpoints per authenticated user."""
    client_ip = request.client.host if request.client else "unknown"
    key = f"{user.id}:{client_ip}"
    llm_rate_limiter.check(key, limit=settings.llm_rate_limit_per_minute)
    return user
