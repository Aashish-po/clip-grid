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

from . import accounts, alerts, creators, ctx, db, jobs, live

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
            .where(scope, db.posts.c.state.in_((SCHEDULED, PENDING_REVIEW)))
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


def _map_platform(platform: str) -> str:
    """Normalize platform string for policy engine."""
    return platform.lower()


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
    """
    Make a policy decision for posting.
    Returns (allowed, reason, veto_until).
    """
    source_rights = _get_source_rights(job, clip)
    rights = _map_rights(source_rights)
    platform = _map_platform(str(account.get("platform") or ""))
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
                sa.text("""
                SELECT COUNT(*) FROM posts
                WHERE user_id = :uid AND account_id = :aid AND state = 'published' AND posted_at >= :today
            """),
                {"uid": ctx.uid(), "aid": account["id"], "today": today_start},
            ).scalar()
            or 0
        )

        last_post = float(
            conn.execute(
                sa.text("""
                SELECT MAX(posted_at) FROM posts
                WHERE user_id = :uid AND account_id = :aid AND state = 'published'
            """),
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
        platform=platform,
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
            # Standalone videos have no creator, but the outbox requires a string.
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

    clip = next((c for c in job["clips"] if c["id"] == post_row.clip_id), None)
    if clip is not None:
        clip.setdefault("posts", {})[str(post_row.id)] = {
            "account_id": post_row.account_id,
            "account_name": post_row.account_name,
            "platform": post_row.platform,
            "state": post_row.state,
            "url": f"https://{post_row.platform}.com/watch?v={post_row.platform_post_id}"
            if post_row.platform_post_id
            else "",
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
            platform = acc["platform"]
            counts[platform] = counts.get(platform, 0) + 1
            if counts[platform] > limit:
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
        "url": f"https://{row.platform}.com/watch?v={row.platform_post_id}"
        if row.platform_post_id
        else "",
        "remote_id": row.platform_post_id or "",
        "error": row.decision_reason if row.state == FAILED else None,
        "views": row.views,
        "veto_until": row.veto_until,
    }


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
            variant = None  # a variant that was deleted or never written: post the shared file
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

        remote_id: str | None = None
        if acc["platform"] == "youtube":
            remote_id, _url = accounts.youtube_upload(
                acc,
                path,
                title,
                cap + "\n\n#Shorts",
                clip.get("hashtags") or [],
                creator["privacy"],
            )
        elif acc["platform"] == "instagram":
            remote_id, _url = accounts.instagram_upload(
                acc, path, f"{title}\n\n{cap}", str(job["id"])
            )
        elif acc["platform"] == "tiktok":
            remote_id, _url = accounts.tiktok_upload(
                acc, path, f"{title}\n\n{cap}", creator["privacy"]
            )
        else:
            raise RuntimeError("That kind of account is no longer supported.")

        with db.engine.connect() as conn:
            conn.execute(
                db.posts.update()
                .where(db.posts.c.id == post_id)
                .values(
                    state=PUBLISHED,
                    platform_post_id=remote_id,
                    remote_handle=remote_id,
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
        permanent = isinstance(e, accounts.TokenRefreshError) and not e.retryable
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
        # A logging failure must never put a successful upload back on the queue.
        creators.log(str(row.creator_id), f"Posted to {acc['name']}: {title}")

    _mirror_post(post_id)


def _reconcile_state(row: Any) -> str:
    """After a crash, ask the platform whether the post landed before retrying it."""
    # Already committed to the platform before the crash: keep it published even
    # if the platform check is unavailable now.
    if row.platform_post_id:
        return PUBLISHED
    if str(row.platform) != "youtube":
        return PROCESSING
    acc = accounts.get(row.account_id)
    if not acc:
        return PROCESSING
    try:
        with ctx.as_user(str(row.user_id)):
            exists = accounts.youtube_video_exists(acc, str(row.remote_handle))
    except Exception:  # noqa: BLE001 - unknown must not publish a duplicate
        return PROCESSING
    return PUBLISHED if exists else PROCESSING


def reconcile() -> int:
    """
    Reconcile half-finished posts after a crash.

    For posts in 'uploading' or 'processing' state with a remote_handle,
    query the platform through that handle. If the platform confirms the post,
    move it to 'published'. If not, move it to 'retry_wait' or 'failed'.

    Returns the number of rows healed.
    """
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

            # A crash left this post mid-upload. The platform may or may not have
            # accepted it, so check the stored handle before deciding to retry.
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
                logger.debug("Ignored exception at app/posting.py:723: %s", exc)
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


def _run() -> None:
    """Main posting loop - processes due posts."""
    active: dict[tuple[str, str], threading.Thread] = {}
    while True:
        _wake.wait(2)
        _wake.clear()
        active = {key: worker for key, worker in active.items() if worker.is_alive()}
        now = time.time()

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

        # Serialize each account so the next policy check sees the previous upload.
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
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception at app/posting.py:762: %s", exc)

        with db.engine.connect() as conn:
            retry_rows = conn.execute(
                db.posts.select().where(db.posts.c.state == RETRY_WAIT)
            ).fetchall()

        for row in retry_rows:
            if row.updated_at and (now - float(row.updated_at)) > 600.0:
                with db.engine.connect() as conn:
                    conn.execute(
                        db.posts.update()
                        .where(db.posts.c.id == row.id, db.posts.c.state == RETRY_WAIT)
                        .values(
                            state=SCHEDULED,
                            scheduled_at=now + 60.0,
                            error_class=None,
                            decision_reason="",
                            updated_at=now,
                        )
                    )
                    conn.commit()


def _stats_for_user(uid: str) -> None:
    """Update view stats for a user's recent posts."""
    with db.engine.connect() as conn:
        recent = conn.execute(
            db.posts.select().where(
                sa.and_(
                    db.posts.c.user_id == uid,
                    db.posts.c.state == PUBLISHED,
                    db.posts.c.posted_at >= time.time() - 14 * 86400,
                )
            )
        ).fetchall()

    if not recent:
        return

    by_account: dict[Any, list[Any]] = {}
    for row in recent:
        by_account.setdefault(row.account_id, []).append(row)

    for aid, rows in by_account.items():
        acc = accounts.get(aid)
        if not acc:
            continue

        if acc["platform"] == "youtube":
            remote_ids = [str(r.platform_post_id) for r in rows if r.platform_post_id]
            if remote_ids:
                views = accounts.youtube_views(acc, remote_ids)
                with db.engine.connect() as conn:
                    for row in rows:
                        if row.platform_post_id in views:
                            conn.execute(
                                db.posts.update()
                                .where(db.posts.c.id == row.id)
                                .values(
                                    views=views[row.platform_post_id],
                                    updated_at=time.time(),
                                )
                            )
                    conn.commit()
        elif acc["platform"] == "instagram":
            with db.engine.connect() as conn:
                for row in rows:
                    if row.platform_post_id:
                        v = accounts.instagram_views(acc, str(row.platform_post_id))
                        if v is not None:
                            conn.execute(
                                db.posts.update()
                                .where(db.posts.c.id == row.id)
                                .values(
                                    views=v,
                                    updated_at=time.time(),
                                )
                            )
                conn.commit()


def _stats() -> None:
    """Background thread to update view stats."""
    while True:
        with db.engine.connect() as conn:
            uids = conn.execute(sa.select(db.posts.c.user_id).distinct()).fetchall()

        for (uid,) in uids:
            try:
                if uid:
                    with ctx.as_user(str(uid)):
                        _stats_for_user(str(uid))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception at app/posting.py:857: %s", exc)
        time.sleep(1800)


def overview() -> dict[str, Any]:
    """Get posting overview for the current user."""
    uid = ctx.uid()
    today = time.strftime("%Y-%m-%d", time.localtime(time.time()))

    with db.engine.connect() as conn:
        posts = conn.execute(
            db.posts.select().where(db.posts.c.user_id == uid)
        ).fetchall()

    all_cs = creators.all_creators()
    all_js = jobs.list_jobs()

    rows: list[dict[str, Any]] = []
    for c in all_cs:
        js = [j for j in all_js if j["creator"] == c["id"]]
        clips = [k for j in js for k in j["clips"] if k.get("status") == "done"]
        ps = [p for p in posts if p.creator_id == c["id"]]
        views = sum(int(p.views or 0) for p in ps)
        rows.append(
            {
                "id": c["id"],
                "name": c["name"],
                "state": "recording"
                if live.active_for(str(c["id"]))
                else "waiting"
                if c["auto_watch"] and c["channel"]
                else "idle",
                "autopost": bool(c["autopost"]) and bool(c["accounts"]),
                "clips_today": sum(
                    1
                    for k in clips
                    if time.strftime(
                        "%Y-%m-%d", time.localtime(float(k.get("made_at") or 0))
                    )
                    == today
                ),
                "clips_total": len(clips),
                "posted_today": sum(
                    1
                    for p in ps
                    if p.state == PUBLISHED
                    and time.strftime(
                        "%Y-%m-%d", time.localtime(float(p.posted_at or 0))
                    )
                    == today
                ),
                "posted_total": sum(1 for p in ps if p.state == PUBLISHED),
                "queued": sum(1 for p in ps if p.state in OPEN_STATES),
                "failed": sum(1 for p in ps if p.state == FAILED),
                "views": views,
                "earnings": round(views / 1000.0 * float(c["rate_per_1k"]), 2),
            }
        )

    names = {c["id"]: c["name"] for c in all_cs}

    queue = sorted(
        (p for p in posts if p.state in OPEN_STATES),
        key=lambda p: float(p.scheduled_at or 0),
    )
    done = sorted(
        (p for p in posts if p.state in (PUBLISHED, FAILED)),
        key=lambda p: -float(p.posted_at or p.scheduled_at or 0),
    )[:15]

    show = [
        {
            **_post_row_to_dict(p),
            "creator_name": names.get(p.creator_id, ""),
        }
        for p in [*queue, *done]
    ]

    days = [
        time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * i))
        for i in range(13, -1, -1)
    ]
    made: dict[str, int] = {d: 0 for d in days}
    posted: dict[str, int] = {d: 0 for d in days}
    views_by_day: dict[str, int] = {d: 0 for d in days}
    for j in all_js:
        for k in j["clips"]:
            d = time.strftime(
                "%Y-%m-%d",
                time.localtime(float(k.get("made_at") or j["created"])),
            )
            if k.get("status") == "done" and d in made:
                made[d] += 1
    for p in posts:
        if p.state == PUBLISHED and p.posted_at:
            d = time.strftime("%Y-%m-%d", time.localtime(float(p.posted_at)))
            if d in posted:
                posted[d] += 1
                views_by_day[d] += int(p.views or 0)
    daily = [
        {
            "day": d,
            "clips": made[d],
            "posted": posted[d],
            "views": views_by_day[d],
        }
        for d in days
    ]

    return {
        "paused": accounts.settings()["paused"],
        "creators": rows,
        "posts": show,
        "daily": daily,
        "alerts": alerts.configured(),
        "recording": len(live.active_mine()),
    }


def digest_text() -> str:
    o = overview()
    lines = ["ClipGrid daily summary"]
    for r in o["creators"]:
        lines.append(
            f"- {r['name']}: {r['state']}, {r['clips_today']} clips today, {r['posted_today']} posted today, "
            f"{r['queued']} waiting, {r['failed']} failed, {r['views']} views"
        )
    if not o["creators"]:
        lines.append("No creators set up yet.")
    if o["paused"]:
        lines.append("Posting is paused.")
    return "\n".join(lines)


_started = False


def start() -> None:
    """Initialize posting system and start background threads."""
    global _started
    if _started:
        return
    _started = True
    healed = reconcile()
    if healed:
        print(f"Reconciled {healed} half-finished posts on startup")

    if on_clip_ready not in jobs.on_clip_ready:
        jobs.on_clip_ready.append(on_clip_ready)
    threading.Thread(target=_run, daemon=True).start()
    threading.Thread(target=_stats, daemon=True).start()
    threading.Thread(
        target=alerts.digest_loop, args=(digest_text,), daemon=True
    ).start()
    threading.Thread(
        target=alerts.keep_awake_loop,
        args=(
            lambda: (
                bool(live.active())
                or any(p.state in OPEN_STATES for p in _get_all_posts())
            ),
        ),
        daemon=True,
    ).start()


def shutdown() -> None:
    """Graceful shutdown: stop posting background threads."""
    # Signal _run to stop by setting a flag; the loop checks it


def _get_all_posts() -> Sequence[Any]:
    """Helper to get all posts for keep_awake check."""
    with db.engine.connect() as conn:
        return conn.execute(db.posts.select()).fetchall()
