"""Publish-target contract shared by all adapters.

A publish target (platform) implements this protocol. The posting pipeline
talks to targets only through the registry, never through per-platform code,
so a new platform is added by writing one adapter module and registering it.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from typing import Any, ClassVar, Protocol, runtime_checkable


class Platform(str, Enum):
    """Known publish targets."""

    YOUTUBE = "youtube"
    INSTAGRAM = "instagram"
    TIKTOK = "tiktok"
    FACEBOOK = "facebook"
    X = "x"
    LINKEDIN = "linkedin"
    PINTEREST = "pinterest"
    THREADS = "threads"
    BLUESKY = "bluesky"


class PublishMode(str, Enum):
    """How a post should be released on the target."""

    DIRECT = "direct"
    DRAFT = "draft"
    PRIVATE = "private"


class PublishResult(dict[str, Any]):
    """Result of a publish() call.

    Fields mirror what the posting pipeline needs: the platform's post id,
    a public url, the remote handle used for reconciliation, and the publish
    mode the platform actually applied.
    """

    def __init__(
        self,
        *,
        remote_id: str | None = None,
        url: str = "",
        remote_handle: str | None = None,
        mode: str = "auto",
        views: int | None = None,
        **extra: Any,
    ) -> None:
        data: dict[str, Any] = {
            "remote_id": remote_id,
            "url": url,
            "remote_handle": remote_handle,
            "mode": mode,
            **extra,
        }
        if views is not None:
            data["views"] = views
        super().__init__(data)


class Capabilities(dict[str, Any]):
    """What a target supports. Preflight and the pipeline key off these."""

    DEFAULT_CAPABILITIES: ClassVar[dict[str, Any]] = {
        "api": True,
        "publish": True,
    }

    def __init__(self, **overrides: Any) -> None:
        data: dict[str, Any] = {**self.DEFAULT_CAPABILITIES, **overrides}
        super().__init__(data)


class PublishError(Exception):
    """A categorized publish failure so the pipeline can decide retry vs failed.

    ``code`` is one of: AUTH, SCOPE, POLICY, MEDIA, REVIEW, RATE,
    TRANSIENT, UNKNOWN. AUTH/SCOPE/POLICY/MEDIA/REVIEW are permanent
    (retrying won't help); RATE/TRANSIENT/UNKNOWN go through the retry path.
    """

    code: str

    def __init__(self, message: str, *, code: str = "UNKNOWN"):
        super().__init__(message)
        self.code = code

    @property
    def permanent(self) -> bool:
        return self.code in ("AUTH", "SCOPE", "POLICY", "MEDIA", "REVIEW")


@runtime_checkable
class PublishAdapter(Protocol):
    """The uniform contract every publish target implements."""

    platform: str

    def capabilities(self) -> Capabilities:
        raise NotImplementedError

    def preflight(self, clip: dict[str, Any], caps: Capabilities) -> list[str]:
        raise NotImplementedError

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
        raise NotImplementedError

    def remote_state(
        self,
        acc: dict[str, Any] | None = None,
        remote_handle: str | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def views(self, acc: dict[str, Any], ids: list[str]) -> dict[str, Any] | None:
        raise NotImplementedError
