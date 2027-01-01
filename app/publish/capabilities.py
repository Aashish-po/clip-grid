"""Platform capability entries for publish adapters .

Each entry carries provenance (``source_url`` and ``verified_on``) and a
user-facing ``review_consequence`` written as what actually happens rather than
what was requested. Entries for other platforms belong to DS-06.
"""

from __future__ import annotations

from app.publish.base import Capabilities, Platform, PublishMode

CAPABILITIES: dict[Platform, Capabilities] = {
    Platform.X: Capabilities(
        platform=Platform.X.value,
        max_duration_s=140,
        min_duration_s=1,
        aspects=("9:16", "16:9", "1:1"),
        max_bytes=512 * 1024 * 1024,
        caption_field="text",
        caption_max_chars=280,
        modes=[PublishMode.DIRECT.value],
        publish_modes=(PublishMode.DIRECT.value,),
        privacy=["public"],
        schedule=False,
        tags=False,
        board=False,
        requires_public_url=False,
        supports_native_schedule=False,
        supports_caption_file=False,
        board_required=False,
        scopes=("tweet.read", "tweet.write", "users.read"),
        review_consequence=(
            "Posts directly to X as a public post. X API access is billed at "
            "volume; posting is disabled unless CLIPGRID_PUBLISH_X_BUDGET_USD > 0."
        ),
        source_url="https://docs.x.com/x-api/posts/creation-of-a-post",
        verified_on="2027-01-01",
    ),
    Platform.LINKEDIN: Capabilities(
        platform=Platform.LINKEDIN.value,
        max_duration_s=900,
        min_duration_s=3,
        aspects=("9:16", "1:1", "16:9"),
        max_bytes=200 * 1024 * 1024,
        caption_field="commentary",
        caption_max_chars=3000,
        modes=[PublishMode.DIRECT.value],
        publish_modes=(PublishMode.DIRECT.value,),
        privacy=["public"],
        schedule=False,
        tags=False,
        board=False,
        requires_public_url=False,
        supports_native_schedule=False,
        supports_caption_file=False,
        board_required=False,
        scopes=("w_member_social", "w_organization_social"),
        review_consequence=(
            "Posts directly to your personal LinkedIn profile. Posting to an "
            "organization page requires the w_organization_social scope and "
            "LinkedIn Marketing Developer Platform approval."
        ),
        source_url="https://learn.microsoft.com/en-us/linkedin/marketing/community-management/shares/videos-api",
        verified_on="2027-01-01",
    ),
}


def for_platform(platform: str | Platform) -> Capabilities:
    """Return a copy of the capability entry for *platform*."""
    key = platform if isinstance(platform, Platform) else Platform(platform)
    return Capabilities(**CAPABILITIES[key])
