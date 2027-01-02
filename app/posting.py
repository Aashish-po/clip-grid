"""Manage delivery of finished clips across publishing accounts.

Each destination has its own state so the queue can distinguish pending review,
scheduled work and completed posts for the same clip.
The database outbox uses idempotency keys to prevent duplicate deliveries.
Publishing policy limits automation based on source rights.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy import exc

from app.publish.base import PublishError, PublishResult

from . import accounts, alerts, creators, ctx, db, jobs
from .publish import registry as _publish_registry

logger = logging.getLogger(__name__)

_POLICY_AVAILABLE = False
Level: Any = None
Rights: Any = None
check_post: Callable[..., Any] | None = None
clamp_level: Callable[..., Any] | None = None
max_level: Callable[..., Any] | None = None
POLICY_MAX_LEVEL = 3

try:
    from .domain.policy import MAX_LEVEL as _POLICY_MAX_LEVEL
    from .domain.policy import Level as _Level
    from .domain.policy import Rights as _Rights
    from .domain.policy import check_post as _check_post
    from .domain.policy import clamp_level as _clamp_level
    from .domain.policy import max_level as _max_level

    Level = _Level
    Rights = _Rights
    check_post = _check_post
    clamp_level = _clamp_level
    max_level = _max_level
    POLICY_MAX_LEVEL = _POLICY_MAX_LEVEL
    _POLICY_AVAILABLE = True
except ModuleNotFoundError:
    pass


# Post states

# Legacy in-memory mirror kept for tests/compat; production state lives in db.posts.
_unused_posts: list[dict[str, Any]] = []
_enqueue_lock = threading.RLock()
_worker_lock = threading.Lock()
_worker_thread: threading.Thread | None = None
_wake = threading.Event()
PENDING_REVIEW = "pending_review"
SCHEDULED = "scheduled"
UPLOADING = "uploading"
PROCESSING = "processing"
PUBLISHED = "published"
FAILED = "failed"
RETRY_WAIT = "retry_wait"
CANCELLED = "cancelled"
DELETED = "deleted"

OPEN_STATES = (SCHEDULED, UPLOADING, PROCESSING)


class InvalidSelection(ValueError):
    """The requested manual destinations cannot be queued together."""


def forget(uid: str) -> None:
    """Drop everything queued or recorded for a deleted account, so nothing is posted or retried for it any more."""
    with db.engine.connect() as conn:
        conn.execute(
            db.posts.update()
            .where(
                sa.and_(
                    db.posts.c.user_id == uid,
                    db.posts.c.state.in_(OPEN_STATES + (PENDING_REVIEW,)),
                )
            )
            .values(
                state=DELETED,
                updated_at=time.time(),
            )
        )
        conn.commit()

    global _unused_posts
    _unused_posts = [p for p in _unused_posts if p.get("user") != uid]


def cancel_clip_deliveries(job_id: str, clip_id: str) -> bool:
    """Cancel open review/scheduled posts for a clip unless an active delivery blocks removal."""
    scope = sa.and_(
        db.posts.c.user_id == ctx.uid(),
        db.posts.c.job_id == job_id,
        db.posts.c.clip_id == clip_id,
    )
    with db.engine.connect() as conn:
        conn.execute(
            db.posts.update()
            .where(scope, db.posts.c.state.in_(OPEN_STATES[:1] + (PENDING_REVIEW,)))
            .values(state=CANCELLED, updated_at=time.time())
        )
        active = conn.execute(
            db.posts.select().where(
                scope,
                db.posts.c.state.in_((UPLOADING, PROCESSING, PUBLISHED)),
            )
        ).fetchone()
        if active is not None:
            conn.rollback()
            return False
        conn.commit()
    return True


def _idempotency_key(
    clip_id: str,
    account_id: str,
    clip_version: int = 0,
    user_id: str = "",
    job_id: str = "",
) -> str:
    """Generate a stable delivery key scoped to its owner and source job."""
    raw = f"{user_id}:{job_id}:{clip_id}:{account_id}:{clip_version}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _map_rights(source_rights: str) -> Any:
    """Map app rights string to policy engine Rights enum."""
    if Rights is None:
        return source_rights
    mapping = {
        "owned": Rights.OWNED,
        "authorized": Rights.AUTHORIZED,
        "unverified": Rights.UNVERIFIED,
    }
    return mapping.get(source_rights, Rights.UNVERIFIED)


def _map_platform(platform_name: str) -> str:
    """Normalize platform string for policy engine."""
    return platform_name.lower()


def _get_source_rights(job: Mapping[str, Any], clip: Mapping[str, Any]) -> str:
    """Get source rights for a clip from job/creator data."""
    creator = creators.get(str(job.get("creator") or ""))
    if creator and creator.get("source_rights"):
        return str(creator["source_rights"])
    if clip.get("source_rights"):
        return str(clip["source_rights"])
    return "unverified"


def _decide_post_rights(
    job: Mapping[str, Any],
    clip: Mapping[str, Any],
    account: Mapping[str, Any],
    now: float,
    allow_below_minimum: bool = False,
    manual: bool = False,
) -> tuple[bool, str, float | None]:
    """Make a policy decision for posting. Returns (allowed, reason, veto_until)."""
    source_rights = _get_source_rights(job, clip)
    rights = _map_rights(source_rights)
    platform_name = _map_platform(str(account.get("platform") or ""))
    autonomy = account.get("autonomy", 1)

    creator = creators.get(str(job.get("creator") or "")) or creators.DEFAULTS

    if Level is not None:
        if autonomy == 0:
            requested_level = Level.L0
        elif autonomy == 1:
            requested_level = Level.L1
        elif autonomy == 2:
            requested_level = Level.L2
        else:
            requested_level = Level.L3
    else:
        requested_level = autonomy

    kill_switch = bool(accounts.settings().get("paused", False))
    quiet_hours = False

    today_start = (
        datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    )

    with db.engine.connect() as conn:
        daily_count = int(
            conn.execute(
                sa.text(
                    """
                    SELECT COUNT(*) FROM posts
                    WHERE user_id = :uid AND account_id = :aid AND state = 'published' AND posted_at >= :today
                    """
                ),
                {"uid": ctx.uid(), "aid": account["id"], "today": today_start},
            ).scalar()
            or 0
        )

        last_post = float(
            conn.execute(
                sa.text(
                    """
                    SELECT MAX(posted_at) FROM posts
                    WHERE user_id = :uid AND account_id = :aid AND state = 'published'
                    """
                ),
                {"uid": ctx.uid(), "aid": account["id"]},
            ).scalar()
            or 0.0
        )

    since_last_post_min = (now - last_post) / 60.0 if last_post else 9999.0
    daily_cap = int(creator.get("daily_cap", 3))
    min_spacing_min = int(creator.get("post_gap_min", 120))
    min_score = float(creator.get("post_min_score", 0))
    duplicate = False

    if not _POLICY_AVAILABLE or check_post is None:
        return not kill_switch, "ok" if not kill_switch else "paused", None

    decision = check_post(
        rights=rights,
        platform=platform_name,
        requested_level=requested_level,
        kill_switch=kill_switch,
        quiet_hours=quiet_hours,
        daily_count=daily_count,
        daily_cap=None if manual else daily_cap,
        since_last_post_min=since_last_post_min,
        min_spacing_min=0 if manual else min_spacing_min,
        score=float(clip.get("score", 0)),
        min_score=min_score,
        duplicate=duplicate,
        allow_below_minimum=allow_below_minimum,
    )

    veto_until: float | None = None
    if decision.allowed and Level is not None and decision.level == Level.L2:
        veto_until = now + float(creator.get("veto_window_s", 3600))

    return bool(decision.allowed), str(decision.reason), veto_until


def _save_post_row(
    conn: Any,
    job: Mapping[str, Any],
    clip: Mapping[str, Any],
    account: Mapping[str, Any],
    state: str,
    now: float,
    scheduled_at: float | None = None,
    veto_until: float | None = None,
    remote_handle: str | None = None,
    platform_post_id: str | None = None,
    attempt: int = 0,
    error_class: str | None = None,
    decision_reason: str = "",
    manual: bool = False,
) -> tuple[int, bool]:
    """Insert a delivery without resetting existing history; return its ID and whether it was created."""
    uid = ctx.uid()
    clip_version = int(clip.get("version", 0))
    key = _idempotency_key(
        str(clip["id"]),
        str(account["id"]),
        clip_version,
        user_id=uid,
        job_id=str(job["id"]),
    )

    existing = conn.execute(
        db.posts.select().where(
            sa.and_(
                db.posts.c.user_id == uid,
                db.posts.c.job_id == job["id"],
                db.posts.c.clip_id == clip["id"],
                db.posts.c.account_id == account["id"],
                db.posts.c.clip_version == clip_version,
            )
        )
    ).fetchone()
    if existing:
        return int(existing.id), False

    result = conn.execute(
        db.posts.insert().values(
            user_id=uid,
            job_id=job["id"],
            clip_id=clip["id"],
            clip_version=clip_version,
            creator_id=str(job.get("creator") or ""),
            account_id=account["id"],
            account_name=account["name"],
            platform=account["platform"],
            state=state,
            idempotency_key=key,
            remote_handle=remote_handle,
            platform_post_id=platform_post_id,
            scheduled_at=scheduled_at,
            veto_until=veto_until,
            attempt=attempt,
            error_class=error_class,
            decision_reason=decision_reason,
            manual=manual,
            title=clip.get("title") or clip.get("hook") or "Clip",
            score=clip.get("score", 0),
            created_at=now,
            updated_at=now,
        )
    )
    pk = cast(Sequence[Any], result.inserted_primary_key)
    return int(pk[0]), True


def _fallback_post_url(platform: str | None, remote_id: str | None) -> str:
    if not remote_id:
        return ""
    plat = str(platform or "").lower()
    rid = str(remote_id)
    if plat == "youtube":
        return f"https://www.youtube.com/shorts/{rid}"
    if plat == "x":
        return f"https://x.com/i/web/status/{rid}"
    if plat == "linkedin":
        return f"https://www.linkedin.com/feed/update/{rid}"
    if plat == "facebook":
        return f"https://www.facebook.com/watch/?v={rid}"
    if plat == "instagram":
        return f"https://www.instagram.com/reel/{rid}/"
    return f"https://{plat}.com/watch?v={rid}" if plat else ""


def _mirror_post(post_id: int) -> None:
    """Copy the post's state onto its clip so the clip card can show it."""
    with db.engine.connect() as conn:
        post_row = conn.execute(
            db.posts.select().where(
                db.posts.c.id == post_id, db.posts.c.user_id == ctx.uid()
            )
        ).fetchone()

    if not post_row:
        return

    job = jobs.get(str(post_row.job_id))
    if job is None:
        return

    stored_url = str(getattr(post_row, "remote_url", None) or "")
    url = stored_url or _fallback_post_url(post_row.platform, post_row.platform_post_id)
    stored_url = str(getattr(post_row, "remote_url", None) or "")
    url = stored_url or _fallback_post_url(post_row.platform, post_row.platform_post_id)
    clip = next((c for c in job["clips"] if c["id"] == post_row.clip_id), None)
    if clip is not None:
        clip.setdefault("posts", {})[str(post_row.id)] = {
            "account_id": post_row.account_id,
            "account_name": post_row.account_name,
            "platform": post_row.platform,
            "state": post_row.state,
            "url": url,
            "due_at": post_row.scheduled_at,
            "error": post_row.decision_reason if post_row.state == FAILED else None,
        }
        jobs.save(job)


