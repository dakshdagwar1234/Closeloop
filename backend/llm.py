"""Groq OpenAI-compatible LLM client with Pydantic validation, repair retry, 429 backoff, and fallback."""

from collections import defaultdict, deque
from dataclasses import dataclass, field
import json
import logging
import re
import time
from typing import Any, Callable, Optional, Type, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from backend.config import Settings, settings


logger = logging.getLogger("closeloop.llm")

T = TypeVar("T", bound=BaseModel)


class LLMCallFailedError(RuntimeError):
    """Raised when both primary and fallback models fail after retries."""

    def __init__(self, message: str, attempts: list["LLMCallAttempt"]) -> None:
        super().__init__(message)
        self.attempts = attempts


class LLMQuotaExhaustedError(LLMCallFailedError):
    """Raised when Groq daily/rate quota is exhausted across configured models."""


@dataclass
class LLMCallAttempt:
    """Telemetry record for a single HTTP LLM invocation."""

    model_used: str
    phase: str  # "primary", "repair", "fallback", "fallback_repair"
    success: bool
    status_code: Optional[int]
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    error: Optional[str] = None


@dataclass
class LLMResult:
    """Validated structured response and call telemetry."""

    data: Any
    model_used: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    used_fallback: bool
    attempts: list[LLMCallAttempt] = field(default_factory=list)


def parse_duration_seconds(raw: Optional[str]) -> Optional[float]:
    """Parse numeric seconds or Groq reset durations like '1m12.5s' or '450ms'."""
    if not raw:
        return None
    text = raw.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass

    total = 0.0
    matched = False
    for num_str, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", text):
        matched = True
        val = float(num_str)
        if unit == "ms":
            total += val / 1000.0
        elif unit == "s":
            total += val
        elif unit == "m":
            total += val * 60.0
        elif unit == "h":
            total += val * 3600.0
    return total if matched else None


