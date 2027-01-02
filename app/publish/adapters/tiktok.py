"""TikTok publish adapter — thin delegate to app.accounts.tiktok_upload."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from app.publish.base import Capabilities, PublishAdapter, PublishResult

logger = logging.getLogger(__name__)


class TikTokAdapter(PublishAdapter):
    platform = "tiktok"

    def capabilities(self) -> Capabilities:
        return Capabilities()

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
        job_id: str = "",
        tags: Sequence[str] = (),
    ) -> PublishResult:
        from app import accounts

        _ = (publish_at, board, on_progress, job_id, tags)
        remote_id, url = accounts.tiktok_upload(acc, path, caption or title, mode)
        return PublishResult(
            remote_id=remote_id, url=url, remote_handle=remote_id, mode=mode
        )

    def remote_state(
        self,
        acc: dict[str, Any] | None = None,
        remote_handle: str | None = None,
    ) -> dict[str, Any]:
        _ = (acc, remote_handle)
        return {}

    def views(self, acc: dict[str, Any], ids: list[str]) -> dict[str, Any] | None:
        return {}