def enqueue_with_results(
    job: dict[str, Any],
    clip: dict[str, Any],
    account_ids: Sequence[Any],
    now: bool = False,
    scheduled_for: float | None = None,
) -> list[dict[str, Any]]:
    """Enqueue or replay deliveries and report the persisted state for each account."""
    candidates: list[dict[str, Any]] = []
    now_ts = time.time()
    manual = now or scheduled_for is not None
    if job.get("user", ctx.uid()) != ctx.uid():
        raise InvalidSelection("This clip is unavailable.")
    limit = accounts.MAX_ACCOUNTS_PER_PLATFORM
    if manual and (
        isinstance(account_ids, str)
        or not account_ids
        or len(account_ids) > limit * len(accounts.PLATFORM_NAMES)
        or any(not isinstance(aid, str) or not aid.strip() for aid in account_ids)
        or len(set(account_ids)) != len(account_ids)
    ):
        raise InvalidSelection("Choose distinct connected accounts.")

    counts: dict[str, int] = {}
    for aid in account_ids:
        acc = accounts.get(aid)
        if manual:
            if not acc or acc.get("id") != aid or not accounts.account_ready(acc)[0]:
                raise InvalidSelection("One or more accounts are unavailable.")
            platform_name = acc["platform"]
            counts[platform_name] = counts.get(platform_name, 0) + 1
            if counts[platform_name] > limit:
                raise InvalidSelection(f"Choose up to {limit} accounts per platform.")
        if not acc:
            continue

        allowed, reason, veto_until = _decide_post_rights(
            job, clip, acc, now_ts, manual=manual
        )

        if allowed:
            state = SCHEDULED
            requested_at = (
                scheduled_for
                if scheduled_for is not None
                else now_ts
                if now
                else now_ts + 300.0
            )
            scheduled_at: float | None = max(requested_at, veto_until or requested_at)
        else:
            state = PENDING_REVIEW
            scheduled_at = None
            veto_until = None
        candidates.append(
            {
                "account": acc,
                "state": state,
                "scheduledAt": scheduled_at,
                "vetoUntil": veto_until,
                "decisionAllowed": allowed,
                "decisionReason": reason,
            }
        )

    results: list[dict[str, Any]] = []
    with _enqueue_lock:
        for attempt in range(2):
            results.clear()
            try:
                with db.engine.connect() as conn, conn.begin():
                    for item in candidates:
                        acc = item["account"]
                        if acc is None:
                            continue
                        post_id, created = _save_post_row(
                            conn,
                            job,
                            clip,
                            acc,
                            item["state"],
                            now_ts,
                            scheduled_at=item["scheduledAt"],
                            veto_until=item["vetoUntil"],
                            decision_reason=item["decisionReason"],
                            manual=manual,
                        )
                        row = conn.execute(
                            db.posts.select().where(db.posts.c.id == post_id)
                        ).fetchone()
                        if row is None:
                            raise RuntimeError(
                                "The delivery could not be read after it was saved."
                            )
                        results.append(
                            {
                                "id": post_id,
                                "accountId": str(acc["id"]),
                                "platform": str(acc["platform"]),
                                "state": str(row.state),
                                "scheduledAt": row.scheduled_at,
                                "decisionAllowed": item["decisionAllowed"],
                                "decisionReason": item["decisionReason"],
                                "created": created,
                            }
                        )
                break
            except exc.IntegrityError:
                if attempt:
                    raise

    for candidate, item in zip(candidates, results, strict=True):
        _mirror_post(int(item["id"]))
        if item["created"] and item["decisionAllowed"]:
            account = candidate["account"]
            creators.log(
                str(job.get("creator") or ""),
                f"Queued for {account['name']}: {clip.get('title') or clip.get('hook')}",
            )
    if now:
        _wake.set()
    return results


