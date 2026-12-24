"""Tests for campaign suggested_sources, clip generation jobs, and submissions."""

from __future__ import annotations

import time

from app import auth, campaigns, config, ctx, jobs, media


def test_suggested_sources_roundtrip_and_validation(page_client):
    created = page_client.post(
        "/api/campaigns",
        json={
            "name": "Clip Fest",
            "brand": "Acme",
            "hashtags": ["clipfest", "acme"],
            "suggested_sources": [
                {
                    "id": "src_1",
                    "label": "Official VOD #42",
                    "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    "platform": "youtube",
                    "kind": "vod",
                    "verified": True,
                }
            ],
        },
    )
    assert created.status_code == 200, created.text
    camp = created.json()
    key = camp["key"]
    assert camp["suggested_sources"] == [
        {
            "id": "src_1",
            "label": "Official VOD #42",
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "platform": "youtube",
            "kind": "vod",
            "verified": True,
        }
    ]

    detail = page_client.get(f"/api/campaigns/{key}")
    assert detail.status_code == 200
    assert detail.json()["suggested_sources"][0]["id"] == "src_1"

    bad = page_client.put(
        f"/api/campaigns/{key}",
        json={
            "suggested_sources": [
                {"url": "https://user:pass@www.youtube.com/watch?v=abc"}
            ]
        },
    )
    assert bad.status_code == 400


def test_generate_clips_vod_and_live_guardrails(page_client, monkeypatch):
    # Don't push onto background worker queue in tests.
    real_create = jobs.create

    def create_no_enqueue(*args, **kwargs):
        kwargs["enqueue"] = False
        return real_create(*args, **kwargs)

    monkeypatch.setattr(jobs, "create", create_no_enqueue)

    camp = page_client.post(
        "/api/campaigns",
        json={
            "name": "Launch Sprint",
            "brand": "Orbit",
            "hashtags": ["orbit"],
            "suggested_sources": [
                {
                    "id": "src_vod_1",
                    "label": "Keynote VOD",
                    "url": "https://www.youtube.com/watch?v=abc12345",
                    "platform": "youtube",
                    "kind": "vod",
                }
            ],
        },
    ).json()
    key = camp["key"]

    # Reject credentialed URL and unsupported host.
    bad_cred = page_client.post(
        f"/api/campaigns/{key}/generate-clips",
        json={"source_url": "https://user:pw@www.youtube.com/watch?v=1"},
    )
    assert bad_cred.status_code == 400
    bad_host = page_client.post(
        f"/api/campaigns/{key}/generate-clips",
        json={"source_url": "https://evil.example.com/stream"},
    )
    assert bad_host.status_code == 400

    # VOD generation by suggested source_id.
    vod_resp = page_client.post(
        f"/api/campaigns/{key}/generate-clips",
        json={"source_id": "src_vod_1", "clip_count": 3, "auto_submit": True},
    )
    assert vod_resp.status_code == 202, vod_resp.text
    vod_data = vod_resp.json()
    assert vod_data["campaign_key"] == key
    assert vod_data["mode"] == "vod"
    assert vod_data["auto_submit"] is True
    vod_job = jobs._jobs[vod_data["job_id"]]
    assert vod_job["kind"] == "video"
    assert vod_job["options"]["campaign"]["key"] == key
    assert vod_job["options"]["campaign"]["title"] == "Launch Sprint"
    assert vod_job["options"]["campaign"]["brand"] == "Orbit"
    assert vod_job["options"]["campaign"]["source_platform"] == "youtube"
    assert vod_job["options"]["campaign"]["auto_submit"] == {
        "enabled": True,
        "top_n": 3,
        "min_status": "done",
    }

    # Live generation enforces explicit duration cap and kind == "live".
    live_resp = page_client.post(
        f"/api/campaigns/{key}/generate-clips",
        json={
            "source_url": "https://www.twitch.tv/example_channel",
            "platform": "twitch",
            "mode": "live",
            "creator_id": "creator_123",
            "clip_count": 4,
            "auto_submit": True,
        },
    )
    assert live_resp.status_code == 202, live_resp.text
    live_data = live_resp.json()
    assert live_data["mode"] == "live"
    live_job = jobs._jobs[live_data["job_id"]]
    assert live_job["kind"] == "live"
    assert live_job["source"]["is_live"] is True
    assert 30 <= live_job["source"]["live_window_sec"] <= 14400
    assert (
        live_job["options"]["campaign"]["max_live_seconds"]
        == live_job["source"]["live_window_sec"]
    )
    assert live_job["options"]["campaign"]["creator_id"] == "creator_123"

    # Both appear in existing usage() under videos / recordings.
    usage = page_client.get(f"/api/campaigns/{key}/usage").json()
    assert [v["id"] for v in usage["videos"]] == [vod_data["job_id"]]
    assert [r["id"] for r in usage["recordings"]] == [live_data["job_id"]]


