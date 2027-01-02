"""Baseline fixture harness — record one publish per platform.

Runs the enqueue + worker workflow against a fake HTTP transport (no network)
and captures:
  - All columns of the `posts` table rows created for each platform
  - Ordered list of outbound HTTP requests captured at the transport boundary
  - The publish result separately from the request sequence

Output goes to tests/fixtures/publish/<platform>_outbound.json.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import sqlalchemy as sa

ROOT = Path(__file__).resolve().parent.parent
BASE_DIR = ROOT / "tests" / "fixtures" / "publish"
logger = logging.getLogger(__name__)

# Platforms to record (default order matches CLIPGRID_PUBLISH_ADAPTERS)
PLATFORMS = ["youtube", "instagram", "tiktok"]


def _serialize_row(row: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in row._mapping.items():
        if isinstance(val, (str, int, float, bool)) or val is None:
            out[key] = val
        else:
            out[key] = str(val)
    return out


def _capture_platform(plat: str, tmp_root: Path) -> dict[str, Any]:
    from app import accounts, alerts, creators, ctx, db, jobs, posting
    from app.publish import registry

    job_dir = tmp_root / plat
    clips_dir = job_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    clip_id = f"clip-{plat}-baseline"
    media_file = clips_dir / f"{clip_id}.mp4"
    media_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)

    engine = sa.create_engine(f"sqlite:///{tmp_root / f'{plat}.db'}")
    db.meta.create_all(engine)

    job: dict[str, Any] = {
        "id": f"job-{plat}",
        "user": "uid",
        "creator": None,
        "dir": str(job_dir),
        "clips": [
            {
                "id": clip_id,
                "status": "done",
                "version": 0,
                "score": 0,
                "title": "Baseline clip",
                "file": media_file.name,
            }
        ],
    }
    acc: dict[str, Any] = {
        "id": f"acc-{plat}",
        "name": plat.capitalize(),
        "platform": plat,
        "access_token": "fake",
        "token": "fake",
        "refresh_token": "fake",
        "expires": time.time() + 3600,
    }

    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "content_type": request.headers.get("content-type", ""),
            }
        )
        url = str(request.url)
        if plat == "youtube":
            if "upload/youtube/v3/videos" in url:
                return httpx.Response(
                    200,
                    headers={"Location": "https://www.googleapis.com/upload/session/1"},
                    json={},
                )
            return httpx.Response(200, json={"id": "yt-baseline-1"})
        if plat == "instagram":
            if "media_publish" in url:
                return httpx.Response(200, json={"id": "ig-baseline-1"})
            if "media" in url:
                return httpx.Response(200, json={"id": "ig-container-1"})
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if "creator_info" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "privacy_level_options": ["SELF_ONLY", "PUBLIC_TO_EVERYONE"],
                        "creator_username": "demo",
                    }
                },
            )
        if "video/init" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "publish_id": "tt-pub-1",
                        "upload_url": "https://upload.tiktok.example/part",
                    }
                },
            )
        if "status/fetch" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "status": "PUBLISH_COMPLETE",
                        "publicly_available_post_id": ["tt-1"],
                    }
                },
            )
        return httpx.Response(201)

    orig_client = httpx.Client

    def fake_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs.pop("transport", None)
        return orig_client(transport=httpx.MockTransport(handler), **kwargs)

    publish_result: dict[str, Any] = {}
    with (
        ctx.as_user("uid"),
        patch.dict(os.environ, {"CLIPGRID_PUBLISH_ADAPTERS": plat}),
        patch.object(db, "engine", engine),
        patch.object(accounts, "account_ready", return_value=(True, "")),
        patch.object(accounts, "get", return_value=acc),
        patch.object(accounts, "settings", return_value={"paused": False}),
        patch.object(creators, "get", return_value=dict(creators.DEFAULTS)),
        patch.object(creators, "log"),
        patch.object(alerts, "notify"),
        patch.object(jobs, "get", return_value=job),
        patch.object(jobs, "save"),
        patch.object(httpx, "Client", fake_client),
        patch.object(httpx, "post", lambda u, **kw: fake_client().post(u, **kw)),
        patch.object(httpx, "put", lambda u, **kw: fake_client().put(u, **kw)),
        patch.object(httpx, "get", lambda u, **kw: fake_client().get(u, **kw)),
    ):
        registry.reset()
        try:
            enqueued = posting.enqueue_with_results(
                job, job["clips"][0], [acc["id"]], now=True
            )
            post_id = int(enqueued[0]["id"])
            posting._run_post(post_id)
            publish_result = {"enqueued": enqueued}
            with engine.connect() as conn:
                rows = [
                    _serialize_row(r)
                    for r in conn.execute(db.posts.select()).fetchall()
                ]
        finally:
            registry.reset()
    engine.dispose()
    return {
        "platform": plat,
        "requests": requests,
        "posts": rows,
        "publish_result": publish_result,
    }


def main() -> int:
    """Run baseline publishes for each platform. Returns non-zero if something fails."""
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    failed: list[str] = []
    with tempfile.TemporaryDirectory(prefix="clipgrid_fixtures_") as tmp:
        tmp_root = Path(tmp)
        for plat in PLATFORMS:
            print(f"\n=== Baseline: {plat} ===")
            try:
                payload = _capture_platform(plat, tmp_root)
                (BASE_DIR / f"{plat}_outbound.json").write_text(
                    json.dumps(payload, indent=2),
                    encoding="utf-8",
                )
                print(
                    f"Recorded {plat}: {len(payload['requests'])} request(s), "
                    f"{len(payload['posts'])} post row(s)"
                )
            except (OSError, ValueError, KeyError, RuntimeError) as exc:
                logger.warning("Skipping fixture %s: %s", plat, exc)
                print(f"{plat}: {exc}")
                failed.append(f"{plat}: {exc}")

    print("\nBaseline complete.")
    if failed:
        print("Failed:", ", ".join(failed))
        return 1
    print("No failures recorded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