def enqueue(
    job: dict[str, Any],
    clip: dict[str, Any],
    account_ids: Sequence[Any],
    now: bool = False,
    scheduled_for: float | None = None,
) -> list[int]:
    """Enqueue posts for the given accounts. Returns delivery IDs."""
    return [
        int(item["id"])
        for item in enqueue_with_results(job, clip, account_ids, now, scheduled_for)
    ]


def on_clip_ready(job: dict[str, Any], clip: dict[str, Any]) -> None:
    """Called once when a clip first finishes rendering."""
    creator = creators.get(job.get("creator"))
    if not creator or not creator["autopost"] or not creator["accounts"]:
        return
    if float(clip.get("score", 0)) < float(creator["post_min_score"]):
        return
    enqueue(job, clip, creator["accounts"])


def _caption(clip: Mapping[str, Any], creator: Mapping[str, Any]) -> str:
    tags = (
        ""
        if clip.get("fixed_description") or clip.get("hashtags_in_description")
        else " ".join("#" + str(h) for h in (clip.get("hashtags") or []))
    )
    return "\n\n".join(
        str(x)
        for x in (clip.get("description", ""), tags, creator.get("post_footer", ""))
        if x
    )


def _post_row_to_dict(row: Any) -> dict[str, Any]:
    """Convert a database row to a dict for compatibility."""
    stored_url = str(getattr(row, "remote_url", None) or "")
    url = stored_url or _fallback_post_url(row.platform, row.platform_post_id)
    return {
        "id": str(row.id),
        "user": row.user_id,
        "job": row.job_id,
        "clip": row.clip_id,
        "creator": row.creator_id,
        "account": row.account_id,
        "account_name": row.account_name,
        "platform": row.platform,
        "status": row.state,
        "due_at": row.scheduled_at,
        "created": row.created_at,
        "title": row.title,
        "score": row.score,
        "tries": row.attempt,
        "url": url,
        "remote_id": row.platform_post_id or "",
        "error": row.decision_reason if row.state == FAILED else None,
        "views": row.views,
        "veto_until": row.veto_until,
    }


