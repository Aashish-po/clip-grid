"""Test publishing across multiple accounts offline.

Cover connection limits, simultaneous callbacks, account selection and partial
scheduling failures using isolated storage.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def backend(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIPGRID_DATA", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    from app import accounts, config, ctx, db, server
    from app.routers import settings

    monkeypatch.setattr(config, "USERS_DIR", tmp_path / "users")
    monkeypatch.setattr(accounts, "app_keys", lambda name: ("client", "secret"))
    monkeypatch.setattr(accounts, "_states", {})
    monkeypatch.setattr(accounts, "_instagram_choices", {})
    monkeypatch.setattr(settings, "_throttle", lambda *args: None)
    engine = sa.create_engine("sqlite://")
    monkeypatch.setattr(db, "engine", engine)
    db.posts.create(engine)
    with ctx.as_user("user_one"):
        yield server
    engine.dispose()


def record(platform: str, n: int) -> dict[str, object]:
    prefix = {"youtube": "yt", "instagram": "ig", "tiktok": "tt"}[platform]
    return {
        "id": f"{prefix}_{n}",
        "platform": platform,
        "name": "Same name",
        "added": 1,
        "token": "initial",
    }


def test_limits_and_reconnect(backend):
    accounts = backend.accounts
    for platform in accounts.PLATFORM_NAMES:
        for n in range(5):
            accounts._put(record(platform, n))
        before = accounts._all()
        with pytest.raises(ValueError, match="up to 5"):
            accounts._put(record(platform, 5))
        assert accounts._all() == before
        acc = record(platform, 2)
        accounts._put(dict(acc, token="renewed", added=2))
        assert accounts.get(acc["id"]) == dict(acc, token="renewed")
    public = backend.settings_router.list_accounts()
    assert isinstance(public, list) and len(public) == 15
    assert all(
        set(a) == {"id", "name", "platform", "added", "label", "detail"} for a in public
    )
    with backend.ctx.as_user("user_two"):
        assert backend.settings_router.list_accounts() == []
        accounts._put(record("youtube", 2))
        assert accounts.get("yt_2")["token"] == "initial"
    assert accounts.get("yt_2")["token"] == "renewed"


def test_existing_channels(backend, monkeypatch):
    accounts = backend.accounts
    channels = [record("youtube", n) for n in range(6)]
    accounts._write("accounts.json", channels)
    params = parse_qs(urlsplit(accounts.connect_url("youtube")).query)
    assert set(params["prompt"][0].split()) == {"consent", "select_account"}
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *args, **kwargs: httpx.Response(
            200, json={"access_token": "new", "refresh_token": "renewed"}
        ),
    )
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *args, **kwargs: httpx.Response(
            200, json={"items": [{"id": "3", "snippet": {"title": "updated"}}]}
        ),
    )
    accounts.connect_finish("youtube", "code", params["state"][0])
    assert accounts.get("yt_3")["refresh_token"] == "renewed"
    with pytest.raises(ValueError, match="up to 5"):
        accounts._put(record("youtube", 6))
    assert len(accounts.list_accounts()) == 6
    assert accounts.get("yt_5") == channels[5]


def test_parallel_callbacks(backend, monkeypatch):
    accounts = backend.accounts
    for n in range(4):
        accounts._put(record("tiktok", n))
    barrier = Barrier(8, timeout=10)

    def tokens(form):
        barrier.wait()
        return {
            "open_id": form["code"],
            "scope": "video.publish",
            "access_token": "a",
            "refresh_token": "r",
        }

    monkeypatch.setattr(accounts, "_tt_tokens", tokens)
    monkeypatch.setattr(accounts, "_tiktok_creator", lambda acc: {})

    def callback(n):
        with backend.ctx.as_user("user_one"):
            state = accounts._new_state("tiktok")
            response = backend.settings_router.connect_callback("tiktok", str(n), state)
            return parse_qs(urlsplit(response.headers["location"]).query)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(callback, range(4, 12)))
    assert sum("connected" in r for r in results) == 1
    assert (
        sum("up to 5 TikTok" in r.get("connect_error", [""])[0] for r in results) == 7
    )
    assert len(accounts.list_accounts()) == 5


def test_instagram_choice(backend, monkeypatch):
    accounts = backend.accounts
    pages = [
        {
            "id": str(i),
            "access_token": f"private{i}",
            "instagram_business_account": {"id": str(i), "username": f"name{i}"},
        }
        for i in (1, 2, 2)
    ]
    replies = iter(
        [{"access_token": "short"}, {"access_token": "long"}, {"data": pages}]
    )
    monkeypatch.setattr(
        httpx, "get", lambda *args, **kwargs: httpx.Response(200, json=next(replies))
    )
    result = backend.settings_router.connect_callback(
        "instagram", "code", accounts._new_state("instagram")
    )
    html = result.body.decode()
    assert "private" not in html and html.count("<button") == 2
    assert not accounts.list_accounts()
    match = re.search('name="state" value="([^"]+)"', html)
    assert match is not None, "Expected a state field in the form"
    state = match[1]
    with backend.ctx.as_user("user_two"), pytest.raises(ValueError):
        accounts.choose_instagram(state, "ig_2")
    assert (
        backend.settings_router.connect_instagram_choice(state, "ig_2").status_code
        == 303
    )
    assert accounts.get("ig_2")["token"] == "private2"
    assert accounts.get("ig_1") is None
    with pytest.raises(ValueError):
        accounts.choose_instagram(state, "ig_1")


def test_instagram_choice_referrer_policy(backend, monkeypatch):
    monkeypatch.setattr(backend.config, "ACCOUNTS", False)
    monkeypatch.setattr(
        backend.auth, "local_user", lambda: SimpleNamespace(id="user_one")
    )
    monkeypatch.setattr(backend.auth, "throttle", lambda *args: None)
    monkeypatch.setattr(
        backend.accounts,
        "connect_finish",
        lambda *args: {"state": "choice", "choices": {"ig_1": "One", "ig_2": "Two"}},
    )
    with closing(TestClient(backend.app, base_url="http://localhost")) as client:
        response = client.get("/oauth/instagram/callback?code=test&state=test")
    assert response.status_code == 200 and "/oauth/instagram/choose" in response.text
    assert response.headers.get_list("Referrer-Policy") == ["no-referrer"]


def test_disconnect(backend):
    accounts, db = backend.accounts, backend.db
    old = record("youtube", 1)
    accounts._put(old)
    accounts._put(record("youtube", 2))
    with db.engine.begin() as conn:
        conn.execute(
            db.posts.insert().values(
                user_id="user_one",
                account_id="yt_1",
                platform="youtube",
                account_name="test",
                job_id="j",
                clip_id="c",
                creator_id="a",
                idempotency_key="k",
                created_at=1,
                updated_at=1,
                state="retry_wait",
            )
        )
    with pytest.raises(HTTPException) as error:
        backend.settings_router.disconnect_account("yt_1")
    assert error.value.status_code == 409
    with backend.ctx.as_user("user_two"):
        with pytest.raises(HTTPException) as error:
            backend.settings_router.disconnect_account("yt_1")
        assert error.value.status_code == 404
        accounts._put(old)
        assert backend.settings_router.disconnect_account("yt_1") == {"ok": True}
    with db.engine.begin() as conn:
        conn.execute(db.posts.update().values(state="published"))
    assert backend.settings_router.disconnect_account("yt_1") == {"ok": True}
    accounts._mark_needs_reauth(old, "youtube")
    assert accounts.get("yt_1") is None
    assert accounts.get("yt_2") == record("youtube", 2)


def test_priority_paging_and_calendar(backend):
    scheduler, db = backend.scheduler, backend.db
    states = [
        "published",
        "pending_review",
        "scheduled",
        "pending_review",
        "published",
        "deleted",
    ]
    with db.engine.begin() as conn:
        for i, state in enumerate(states, 1):
            conn.execute(
                db.posts.insert().values(
                    user_id="user_one",
                    job_id="video123",
                    clip_id=str(i),
                    creator_id="creator",
                    account_id="yt_1",
                    account_name="name",
                    platform="youtube",
                    state=state,
                    idempotency_key=str(i),
                    scheduled_at=None if state == "pending_review" else i,
                    posted_at=i if state == "published" else None,
                    created_at=i,
                    updated_at=i,
                )
            )

    def collect(view: str) -> list[str]:
        cursor = None
        ids: list[str] = []
        for _ in range(6):
            page = scheduler.list_schedule(None, None, 1, cursor, view)
            ids.extend(item["id"] for item in page["items"])
            cursor = page["nextCursor"]
            if not cursor:
                break
        return ids

    assert collect("calendar") == ["1", "3", "5", "2", "4"]
    assert collect("priority") == ["2", "4", "3", "5", "1"]
    page = scheduler.list_schedule(None, None, 1, None, "priority", ["published"])
    assert page["counts"] == {"published": 2, "pending_review": 2, "scheduled": 1}
    assert page["items"][0]["id"] == "5"
    with pytest.raises(scheduler.ContractHTTPError):
        scheduler.list_schedule(None, None, 1, page["nextCursor"], "priority")


@pytest.mark.parametrize("when", [None, "2099-01-01T00:00:00Z"])
def test_schedule_batch_preserves_successes(backend, monkeypatch, when):
    scheduler = backend.scheduler
    calls = []

    def queue(body, ids, instant):
        calls.append(body["clipId"])
        assert ids == ["yt_1"]
        assert (instant is None) == (when is None)
        if body["clipId"] == "2":
            raise scheduler.ContractHTTPError(409, "CLIP_NOT_READY", "Still rendering")
        return [{"id": body["clipId"]}], 1

    monkeypatch.setattr(scheduler, "_queue_clip", queue)
    clips = [
        {"jobId": "video123", "clipId": str(i), "expectedClipVersion": 0}
        for i in range(1, 4)
    ]
    body = {"accountIds": ["yt_1"], "scheduledFor": when, "clips": clips}
    assert scheduler.queue_batch(body)["outcomes"] == [
        {"items": [{"id": "1"}]},
        {"error": "Still rendering"},
        {"items": [{"id": "3"}]},
    ]
    assert calls == ["1", "2", "3"]
    with pytest.raises(scheduler.ContractHTTPError):
        scheduler.queue_batch({**body, "clips": clips * 7})
