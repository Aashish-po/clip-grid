"""Check how AI calls contribute to usage reports.

Cover retries, model fallback, provider token counts and failures while
recording telemetry.
"""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Row, create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import ai, brain, config, ctx, db, usage
from app import ai_telemetry as telemetry

Provider = tuple[dict[str, object], Mock]


@pytest.fixture
def usage_record(monkeypatch: pytest.MonkeyPatch) -> Mock:
    record = Mock()
    monkeypatch.setattr(usage, "record", record)
    return record


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch, usage_record: Mock) -> Iterator[Provider]:
    # Share the isolated in-memory database with FastAPI's worker thread.
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    telemetry.TelemetryBase.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    settings: dict[str, object] = {
        "provider": "custom",
        "protocol": "openai_chat",
        "key": "",
        "models": ["a", "b"],
        "base_url": "https://example.test/v1",
    }
    monkeypatch.setattr(ai, "current", lambda: settings)
    monkeypatch.setattr(ai, "ready", lambda: True)
    post = Mock()
    monkeypatch.setattr(httpx, "post", post)
    with ctx.as_user("first"):
        yield settings, post
    engine.dispose()


def rows() -> Sequence[Row[Any]]:
    with db.engine.connect() as conn:
        return conn.execute(
            select(telemetry.AIUsageLog).order_by(telemetry.AIUsageLog.id)
        ).all()


def chat() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": '["ok"]'}}],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 3,
                "prompt_tokens_details": {"cached_tokens": 6},
            },
        },
    )


def test_model_test_and_vision_are_scoped(
    provider: Provider, monkeypatch: pytest.MonkeyPatch, usage_record: Mock
) -> None:
    _, post = provider
    post.return_value = chat()
    clock = Mock(side_effect=[1, 1.125, 2, 2.25])
    monkeypatch.setattr(telemetry, "time", Mock(perf_counter=clock))
    assert ai.test()["tokens"] == 13
    with ctx.as_user("second"):
        assert ai.see("private", b"jpeg")[1:] == (10, 3)
    with ctx.as_user(None):
        assert ai.test()["ok"]
    assert [(r.user_id, r.task, r.latency_ms) for r in rows()] == [
        ("first", "chat", 125),
        ("second", "scoring", 250),
    ]
    with db.engine.connect() as conn:
        since = datetime(2000, 1, 1, tzinfo=UTC)
        assert telemetry.get_user_usage_summary(conn, "first", since, "scoring") == []
        assert telemetry.get_user_usage_summary(conn, "first", since) == [
            {
                "provider": "custom",
                "model_id": "a",
                "requests": 1,
                "failed_requests": 0,
                "fallback_requests": 0,
                "input_tokens": 10,
                "output_tokens": 3,
                "cached_tokens": 6,
                "avg_latency_ms": 125,
            }
        ]
    usage_record.assert_not_called()


def test_protocol_retry_and_model_fallback(
    provider: Provider, usage_record: Mock
) -> None:
    _, post = provider
    post.side_effect = [httpx.Response(400), httpx.Response(404), chat()]
    assert brain.ask_ai("private", purpose="Caption translation") == (["ok"], "b", 13)
    assert [
        (r.model_id, r.status_code, r.is_fallback, r.input_tokens) for r in rows()
    ] == [("a", 400, False, 0), ("a", 404, False, 0), ("b", 200, True, 10)]
    assert {r.task for r in rows()} == {"captions"}
    usage_record.assert_called_once_with(10, 3, "Caption translation")


def test_transport_failure_and_invalid_answer(provider):
    settings, post = provider
    settings["protocol"] = "openai_responses"
    post.side_effect = [
        httpx.ConnectError("offline"),
        httpx.Response(
            200,
            json={
                "output_text": "invalid",
                "usage": {
                    "input_tokens": 5,
                    "input_tokens_details": {"cached_tokens": 2},
                },
            },
        ),
    ]
    with pytest.raises(RuntimeError, match="Cannot connect"):
        ai.test()
    with pytest.raises(ai.AIError, match="did not answer with JSON"):
        ai.test()
    assert [(r.status_code, r.input_tokens, r.cached_tokens) for r in rows()] == [
        (502, 0, 0),
        (200, 5, 2),
    ]
    with db.engine.connect() as conn:
        (summary,) = telemetry.get_user_usage_summary(
            conn, "first", datetime.now(UTC) - timedelta(days=1)
        )
    assert summary["requests"] == 2
    assert summary["failed_requests"] == 1


