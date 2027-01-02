"""YouTube publish adapter — thin delegate to app.accounts.youtube_upload."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from app.publish.base import Capabilities, PublishAdapter, PublishResult

logger = logging.getLogger(__name__)


class YouTubeAdapter(PublishAdapter):
    platform = "youtube"

    def capabilities(self) -> Capabilities:
        return Capabilities(modes=["direct", "draft", "private"])

    def preflight(self, clip: dict[str, Any], caps: Capabilities) -> list[str]:
        if not isinstance(clip.get("file"), str):
            return ["no clip file"]
        if clip.get("status") != "done":
            return ["clip not finished"]
        return []

    def publish(
        self,
        acc: dict[str, Any],
        *,
        path: Any,
        title: str,
        caption: str,
        mode: str,
        publish_at: Any = None,
        board: Any = None,
        on_progress: Any = None,
        tags: Sequence[str] = (),
        job_id: str = "",
    ) -> PublishResult:
        from app import accounts

        tag_list = list(tags) if tags else []
        remote_id, url = accounts.youtube_upload(
            acc, path, title, caption, tag_list, mode
        )
        return PublishResult(
            remote_id=remote_id, url=url, remote_handle=remote_id, mode=mode
        )

    def remote_state(
        self,
        acc: dict[str, Any] | None = None,
        remote_handle: str | None = None,
    ) -> dict[str, Any]:
        from app import accounts

        if acc is None or not remote_handle:
            return {"exists": False}

        return {"exists": accounts.youtube_video_exists(acc, remote_handle)}

    def views(self, acc: dict[str, Any], ids: list[str]) -> dict[str, Any] | None:
        from app import accounts

        return accounts.youtube_views(acc, ids)
