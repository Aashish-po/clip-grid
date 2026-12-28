"""Tests for Phase 3 & 4 campaigns: allowed_channels, global stream cache, auto-submit guardrails, ledger & earnings."""

from __future__ import annotations

import json
from pathlib import Path

from app import auth, cache, campaigns, config, ctx, jobs


def test_allowed_channels_roundtrip_and_extraction(page_client):
    # Explicit channels roundtrip cleanly.
    created = page_client.post(
        "/api/campaigns",
        json={
            "name": "Stream Camp",
            "brand": "Acme",
            "allowed_channels": [
                "twitch:Fixture_Creator",
                "youtube:UCfixturechannel001",
            ],
        },
    )
    assert created.status_code == 200, created.text
    camp = created.json()
    assert camp["allowed_channels"] == [
        {"platform": "twitch", "id": "fixture_creator", "label": "fixture_creator"},
        {
            "platform": "youtube",
            "id": "UCfixturechannel001",
            "label": "UCfixturechannel001",
        },
    ]

    # Extraction from brief URLs when allowed_channels is omitted.
    extracted = page_client.post(
        "/api/campaigns",
        json={
            "name": "Brief Camp",
            "brief": "Clip from https://www.twitch.tv/coolstreamer and https://www.youtube.com/@CoolYT",
        },
    ).json()
    assert {c["platform"] for c in extracted["allowed_channels"]} == {
        "twitch",
        "youtube",
    }
    assert {c["id"] for c in extracted["allowed_channels"]} == {
        "coolstreamer",
        "@CoolYT",
    }


def test_campaign_streams_fixture_and_global_cache_dedup(page_client, monkeypatch):
    cache.forget()
    fixtures_dir = Path(__file__).parent / "fixtures" / "discover"
    monkeypatch.setattr(config, "FIXTURES", fixtures_dir)

    calls: list[tuple[str, str]] = []
    real_fetch = campaigns._fetch_channel_streams

    def counting_fetch(platform: str, channel_id: str) -> list[dict[str, object]]:
        calls.append((platform, channel_id.lower()))
        return real_fetch(platform, channel_id)

    monkeypatch.setattr(campaigns, "_fetch_channel_streams", counting_fetch)

    c1 = page_client.post(
        "/api/campaigns",
        json={
            "name": "Camp One",
            "allowed_channels": ["twitch:fixture_creator"],
        },
    ).json()
    c2 = page_client.post(
        "/api/campaigns",
        json={
            "name": "Camp Two",
            "allowed_channels": [
                "twitch:fixture_creator",
                "youtube:UCfixturechannel001",
            ],
        },
    ).json()

    r1 = page_client.get(f"/api/campaigns/{c1['key']}/streams")
    assert r1.status_code == 200, r1.text
    streams1 = r1.json()["streams"]
    assert len(streams1) == 2
    assert streams1[0]["is_live"] is True
    assert streams1[0]["viewers"] == 4200

    # Second campaign shares the same cached lookup for twitch:fixture_creator.
    r2 = page_client.get(f"/api/campaigns/{c2['key']}/streams")
    assert r2.status_code == 200, r2.text
    assert len(r2.json()["streams"]) == 3
    assert calls.count(("twitch", "fixture_creator")) == 1
    assert calls.count(("youtube", "ucfixturechannel001")) == 1
    cache.forget()


def test_auto_submit_validation_and_ready_state(page_client):
    camp = page_client.post("/api/campaigns", json={"name": "Quality Camp"}).json()
    key = camp["key"]
    with ctx.as_user(auth.local_user().id):
        job = jobs.create(
            {
                "type": "url",
                "url": "https://www.youtube.com/watch?v=qual1",
                "name": "Qual",
            },
            {
                "campaign": {
                    "key": key,
                    "title": "Quality Camp",
                    "hashtags": ["#qual"],
                    "auto_submit": True,
                    "target_platforms": ["tiktok", "youtube"],
                }
            },
            enqueue=False,
        )
        # Override min_duration_sec for deterministic validation check.
        job["options"]["campaign"]["auto_submit"]["min_duration_sec"] = 15
        job["options"]["campaign"]["auto_submit"]["review_before_submit"] = True
        job["clips"] = [
            {
                "id": "short_clip",
                "status": "done",
                "score": 99,
                "duration": 8.0,
                "has_audio": True,
            },
            {
                "id": "silent_clip",
                "status": "done",
                "score": 95,
                "duration": 25.0,
                "has_audio": False,
            },
            {
                "id": "good_clip",
                "status": "done",
                "score": 88,
                "duration": 22.0,
                "has_audio": True,
            },
        ]
        jobs.save(job)
        created = campaigns.auto_submit_job_clips(job)

    assert len(created) == 1
    assert created[0]["clip_id"] == "good_clip"
    assert created[0]["platform"] == "tiktok"
    assert created[0]["status"] == "ready"