def test_public_uuid_auto_imports_once(page_client, monkeypatch):
    pub_id = "11111111-2222-3333-4444-555555555555"
    monkeypatch.setattr(
        campaigns,
        "detail",
        lambda cid: {
            "id": pub_id,
            "key": pub_id,
            "title": "Public Brand",
            "brand": "BrandCo",
            "url": f"https://contentrewards.com/c/campaigns/{pub_id}",
            "rate": 2.5,
            "budget": 1000.0,
            "brief": "Clip the best moments.",
            "about": "Clip the best moments.",
            "suggested_sources": [],
        },
    )
    real_create = jobs.create
    monkeypatch.setattr(
        jobs, "create", lambda *a, **kw: real_create(*a, **{**kw, "enqueue": False})
    )

    first = page_client.post(
        f"/api/campaigns/{pub_id}/generate-clips",
        json={"source_url": "https://www.twitch.tv/brandco", "mode": "live"},
    )
    assert first.status_code == 202, first.text
    second = page_client.post(
        f"/api/campaigns/{pub_id}/generate-clips",
        json={"source_url": "https://www.youtube.com/watch?v=xyz"},
    )
    assert second.status_code == 202, second.text
    # Both jobs resolve to the same auto-imported own campaign key.
    assert first.json()["campaign_key"] == second.json()["campaign_key"]
    assert len(first.json()["campaign_key"]) == 8


