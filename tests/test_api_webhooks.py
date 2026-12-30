"""Tests for app/api/webhooks.py signed webhooks.

Covers:
- v1= HMAC signing over timestamp.body
- replay outside tolerance rejected
- retry/backoff/dead-letter via mark_attempt
- SSRF guard on endpoint creation (private/loopback refused)
- per-endpoint secret returned once
- CLIPGRID_API_WEBHOOKS=0 -> no delivery worker runs
"""

from __future__ import annotations

import json
import pathlib
import sys
import time
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config, db
from app.api import webhooks


def _table(name: str) -> sa.Table:
    return db.meta.tables[name]


@pytest.fixture
def isolated_db(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[sa.Engine]:
    db_path = tmp_path / "test_api_webhooks.db"
    monkeypatch.setattr(config, "DATABASE_URL", f"sqlite:///{db_path}")
    engine = sa.create_engine(f"sqlite:///{db_path}", future=True)
    monkeypatch.setattr(db, "engine", engine)
    db.meta.create_all(engine)
    db.init()
    yield engine
    engine.dispose()


def _payload() -> tuple[bytes, dict[str, Any]]:
    body = {"id": "evt_1", "type": "job.completed", "data": {"ok": True}}
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return raw, body


class TestSigning:
    def test_sign_and_verify_roundtrip(self) -> None:
        secret = "whsec_" + "a" * 48
        raw, _ = _payload()
        ts = str(int(time.time()))
        sig = webhooks._sign(secret, ts, raw)
        assert sig.startswith("v1=")
        assert webhooks.verify_delivery(sig, secret, ts, raw)

    def test_wrong_signature_rejected(self) -> None:
        secret = "whsec_" + "a" * 48
        raw, _ = _payload()
        ts = str(int(time.time()))
        sig = webhooks._sign(secret, ts, raw)
        assert not webhooks.verify_delivery(sig + "x", secret, ts, raw)
        assert not webhooks.verify_delivery(sig, "whsec_wrong", ts, raw)

    def test_body_tamper_rejected(self) -> None:
        secret = "whsec_" + "a" * 48
        raw, _ = _payload()
        ts = str(int(time.time()))
        sig = webhooks._sign(secret, ts, raw)
        assert not webhooks.verify_delivery(sig, secret, ts, raw + b" ")

    def test_replay_outside_tolerance_rejected(self) -> None:
        secret = "whsec_" + "a" * 48
        raw, _ = _payload()
        old_ts = str(int(time.time()) - 10000)
        sig = webhooks._sign(secret, old_ts, raw)
        # Signature itself is valid for that timestamp, but tolerance rejects it.
        assert webhooks._sign(secret, old_ts, raw) == sig
        assert not webhooks.verify_delivery(sig, secret, old_ts, raw)

    def test_missing_timestamp_rejected(self) -> None:
        secret = "whsec_" + "a" * 48
        raw, _ = _payload()
        assert not webhooks.verify_delivery("v1=abc", secret, "", raw)


class TestEndpointCreation:
    def test_secret_returned_once_and_hashed_in_db(
        self, isolated_db: sa.Engine
    ) -> None:
        _ = isolated_db
        endpoints = _table("webhook_endpoints")
        ep = webhooks.create_endpoint(
            "u1", "https://93.184.216.34/hook", ["job.completed"]
        )
        assert ep["secret"].startswith("whsec_")
        with db.engine.connect() as conn:
            row = (
                conn.execute(sa.select(endpoints).where(endpoints.c.id == ep["id"]))
                .mappings()
                .first()
            )
        assert row is not None
        assert row["secret_hash"] != ep["secret"]
        assert ep["secret"] not in json.dumps(dict(row), default=str)

    def test_ssrf_guard_blocks_loopback(self, isolated_db: sa.Engine) -> None:
        _ = isolated_db
        with pytest.raises(webhooks.WebhookError):
            webhooks.create_endpoint("u1", "http://127.0.0.1/hook")

    def test_ssrf_guard_blocks_private_lan(self, isolated_db: sa.Engine) -> None:
        _ = isolated_db
        with pytest.raises(webhooks.WebhookError):
            webhooks.create_endpoint("u1", "http://192.168.1.10/hook")

    def test_bad_scheme_rejected(self, isolated_db: sa.Engine) -> None:
        _ = isolated_db
        with pytest.raises(webhooks.WebhookError):
            webhooks.create_endpoint("u1", "ftp://93.184.216.34/hook")


class TestRetryBackoffDeadLetter:
    def _make_delivery(self, n: int = 5) -> list[str]:
        deliveries = _table("webhook_deliveries")
        ep = webhooks.create_endpoint(
            "u1", "https://93.184.216.34/hook", ["job.completed"]
        )
        ids: list[str] = []
        for idx in range(n):
            did = f"whd_{time.time_ns()}_{idx}"
            with db.engine.begin() as conn:
                conn.execute(
                    deliveries.insert().values(
                        id=did,
                        endpoint_id=ep["id"],
                        event_id="evt_x",
                        event_type="job.completed",
                        payload="{}",
                        attempt=0,
                        status="pending",
                        next_attempt_at=0.0,
                        created_at=time.time(),
                    )
                )
            ids.append(did)
        return ids

    def test_retry_backoff_then_dead_letter(
        self, isolated_db: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _ = isolated_db
        deliveries = _table("webhook_deliveries")
        monkeypatch.setattr(config, "API_WEBHOOK_RETRIES", 3)
        monkeypatch.setattr(config, "API_WEBHOOKS", True)
        (did,) = self._make_delivery(1)

        assert webhooks.mark_attempt(did, succeeded=False) == "pending"
        with db.engine.connect() as conn:
            row = (
                conn.execute(sa.select(deliveries).where(deliveries.c.id == did))
                .mappings()
                .first()
            )
        assert row is not None
        assert row["attempt"] == 1
        assert row["status"] == "pending"
        assert row["next_attempt_at"] > row["created_at"]

        assert webhooks.mark_attempt(did, succeeded=False) == "pending"
        assert webhooks.mark_attempt(did, succeeded=False) == "dead_letter"

    def test_success_marks_delivered(
        self, isolated_db: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _ = isolated_db
        deliveries = _table("webhook_deliveries")
        monkeypatch.setattr(config, "API_WEBHOOKS", True)
        (did,) = self._make_delivery(1)
        assert webhooks.mark_attempt(did, succeeded=True) == "delivered"
        with db.engine.connect() as conn:
            row = (
                conn.execute(sa.select(deliveries).where(deliveries.c.id == did))
                .mappings()
                .first()
            )
        assert row is not None
        assert row["status"] == "delivered"


class TestEventEmission:
    def test_flag_off_no_worker_and_no_emit(
        self, isolated_db: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _ = isolated_db
        deliveries = _table("webhook_deliveries")
        monkeypatch.setattr(config, "API_WEBHOOKS", False)
        webhooks.create_endpoint("u1", "https://93.184.216.34/hook", ["job.completed"])
        assert webhooks.worker_runs() is False
        assert webhooks.emit_event("job.completed", {"job_id": "j1"}) == []
        assert webhooks.run_due(now=time.time()) == []
        with db.engine.connect() as conn:
            count = conn.execute(
                sa.select(sa.func.count()).select_from(deliveries)
            ).scalar()
        assert count == 0

    def test_emit_creates_delivery_when_enabled(
        self, isolated_db: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _ = isolated_db
        monkeypatch.setattr(config, "API_WEBHOOKS", True)
        webhooks.create_endpoint("u1", "https://93.184.216.34/hook", ["job.completed"])
        got = webhooks.emit_event("job.completed", {"job_id": "j1"})
        assert len(got) == 1
        assert got[0]["type"] == "job.completed"

    def test_emit_skips_unsubscribed_event(
        self, isolated_db: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _ = isolated_db
        monkeypatch.setattr(config, "API_WEBHOOKS", True)
        webhooks.create_endpoint("u1", "https://93.184.216.34/hook", ["post.published"])
        assert webhooks.emit_event("job.completed", {"job_id": "j1"}) == []
