"""Tests for  (X / Twitter) and (LinkedIn) publish adapters."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

import app.publish.adapters.x as x_adapter
from app.publish import capabilities, registry
from app.publish.adapters.linkedin import (
    LinkedInAdapter,
    can_publish_org,
    has_org_scope,
    resolve_author_urn,
)
from app.publish.adapters.x import XAdapter
from app.publish.base import Platform, PublishError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "publish"


def _load_fixture(platform: str, name: str) -> dict[str, Any]:
    return json.loads(
        (FIXTURES / platform / f"{name}.json").read_text(encoding="utf-8")
    )


def _make_clip(tmp_path: Path, **overrides: Any) -> tuple[dict[str, Any], Path]:
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 1024)
    clip: dict[str, Any] = {
        "id": "clip-1",
        "file": media.name,
        "status": "done",
        "start": 0.0,
        "end": 30.0,
        "aspectRatio": "9:16",
        "size_bytes": media.stat().st_size,
    }
    clip.update(overrides)
    return clip, media


# ------------------------------------------------------------------ capabilities


def test_capabilities_rows_exist_with_provenance() -> None:
    for plat in (Platform.X, Platform.LINKEDIN):
        caps = capabilities.for_platform(plat)
        assert caps["platform"] == plat.value
        assert caps["scopes"]
        assert caps["review_consequence"]
        assert caps["source_url"].startswith("https://")
        assert caps["verified_on"]


# ------------------------------------------------------------------ DS-03: X


def test_x_registry_gated_by_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLIPGRID_PUBLISH_ADAPTERS", "youtube,x,linkedin")
    monkeypatch.setenv("CLIPGRID_PUBLISH_X_BUDGET_USD", "0")
    registry.reset()
    try:
        loaded = registry.all()
        assert "x" not in loaded
        assert "linkedin" in loaded

        monkeypatch.setenv("CLIPGRID_PUBLISH_X_BUDGET_USD", "25")
        registry.reset()
        loaded_enabled = registry.all()
        assert "x" in loaded_enabled
        assert loaded_enabled["x"] is XAdapter
    finally:
        monkeypatch.delenv("CLIPGRID_PUBLISH_ADAPTERS", raising=False)
        monkeypatch.delenv("CLIPGRID_PUBLISH_X_BUDGET_USD", raising=False)
        registry.reset()


def test_x_preflight_rejects_without_network(tmp_path: Path) -> None:
    adapter = XAdapter()
    caps = adapter.capabilities()
    ok_clip, _ = _make_clip(tmp_path)
    assert adapter.preflight(ok_clip, caps) == []

    too_long, _ = _make_clip(tmp_path, end=180.0)
    assert any("limit" in r for r in adapter.preflight(too_long, caps))

    bad_aspect, _ = _make_clip(tmp_path, aspectRatio="21:9")
    assert any("aspect" in r for r in adapter.preflight(bad_aspect, caps))

    unfinished, _ = _make_clip(tmp_path, status="rendering")
    assert any("finished" in r for r in adapter.preflight(unfinished, caps))


def test_x_recorded_success_fixture(tmp_path: Path) -> None:
    fx = _load_fixture("x", "success")
    seq = iter(fx["requests"])
    seen: list[tuple[str, str]] = []
    _, media = _make_clip(tmp_path)
    media_bytes = media.read_bytes()
    media_id = fx["requests"][0]["body"]["data"]["id"]

    def handler(request: httpx.Request) -> httpx.Response:
        step = next(seq)
        seen.append((request.method, str(request.url)))
        assert request.method == step["method"]
        assert str(request.url) == step["url"]

        command = step.get("command", "TWEET")
        if command == "APPEND":
            assert request.headers["content-type"].startswith("multipart/form-data;")
            assert b'name="segment_index"' in request.content
            assert b'name="segment_index"\r\n\r\n0\r\n' in request.content
            assert media_bytes in request.content
        elif command == "INIT":
            assert json.loads(request.content.decode("utf-8")) == {
                "total_bytes": len(media_bytes),
                "media_type": "video/mp4",
                "media_category": "tweet_video",
            }
        elif command == "FINALIZE":
            assert request.url.path.endswith(f"/{media_id}/finalize")
        else:
            assert command == "TWEET"
            assert json.loads(request.content.decode("utf-8")) == {
                "text": "Clip caption",
                "media": {"media_ids": [media_id]},
            }
        return httpx.Response(step["status_code"], json=step["body"])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = XAdapter(client=client)
    res = adapter.publish(
        {"access_token": "tok_x"},
        path=media,
        title="Clip title",
        caption="Clip caption",
        mode="direct",
    )
    assert res["remote_id"] == fx["expected_remote_id"]
    assert res["url"] == fx["expected_url"]
    assert res["mode"] == fx["expected_mode"]
    assert len(seen) == 4
    assert next(seq, None) is None


def test_x_uploads_media_in_ordered_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(x_adapter, "CHUNK_BYTES", 4)
    _, media = _make_clip(tmp_path)
    media.write_bytes(b"abcdefghij")
    chunks: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == x_adapter.UPLOAD_INIT_URL:
            return httpx.Response(202, json={"data": {"id": "m42"}})
        if url == f"{x_adapter.UPLOAD_URL}/m42/append":
            body = request.content
            segment = len(chunks)
            chunk = b"abcdefghij"[segment * 4 : (segment + 1) * 4]
            assert f'name="segment_index"\r\n\r\n{segment}\r\n'.encode() in body
            assert chunk in body
            chunks.append(chunk)
            return httpx.Response(204)
        if url == f"{x_adapter.UPLOAD_URL}/m42/finalize":
            return httpx.Response(201, json={"data": {"id": "m42"}})
        return httpx.Response(201, json={"data": {"id": "tw99"}})

    adapter = XAdapter(client=httpx.Client(transport=httpx.MockTransport(handler)))
    result = adapter.publish(
        {"access_token": "tok_x"},
        path=media,
        title="Clip title",
        caption="Clip caption",
        mode="direct",
    )

    assert chunks == [b"abcd", b"efgh", b"ij"]
    assert result["remote_id"] == "tw99"


def test_x_rejects_oversized_file_without_reading_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, media = _make_clip(tmp_path)
    adapter = XAdapter()
    monkeypatch.setattr(adapter, "capabilities", lambda: {"max_bytes": 3})

    def fail_read_bytes(_path: Path) -> bytes:
        raise AssertionError("oversized file contents must not be loaded")

    monkeypatch.setattr(Path, "read_bytes", fail_read_bytes)
    with pytest.raises(PublishError, match="exceeds X maximum size"):
        adapter.publish(
            {"access_token": "tok_x"},
            path=media,
            title="Clip title",
            caption="Clip caption",
            mode="direct",
        )


@pytest.mark.parametrize("name", ["auth", "scope", "rate", "media", "review"])
def test_x_recorded_error_fixtures_and_no_internal_retry(
    tmp_path: Path, name: str
) -> None:
    fx = _load_fixture("x", name)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(fx["status_code"], json=fx["body"])

    _, media = _make_clip(tmp_path)
    adapter = XAdapter(client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(PublishError) as exc_info:
        adapter.publish(
            {"access_token": "tok_x"},
            path=media,
            title="t",
            caption="c",
            mode="direct",
        )
    assert exc_info.value.code == fx["expected_error"]
    # Adapter never retries internally (outbox owns retry on RATE).
    assert calls == 1
    if name == "rate":
        assert not exc_info.value.permanent
    else:
        assert exc_info.value.permanent


def test_x_remote_state_and_views() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/404"):
            return httpx.Response(404, json={"detail": "not found"})
        if "public_metrics" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "123", "public_metrics": {"impression_count": 42}}]
                },
            )
        return httpx.Response(200, json={"data": {"id": "123"}})

    adapter = XAdapter(client=httpx.Client(transport=httpx.MockTransport(handler)))
    acc = {"access_token": "tok"}
    assert adapter.remote_state(acc, "123")["exists"] is True
    assert adapter.remote_state(acc, "404")["exists"] is False
    assert adapter.views(acc, ["123"]) == {"123": 42}
    assert adapter.views(acc, []) == {}
    assert adapter.requires_reauth({}) is True
    assert (
        adapter.requires_reauth({"access_token": "tok", "needs_reauth": True}) is True
    )
    assert adapter.requires_reauth(acc) is False


def test_x_status_polling_pending_then_succeeded(tmp_path: Path) -> None:
    calls: list[str] = []
    slept: list[float] = []
    statuses = iter(
        [
            {"processing_info": {"state": "in_progress", "check_after_secs": 1}},
            {"processing_info": {"state": "succeeded"}},
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/initialize"):
            cmd = "INIT"
        elif path.endswith("/append"):
            cmd = "APPEND"
        elif path.endswith("/finalize"):
            cmd = "FINALIZE"
        elif request.url.params.get("command") == "STATUS":
            cmd = "STATUS"
        else:
            cmd = ""
        calls.append(f"{request.method}:{cmd}")
        if cmd == "INIT":
            return httpx.Response(202, json={"data": {"id": "m42"}})
        if cmd == "APPEND":
            return httpx.Response(204)
        if cmd == "FINALIZE":
            return httpx.Response(
                201,
                json={
                    "data": {
                        "id": "m42",
                        "processing_info": {"state": "pending", "check_after_secs": 2},
                    }
                },
            )
        if cmd == "STATUS":
            return httpx.Response(200, json=next(statuses))
        return httpx.Response(201, json={"data": {"id": "tw99"}})

    _, media = _make_clip(tmp_path)
    adapter = XAdapter(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=slept.append,
        max_status_polls=5,
    )
    res = adapter.publish(
        {"access_token": "tok"}, path=media, title="t", caption="c", mode="direct"
    )
    assert res["remote_id"] == "tw99"
    assert calls.count("GET:STATUS") == 2
    assert slept == [2.0, 1.0]


def test_x_status_polling_timeout_raises_transient(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/initialize"):
            return httpx.Response(202, json={"data": {"id": "m1"}})
        if path.endswith("/append"):
            return httpx.Response(204)
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": "m1",
                    "processing_info": {"state": "pending", "check_after_secs": 0},
                }
            },
        )

    _, media = _make_clip(tmp_path)
    adapter = XAdapter(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=lambda _s: None,
        max_status_polls=1,
    )
    with pytest.raises(PublishError) as exc_info:
        adapter.publish(
            {"access_token": "tok"}, path=media, title="t", caption="c", mode="direct"
        )
    assert exc_info.value.code == "TRANSIENT"


def test_x_rate_limit_outbox_retries_once(tmp_path: Path) -> None:
    """Outbox retry semantics for PublishError(RATE): attempt 0->1 retries, 1->2 fails."""
    from unittest.mock import patch

    import sqlalchemy as sa

    from app import accounts, alerts, creators, ctx, db, jobs, posting

    engine = sa.create_engine("sqlite://")
    db.posts.create(engine)
    clip, media = _make_clip(tmp_path, score=99)
    job = {"id": "x-retry-job", "dir": str(tmp_path), "clips": [clip]}
    (tmp_path / "clips").mkdir(exist_ok=True)
    (tmp_path / "clips" / media.name).write_bytes(media.read_bytes())

    acc = {"id": "x-1", "name": "X Test", "platform": "x", "access_token": "tok"}
    fx = _load_fixture("x", "rate")
    request_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(fx["status_code"], json=fx["body"])

    real_adapter = XAdapter(client=httpx.Client(transport=httpx.MockTransport(handler)))

    class _AdapterShim:
        @staticmethod
        def publish(*args: Any, **kwargs: Any) -> Any:
            return real_adapter.publish(*args, **kwargs)

    with (
        ctx.as_user("x-owner"),
        patch.object(db, "engine", engine),
        patch.object(accounts, "PLATFORM_NAMES", {**accounts.PLATFORM_NAMES, "x": "X"}),
        patch.object(accounts, "account_ready", return_value=(True, "")),
        patch.object(accounts, "get", return_value=acc),
        patch.object(accounts, "settings", return_value={"paused": False}),
        patch.object(
            creators, "get", return_value=dict(creators.DEFAULTS, daily_cap=10)
        ),
        patch.object(creators, "log"),
        patch.object(alerts, "notify"),
        patch.object(jobs, "get", return_value=job),
        patch.object(jobs, "save"),
        patch.object(registry, "get", return_value=_AdapterShim),
    ):
        post = posting.enqueue_with_results(job, clip, ["x-1"], now=True)[0]
        posting._run_post(post["id"])
        with engine.connect() as conn:
            row1 = conn.execute(
                db.posts.select().where(db.posts.c.id == post["id"])
            ).first()
        assert row1 is not None and row1.state == posting.RETRY_WAIT
        assert row1.attempt == 1
        # Use production retry scheduler after the backoff delay without mutating attempt.
        with engine.connect() as conn:
            conn.execute(
                db.posts.update()
                .where(db.posts.c.id == post["id"])
                .values(
                    updated_at=float(row1.updated_at or 0.0)
                    - posting._retry_delay_s(1)
                    - 1.0
                )
            )
            conn.commit()
        moved = posting.reschedule_retries()
        assert moved == 1
        with engine.connect() as conn:
            row_sched = conn.execute(
                db.posts.select().where(db.posts.c.id == post["id"])
            ).first()
        assert row_sched is not None and row_sched.state == posting.SCHEDULED
        assert row_sched.attempt == 1
        posting._run_post(post["id"])
        with engine.connect() as conn:
            row2 = conn.execute(
                db.posts.select().where(db.posts.c.id == post["id"])
            ).first()
        assert row2 is not None and row2.state == posting.RETRY_WAIT
        assert row2.attempt == 2
        assert request_count == 2


# ------------------------------------------------------------------ DS-04: LinkedIn


def test_linkedin_org_scope_degrades_cleanly(tmp_path: Path) -> None:
    adapter = LinkedInAdapter()
    caps = adapter.capabilities()
    clip, media = _make_clip(tmp_path, score=99)

    member_acc = {
        "access_token": "tok",
        "member_id": "m1",
        "scopes": ["w_member_social"],
    }
    org_no_scope = {
        "access_token": "tok",
        "target_type": "organization",
        "organization_id": "999",
        "scopes": ["w_member_social"],
    }
    org_with_scope = {
        **org_no_scope,
        "scopes": ["w_member_social", "w_organization_social"],
    }

    assert resolve_author_urn(member_acc) == ("urn:li:person:m1", "member")
    assert resolve_author_urn(org_no_scope) == (
        "urn:li:organization:999",
        "organization",
    )
    assert not has_org_scope(org_no_scope)
    assert not can_publish_org(org_no_scope)
    assert can_publish_org(org_with_scope)

    assert adapter.preflight(clip, caps, acc=member_acc) == []
    assert any(
        "w_organization_social" in r
        for r in adapter.preflight(clip, caps, acc=org_no_scope)
    )
    assert adapter.preflight(clip, caps, acc=org_with_scope) == []

    # Publishing to an org without scope fails before any network call.
    called = False

    def fail_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    guarded = LinkedInAdapter(
        client=httpx.Client(transport=httpx.MockTransport(fail_handler))
    )
    with pytest.raises(PublishError) as exc_info:
        guarded.publish(org_no_scope, path=media, title="t", caption="c", mode="direct")
    assert exc_info.value.code == "SCOPE"
    assert not called


@pytest.mark.parametrize("name", ["success_member", "success_org"])
def test_linkedin_recorded_success_fixtures(tmp_path: Path, name: str) -> None:
    fx = _load_fixture("linkedin", name)
    seq = iter(fx["requests"])
    authors: list[str] = []
    _, media = _make_clip(tmp_path)
    media_bytes = media.read_bytes()
    instructions = fx["requests"][0]["body"]["value"]["uploadInstructions"]
    uploaded_parts = [
        (step["headers"]["ETag"] or "").strip('"')
        for step in fx["requests"]
        if step["method"] == "PUT"
    ]
    author = (
        f"urn:li:person:{fx['account']['member_id']}"
        if fx["expected_target_type"] == "member"
        else f"urn:li:organization:{fx['account']['organization_id']}"
    )
    upload_index = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal upload_index
        step = next(seq)
        assert request.method == step["method"]
        assert str(request.url) == step["url"]

        if request.url.path.endswith("/posts"):
            body = json.loads(request.content.decode("utf-8"))
            assert body == {
                "author": author,
                "commentary": "Clip commentary",
                "visibility": "PUBLIC",
                "distribution": {
                    "feedDistribution": "MAIN_FEED",
                    "targetEntities": [],
                    "thirdPartyDistributionChannels": [],
                },
                "content": {
                    "media": {
                        "id": fx["requests"][0]["body"]["value"]["video"],
                        "title": "Clip title",
                    }
                },
                "lifecycleState": "PUBLISHED",
                "isReshareDisabledByAuthor": False,
            }
            authors.append(body["author"])
        elif request.method == "PUT":
            instruction = instructions[upload_index]
            upload_index += 1
            first, last = instruction["firstByte"], instruction["lastByte"]
            assert request.headers["content-type"] == "application/octet-stream"
            assert request.content == media_bytes[first : last + 1]
        elif step["url"].endswith("initializeUpload"):
            assert json.loads(request.content.decode("utf-8")) == {
                "initializeUploadRequest": {
                    "owner": author,
                    "fileSizeBytes": len(media_bytes),
                    "uploadCaptions": False,
                    "uploadThumbnail": False,
                }
            }
        elif step["url"].endswith("finalizeUpload"):
            assert json.loads(request.content.decode("utf-8")) == {
                "finalizeUploadRequest": {
                    "video": fx["requests"][0]["body"]["value"]["video"],
                    "uploadToken": fx["requests"][0]["body"]["value"]["uploadToken"],
                    "uploadedPartIds": uploaded_parts,
                }
            }
        else:
            raise AssertionError(
                f"Unexpected LinkedIn request: {request.method} {request.url}"
            )
        return httpx.Response(
            step["status_code"],
            headers=step.get("headers") or {},
            json=step["body"],
        )

    adapter = LinkedInAdapter(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    res = adapter.publish(
        fx["account"],
        path=media,
        title="Clip title",
        caption="Clip commentary",
        mode="direct",
    )
    assert res["remote_id"] == fx["expected_remote_id"]
    assert res["url"] == fx["expected_url"]
    assert res["target_type"] == fx["expected_target_type"]
    assert upload_index == len(instructions)
    assert next(seq, None) is None
    expected_prefix = (
        "urn:li:person:"
        if fx["expected_target_type"] == "member"
        else "urn:li:organization:"
    )
    assert authors[0].startswith(expected_prefix)


@pytest.mark.parametrize("name", ["auth", "scope", "rate", "media"])
def test_linkedin_recorded_error_fixtures(tmp_path: Path, name: str) -> None:
    fx = _load_fixture("linkedin", name)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(fx["status_code"], json=fx["body"])

    _, media = _make_clip(tmp_path)
    adapter = LinkedInAdapter(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(PublishError) as exc_info:
        adapter.publish(
            {"access_token": "tok", "member_id": "m1", "scopes": ["w_member_social"]},
            path=media,
            title="t",
            caption="c",
            mode="direct",
        )
    assert exc_info.value.code == fx["expected_error"]


def test_linkedin_missing_org_scope_fixture(tmp_path: Path) -> None:
    fx = _load_fixture("linkedin", "scope_missing_org")
    clip, media = _make_clip(tmp_path, score=99)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200)

    adapter = LinkedInAdapter(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    reasons = adapter.preflight(clip, adapter.capabilities(), acc=fx["account"])
    assert any(fx["expected_preflight_substring"] in r for r in reasons)
    with pytest.raises(PublishError) as exc_info:
        adapter.publish(
            fx["account"], path=media, title="t", caption="c", mode="direct"
        )
    assert exc_info.value.code == fx["expected_error"]
    assert calls == fx["expected_network_calls"]


def test_linkedin_remote_state_views_and_reauth() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "missing" in str(request.url):
            return httpx.Response(404, json={"message": "Not found"})
        if "unauth" in str(request.url):
            return httpx.Response(401, json={"message": "Expired"})
        return httpx.Response(200, json={"id": "urn:li:ugcPost:1"})

    adapter = LinkedInAdapter(
        client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    acc = {"access_token": "tok"}
    assert adapter.remote_state(acc, "urn:li:ugcPost:1")["exists"] is True
    assert adapter.remote_state(acc, "urn:li:ugcPost:missing")["exists"] is False
    with pytest.raises(PublishError) as exc_info:
        adapter.remote_state(acc, "urn:li:ugcPost:unauth")
    assert exc_info.value.code == "AUTH"
    assert adapter.views(acc, ["urn:li:ugcPost:1"]) == {}
    assert adapter.requires_reauth({}) is True
    assert adapter.requires_reauth(acc) is False
