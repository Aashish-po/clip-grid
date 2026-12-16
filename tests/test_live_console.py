"""Test live capture, playback and session cleanup.

Cover recorder startup, repeated clip requests, buffer limits, status updates
and HLS proxy behavior.
"""

import asyncio
import collections
import socket
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app import live as live_mod
from app.db import engine, live_streams_table
from app.routers import live_console as live_router
from app.server import app

client = TestClient(
    app, base_url="http://127.0.0.1:8000", headers={"Origin": "http://127.0.0.1:8000"}
)


def _make_fake_session(
    stream_id: str,
    source_url: str = "https://twitch.tv/streamer",
    *,
    buffer_sec: float = 84.5,
    words_count: int = 512,
    finished: bool = False,
    user_stopped: bool = False,
) -> SimpleNamespace:
    """Build a lightweight fake live_mod.Session matching attributes inspected by live_router."""
    manual_requests: dict[str, dict[str, Any]] = {}
    manual_queue: list[dict[str, Any]] = []

    def _clip_last(
        seconds: float, request_id: str | None = None, aspect_ratio: str = "9:16"
    ) -> dict[str, Any]:
        if request_id and request_id in manual_requests:
            return {**manual_requests[request_id], "replayed": True}
        if seconds > buffer_sec:
            raise ValueError("There is not enough recorded video for that clip length.")
        entry = {
            "requestId": request_id,
            "seconds": seconds,
            "state": "queued",
            "clipId": None,
        }
        if request_id:
            manual_requests[request_id] = entry
        manual_queue.append({"start": 0.0, "end": seconds, "request_id": request_id})
        return {**entry, "replayed": False}

    segments = (
        [(f"/tmp/{stream_id}_000.ts", 10.0, 10.0 + buffer_sec)]
        if buffer_sec > 0
        else []
    )

    return SimpleNamespace(
        job={
            "id": stream_id,
            "source": {"url": source_url, "stream_id": stream_id},
            "clips": [],
        },
        settings={"ai_every_min": 2},
        segments=segments,
        words=[
            {"w": f"word{i}", "s": float(i), "e": float(i) + 0.4}
            for i in range(words_count)
        ],
        verdicts=[{"t": 60, "transcript": 88.0, "reaction": 75.0, "result": "Clipped"}],
        db=[-18.2, -14.0, -11.5],
        samples=16000 * 120,
        chat_on=True,
        chat_total=45,
        chat=collections.Counter({118: 4, 119: 7}),
        checks=3,
        skipped=1,
        tokens=1450,
        manual=manual_queue,
        manual_requests=manual_requests,
        finished=finished,
        user_stopped=user_stopped,
        clip_last=MagicMock(side_effect=_clip_last),
        stop=MagicMock(),
    )


@pytest.fixture(autouse=True)
def isolate_live_state():
    """Clean DB rows, in-memory caches, and live.SESSIONS before and after every test."""
    live_router._clip_request_cache.clear()
    live_router._manifest_cache.clear()
    live_mod.SESSIONS.clear()
    with engine.begin() as conn:
        conn.execute(delete(live_streams_table))
    yield
    live_router._clip_request_cache.clear()
    live_router._manifest_cache.clear()
    live_mod.SESSIONS.clear()
    with engine.begin() as conn:
        conn.execute(delete(live_streams_table))


# ---------------------------------------------------------------------------
# 1. Stream CRUD, Manifest Refresh & Session Lifecycle
# ---------------------------------------------------------------------------


def test_stream_crud_lifecycle_and_session_stop():
    res = client.get("/api/live/streams")
    assert res.status_code == 200
    assert res.json() == []

    fake_meta = {
        "title": "Live Coding Session",
        "uploader": "BuilderTV",
        "manifest_url": "https://cdn.example.com/live/master.m3u8",
        "thumbnail": "https://cdn.example.com/thumb.jpg",
        "concurrent_view_count": 1420,
    }
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    with (
        patch("socket.getaddrinfo", return_value=public_dns),
        patch("app.live_manifest.media.info", return_value=fake_meta) as mock_info,
        patch(
            "app.routers.live_console._get_or_start_live_session"
        ) as mock_start_session,
    ):
        create_res = client.post(
            "/api/live/streams",
            json={"url": "https://youtube.com/@BuilderTV"},
        )

    assert create_res.status_code == 201
    created = create_res.json()
    stream_id = created["id"]
    assert stream_id.startswith("live_")
    assert created["platform"] == "youtube"
    assert created["source_url"] == "https://youtube.com/@BuilderTV/live"
    assert created["hls_url"] == "https://cdn.example.com/live/master.m3u8"
    assert created["status"] == "live"
    mock_info.assert_called_once_with("https://youtube.com/@BuilderTV/live")
    mock_start_session.assert_called_once()

    # Register an active session in live.SESSIONS to verify DELETE stops it cleanly
    fake_session = _make_fake_session(stream_id, created["source_url"])
    live_mod.SESSIONS[stream_id] = fake_session  # type: ignore[assignment]

    # GET single stream with refresh_manifest=True updates hls_url
    refreshed_meta = {
        **fake_meta,
        "manifest_url": "https://cdn.example.com/live/master_v2.m3u8",
    }
    with patch("app.live_manifest.media.info", return_value=refreshed_meta):
        get_res = client.get(
            f"/api/live/streams/{stream_id}",
            params={"refresh_manifest": True},
        )
    assert get_res.status_code == 200
    assert get_res.json()["hls_url"] == "https://cdn.example.com/live/master_v2.m3u8"

    # DELETE stops active live.Session and deletes DB row
    del_res = client.delete(f"/api/live/streams/{stream_id}")
    assert del_res.status_code == 204
    fake_session.stop.assert_called_once_with("Disconnected from Live Console")
    assert client.get(f"/api/live/streams/{stream_id}").status_code == 404