def _extract_remote_id(publish_result: PublishResult) -> str:
    """Extract a remote identifier across PublishResult mapping and attribute forms."""
    for key in ("remote_id", "post_id", "external_id", "id", "remote_handle", "url"):
        val = (
            publish_result.get(key)
            if isinstance(publish_result, Mapping)
            else getattr(publish_result, key, None)
        )
        if not val:
            val = getattr(publish_result, key, None)
        if val:
            return str(val)
    return ""


def _extract_remote_url(publish_result: PublishResult) -> str:
    if isinstance(publish_result, Mapping):
        val = publish_result.get("url")
        if val:
            return str(val)
    val = getattr(publish_result, "url", None)
    return str(val) if val else ""


def _resolve_delivery_mode(
    platform_name: str,
    creator: Mapping[str, Any],
    caps: Mapping[str, Any],
    row_publish_mode: str | None = None,
) -> str:
    """Determine the adapter delivery mode separately from creator privacy."""
    explicit = str(row_publish_mode or "").strip().lower()
    privacy = str(creator.get("privacy") or "").strip().lower()
    supported = [str(m).lower() for m in (caps.get("modes") or ())]

    if explicit and explicit != "auto":
        mode = explicit
    elif privacy == "public":
        mode = "direct"
    elif privacy in ("draft", "private"):
        mode = privacy
    elif privacy == "unlisted" and platform_name in ("youtube", "tiktok"):
        mode = "unlisted"
    elif supported:
        mode = supported[0]
    else:
        mode = "direct" if privacy in ("", "public") else privacy

    if supported and mode not in supported:
        if (
            explicit in ("", "auto")
            and privacy in ("", "private")
            and "direct" in supported
            and platform_name not in ("x", "linkedin")
        ):
            return "direct"
        if mode in ("draft", "private") and mode not in supported:
            raise PublishError(
                f"{platform_name} does not support {mode!r} publishing mode.",
                code="MEDIA",
            )
    return mode