def extract_json_payload(content: str) -> Any:
    """Extract and parse JSON from raw text or fenced markdown blocks."""
    text = (content or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


class GroqClient:
    """Groq API client with model verification, TPM throttling, 429 backoff, and fallback."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        primary_model: Optional[str] = None,
        fallback_model: Optional[str] = None,
        base_url: Optional[str] = None,
        min_interval_seconds: Optional[float] = None,
        tpm_budget: Optional[int] = None,
        max_429_retries: Optional[int] = None,
        http_client: Optional[httpx.Client] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
        verify_models_on_first_call: bool = True,
    ) -> None:
        self.api_key = (api_key if api_key is not None else settings.groq_api_key).strip()
        self.primary_model = (primary_model or settings.groq_model).strip()
        self.fallback_model = (fallback_model or settings.groq_fallback_model).strip()
        self.base_url = (base_url or settings.groq_base_url).rstrip("/")
        self.min_interval_seconds = (
            settings.groq_min_interval_seconds
            if min_interval_seconds is None
            else min_interval_seconds
        )
        self.tpm_budget = settings.groq_tpm_budget if tpm_budget is None else tpm_budget
        self.max_429_retries = (
            settings.groq_max_429_retries if max_429_retries is None else max_429_retries
        )
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=45.0)
        self._sleep = sleep_fn
        self._clock = clock_fn
        self._verify_models_on_first_call = verify_models_on_first_call
        self._verified_models: Optional[set[str]] = None

        self._last_call_at: dict[str, float] = {}
        self._token_window: dict[str, deque[tuple[float, int]]] = defaultdict(deque)

    def close(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client:
            self._client.close()

    def _auth_headers(self) -> dict[str, str]:
        if not self.api_key:
            raise LLMCallFailedError("GROQ_API_KEY is not configured.", attempts=[])
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def fetch_available_models(self) -> list[str]:
        """Query Groq's /models endpoint and cache active model IDs."""
        resp = self._client.get(
            f"{self.base_url}/models",
            headers=self._auth_headers(),
        )
        if resp.status_code != 200:
            raise LLMCallFailedError(
                f"Failed to fetch Groq models (status {resp.status_code}): {resp.text[:250]}",
                attempts=[],
            )
        payload = resp.json()
        models = [item["id"] for item in payload.get("data", []) if "id" in item]
        self._verified_models = set(models)
        return models

    def ensure_models_verified(self) -> None:
        """Check configured models against Groq's /models list once per client."""
        if not self._verify_models_on_first_call or self._verified_models is not None:
            return
        models = set(self.fetch_available_models())
        if self.primary_model not in models:
            raise LLMCallFailedError(
                f"Configured GROQ_MODEL '{self.primary_model}' is not in Groq's active model list.",
                attempts=[],
            )
        if self.fallback_model and self.fallback_model not in models:
            logger.warning(
                "Configured GROQ_FALLBACK_MODEL '%s' not found in Groq model list",
                self.fallback_model,
            )

    def _estimate_tokens(self, messages: list[dict[str, str]]) -> int:
        chars = sum(len(m.get("content", "")) for m in messages)
        return max(100, chars // 4 + 350)

    def _throttle_model(self, model: str, estimated_tokens: int) -> None:
        """Respect minimum spacing and 60s token budget per model."""
        now = self._clock()
        last = self._last_call_at.get(model)
        if last is not None and self.min_interval_seconds > 0:
            elapsed = now - last
            if elapsed < self.min_interval_seconds:
                self._sleep(self.min_interval_seconds - elapsed)
                now = self._clock()

        window = self._token_window[model]
        while window and (now - window[0][0]) >= 60.0:
            window.popleft()

        recent_tokens = sum(tok for _, tok in window)
        if self.tpm_budget > 0 and recent_tokens + estimated_tokens > self.tpm_budget and window:
            wait_seconds = max(0.5, 60.5 - (now - window[0][0]))
            logger.info("Throttling %s for %.2fs (recent_tokens=%d)", model, wait_seconds, recent_tokens)
            self._sleep(wait_seconds)
            now = self._clock()
            while window and (now - window[0][0]) >= 60.0:
                window.popleft()

    def _record_usage(self, model: str, total_tokens: int) -> None:
        now = self._clock()
        self._last_call_at[model] = now
        self._token_window[model].append((now, max(1, total_tokens)))

    def _is_daily_rate_limit(self, resp: httpx.Response) -> bool:
        body_lower = (resp.text or "").lower()
        daily_markers = (
            "tokens per day",
            "requests per day",
            "(tpd)",
            "(rpd)",
            "daily limit",
            "per day",
        )
        if any(marker in body_lower for marker in daily_markers):
            return True
        retry_after = parse_duration_seconds(resp.headers.get("Retry-After"))
        if retry_after is not None and retry_after > 300.0:
            return True
        return False

    def _compute_retry_delay(self, resp: Optional[httpx.Response], retry_index: int) -> float:
        if resp is not None:
            retry_after = parse_duration_seconds(resp.headers.get("Retry-After"))
            if retry_after is not None:
                return min(65.0, max(1.0, retry_after + 0.25))
            reset_tokens = parse_duration_seconds(resp.headers.get("x-ratelimit-reset-tokens"))
            if reset_tokens is not None:
                return min(65.0, max(1.0, reset_tokens + 0.25))
        return min(30.0, float(2 ** (retry_index + 1)))

    def _invoke_http(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        phase: str,
        max_completion_tokens: int,
    ) -> tuple[Optional[str], LLMCallAttempt]:
        """Execute a single chat completion call with 429/5xx retries."""
        estimated = self._estimate_tokens(messages)
        last_attempt: Optional[LLMCallAttempt] = None

        for retry_idx in range(self.max_429_retries + 1):
            self._throttle_model(model, estimated)
            body: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "temperature": 0,
                "max_completion_tokens": max_completion_tokens,
                "response_format": {"type": "json_object"},
            }
            if "gpt-oss" in model:
                body["reasoning_effort"] = "low"

            started = self._clock()
            try:
                resp = self._client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._auth_headers(),
                    json=body,
                )
            except httpx.HTTPError as exc:
                latency_ms = round((self._clock() - started) * 1000.0, 2)
                last_attempt = LLMCallAttempt(
                    model_used=model,
                    phase=phase,
                    success=False,
                    status_code=None,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    latency_ms=latency_ms,
                    error=str(exc),
                )
                if retry_idx < self.max_429_retries:
                    self._sleep(self._compute_retry_delay(None, retry_idx))
                    continue
                return None, last_attempt

            latency_ms = round((self._clock() - started) * 1000.0, 2)
            if resp.status_code == 200:
                data = resp.json()
                usage = data.get("usage") or {}
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                completion_tokens = int(usage.get("completion_tokens") or 0)
                total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
                self._record_usage(model, total_tokens)
                content = data["choices"][0]["message"]["content"]
                attempt = LLMCallAttempt(
                    model_used=model,
                    phase=phase,
                    success=True,
                    status_code=200,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    latency_ms=latency_ms,
                )
                return content, attempt

            err_text = resp.text[:300]
            last_attempt = LLMCallAttempt(
                model_used=model,
                phase=phase,
                success=False,
                status_code=resp.status_code,
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                latency_ms=latency_ms,
                error=err_text,
            )
            self._last_call_at[model] = self._clock()

            if resp.status_code == 429 and self._is_daily_rate_limit(resp):
                logger.warning(
                    "Groq %s hit daily quota (%s); skipping sleep/retry to allow immediate fallback",
                    model,
                    phase,
                )
                last_attempt.error = f"Daily quota exhausted: {err_text}"
                return None, last_attempt

            if resp.status_code in (429, 500, 502, 503, 504) and retry_idx < self.max_429_retries:
                delay = self._compute_retry_delay(resp, retry_idx)
                logger.warning(
                    "Groq %s returned %d (%s); sleeping %.2fs before retry %d/%d",
                    model,
                    resp.status_code,
                    phase,
                    delay,
                    retry_idx + 1,
                    self.max_429_retries,
                )
                self._sleep(delay)
                continue
            return None, last_attempt

        assert last_attempt is not None
        return None, last_attempt

    def _run_model_with_repair(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        response_model: Type[T],
        is_fallback: bool,
        max_completion_tokens: int,
    ) -> tuple[Optional[T], list[LLMCallAttempt]]:
        """Run one model, validating output and allowing at most one repair retry."""
        attempts: list[LLMCallAttempt] = []
        base_phase = "fallback" if is_fallback else "primary"
        raw_content, first_attempt = self._invoke_http(
            model=model,
            messages=messages,
            phase=base_phase,
            max_completion_tokens=max_completion_tokens,
        )
        attempts.append(first_attempt)
        if raw_content is None:
            return None, attempts

        try:
            parsed = extract_json_payload(raw_content)
            validated = response_model.model_validate(parsed)
            return validated, attempts
        except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
            first_attempt.success = False
            first_attempt.error = f"Validation failed: {str(exc)[:220]}"

            repair_phase = "fallback_repair" if is_fallback else "repair"
            repair_messages = [
                *messages,
                {"role": "assistant", "content": raw_content[:600]},
                {
                    "role": "user",
                    "content": (
                        "Your previous JSON failed schema validation:\n"
                        f"{str(exc)[:300]}\n"
                        "Return ONLY valid JSON matching the required schema."
                    ),
                },
            ]
            repaired_raw, repair_attempt = self._invoke_http(
                model=model,
                messages=repair_messages,
                phase=repair_phase,
                max_completion_tokens=max_completion_tokens,
            )
            attempts.append(repair_attempt)
            if repaired_raw is None:
                return None, attempts
            try:
                repaired_parsed = extract_json_payload(repaired_raw)
                validated = response_model.model_validate(repaired_parsed)
                return validated, attempts
            except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as repair_exc:
                repair_attempt.success = False
                repair_attempt.error = f"Repair validation failed: {str(repair_exc)[:220]}"
                return None, attempts

    def structured_call(
        self,
        *,
        messages: list[dict[str, str]],
        response_model: Type[T],
        max_completion_tokens: int = 1100,
    ) -> LLMResult:
        """Invoke Groq primary model, falling back only after primary retries fail."""
        self.ensure_models_verified()
        all_attempts: list[LLMCallAttempt] = []

        validated, primary_attempts = self._run_model_with_repair(
            model=self.primary_model,
            messages=messages,
            response_model=response_model,
            is_fallback=False,
            max_completion_tokens=max_completion_tokens,
        )
        all_attempts.extend(primary_attempts)
        if validated is not None:
            return self._build_result(validated, self.primary_model, False, all_attempts)

        if self.fallback_model and self.fallback_model != self.primary_model:
            logger.warning(
                "Primary model %s failed; falling back to %s",
                self.primary_model,
                self.fallback_model,
            )
            validated, fallback_attempts = self._run_model_with_repair(
                model=self.fallback_model,
                messages=messages,
                response_model=response_model,
                is_fallback=True,
                max_completion_tokens=max_completion_tokens,
            )
            all_attempts.extend(fallback_attempts)
            if validated is not None:
                return self._build_result(validated, self.fallback_model, True, all_attempts)

        if any(
            a.status_code == 429 and a.error and "quota" in a.error.lower()
            for a in all_attempts
        ) or all(a.status_code == 429 for a in all_attempts if a.status_code is not None):
            raise LLMQuotaExhaustedError(
                f"Groq quota exhausted across models ({self.primary_model}, {self.fallback_model}).",
                attempts=all_attempts,
            )

        raise LLMCallFailedError(
            f"All Groq models failed after retries and repair attempts ({self.primary_model}, {self.fallback_model}).",
            attempts=all_attempts,
        )

    @staticmethod
    def _build_result(
        validated: BaseModel,
        model_used: str,
        used_fallback: bool,
        attempts: list[LLMCallAttempt],
    ) -> LLMResult:
        return LLMResult(
            data=validated,
            model_used=model_used,
            prompt_tokens=sum(a.prompt_tokens for a in attempts),
            completion_tokens=sum(a.completion_tokens for a in attempts),
            total_tokens=sum(a.total_tokens for a in attempts),
            latency_ms=round(sum(a.latency_ms for a in attempts), 2),
            used_fallback=used_fallback,
            attempts=attempts,
        )