def test_create_stream_starts_recorder_even_when_hls_unavailable():
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
    with (
        patch("socket.getaddrinfo", return_value=public_dns),
        patch(
            "app.live_manifest.media.info", side_effect=RuntimeError("Unsupported URL")
        ),
    ):
        res = client.post(
            "/api/live/streams",
            json={"url": "https://example.com/not-a-stream"},
        )
    # New behavior: returns 201 and starts recorder even if HLS manifest fails
    assert res.status_code == 201
    data = res.json()
    assert "id" in data
    assert data["hls_url"] == ""


# ---------------------------------------------------------------------------
# 2. Rolling-Buffer Clip Queuing & Idempotency via live.SESSIONS.clip_last
# ---------------------------------------------------------------------------


def test_clip_live_stream_delegates_to_live_session_clip_last_and_is_idempotent():
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
    with (
        patch("socket.getaddrinfo", return_value=public_dns),
        patch(
            "app.live_manifest.media.info",
            return_value={
                "title": "Clip Target",
                "uploader": "Streamer",
                "manifest_url": "https://cdn.example.com/live/master.m3u8",
            },
        ),
        patch("app.routers.live_console._get_or_start_live_session"),
    ):
        stream = client.post(
            "/api/live/streams",
            json={"url": "https://twitch.tv/streamer"},
        ).json()

    stream_id = stream["id"]
    fake_session = _make_fake_session(
        stream_id, "https://twitch.tv/streamer", buffer_sec=75.0
    )
    live_mod.SESSIONS[stream_id] = fake_session  # type: ignore[assignment]

    first = client.post(
        f"/api/live/streams/{stream_id}/clip",
        json={"duration_sec": 60, "request_id": "req-dedup-1"},
    )
    second = client.post(
        f"/api/live/{stream_id}/clip",
        json={"duration_sec": 60, "request_id": "req-dedup-1"},
    )

    assert first.status_code == 200
    assert first.json() == {
        "job_id": stream_id,
        "stream_id": stream_id,
        "status": "queued",
        "duration_sec": 60,
        "request_id": "req-dedup-1",
        "clip_id": None,
        "replayed": False,
    }

    # Identical (stream_id, request_id) replays cached response without calling clip_last twice
    assert second.status_code == 200
    assert second.json()["replayed"] is True
    fake_session.clip_last.assert_called_once_with(
        seconds=60.0, request_id="req-dedup-1", aspect_ratio="9:16"
    )


def test_clip_live_stream_returns_409_when_buffer_insufficient():
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
    with (
        patch("socket.getaddrinfo", return_value=public_dns),
        patch(
            "app.live_manifest.media.info",
            return_value={
                "title": "Short Buffer Stream",
                "uploader": "Streamer",
                "manifest_url": "https://cdn.example.com/live/master.m3u8",
            },
        ),
        patch("app.routers.live_console._get_or_start_live_session"),
    ):
        stream = client.post(
            "/api/live/streams",
            json={"url": "https://twitch.tv/streamer"},
        ).json()

    stream_id = stream["id"]
    # Only 20s in buffer, user requests 90s clip
    fake_session = _make_fake_session(
        stream_id, "https://twitch.tv/streamer", buffer_sec=20.0
    )
    live_mod.SESSIONS[stream_id] = fake_session  # type: ignore[assignment]

    res = client.post(
        f"/api/live/streams/{stream_id}/clip",
        json={"duration_sec": 90, "request_id": "req-too-long"},
    )
    assert res.status_code == 409
    assert "not enough recorded video" in res.json()["detail"].lower()