def _run_post(post_id: int) -> None:
    """Execute the actual upload for a post."""
    with db.engine.connect() as conn:
        row = conn.execute(
            db.posts.select().where(
                db.posts.c.id == post_id, db.posts.c.user_id == ctx.uid()
            )
        ).fetchone()

    if not row:
        return

    job = jobs.get(str(row.job_id))
    clip = (
        next((c for c in job["clips"] if c["id"] == row.clip_id), None)
        if job is not None
        else None
    )
    acc = accounts.get(row.account_id)
    if acc and (acc.get("id") != row.account_id or acc.get("platform") != row.platform):
        acc = None

    now = time.time()
    if row.state != SCHEDULED or row.scheduled_at is None or row.scheduled_at > now:
        return

    if row.veto_until and float(row.veto_until) > now:
        with db.engine.connect() as conn:
            conn.execute(
                db.posts.update()
                .where(
                    sa.and_(
                        db.posts.c.id == post_id,
                        db.posts.c.state == SCHEDULED,
                    )
                )
                .values(
                    scheduled_at=float(row.veto_until),
                    updated_at=now,
                )
            )
            conn.commit()
        _mirror_post(post_id)
        return

    if job is not None and clip is not None and acc is not None:
        allowed, reason, _ = _decide_post_rights(
            job,
            clip,
            acc,
            now,
            allow_below_minimum=row.decision_reason == "approved below minimum",
            manual=row.manual,
        )
        if not allowed:
            with db.engine.connect() as conn:
                result = conn.execute(
                    db.posts.update()
                    .where(
                        sa.and_(
                            db.posts.c.id == post_id,
                            db.posts.c.state == SCHEDULED,
                        )
                    )
                    .values(
                        state=PENDING_REVIEW,
                        scheduled_at=None,
                        decision_reason=reason,
                        updated_at=now,
                    )
                )
                conn.commit()
            if result.rowcount:
                _mirror_post(post_id)
            return

    with db.engine.connect() as conn:
        claimed = conn.execute(
            db.posts.update()
            .where(
                sa.and_(
                    db.posts.c.id == post_id,
                    db.posts.c.state == SCHEDULED,
                    db.posts.c.scheduled_at <= now,
                )
            )
            .values(
                state=UPLOADING,
                updated_at=now,
            )
        )
        conn.commit()
    if not claimed.rowcount:
        return
    ctx.bump()

    account_name = str(acc["name"]) if acc is not None else str(row.account_name)
    title = "Clip"

    try:
        if job is None or not clip or clip.get("status") != "done":
            raise RuntimeError("The clip no longer exists or is not finished.")
        if not acc:
            raise RuntimeError("That account was disconnected.")

        variants = (
            clip.get("variants") if isinstance(clip.get("variants"), dict) else {}
        )
        variant = variants.get(
            {"youtube": "shorts", "instagram": "reels", "tiktok": "tiktok"}.get(
                str(acc["platform"]), ""
            )
        )
        if variant and not (Path(str(job["dir"])) / "clips" / str(variant)).is_file():
            variant = None
        path = (
            Path(str(job["dir"])) / "clips" / str(variant)
            if variant
            else Path(str(job["dir"])) / "clips" / str(clip["file"])
        )
        creator = creators.get(job.get("creator")) or dict(
            creators.DEFAULTS, name="clips"
        )
        title = str(clip.get("title") or clip.get("hook") or "Clip")
        cap = _caption(clip, creator)

        platform_name = str(acc.get("platform") or "")
        adapter_entry = _publish_registry.get(platform_name)
        if adapter_entry is None:
            raise RuntimeError(
                f"No publish adapter registered for platform {platform_name!r}."
            )
        adapter = adapter_entry()
        caps_fn = getattr(adapter, "capabilities", None)
        caps = caps_fn() if callable(caps_fn) else {}
        delivery_mode = _resolve_delivery_mode(
            platform_name,
            creator,
            caps if isinstance(caps, Mapping) else {},
            getattr(row, "publish_mode", None),
        )
        publish_at: float | None = None
        if (
            isinstance(caps, Mapping)
            and caps.get("supports_native_schedule")
            and row.scheduled_at is not None
            and float(row.scheduled_at) > now
        ):
            publish_at = float(row.scheduled_at)

        publish_result: PublishResult = adapter.publish(
            acc,
            path=path,
            title=title,
            caption=cap,
            mode=delivery_mode,
            publish_at=publish_at,
            job_id=str(job["id"]),
        )

        remote_id = _extract_remote_id(publish_result)
        remote_url = _extract_remote_url(publish_result)

        with db.engine.connect() as conn:
            conn.execute(
                db.posts.update()
                .where(db.posts.c.id == post_id)
                .values(
                    state=PUBLISHED,
                    platform_post_id=remote_id,
                    remote_handle=remote_id,
                    remote_url=remote_url or None,
                    publish_mode=delivery_mode,
                    posted_at=now,
                    updated_at=now,
                    error_class=None,
                    decision_reason="ok",
                )
            )
            conn.commit()
        try:
            from .api import webhooks as _webhooks

            _webhooks.emit_event(
                "post.published",
                {
                    "post_id": post_id,
                    "platform": acc["platform"],
                    "platform_post_id": remote_id,
                },
                user_id=str(row.user_id),
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not emit post.published webhook: %s", exc)

    except Exception as e:  # noqa: BLE001
        error_msg = str(e)[-300:]
        permanent = (isinstance(e, accounts.TokenRefreshError) and not e.retryable) or (
            isinstance(e, PublishError) and e.permanent
        )
        error_class = (
            "permanent" if permanent or int(row.attempt or 0) >= 2 else "transient"
        )

        with db.engine.connect() as conn:
            if not permanent and int(row.attempt or 0) < 2:
                conn.execute(
                    db.posts.update()
                    .where(db.posts.c.id == post_id)
                    .values(
                        state=RETRY_WAIT,
                        attempt=int(row.attempt or 0) + 1,
                        error_class=error_class,
                        decision_reason=error_msg,
                        updated_at=now,
                        veto_until=None,
                    )
                )
            else:
                conn.execute(
                    db.posts.update()
                    .where(db.posts.c.id == post_id)
                    .values(
                        state=FAILED,
                        attempt=int(row.attempt or 0) + 1,
                        error_class="permanent",
                        decision_reason=error_msg,
                        updated_at=now,
                    )
                )
                try:
                    from .api import webhooks as _webhooks

                    _webhooks.emit_event(
                        "post.failed",
                        {"post_id": post_id, "error": error_msg},
                        user_id=str(row.user_id),
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Could not emit post.failed webhook: %s", exc)
                creators.log(
                    str(row.creator_id),
                    f"Post failed on {row.account_name}: {error_msg}",
                )
                alerts.notify(
                    f"post failed on {row.account_name} ({row.title}): {error_msg[:200]}",
                    kind="post",
                )
            conn.commit()
    else:
        creators.log(str(row.creator_id), f"Posted to {account_name}: {title}")

    _mirror_post(post_id)


def _reconcile_state(row: Any) -> str:
    """After a crash, ask the platform whether the post landed before retrying it."""
    if row.platform_post_id:
        return PUBLISHED
    acc = accounts.get(row.account_id)
    if not acc:
        return PROCESSING
    platform_name = str(row.platform)
    try:
        with ctx.as_user(str(row.user_id)):
            if platform_name == "youtube":
                exists = accounts.youtube_video_exists(acc, str(row.remote_handle))
                return PUBLISHED if exists else PROCESSING
            adapter_entry = _publish_registry.get(platform_name)
            adapter = adapter_entry()
            info = adapter.remote_state(acc, str(row.remote_handle))
    except PublishError as exc:
        if platform_name == "linkedin" and exc.code == "SCOPE":
            # Write-only member token cannot read Posts; preserve state without failing.
            return PROCESSING
        return PROCESSING
    except Exception:  # noqa: BLE001
        return PROCESSING
    if not isinstance(info, Mapping):
        return PROCESSING
    state = str(info.get("state") or "").lower()
    exists_val = info.get("exists")
    # Lookup timeout/unavailable must never be treated as confirmed absence.
    if exists_val is None or state in ("error", "unknown", "unavailable"):
        return PROCESSING
    if state == "published" or (exists_val is True and state == ""):
        return PUBLISHED
    if state == "failed":
        return FAILED
    return PROCESSING


def reconcile() -> int:
    """Reconcile half-finished posts after a crash. Returns the number of rows healed."""
    healed = 0
    now = time.time()

    with db.engine.connect() as conn:
        rows = conn.execute(
            db.posts.select().where(db.posts.c.state.in_([UPLOADING, PROCESSING]))
        ).fetchall()

    for row in rows:
        try:
            remote_handle = row.remote_handle

            if not remote_handle:
                with db.engine.connect() as conn:
                    conn.execute(
                        db.posts.update()
                        .where(db.posts.c.id == row.id)
                        .values(
                            state=FAILED,
                            error_class="permanent",
                            decision_reason="No remote handle for reconciliation",
                            updated_at=now,
                        )
                    )
                    conn.commit()
                healed += 1
                continue

            state = _reconcile_state(row)
            with db.engine.connect() as conn:
                conn.execute(
                    db.posts.update()
                    .where(db.posts.c.id == row.id)
                    .values(
                        state=state,
                        updated_at=now,
                        **(
                            {
                                "platform_post_id": remote_handle,
                                "posted_at": row.posted_at or now,
                                "error_class": None,
                                "decision_reason": "reconciled as published",
                            }
                            if state == PUBLISHED and not row.platform_post_id
                            else {}
                        ),
                    )
                )
                conn.commit()
            healed += 1
        except Exception:  # noqa: BLE001
            try:
                with db.engine.connect() as conn:
                    conn.execute(
                        db.posts.update()
                        .where(db.posts.c.id == row.id)
                        .values(
                            state=FAILED,
                            error_class="transient",
                            decision_reason="Reconcile check failed",
                            updated_at=now,
                        )
                    )
                    conn.commit()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception during reconcile cleanup: %s", exc)
            healed += 1

    return healed


def _upload(uid: str, post_id: int) -> None:
    try:
        with ctx.as_user(uid):
            _run_post(post_id)
    except Exception:
        logger.exception("Could not process delivery %s", post_id)
    finally:
        _wake.set()


_stop_event = threading.Event()
_worker_thread: threading.Thread | None = None


def start() -> None:
    """Start the background posting worker thread if it is not already running."""
    global _worker_thread
    with _worker_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _stop_event.clear()
        worker = threading.Thread(target=_run, name="posting-worker", daemon=True)
        worker.start()
        _worker_thread = worker


def shutdown() -> None:
    """Signal the posting worker to stop waiting on future ticks."""
    _stop_event.set()
    _wake.set()


def _retry_delay_s(attempt: int) -> float:
    """Exponential retry delay in seconds for transient post failures."""
    return float(min(3600, 60 * (2 ** max(0, int(attempt) - 1))))


def reschedule_retries(now: float | None = None) -> int:
    """Return due RETRY_WAIT posts to SCHEDULED without altering attempt counts."""
    ts = time.time() if now is None else now
    moved = 0
    with db.engine.begin() as conn:
        waiting = conn.execute(
            sa.select(
                db.posts.c.id,
                db.posts.c.attempt,
                db.posts.c.updated_at,
            ).where(db.posts.c.state == RETRY_WAIT)
        ).fetchall()
        for row in waiting:
            delay = _retry_delay_s(int(row.attempt or 1))
            if float(row.updated_at or 0.0) + delay <= ts:
                res = conn.execute(
                    db.posts.update()
                    .where(
                        sa.and_(
                            db.posts.c.id == row.id,
                            db.posts.c.state == RETRY_WAIT,
                        )
                    )
                    .values(
                        state=SCHEDULED,
                        scheduled_at=ts,
                        updated_at=ts,
                    )
                )
                moved += int(res.rowcount or 0)
    return moved


def _run() -> None:
    """Main posting loop - processes due posts."""
    active: dict[tuple[str, str], threading.Thread] = {}
    while True:
        if _stop_event.is_set():
            break
        _wake.wait(2)
        _wake.clear()
        if _stop_event.is_set():
            break
        active = {key: worker for key, worker in active.items() if worker.is_alive()}
        now = time.time()
        reschedule_retries(now)

        with db.engine.connect() as conn:
            due_rows = conn.execute(
                sa.select(db.posts.c.id, db.posts.c.user_id, db.posts.c.account_id)
                .where(
                    sa.and_(
                        db.posts.c.state == SCHEDULED,
                        db.posts.c.scheduled_at <= now,
                    )
                )
                .order_by(db.posts.c.scheduled_at, db.posts.c.id)
            ).fetchall()

        seen = set(active)
        for row in due_rows:
            if len(active) >= 4:
                break
            key = (str(row.user_id), str(row.account_id))
            if key in seen:
                continue
            seen.add(key)
            try:
                with ctx.as_user(str(row.user_id)):
                    if accounts.settings()["paused"]:
                        continue
                worker = threading.Thread(
                    target=_upload, args=(key[0], int(row.id)), daemon=True
                )
                worker.start()
                active[key] = worker
            except Exception:
                logger.exception(
                    "Could not schedule upload worker for delivery %s", row.id
                )
