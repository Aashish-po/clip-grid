"""Multi-provider campaign ingestion: registry, namespaced keys, and per-source degradation."""

from app import cache, campaigns
from app.accounts import settings


def test_public_key_namespacing():
    # Content Rewards ids stay bare for compatibility with saved campaigns.
    assert campaigns.public_key("f1234567-1234-abcd-5678-9abc1234def0")
    assert campaigns.public_key("f1234567")  # 8-hex is valid
    assert campaigns.public_key("whop:abc-123")
    assert not campaigns.public_key("nope:abc-123")
    assert not campaigns.public_key("whop:bad id!")


def test_normalise_public_cpm_cents():
    row = campaigns.normalise_public(
        {"id": "f1234567", "title": "T", "payoutSortRaw": 2.5}
    )
    assert row is not None
    assert row["cpm_cents"] == 250


def test_whop_rows_get_namespaced_keys():
    row = campaigns.normalise_public({"id": "camp-abc123xyz", "title": "T"}, "whop")
    assert row is not None
    assert row["key"] == "whop:camp-abc123xyz"
    assert row["source"] == "whop"
    assert row["cpm_cents"] == 0


def test_listing_degrades_per_source(monkeypatch):
    cache.forget()
    monkeypatch.setattr(
        campaigns.ContentRewardsProvider,
        "fetch_discover",
        lambda self: (_ for _ in ()).throw(campaigns.Unavailable("down")),
    )
    monkeypatch.setattr(
        campaigns.WhopProvider,
        "fetch_discover",
        lambda self: [
            campaigns.normalise_public({"id": "w-abc123", "title": "W"}, "whop")
        ],
    )
    rows = campaigns.listing()
    assert [r["key"] for r in rows] == ["whop:w-abc123"]
    assert campaigns.sources_status() == {"contentrewards": False, "whop": True}
    cache.forget()


def test_listing_all_down_raises(monkeypatch):
    cache.forget()
    monkeypatch.setattr(
        campaigns.ContentRewardsProvider,
        "fetch_discover",
        lambda self: (_ for _ in ()).throw(campaigns.Unavailable("down")),
    )
    monkeypatch.setattr(
        campaigns.WhopProvider,
        "fetch_discover",
        lambda self: (_ for _ in ()).throw(campaigns.Unavailable("down")),
    )
    try:
        campaigns.listing()
        raise AssertionError("expected Unavailable")
    except campaigns.Unavailable:
        pass
    finally:
        cache.forget()


def test_detail_routes_by_namespace(monkeypatch):
    cache.forget()
    row = campaigns.normalise_public(
        {"id": "w-abc123", "title": "W", "payoutSortRaw": 1.0}, "whop"
    )
    monkeypatch.setattr(campaigns.WhopProvider, "fetch_detail", lambda self, ext: row)
    monkeypatch.setattr(
        campaigns.ContentRewardsProvider, "fetch_detail", lambda self, ext: None
    )
    assert campaigns.detail("whop:w-abc123") is row
    try:
        campaigns.detail("nope:w-abc123")
        raise AssertionError("expected NotFound")
    except campaigns.NotFound:
        pass
    cache.forget()


def test_whop_fetch_detail_uses_dedicated_endpoint(monkeypatch):
    import json
    from types import SimpleNamespace

    seen_urls: list[str] = []
    provider = campaigns.WhopProvider()

    # Ensure discover fallback is never invoked.
    monkeypatch.setattr(
        provider,
        "fetch_discover",
        lambda: (_ for _ in ()).throw(AssertionError("should not call fetch_discover")),
    )

    body = {
        "campaign": {
            "id": "camp-detail-1",
            "title": "Dedicated Detail",
            "brand": "Acme",
            "description": "Short summary",
            "brief": "Long brief line 1\nLong brief line 2 from https://www.twitch.tv/acmelive",
            "budgetTotalRaw": 2000,
            "budgetSpentRaw": 500,
            "hashtags": ["acme", "detail"],
            "pay": [
                {"platform": "tiktok", "rate": 2.0, "min_payout": 5, "max_payout": 200},
                {
                    "platform": "youtube",
                    "rateCents": 350,
                    "minPayout": 1000,
                    "maxPayout": 50000,
                },
            ],
        }
    }

    def fake_get(url, **_kwargs):
        seen_urls.append(url)
        return SimpleNamespace(
            status_code=200,
            content=json.dumps(body).encode("utf-8"),
        )

    monkeypatch.setattr(settings, "get", fake_get)
    row = provider.fetch_detail("camp-detail-1")
    assert seen_urls == ["https://whop.com/api/discover/campaigns/camp-detail-1"]
    assert row["key"] == "whop:camp-detail-1"
    assert row["source"] == "whop"
    assert row["rate"] == 3.5
    assert row["cpm_cents"] == 350
    assert row["left"] == 1500.0
    assert row["brief"].startswith("Long brief line 1\nLong brief line 2")
    assert row["hashtags"] == ["#acme", "#detail"]
    assert row["platforms"] == ["TikTok", "YouTube"]
    assert row["pay"] == [
        {"platform": "TikTok", "rate": 2.0, "min_payout": 5.0, "max_payout": 200.0},
        {"platform": "YouTube", "rate": 3.5, "min_payout": 10.0, "max_payout": 500.0},
    ]
    assert row["url"] == "https://whop.com/discover/campaigns/camp-detail-1"


def test_whop_fetch_detail_errors_and_bad_id(monkeypatch):
    from types import SimpleNamespace

    provider = campaigns.WhopProvider()

    try:
        provider.fetch_detail("bad id!")
        raise AssertionError("expected NotFound")
    except campaigns.NotFound:
        pass

    monkeypatch.setattr(
        settings,
        "get",
        lambda *_a, **_kw: SimpleNamespace(status_code=404, content=b"{}"),
    )
    try:
        provider.fetch_detail("missing-123")
        raise AssertionError("expected NotFound")
    except campaigns.NotFound:
        pass

    monkeypatch.setattr(
        settings,
        "get",
        lambda *_a, **_kw: SimpleNamespace(status_code=503, content=b"{}"),
    )
    try:
        provider.fetch_detail("down-123")
        raise AssertionError("expected Unavailable")
    except campaigns.Unavailable:
        pass


def test_whop_fetch_detail_fixture(monkeypatch):
    from pathlib import Path

    from app import config

    cache.forget()
    monkeypatch.setattr(
        config, "FIXTURES", Path(__file__).parent / "fixtures" / "discover"
    )
    row = campaigns.detail("whop:whop-fixture-01")
    assert row["key"] == "whop:whop-fixture-01"
    assert row["brand"] == "Whop Labs"
    assert row["rate"] == 4.25
    assert row["cpm_cents"] == 425
    assert row["left"] == 3800.0
    assert row["hashtags"] == ["#whopsprint", "#clips"]
    assert len(row["pay"]) == 2
    assert row["allowed_channels"] == [
        {"platform": "twitch", "id": "whopcreator", "label": "whopcreator"}
    ]
    cache.forget()
