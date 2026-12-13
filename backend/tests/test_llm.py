"""Unit tests for the Groq LLM client."""

import json

import httpx
import pytest

from backend.llm import GroqClient, LLMCallFailedError, LLMQuotaExhaustedError
from backend.schemas import IntakeExtractionOutput


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _chat_ok(content: str, *, prompt_tokens: int = 100, completion_tokens: int = 50) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
    )


def test_groq_client_checks_models_and_forces_temperature_zero() -> None:
    seen_bodies: list[dict] = []
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": "openai/gpt-oss-120b"}, {"id": "openai/gpt-oss-20b"}]},
            )
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        return _chat_ok(
            json.dumps(
                {
                    "case_title": "Dashboard total mismatch",
                    "new_facts": [{"key": "endpoint", "value": "/dashboard/collections"}],
                    "unknown_items": [],
                    "missing_info": [],
                    "vague_or_solution_flags": [],
                    "doc_search_query": "dashboard metrics",
                    "similar_case_query": "dashboard reversed",
                }
            )
        )

    client = GroqClient(
        api_key="gsk_test_key",
        primary_model="openai/gpt-oss-120b",
        fallback_model="openai/gpt-oss-20b",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=clock.sleep,
        clock_fn=clock.time,
    )

    result = client.structured_call(
        messages=[{"role": "user", "content": "dashboard is wrong"}],
        response_model=IntakeExtractionOutput,
    )
    assert seen_bodies[0]["temperature"] == 0
    assert seen_bodies[0]["model"] == "openai/gpt-oss-120b"
    assert result.model_used == "openai/gpt-oss-120b"
    assert result.total_tokens == 150
    assert result.used_fallback is False
    assert isinstance(result.data, IntakeExtractionOutput)


def test_groq_client_missing_model_in_catalog_fails_loudly() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "some-other-model"}]})

    client = GroqClient(
        api_key="gsk_test_key",
        primary_model="openai/gpt-oss-120b",
        fallback_model="openai/gpt-oss-20b",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    with pytest.raises(LLMCallFailedError, match="not in Groq's active model list"):
        client.structured_call(
            messages=[{"role": "user", "content": "hi"}],
            response_model=IntakeExtractionOutput,
        )


def test_groq_client_one_repair_retry_on_invalid_json() -> None:
    calls = 0
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _chat_ok("not valid json at all", prompt_tokens=80, completion_tokens=20)
        return _chat_ok(
            json.dumps({"new_facts": [{"key": "symptom", "value": "500 error"}]}),
            prompt_tokens=110,
            completion_tokens=40,
        )

    client = GroqClient(
        api_key="gsk_test_key",
        primary_model="openai/gpt-oss-120b",
        fallback_model="openai/gpt-oss-20b",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=clock.sleep,
        clock_fn=clock.time,
        verify_models_on_first_call=False,
    )
    result = client.structured_call(
        messages=[{"role": "user", "content": "error"}],
        response_model=IntakeExtractionOutput,
    )
    assert calls == 2
    assert result.used_fallback is False
    assert result.model_used == "openai/gpt-oss-120b"
    assert result.total_tokens == 250
    assert len(result.attempts) == 2
    assert result.attempts[1].phase == "repair"


def test_groq_client_429_respects_retry_after_and_falls_back_only_after_retries_fail() -> None:
    seen_models: list[str] = []
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        model = body["model"]
        seen_models.append(model)
        if model == "openai/gpt-oss-120b":
            return httpx.Response(429, headers={"Retry-After": "3"}, text="rate limited")
        return _chat_ok(json.dumps({"new_facts": [{"key": "topic", "value": "export"}]}))

    client = GroqClient(
        api_key="gsk_test_key",
        primary_model="openai/gpt-oss-120b",
        fallback_model="openai/gpt-oss-20b",
        min_interval_seconds=0.0,
        max_429_retries=2,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=clock.sleep,
        clock_fn=clock.time,
        verify_models_on_first_call=False,
    )
    result = client.structured_call(
        messages=[{"role": "user", "content": "export csv"}],
        response_model=IntakeExtractionOutput,
    )
    assert seen_models == [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
    ]
    assert any(s >= 3.0 for s in clock.sleeps)
    assert result.used_fallback is True
    assert result.model_used == "openai/gpt-oss-20b"


def test_groq_client_raises_on_final_failure() -> None:
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat_ok("{bad json")

    client = GroqClient(
        api_key="gsk_test_key",
        primary_model="openai/gpt-oss-120b",
        fallback_model="openai/gpt-oss-20b",
        min_interval_seconds=0.0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=clock.sleep,
        clock_fn=clock.time,
        verify_models_on_first_call=False,
    )

    with pytest.raises(LLMCallFailedError) as exc_info:
        client.structured_call(
            messages=[{"role": "user", "content": "broken"}],
            response_model=IntakeExtractionOutput,
        )
    # 1 primary + 1 repair + 1 fallback + 1 fallback_repair = 4 attempts
    assert len(exc_info.value.attempts) == 4


def test_groq_client_daily_limit_falls_back_immediately_without_sleeping() -> None:
    seen_models: list[str] = []
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        model = body["model"]
        seen_models.append(model)
        if model == "openai/gpt-oss-120b":
            return httpx.Response(
                429,
                headers={"Retry-After": "3600"},
                text='{"error":{"message":"Rate limit reached on tokens per day (TPD)"}}',
            )
        return _chat_ok(json.dumps({"new_facts": [{"key": "topic", "value": "fallback ok"}]}))

    client = GroqClient(
        api_key="gsk_test_key",
        primary_model="openai/gpt-oss-120b",
        fallback_model="openai/gpt-oss-20b",
        min_interval_seconds=0.0,
        max_429_retries=3,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=clock.sleep,
        clock_fn=clock.time,
        verify_models_on_first_call=False,
    )
    result = client.structured_call(
        messages=[{"role": "user", "content": "test"}],
        response_model=IntakeExtractionOutput,
    )
    assert seen_models == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
    assert clock.sleeps == []
    assert result.used_fallback is True
    assert result.model_used == "openai/gpt-oss-20b"


def test_groq_client_daily_limit_on_both_models_raises_quota_exhausted() -> None:
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            text='{"error":{"message":"Rate limit reached on tokens per day (TPD)"}}',
        )

    client = GroqClient(
        api_key="gsk_test_key",
        primary_model="openai/gpt-oss-120b",
        fallback_model="openai/gpt-oss-20b",
        min_interval_seconds=0.0,
        max_429_retries=3,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=clock.sleep,
        clock_fn=clock.time,
        verify_models_on_first_call=False,
    )

    with pytest.raises(LLMQuotaExhaustedError, match="quota exhausted"):
        client.structured_call(
            messages=[{"role": "user", "content": "test"}],
            response_model=IntakeExtractionOutput,
        )
    assert clock.sleeps == []
