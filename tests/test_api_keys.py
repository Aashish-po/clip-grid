"""Tests for scoped API keys, error factory, and log redaction."""

from __future__ import annotations

import hmac
import logging
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from app import config, db, logging_redaction
from app.api import errors, keys

_PEPPER = "test-pepper-value-that-is-plenty-long-0123456789"


@pytest.fixture
def keys_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[sa.Engine]:
    """Isolated sqlite database with a fixed pepper and clean key throttle state."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'api_keys_test.db'}")
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(keys, "_last_used_written", {})
    for key, path in [
        ("DATA_DIR", tmp_path),
        ("USERS_DIR", tmp_path / "users"),
        ("TMP_DIR", tmp_path / "tmp"),
    ]:
        path.mkdir(exist_ok=True)
        monkeypatch.setattr(config, key, path)
    monkeypatch.setattr(config, "api_key_pepper", lambda: _PEPPER)
    monkeypatch.setattr(config, "API_KEY_MAX_PER_USER", 25)
    monkeypatch.setattr(config, "API_KEY_DEFAULT_TTL_DAYS", 0)
    db.init()
    with db.engine.begin() as conn:
        conn.execute(
            db.users.insert().values(
                id="u_alice1",
                email="alice@example.com",
                password_hash="x",
                created_at=time.time(),
            )
        )
        conn.execute(
            db.users.insert().values(
                id="u_bob111",
                email="bob@example.com",
                password_hash="x",
                created_at=time.time(),
            )
        )
    try:
        yield engine
    finally:
        engine.dispose()


def _make_key(
    user_id: str, name: str = "test-key", scopes: list[str] | None = None
) -> dict[str, Any]:
    return keys.create(user_id=user_id, name=name, scopes=scopes or ["read"])


def _column(key_id: str, column: Any) -> Any:
    with db.engine.connect() as conn:
        return conn.execute(
            sa.select(column).where(db.api_keys.c.id == key_id)
        ).scalar()


class TestCreateVerifyRoundTrip:
    def test_round_trip(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        created = _make_key("u_alice1", scopes=["read", "write:clips"])
        assert created["secret"].startswith("cgk_")
        assert created["prefix"] == created["secret"][: keys.PREFIX_LEN]
        assert created["scopes"] == ["read", "write:clips"]
        row = keys.verify(created["secret"])
        assert row is not None
        assert row["id"] == created["id"]
        assert row["user_id"] == "u_alice1"
        assert row["prefix"] == created["prefix"]
        assert hmac.compare_digest(row["key_hash"], keys.hash_secret(created["secret"]))
        assert row["key_hash"] != created["secret"]
        assert "secret" not in row

    def test_unknown_scope_rejected(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        with pytest.raises(ValueError, match="Unknown scope"):
            keys.create("u_alice1", "bad", ["read", "superuser"])
        with pytest.raises(ValueError, match="Unknown scope"):
            keys.create("u_alice1", "bad", ["write"])  # exact strings only

    def test_max_per_user(
        self, keys_db: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _ = keys_db
        monkeypatch.setattr(config, "API_KEY_MAX_PER_USER", 2)
        _make_key("u_alice1", "k1")
        _make_key("u_alice1", "k2")
        with pytest.raises(keys.KeyError_, match="maximum"):
            keys.create("u_alice1", "k3", ["read"])


class TestVerify:
    def test_wrong_key_equal_length_same_path(
        self, keys_db: sa.Engine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _ = keys_db
        created = _make_key("u_alice1")
        secret = created["secret"]
        calls: list[tuple[str, str]] = []
        real_compare = hmac.compare_digest

        def spy(a: str, b: str) -> bool:
            calls.append((a, b))
            return real_compare(a, b)

        monkeypatch.setattr(hmac, "compare_digest", spy)

        # Same prefix, equal length, wrong tail.
        wrong = secret[:-1] + ("0" if secret[-1] != "0" else "1")
        assert len(wrong) == len(secret)
        assert keys.verify(wrong) is None
        assert len(calls) == 1  # digest compared once

        # Different prefix, equal length, unknown key.
        calls.clear()
        unknown = "cgk_" + ("f" * (len(secret) - 4))
        assert len(unknown) == len(secret)
        assert keys.verify(unknown) is None
        assert len(calls) == 1  # dummy compare still runs

    def test_empty_and_short(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        assert keys.verify("") is None
        assert keys.verify("cgk_") is None

    def test_revoked(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        created = _make_key("u_alice1")
        assert keys.revoke("u_alice1", created["id"]) is True
        assert keys.verify(created["secret"]) is None

    def test_expired(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        created = _make_key("u_alice1")
        with db.engine.begin() as conn:
            conn.execute(
                db.api_keys.update()
                .where(db.api_keys.c.id == created["id"])
                .values(expires_at=time.time() - 10)
            )
        assert keys.verify(created["secret"]) is None


class TestRevoke:
    def test_revoke_then_idempotent_false(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        created = _make_key("u_alice1")
        assert keys.revoke("u_alice1", created["id"]) is True
        assert keys.revoke("u_alice1", created["id"]) is False

    def test_revoke_unknown(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        assert keys.revoke("u_alice1", "no-such-id") is False

    def test_revoke_scoped_to_owner(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        created = _make_key("u_alice1")
        assert keys.revoke("u_bob111", created["id"]) is False
        assert keys.verify(created["secret"]) is not None


class TestRotate:
    def test_rotate_revokes_old(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        old = _make_key("u_alice1", name="rotatable", scopes=["read", "publish"])
        rotated = keys.rotate("u_alice1", old["id"])
        assert rotated["id"] != old["id"]
        assert rotated["secret"] != old["secret"]
        assert rotated["prefix"] != old["prefix"]
        assert sorted(rotated["scopes"]) == ["publish", "read"]
        assert rotated["revoked_old"] == old["id"]
        assert keys.verify(old["secret"]) is None
        new_row = keys.verify(rotated["secret"])
        assert new_row is not None
        assert new_row["id"] == rotated["id"]

    def test_rotate_unknown_raises(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        with pytest.raises(keys.KeyError_):
            keys.rotate("u_alice1", "no-such-id")

    def test_rotate_revoked_raises(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        old = _make_key("u_alice1")
        keys.revoke("u_alice1", old["id"])
        with pytest.raises(keys.KeyError_):
            keys.rotate("u_alice1", old["id"])

    def test_rotate_other_users_key_raises(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        old = _make_key("u_alice1")
        with pytest.raises(keys.KeyError_):
            keys.rotate("u_bob111", old["id"])


class TestListForUser:
    def test_empty(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        assert keys.list_for_user("u_alice1") == []

    def test_no_hash_or_secret_in_rows(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        created = _make_key("u_alice1", name="a1")
        rows = keys.list_for_user("u_alice1")
        assert len(rows) == 1
        assert rows[0]["id"] == created["id"]
        assert rows[0]["name"] == "a1"
        assert "key_hash" not in rows[0]
        assert "secret" not in rows[0]

    def test_scoped_to_user(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        _make_key("u_alice1", name="alice-key")
        _make_key("u_bob111", name="bob-key")
        assert [r["name"] for r in keys.list_for_user("u_alice1")] == ["alice-key"]
        assert [r["name"] for r in keys.list_for_user("u_bob111")] == ["bob-key"]


class TestTouch:
    def test_touch_at_most_once_per_60s(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        created = _make_key("u_alice1", name="throttled")
        keys.touch(created["id"], 1_700_000_000.0)
        keys.touch(created["id"], 1_700_000_030.0)  # inside window: no write
        assert _column(created["id"], db.api_keys.c.last_used_at) == 1_700_000_000.0
        keys.touch(created["id"], 1_700_000_061.0)  # past window: advances
        assert _column(created["id"], db.api_keys.c.last_used_at) == 1_700_000_061.0

    def test_verify_touches_last_used(self, keys_db: sa.Engine) -> None:
        _ = keys_db
        created = _make_key("u_alice1")
        assert keys.verify(created["secret"]) is not None
        assert _column(created["id"], db.api_keys.c.last_used_at) is not None


class TestNoSecretInLogs:
    def test_plaintext_absent_from_all_logs(
        self, keys_db: sa.Engine, caplog: pytest.LogCaptureFixture
    ) -> None:
        _ = keys_db
        caplog.set_level(logging.DEBUG)
        created = _make_key("u_alice1", name="logged")
        secret = created["secret"]
        keys.verify(secret)
        keys.list_for_user("u_alice1")
        rotated = keys.rotate("u_alice1", created["id"])
        keys.revoke("u_alice1", rotated["id"])

        # Also confirm redaction filter scrubs authorization / x-api-key headers.
        flt = logging_redaction.SecretRedactingFilter()
        rec = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="headers authorization='Bearer %s' x-api-key=%s raw=%s",
            args=(secret, rotated["secret"], secret),
            exc_info=None,
        )
        assert flt.filter(rec) is True
        rendered = rec.getMessage()
        assert secret not in str(rec.msg)
        assert rotated["secret"] not in str(rec.msg)
        assert secret not in rendered
        assert rotated["secret"] not in rendered

        combined = "\n".join(r.getMessage() for r in caplog.records)
        assert secret not in combined
        assert rotated["secret"] not in combined


class TestErrorFactory:
    def test_all_error_codes(self) -> None:
        cases = [
            (errors.invalid_key(), 401, "invalid_key"),
            (errors.insufficient_scope("write:clips"), 403, "insufficient_scope"),
            (
                errors.monthly_credit_cap("2027-01-01T00:00:00Z"),
                403,
                "monthly_credit_cap",
            ),
            (errors.concurrency_cap(30), 403, "concurrency_cap"),
            (errors.spend_ceiling_exceeded(5), 403, "spend_ceiling_exceeded"),
            (errors.rate_limited(10, "2027-01-01T00:00:10Z"), 429, "rate_limited"),
            (errors.idempotency_conflict(), 409, "idempotency_conflict"),
            (
                errors.invalid_request("bad field", field="count"),
                422,
                "invalid_request",
            ),
            (errors.queue_saturated(15), 503, "queue_saturated"),
        ]
        for err, status, code in cases:
            assert err.status == status
            assert err.code == code
            model = err.model()
            assert isinstance(model, errors.ErrorBody)
            assert isinstance(model.error, errors.ErrorDetail)
            assert model.error.code == code
            assert model.error.message
            body = err.body()
            assert body["error"]["code"] == code
