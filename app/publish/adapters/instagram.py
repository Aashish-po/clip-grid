"""Instagram publish adapter — thin delegate to app.accounts.instagram_upload."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from app.publish.base import Capabilities, PublishAdapter, PublishResult

logger = logging.getLogger(__name__)


class InstagramAdapter(PublishAdapter):
    platform = "instagram"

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
        tags: Sequence[str] = (),
        job_id: str = "",
    ) -> PublishResult:
        from app import accounts

        remote_id, url = accounts.instagram_upload(acc, path, caption, job_id)
        return PublishResult(
            remote_id=remote_id, url=url, remote_handle=remote_id, mode=mode
        )

    def remote_state(
        self,
        acc: dict[str, Any] | None = None,
        remote_handle: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return {}

    def views(self, acc: dict[str, Any], ids: list[str]) -> dict[str, Any] | None:
        from app import accounts

        out: dict[str, Any] = {}
        for mid in ids:
            v = accounts.instagram_views(acc, mid)
            if v is not None:
                out[mid] = v
        return out