# ---------------------------------------------------------------------------
# 3. Live Status Telemetry from live.SESSIONS & jobs.all_jobs()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["connecting", "ended", "error", "done"])
def test_status_does_not_invent_buffer_or_keep_finished_capture_recording(state):
    stream_id = "live_status_regression"
    if state in {"connecting", "ended"}:
        session = _make_fake_session(stream_id, buffer_sec=0)
        session.ended = state == "ended"
        live_mod.SESSIONS[stream_id] = cast(live_mod.Session, session)
    with (
        patch.object(live_router, "_require_uid", return_value="owner"),
        patch.object(live_router, "engine"),
        patch.object(
            live_router,
            "_row_to_dict",
            return_value={
                "id": stream_id,
                "status": "live",
                "source_url": "https://twitch.tv/streamer",
                "started_at": "2026-01-01T00:00:00+00:00",
            },
        ),
        patch("app.jobs.all_jobs", return_value=[]),
        patch("app.jobs.get", return_value={"status": state}),
    ):
        status = live_router.get_live_stream_status(stream_id)
    assert status["isRecording"] is (state == "connecting")
    assert status["state"] == ("recording" if state == "connecting" else "ended")
    assert status["bufferSeconds"] == 0


def test_get_live_stream_status_reads_live_sessions_and_all_jobs():
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
    with (
        patch("socket.getaddrinfo", return_value=public_dns),
        patch(
            "app.live_manifest.media.info",
            return_value={
                "title": "Telemetry Stream",
                "uploader": "Host",
                "manifest_url": "https://cdn.example.com/live/master.m3u8",
            },
        ),
        patch("app.routers.live_console._get_or_start_live_session"),
    ):
        stream = client.post(
            "/api/live/streams",
            json={"url": "https://kick.com/host"},
        ).json()

    stream_id = stream["id"]

    # Populate active live.Session with rolling segments, transcript words, and 1 queued manual request
    fake_session = _make_fake_session(
        stream_id,
        "https://kick.com/host",
        buffer_sec=88.4,
        words_count=640,
    )
    fake_session.clip_last(30.0, request_id="req-in-session")
    live_mod.SESSIONS[stream_id] = fake_session  # type: ignore[assignment]

    # Also include an external completed clip job in jobs.all_jobs() to test unscoped merge
    external_jobs = [
        {
            "id": "job_ext_clip",
            "status": "done",
            "source": {
                "stream_id": stream_id,
                "live_window_sec": 60,
                "request_id": "req-completed-job",
            },
            "clips": [{"id": "clip_xyz", "status": "done"}],
        }
    ]

    with patch("app.routers.live_console.jobs.all_jobs", return_value=external_jobs):
        res = client.get(f"/api/live/streams/{stream_id}/status")
        short = client.get(f"/api/live/{stream_id}/status")
        assert short.status_code == 200
        assert short.json()["jobId"] == res.json()["jobId"]

    assert res.status_code == 200
    body = res.json()
    assert body["jobId"] == stream_id
    assert body["state"] == "recording"
    assert body["isRecording"] is True
    assert body["bufferSeconds"] == 88.4
    assert body["words"] == 640
    assert body["analysisEveryMin"] == 2
    assert body["pendingClips"] == 1
    assert body["checks"] == 3
    assert body["skipped"] == 1
    assert body["tokens"] == 1450
    assert body["level"] == [-18, -14, -12]
    assert len(body["manualRequests"]) == 2
    assert body["manualRequests"][0]["requestId"] == "req-in-session"
    assert body["manualRequests"][1] == {
        "requestId": "req-completed-job",
        "seconds": 60,
        "state": "completed",
        "clipId": "clip_xyz",
        "error": None,
    }


# ---------------------------------------------------------------------------
# 4. HLS Proxy Rewriting & Variant Sub-Playlist Isolation
# ---------------------------------------------------------------------------