def test_webhook_ledger_dedup_and_feature_flag(page_client, monkeypatch):
    camp = page_client.post(
        "/api/campaigns", json={"name": "Ledger Camp", "rate": 5.0}
    ).json()
    key = camp["key"]

    # Blocked when CLIPGRID_CAMPAIGNS_V2 is off.
    monkeypatch.setattr(config, "CAMPAIGNS_V2", False)
    off = page_client.post(
        "/api/campaigns/webhooks/whop",
        json={
            "campaign_key": key,
            "amount_cents": 1000,
            "external_event_id": "evt_off",
        },
    )
    assert off.status_code == 404

    # Allowed when enabled; deduplicates repeated external_event_id.
    monkeypatch.setattr(config, "CAMPAIGNS_V2", True)
    payload = json.loads(
        (
            Path(__file__).parent / "fixtures" / "discover" / "campaign_webhooks.json"
        ).read_text(encoding="utf-8")
    )
    ev1 = {**payload["events"][0], "campaign_key": key}
    ev2 = {**payload["events"][1], "campaign_key": key}

    r1 = page_client.post("/api/campaigns/webhooks/contentrewards", json=ev1)
    assert r1.status_code == 201, r1.text
    r1_dup = page_client.post("/api/campaigns/webhooks/contentrewards", json=ev1)
    assert r1_dup.status_code == 200
    assert r1_dup.json()["deduplicated"] is True
    assert r1_dup.json()["id"] == r1.json()["id"]

    r2 = page_client.post("/api/campaigns/webhooks/whop", json=ev2)
    assert r2.status_code == 201, r2.text

    earnings = page_client.get(f"/api/campaigns/earnings?campaign_key={key}").json()
    assert earnings["pending_cents"] == 1500
    assert earnings["available_cents"] == 4200
    assert earnings["total_earned_cents"] == 4200
    assert earnings["total_estimated_cents"] == 5700
    assert earnings["effective_rpm_cents"] == 500
    assert len(earnings["daily_series"]) >= 1
    assert len(earnings["by_campaign"]) == 1
    assert any(e["estimated"] is True for e in earnings["entries"])
    assert any(e["estimated"] is False for e in earnings["entries"])


def test_cross_network_deduplication_and_etag(page_client, monkeypatch):
    from app import cache

    cache.forget()
    cr_row = campaigns.normalise_public(
        {
            "id": "f1234567",
            "title": "Summer Gaming Sprint",
            "brand": "Acme",
            "payoutSortRaw": 2.0,
        },
        "contentrewards",
    )
    whop_row = campaigns.normalise_public(
        {
            "id": "whop-dup-1",
            "title": "Summer Gaming Sprint!",
            "brand": "Acme",
            "payoutSortRaw": 3.25,
        },
        "whop",
    )
    unique_row = campaigns.normalise_public(
        {
            "id": "whop-uni-2",
            "title": "Different Brand Brief",
            "brand": "Beta",
            "payoutSortRaw": 1.5,
        },
        "whop",
    )
    assert cr_row is not None and whop_row is not None and unique_row is not None

    monkeypatch.setattr(
        campaigns,
        "_listing_with_sources",
        lambda: (
            [cr_row, whop_row, unique_row],
            {"contentrewards": True, "whop": True},
        ),
    )

    first = page_client.get("/api/campaigns")
    assert first.status_code == 200, first.text
    etag = first.headers.get("etag")
    assert etag
    data = first.json()
    pubs = [c for c in data["campaigns"] if not c["mine"]]
    assert len(pubs) == 2
    sprint = next(c for c in pubs if "Summer Gaming" in c["title"])
    assert sprint["alt_sources"] == ["whop"]
    assert sprint["sources_list"] == ["contentrewards", "whop"]
    assert sprint["rate"] == 3.25
    assert sprint["cpm_cents"] == 325

    not_modified = page_client.get("/api/campaigns", headers={"If-None-Match": etag})
    assert not_modified.status_code == 304
    cache.forget()


def test_connected_accounts_bio_verification_lifecycle(page_client, monkeypatch):
    monkeypatch.setattr(config, "CAMPAIGNS_V2", True)
    # Link without token/secret -> starts pending with bio verification code.
    linked = page_client.post(
        "/api/campaigns/accounts",
        json={"provider": "twitch", "handle": "@fixture_creator"},
    )
    assert linked.status_code == 201, linked.text
    acc = linked.json()
    acc_id = acc["id"]
    assert acc["status"] == "pending"
    assert acc["verification_code"].startswith("cg-verify-")
    assert acc["has_webhook_secret"] is False

    # Wrong code fails.
    bad_verify = page_client.post(
        f"/api/campaigns/accounts/{acc_id}/verify",
        json={"code": "wrong-code"},
    )
    assert bad_verify.status_code == 400

    # Correct code verifies the account.
    ok_verify = page_client.post(
        f"/api/campaigns/accounts/{acc_id}/verify",
        json={"code": acc["verification_code"]},
    )
    assert ok_verify.status_code == 200, ok_verify.text
    assert ok_verify.json()["status"] == "connected"

    # Webhook secret is stored hashed and never returned in plaintext.
    with_secret = page_client.post(
        "/api/campaigns/accounts",
        json={
            "provider": "whop",
            "handle": "whop_creator",
            "webhook_secret": "super-secret-value-123",
        },
    )
    assert with_secret.status_code == 201
    ws = with_secret.json()
    assert ws["status"] == "connected"
    assert ws["has_webhook_secret"] is True
    assert "super-secret-value-123" not in json.dumps(ws)

    listed = page_client.get("/api/campaigns/accounts").json()["accounts"]
    assert len(listed) >= 2

    deleted = page_client.delete(f"/api/campaigns/accounts/{acc_id}")
    assert deleted.status_code == 200
    deleted_again = page_client.delete(f"/api/campaigns/accounts/{acc_id}")
    assert deleted_again.status_code == 404