@pytest.mark.parametrize("accounts", [False, True])
def test_usage_route_attempts(provider, monkeypatch, accounts):
    from app import auth, server
    from app.routers import settings as settings_router

    now = datetime.now(UTC)
    cutoff = now - timedelta(days=30)
    monkeypatch.setattr(settings_router, "datetime", Mock(now=Mock(return_value=now)))
    monkeypatch.setattr(config, "ACCOUNTS", accounts)
    user = Mock(id="first", is_admin=False)
    monkeypatch.setattr(auth, "local_user", Mock(return_value=user))
    monkeypatch.setattr(auth, "user_for", Mock(return_value=user))

    def attempt(
        status: int, fallback: bool = False, **changes: object
    ) -> telemetry.AIUsageLog:
        fields = {
            "user_id": "first",
            "provider": "custom",
            "model_id": "a",
            "task": "chat",
            "created_at": now,
            "latency_ms": 10,
            "input_tokens": 5,
            "output_tokens": 2,
            "cached_tokens": 1,
            "status_code": status,
            "is_fallback": fallback,
        }
        return telemetry.AIUsageLog(**(fields | changes))

    with Session(db.engine) as session:
        session.add_all(
            [
                attempt(500, True, created_at=cutoff - timedelta(microseconds=1)),
                attempt(199, created_at=cutoff),
                attempt(200),
                attempt(299, True),
                attempt(300, True, latency_ms=30),
                attempt(502, task="captions"),
                attempt(429, True, user_id="second"),
                attempt(204, model_id="b"),
                attempt(503, provider="other"),
            ]
        )
        session.commit()

    # Avoid starting the application lifespan and background workers.
    client = TestClient(server.fastapi_app, base_url="http://127.0.0.1")
    if accounts:
        client.cookies.set(auth.COOKIE, "test-session")
    path = "/api/ai/usage"
    response = client.get(path, params={"user_id": "second"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["task"] == "all"
    groups = {(r["provider"], r["model_id"]): r for r in result["usage"]}
    assert set(groups) == {("custom", "a"), ("custom", "b"), ("other", "a")}
    assert groups["custom", "b"]["failed_requests"] == 0
    assert groups["other", "a"]["failed_requests"] == 1
    assert groups["custom", "a"] == {
        "provider": "custom",
        "model_id": "a",
        "requests": 5,
        "failed_requests": 3,
        "fallback_requests": 2,
        "input_tokens": 25,
        "output_tokens": 10,
        "cached_tokens": 5,
        "avg_latency_ms": 14,
    }
    assert client.get(path, params={"task": "captions"}).json() == {
        "task": "captions",
        "usage": [
            {
                "provider": "custom",
                "model_id": "a",
                "requests": 1,
                "failed_requests": 1,
                "fallback_requests": 0,
                "input_tokens": 5,
                "output_tokens": 2,
                "cached_tokens": 1,
                "avg_latency_ms": 10,
            }
        ],
    }
    assert client.get(path, params={"task": "scoring"}).json()["usage"] == []
    assert client.get(path, params={"task": "unknown"}).status_code == 422

    _, post = provider
    post.side_effect = httpx.ConnectError("offline")
    with pytest.raises(RuntimeError, match="Cannot connect"):
        ai.test()
    updated = client.get(path).json()["usage"]
    primary = next(
        r for r in updated if (r["provider"], r["model_id"]) == ("custom", "a")
    )
    assert (
        primary["requests"],
        primary["failed_requests"],
        primary["fallback_requests"],
    ) == (6, 4, 2)


def test_anthropic_cache_preserves_legacy_counts(
    provider: Provider, usage_record: Mock
) -> None:
    settings, post = provider
    settings["protocol"] = "anthropic"
    post.return_value = httpx.Response(
        200,
        json={
            "content": [{"type": "text", "text": "[]"}],
            "usage": {
                "input_tokens": 4,
                "output_tokens": 2,
                "cache_read_input_tokens": 9,
                "cache_creation_input_tokens": 3,
            },
        },
    )
    assert brain.ask_ai("private", purpose="Clip: post text") == ([], "a", 6)
    usage_record.assert_called_once_with(4, 2, "Clip: post text")
    (row,) = rows()
    assert (row.task, row.input_tokens, row.cached_tokens) == ("chat", 16, 9)


def test_gemini_thinking_and_persistence_failure(provider, monkeypatch):
    settings, post = provider
    settings["protocol"] = "gemini"
    post.return_value = httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": "[]"}]}}],
            "usageMetadata": {
                "promptTokenCount": 4,
                "totalTokenCount": 12,
                "candidatesTokenCount": 2,
            },
        },
    )
    assert brain.ask_ai("private", purpose="Live check") == ([], "a", 12)
    (row,) = rows()
    assert (row.task, row.input_tokens, row.output_tokens) == ("scoring", 4, 8)
    monkeypatch.setattr(telemetry, "persist_ai_metrics", Mock(side_effect=RuntimeError))
    assert ai.test()["tokens"] == 12
    post.side_effect = httpx.ReadTimeout("timeout")
    with pytest.raises(httpx.ReadTimeout):
        ai.test()
    assert post.call_count == 3