def test_proxy_rewrites_master_variants_without_stream_id_and_rewrites_keys() -> None:
    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    master_m3u8 = (
        "#EXTM3U\n"
        '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",URI="audio/index.m3u8"\n'
        '#EXT-X-STREAM-INF:BANDWIDTH=2500000,AUDIO="aud"\n'
        "720p/index.m3u8\n"
    )
    media_m3u8 = (
        "#EXTM3U\n"
        '#EXT-X-KEY:METHOD=AES-128,URI="https://keys.example.com/aes.key"\n'
        "#EXTINF:4.0,\n"
        "seg_001.ts?token=abc%2F123\n"
    )

    def _fake_get(url: str, **_kwargs: Any) -> MagicMock:
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        resp.url = httpx.URL(url)
        resp.raise_for_status = MagicMock()
        resp.text = master_m3u8 if "master.m3u8" in url else media_m3u8
        return resp

    with (
        patch("socket.getaddrinfo", return_value=public_dns),
        patch.object(
            live_router._proxy_client,
            "get",
            new=AsyncMock(side_effect=_fake_get),
        ),
    ):
        master_res = client.get(
            "/api/live/proxy.m3u8",
            params={
                "url": "https://cdn.example.com/live/master.m3u8",
                "stream_id": "live_123",
            },
        )
        assert master_res.status_code == 200
        master_text = master_res.text

        # Variant playlists must omit stream_id so MANIFEST_TTL auto-refresh never clobbers them
        assert (
            "/api/live/proxy.m3u8?url=https%3A%2F%2Fcdn.example.com%2Flive%2F720p%2Findex.m3u8"
            in master_text
        )
        assert "stream_id=live_123" not in master_text

        media_res = client.get(
            "/api/live/proxy.m3u8",
            params={"url": "https://cdn.example.com/live/720p/index.m3u8"},
        )
        assert media_res.status_code == 200
        media_text = media_res.text

        assert (
            'URI="http://127.0.0.1:8000/api/live/proxy/segment?url=https%3A%2F%2Fkeys.example.com%2Faes.key"'
            in media_text
        )
        assert (
            "http://127.0.0.1:8000/api/live/proxy/segment?url=https%3A%2F%2Fcdn.example.com%2Flive%2F720p%2Fseg_001.ts%3Ftoken%3Dabc%252F123"
            in media_text
        )


# ---------------------------------------------------------------------------
# 5. SSRF Protection (Private IPs, Cloud Metadata, IPv6 Loopback, Redirects)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "blocked_ip",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.18.0.2",
        "192.168.1.1",
        "169.254.169.254",
        "::1",
    ],
)
def test_proxy_blocks_private_loopback_and_metadata_ips(blocked_ip: str) -> None:
    family = socket.AF_INET6 if ":" in blocked_ip else socket.AF_INET
    addr_tuple = (blocked_ip, 0, 0, 0) if family == socket.AF_INET6 else (blocked_ip, 0)
    fake_dns = [(family, socket.SOCK_STREAM, 6, "", addr_tuple)]

    with patch("socket.getaddrinfo", return_value=fake_dns):
        m3u8_res = client.get(
            "/api/live/proxy.m3u8",
            params={"url": "https://evil.example.com/stream.m3u8"},
        )
        seg_res = client.get(
            "/api/live/proxy/segment",
            params={"url": "https://evil.example.com/seg.ts"},
        )

    assert m3u8_res.status_code == 403
    assert seg_res.status_code == 403


def test_proxy_client_blocks_redirect_to_internal_ip_before_second_request() -> None:
    requests: list[httpx.Request] = []

    def _mock_dns(
        host: str, *_args: Any, **_kwargs: Any
    ) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        if host == "public.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))]

    async def _redirect_transport(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        )

    async def _request_manifest() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_redirect_transport),
            follow_redirects=True,
            event_hooks=live_router._proxy_client.event_hooks,
        ) as proxy_client:
            request = MagicMock()
            request.base_url = "http://127.0.0.1:8000"
            with patch.object(live_router, "_proxy_client", proxy_client):
                await live_router.proxy_hls_manifest(
                    request,
                    url="https://public.example.com/stream.m3u8",
                    stream_id=None,
                )

    with (
        patch("socket.getaddrinfo", side_effect=_mock_dns),
        pytest.raises(HTTPException) as exc_info,
    ):
        asyncio.run(_request_manifest())

    assert exc_info.value.status_code == 403
    assert [str(request.url) for request in requests] == [
        "https://public.example.com/stream.m3u8"
    ]


def test_shutdown_closes_proxy(monkeypatch, tmp_path):
    from app import (
        config,
        db,
        jobs,
        live,
        posting,
        render,
        server,
        skip_ad,
        tools,
        updates,
    )

    monkeypatch.setattr(config, "TMP_DIR", tmp_path)
    monkeypatch.setenv("CLIPGRID_FETCH_MODEL", "0")
    for module, name in [
        (db, "init"),
        (render, "install_fonts"),
        (jobs, "start"),
        (jobs, "shutdown"),
        (live, "start"),
        (posting, "start"),
        (updates, "start"),
        (skip_ad, "ensure"),
        (tools, "missing"),
    ]:
        monkeypatch.setattr(module, name, lambda: None)
    close = AsyncMock()
    monkeypatch.setattr(live_router._proxy_client, "aclose", close)
    with TestClient(server.fastapi_app):
        close.assert_not_awaited()
    close.assert_awaited_once()


if __name__ == "__main__":
    import sys

    sys.exit(pytest.main([__file__, "-q"]))