def test_submissions_upload_and_json_attach_and_cleanup(page_client, monkeypatch):
    monkeypatch.setattr(
        media,
        "probe",
        lambda _path: {"width": 1080, "height": 1920, "duration": 24.5},
    )
    camp = page_client.post("/api/campaigns", json={"name": "Upload Camp"}).json()
    key = camp["key"]

    # Direct multipart upload.
    up = page_client.post(
        f"/api/campaigns/{key}/submissions",
        files={"file": ("short.mp4", b"fake-mp4-bytes", "video/mp4")},
        data={"platform": "youtube", "render_vertical": "false"},
    )
    assert up.status_code == 201, up.text
    sub_up = up.json()
    assert sub_up["source_kind"] == "upload"
    assert sub_up["campaign_key"] == key
    assert sub_up["status"] == "draft"
    assert sub_up["platform"] == "youtube"
    assert sub_up["width"] == 1080
    assert sub_up["height"] == 1920
    assert sub_up["duration"] == 24.5

    # Stored under users/<uid>/campaigns/<key>/submissions/<sub_id>.mp4.
    stored = list(
        (config.USERS_DIR).glob(f"*/campaigns/{key}/submissions/{sub_up['id']}.mp4")
    )
    assert len(stored) == 1 and stored[0].is_file()

    # Reject disallowed extension.
    bad_ext = page_client.post(
        f"/api/campaigns/{key}/submissions",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad_ext.status_code == 400

    # Attach an existing rendered job clip via JSON.
    with ctx.as_user(auth.local_user().id):
        real_job = jobs.create(
            {
                "type": "url",
                "url": "https://www.youtube.com/watch?v=done1",
                "name": "Test",
            },
            {
                "campaign": {
                    "key": key,
                    "title": "Upload Camp",
                    "brand": "",
                    "hashtags": [],
                }
            },
            enqueue=False,
        )
        real_job["clips"] = [
            {"id": "clip_01", "status": "done", "score": 92, "duration": 31.2},
            {"id": "clip_pending", "status": "queued", "score": 50},
        ]
        jobs.save(real_job)

    bad_clip = page_client.post(
        f"/api/campaigns/{key}/submissions",
        json={
            "source_kind": "job_clip",
            "job_id": real_job["id"],
            "clip_id": "clip_pending",
        },
    )
    assert bad_clip.status_code == 400

    attached = page_client.post(
        f"/api/campaigns/{key}/submissions",
        json={
            "source_kind": "job_clip",
            "job_id": real_job["id"],
            "clip_id": "clip_01",
            "platform": "tiktok",
            "post_url": "https://www.tiktok.com/@creator/video/123",
        },
    )
    assert attached.status_code == 201, attached.text
    sub_job = attached.json()
    assert sub_job["job_id"] == real_job["id"]
    assert sub_job["clip_id"] == "clip_01"
    assert sub_job["platform"] == "tiktok"

    # Re-attaching the same clip deduplicates.
    dup = page_client.post(
        f"/api/campaigns/{key}/submissions",
        json={
            "source_kind": "job_clip",
            "job_id": real_job["id"],
            "clip_id": "clip_01",
        },
    )
    assert dup.status_code == 201
    assert dup.json()["id"] == sub_job["id"]

    listing = page_client.get(f"/api/campaigns/{key}/submissions").json()
    assert len(listing["submissions"]) == 2

    # Deleting one submission removes its file.
    deleted = page_client.delete(f"/api/campaigns/{key}/submissions/{sub_up['id']}")
    assert deleted.status_code == 200
    assert not stored[0].exists()

    # Deleting the campaign cleans up remaining submission records.
    deleted_campaign = page_client.delete(f"/api/campaigns/{key}")
    assert deleted_campaign.status_code == 200
    assert page_client.get(f"/api/campaigns/{key}/submissions").status_code == 404


def test_auto_submit_hook_never_fails_finished_job(page_client, monkeypatch):
    camp = page_client.post("/api/campaigns", json={"name": "Auto Camp"}).json()
    key = camp["key"]
    with ctx.as_user(auth.local_user().id):
        job = jobs.create(
            {
                "type": "url",
                "url": "https://www.youtube.com/watch?v=auto1",
                "name": "Auto",
            },
            {
                "campaign": {
                    "key": key,
                    "title": "Auto Camp",
                    "brand": "",
                    "hashtags": [],
                    "auto_submit": {"enabled": True, "top_n": 2},
                }
            },
            enqueue=False,
        )
        job["clips"] = [
            {"id": "c1", "status": "done", "score": 60},
            {"id": "c2", "status": "done", "score": 95},
            {"id": "c3", "status": "done", "score": 80},
            {"id": "c4", "status": "done", "score": 99, "rejected": True},
        ]
        jobs._finish_job(job, time.time(), [])
    assert job["status"] == "done"
    subs = page_client.get(f"/api/campaigns/{key}/submissions").json()["submissions"]
    assert {s["clip_id"] for s in subs} == {"c2", "c3"}
    assert all(s["source_kind"] == "auto" for s in subs)

    # Even when auto-submit raises, _finish_job keeps status == "done".
    def boom(_job):
        raise RuntimeError("quota blew up")

    monkeypatch.setattr(campaigns, "auto_submit_job_clips", boom)
    with ctx.as_user(auth.local_user().id):
        jobs._finish_job(job, time.time(), [])
    assert job["status"] == "done"


def test_campaign_join_leave_patch_and_earnings(page_client, monkeypatch):
    monkeypatch.setattr(
        media,
        "probe",
        lambda _path: {"width": 1080, "height": 1920, "duration": 22.0},
    )
    camp = page_client.post(
        "/api/campaigns",
        json={
            "name": "Earnings Camp",
            "brand": "Acme",
            "rate": 5.0,
            "hashtags": ["acme", "clip"],
        },
    ).json()
    key = camp["key"]

    # Join campaign.
    joined = page_client.post(f"/api/campaigns/{key}/join", json={"auto_import": True})
    assert joined.status_code == 200, joined.text
    assert joined.json()["membership"]["status"] == "joined"

    # Detail includes membership and requirements.
    detail = page_client.get(f"/api/campaigns/{key}").json()
    assert detail["membership"]["status"] == "joined"
    assert detail["requirements"]["aspect_ratio"] == "9:16"
    assert detail["requirements"]["required_hashtags"] == ["#acme", "#clip"]

    # Leave succeeds while no submissions exist.
    left = page_client.delete(f"/api/campaigns/{key}/join")
    assert left.status_code == 204

    # Re-join and upload a clip.
    rejoined = page_client.post(f"/api/campaigns/{key}/join", json={})
    assert rejoined.status_code == 200
    up = page_client.post(
        f"/api/campaigns/{key}/submissions",
        files={"file": ("demo.mp4", b"fake-mp4-bytes", "video/mp4")},
    )
    assert up.status_code == 201, up.text
    sub = up.json()
    assert sub["video_url"] == f"/api/campaigns/{key}/submissions/{sub['id']}/video"

    # Leaving is blocked once a submission exists.
    blocked_leave = page_client.delete(f"/api/campaigns/{key}/join")
    assert blocked_leave.status_code == 409

    # PATCH updates post_url, views, status -> posted, and recalculates estimated_cents.
    patched = page_client.patch(
        f"/api/campaigns/{key}/submissions/{sub['id']}",
        json={
            "platform": "youtube",
            "post_url": "https://youtube.com/shorts/abc123",
            "views": 2400,
        },
    )
    assert patched.status_code == 200, patched.text
    p = patched.json()
    assert p["status"] == "posted"
    assert p["platform"] == "youtube"
    assert p["views"] == 2400
    assert p["estimated_cents"] == 1200  # 2.4k * $5.00 = $12.00

    # Earnings JSON & CSV endpoints aggregate and filter cleanly.
    earnings = page_client.get("/api/campaigns/earnings")
    assert earnings.status_code == 200, earnings.text
    summary = earnings.json()
    assert summary["total_estimated_cents"] == 1200
    assert summary["currency"] == "USD"
    assert summary["entries"][0]["rpm_cents"] == 500
    assert summary["entries"][0]["campaign_key"] == key

    csv_resp = page_client.get(f"/api/campaigns/earnings.csv?campaign_key={key}")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "attachment" in csv_resp.headers["content-disposition"]
    assert "Earnings Camp" in csv_resp.text
    assert "12.00" in csv_resp.text

    # Deleting the campaign also removes membership.
    deleted = page_client.delete(f"/api/campaigns/{key}")
    assert deleted.status_code == 200
    assert page_client.get("/api/campaigns/earnings").json()["entries"] == []
