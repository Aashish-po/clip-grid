"""Coordinate clip review and scheduled publishing.

The scheduler supports individual and batch bookings, approval, rescheduling
and cancellation alongside manual posting and rejection.
"""

from __future__ import annotations

import base64
import json
import re
import time
from datetime import datetime
from typing import Annotated, Any, Literal

import sqlalchemy as sa
from fastapi import (
    APIRouter,
    Body,
    HTTPException,
    Query,
)
from fastapi.responses import (
    JSONResponse,
    Response,
)

from app import (
    account,
    accounts,
    creators,
    ctx,
    db,
    jobs,
    posting,
)
from app.api_contracts import ContractHTTPError, _clip_or_404, _job_or_404, _wire_time

router = APIRouter()


def _parse_wire_time(value: Any) -> float:
    if not isinstance(value, str) or not value.strip():
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Choose a valid date and time."
        )
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as error:
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Use a date and time with a UTC offset."
        ) from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Use a date and time with a UTC offset."
        )
    return parsed.timestamp()


def _delivery_dto(row: Any, replayed: bool = False) -> dict[str, Any]:
    is_allowed = row.state != posting.PENDING_REVIEW
    return {
        "id": str(row.id),
        "jobId": str(row.job_id),
        "clipId": str(row.clip_id),
        "clipVersion": int(row.clip_version),
        "accountId": str(row.account_id),
        "platform": str(row.platform),
        "state": str(row.state),
        "scheduledFor": _wire_time(row.scheduled_at),
        "publishedAt": _wire_time(row.posted_at),
        "decision": {
            "allowed": is_allowed,
            "code": "ALLOWED" if is_allowed else "POLICY_BLOCKED",
            "message": str(row.decision_reason or "Ready to post."),
        },
        "replayed": replayed,
    }


def _queued_deliveries(
    results: list[dict[str, Any]], version: int
) -> list[dict[str, Any]]:
    ids = [int(item["id"]) for item in results]
    with db.engine.connect() as conn:
        rows = {
            row.id: row
            for row in conn.execute(
                db.posts.select().where(
                    db.posts.c.user_id == ctx.uid(),
                    db.posts.c.id.in_(ids),
                    db.posts.c.clip_version == version,
                )
            )
        }
    if len(rows) != len(ids):
        raise RuntimeError("A queued delivery was unavailable for this clip version.")
    return [
        _delivery_dto(rows[int(item["id"])], replayed=not item["created"])
        for item in results
    ]


def _account_capabilities() -> dict[str, Any]:
    connected = accounts.list_accounts()
    available_by_id: dict[str, tuple[bool, str]] = {}
    for entry in connected:
        raw = accounts.get(str(entry["id"]))
        ready, reason = accounts.account_ready(raw)
        available_by_id[str(entry["id"])] = (ready, reason)

    platforms = [
        {
            "id": platform,
            "label": label,
            "enabled": any(
                account.get("platform") == platform
                and available_by_id.get(str(account["id"]), (False, ""))[0]
                for account in connected
            ),
        }
        for platform, label in accounts.PLATFORM_NAMES.items()
    ]
    account_rows = [
        {
            "id": str(account["id"]),
            "platform": str(account["platform"]),
            "displayName": str(account["name"]),
            "publishingAvailable": available_by_id[str(account["id"])][0],
            "reason": available_by_id[str(account["id"])][1],
        }
        for account in connected
    ]
    return {"platforms": platforms, "accounts": account_rows}


def _read_cursor(
    token: str, user_id: str, from_ts: float | None, to_ts: float | None
) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        value = json.loads(raw)
    except (ValueError, json.JSONDecodeError) as error:
        raise ContractHTTPError(
            400, "INVALID_CURSOR", "Refresh the calendar and try again."
        ) from error
    if (
        not isinstance(value, dict)
        or value.get("userId") != user_id
        or not isinstance(value.get("rank", 0), int)
        or "lastTime" not in value
        or value.get("from") != from_ts
        or value.get("to") != to_ts
        or not isinstance(value.get("lastId"), int)
        or (
            value.get("lastTime") is not None
            and not isinstance(value.get("lastTime"), (int, float))
        )
    ):
        raise ContractHTTPError(
            400, "INVALID_CURSOR", "Refresh the calendar and try again."
        )
    return value


def _schedule_cursor(
    row: Any,
    user_id: str,
    from_ts: float | None,
    to_ts: float | None,
    view: str,
    states: list[str],
) -> str:
    payload = json.dumps(
        {
            "userId": user_id,
            "from": from_ts,
            "to": to_ts,
            "lastTime": row.sort_time,
            "rank": row.sort_rank,
            "view": view,
            "states": states,
            "lastId": int(row.id),
        },
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def _require_account_ids(body: dict[str, Any]) -> list[str]:
    account_ids = body.get("accountIds")
    limit = accounts.MAX_ACCOUNTS_PER_PLATFORM * len(accounts.PLATFORM_NAMES)
    if (
        not isinstance(account_ids, list)
        or not account_ids
        or len(account_ids) > limit
        or any(not isinstance(item, str) or not item for item in account_ids)
        or len(set(account_ids)) != len(account_ids)
    ):
        raise ContractHTTPError(
            422,
            "INVALID_ACCOUNTS",
            f"Choose between 1 and {limit} distinct connected accounts.",
        )
    return account_ids


def _validate_clip_version(body: dict[str, Any], clip: dict[str, Any]) -> int:
    expected = body.get("expectedClipVersion")
    if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
        raise ContractHTTPError(
            422, "INVALID_CLIP_VERSION", "Refresh the clip before continuing."
        )
    current = clip.get("version", 0)
    if isinstance(current, bool) or not isinstance(current, int) or current < 0:
        raise RuntimeError("The clip has an invalid version.")
    if expected != current:
        raise ContractHTTPError(
            409,
            "CLIP_VERSION_CONFLICT",
            "This clip changed. Refresh it before posting.",
            {"expectedVersion": expected, "currentVersion": current},
        )
    return int(current)


def _validate_delivery_accounts(account_ids: list[str]) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    unavailable: list[str] = []
    for account_id in account_ids:
        account = accounts.get(account_id)
        if not account or account.get("platform") not in accounts.PLATFORM_NAMES:
            unavailable.append(account_id)
            continue
        ready, _ = accounts.account_ready(account)
        if not ready:
            unavailable.append(account_id)
            continue
        selected.append(account)
    if unavailable:
        raise ContractHTTPError(
            409,
            "ACCOUNT_UNAVAILABLE",
            "One or more selected accounts are no longer available.",
            {"accountIds": unavailable},
        )
    return selected


@router.post("/api/jobs/{jid}/clips/{cid}/post")
def post_clip(jid: str, cid: str, body: dict[str, Any] = Body(...)) -> Response:
    if set(body) != {"accountIds", "expectedClipVersion"}:
        raise ContractHTTPError(
            400,
            "INVALID_REQUEST",
            "Choose accounts and refresh the clip before posting.",
        )
    account_ids = _require_account_ids(body)
    deliveries, created_count = _queue_clip(
        {**body, "jobId": jid, "clipId": cid}, account_ids, None
    )
    replayed_count = len(deliveries) - created_count
    queued_count = sum(item["state"] == posting.SCHEDULED for item in deliveries)
    review_count = sum(item["state"] == posting.PENDING_REVIEW for item in deliveries)
    status = 202 if created_count else 200
    return JSONResponse(
        status_code=status,
        content={
            "deliveries": deliveries,
            "requestedCount": len(account_ids),
            "createdCount": created_count,
            "replayedCount": replayed_count,
            "queuedCount": queued_count,
            "pendingReviewCount": review_count,
        },
    )


@router.post("/api/jobs/{jid}/clips/{cid}/reject")
def reject_clip(
    jid: str, cid: str, body: dict[str, Any] = Body(default={})
) -> dict[str, Any]:
    if body:
        raise ContractHTTPError(
            400, "INVALID_REQUEST", "This rejection does not accept extra settings."
        )
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)
    REJECTABLE_STATUSES = {
        "done",
        "ready",
        "pending",
        "candidate",
        "error",
    }
    if clip.get("status") not in REJECTABLE_STATUSES:
        raise ContractHTTPError(
            409, "CLIP_NOT_READY", "This clip is not ready for review."
        )
    with db.engine.connect() as conn:
        conn.execute(
            db.posts.update()
            .where(
                sa.and_(
                    db.posts.c.user_id == ctx.uid(),
                    db.posts.c.job_id == job["id"],
                    db.posts.c.clip_id == clip["id"],
                    db.posts.c.state.in_((posting.SCHEDULED, posting.PENDING_REVIEW)),
                )
            )
            .values(state=posting.CANCELLED, updated_at=time.time())
        )
        active = conn.execute(
            db.posts.select().where(
                sa.and_(
                    db.posts.c.user_id == ctx.uid(),
                    db.posts.c.job_id == job["id"],
                    db.posts.c.clip_id == clip["id"],
                    db.posts.c.state.in_(
                        (posting.UPLOADING, posting.PROCESSING, posting.PUBLISHED)
                    ),
                )
            )
        ).fetchone()
        if active:
            raise ContractHTTPError(
                409,
                "DELIVERY_ALREADY_QUEUED",
                "This clip already has a delivery. Manage it from the Scheduler.",
            )
        conn.commit()
    try:
        deleted = account.delete_clip(job["id"], clip["id"])
    except account.Busy as exc:
        raise HTTPException(409, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "No such clip")
    return {"jobId": job["id"], "clipId": clip["id"], "rejected": True}


@router.delete("/api/jobs/{jid}/clips/{cid}")
def delete_clip(jid: str, cid: str) -> dict[str, Any]:
    job = jobs.get(jid) if re.fullmatch(r"[\w\-]{8,60}", jid) else None
    clip = (
        next((item for item in job["clips"] if item.get("id") == cid), None)
        if job
        else None
    )
    if clip is not None and clip.get("status") != "done":
        raise HTTPException(409, "Only finished clips can be deleted from review.")
    scope = sa.and_(
        db.posts.c.user_id == ctx.uid(),
        db.posts.c.job_id == jid,
        db.posts.c.clip_id == cid,
    )
    with db.engine.begin() as conn:
        # Claim pending rows before checking other accounts so approval cannot race deletion.
        removed = conn.execute(
            db.posts.update()
            .where(scope, db.posts.c.state == posting.PENDING_REVIEW)
            .values(state=posting.DELETED, updated_at=time.time())
        )
        if not removed.rowcount:
            raise HTTPException(409, "This clip is no longer waiting for approval.")
        active = conn.execute(
            sa.select(db.posts.c.id)
            .where(
                scope,
                db.posts.c.state.not_in(
                    (posting.DELETED, posting.CANCELLED, posting.FAILED)
                ),
            )
            .limit(1)
        ).first()
        if active is not None:
            raise ContractHTTPError(
                409,
                "DELIVERY_ALREADY_QUEUED",
                "This clip has a scheduled, active or published post and cannot be deleted.",
            )
        if job is not None and clip is not None:
            try:
                account.delete_clip(job["id"], cid)
            except account.Busy as exc:
                raise HTTPException(409, str(exc)) from exc
    return {"jobId": jid, "clipId": cid, "deleted": True}


def _schedule_order(view: str) -> tuple[Any, Any]:
    posts = db.posts.c
    if view == "calendar":
        return sa.literal(0), posts.scheduled_at
    rank = sa.case(
        (posts.state.in_([posting.UPLOADING, posting.PROCESSING]), 0),
        (posts.state.in_([posting.PENDING_REVIEW, posting.FAILED]), 1),
        (posts.state.in_([posting.SCHEDULED, posting.RETRY_WAIT]), 2),
        (posts.state == posting.PUBLISHED, 3),
        else_=4,
    )
    # Reverse publication times so a single ascending cursor covers every group.
    when = sa.case(
        (
            posts.state == posting.PUBLISHED,
            -sa.func.coalesce(posts.posted_at, posts.scheduled_at),
        ),
        else_=posts.scheduled_at,
    )
    return rank, when


def _page_key(rank: Any, when: Any) -> tuple[Any, ...]:
    # SQL comparisons with NULL yield unknown. Put missing times last explicitly.
    return (
        rank,
        sa.case((when.is_(None), 1), else_=0),
        sa.func.coalesce(when, 0),
        db.posts.c.id,
    )


@router.get("/api/schedule")
def list_schedule(
    from_time: str | None = Query(default=None, alias="from"),
    to_time: str | None = Query(default=None, alias="to"),
    limit: int = 100,
    cursor: str | None = None,
    view: Literal["calendar", "priority"] = "calendar",
    state: Annotated[list[str] | None, Query()] = None,
) -> dict[str, Any]:
    if limit < 1 or limit > 200:
        raise ContractHTTPError(
            422, "INVALID_LIMIT", "Choose a calendar page size from 1 to 200."
        )
    from_ts = _parse_wire_time(from_time) if from_time is not None else None
    to_ts = _parse_wire_time(to_time) if to_time is not None else None
    if from_ts is not None and to_ts is not None and from_ts >= to_ts:
        raise ContractHTTPError(
            422, "INVALID_RANGE", "The end date must be after the start date."
        )
    uid = ctx.uid()
    conditions: list[Any] = [
        db.posts.c.user_id == uid,
        db.posts.c.state != posting.DELETED,
    ]
    if from_ts is not None:
        conditions.append(db.posts.c.scheduled_at >= from_ts)
    if to_ts is not None:
        conditions.append(db.posts.c.scheduled_at < to_ts)
    states = sorted(set(state or []))
    posts = db.posts.c
    totals = (
        sa.select(posts.state, sa.func.count()).where(*conditions).group_by(posts.state)
    )
    if states:
        conditions.append(posts.state.in_(states))
    rank, when = _schedule_order(view)
    key = _page_key(rank, when)
    if cursor:
        current = _read_cursor(cursor, uid, from_ts, to_ts)
        if (
            current.get("view", "calendar") != view
            or current.get("states", []) != states
        ):
            raise ContractHTTPError(
                400, "INVALID_CURSOR", "Refresh the calendar and try again."
            )
        last = current["lastTime"]
        conditions.append(
            sa.tuple_(*key)
            > sa.tuple_(
                current.get("rank", 0), int(last is None), last or 0, current["lastId"]
            )
        )
    with db.engine.connect() as conn:
        counts: dict[str, int] = (
            dict(conn.execute(totals).all()) if view == "priority" else {}
        )
        rows = conn.execute(
            sa.select(db.posts, rank.label("sort_rank"), when.label("sort_time"))
            .where(*conditions)
            .order_by(*key)
            .limit(limit + 1)
        ).all()
    more = len(rows) > limit
    page = rows[:limit]
    return {
        "items": [_delivery_dto(row) for row in page],
        "nextCursor": _schedule_cursor(page[-1], uid, from_ts, to_ts, view, states)
        if more and page
        else None,
        "capabilities": _account_capabilities(),
        **({"counts": counts} if view == "priority" else {}),
    }


@router.post("/api/schedule")
def create_schedule(body: dict[str, Any] = Body(...)) -> Response:
    required = {"jobId", "clipId", "expectedClipVersion", "accountIds", "scheduledFor"}
    if set(body) != required:
        raise ContractHTTPError(
            400, "INVALID_REQUEST", "Choose a clip, accounts, and a scheduled time."
        )
    scheduled_for = _parse_wire_time(body["scheduledFor"])
    if scheduled_for <= time.time():
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Choose a future date and time."
        )
    deliveries, created_count = _queue_clip(
        body, _require_account_ids(body), scheduled_for
    )
    return JSONResponse(
        status_code=201 if created_count else 200,
        content={
            "items": deliveries,
            "createdCount": created_count,
            "replayedCount": len(deliveries) - created_count,
        },
    )


def _queue_clip(
    body: dict[str, Any], account_ids: list[str], scheduled_for: float | None
) -> tuple[list[dict[str, Any]], int]:
    job_id, clip_id = body["jobId"], body["clipId"]
    if not isinstance(job_id, str) or not isinstance(clip_id, str):
        raise ContractHTTPError(400, "INVALID_REQUEST", "Choose a valid clip.")
    job = _job_or_404(job_id)
    clip = _clip_or_404(job, clip_id)
    version = _validate_clip_version(body, clip)
    if clip.get("status") != "done" or clip.get("rejected"):
        raise ContractHTTPError(
            409, "CLIP_NOT_READY", "This clip is not ready to schedule."
        )
    selected = _validate_delivery_accounts(account_ids)
    if scheduled_for is not None:
        _check_schedule_rights(job, clip, selected)
    try:
        results = posting.enqueue_with_results(
            job,
            clip,
            account_ids,
            now=scheduled_for is None,
            scheduled_for=scheduled_for,
        )
    except posting.InvalidSelection as error:
        raise ContractHTTPError(
            422, "INVALID_ACCOUNTS", "Check your selected accounts and try again."
        ) from error
    return _queued_deliveries(results, version), sum(
        bool(item["created"]) for item in results
    )


def _check_schedule_rights(
    job: Any, clip: Any, selected_accounts: list[dict[str, Any]]
) -> None:
    blocked = []
    for account in selected_accounts:  # noqa: F402
        allowed, reason, _veto_until = posting._decide_post_rights(
            job, clip, account, time.time(), manual=True
        )
        if not allowed:
            blocked.append({"accountId": str(account["id"]), "reason": reason})
    if blocked:
        raise ContractHTTPError(
            409,
            "POLICY_BLOCKED",
            "Cannot schedule this clip: "
            + ", ".join(dict.fromkeys(item["reason"] for item in blocked))
            + ".",
            {"accounts": blocked},
        )


@router.post("/api/schedule/batch")
def queue_batch(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Queue in selection order so each clip sees prior outbox decisions."""
    clips = body.get("clips")
    if (
        set(body) != {"clips", "accountIds", "scheduledFor"}
        or not isinstance(clips, list)
        or not 1 <= len(clips) <= 20
        or any(
            not isinstance(item, dict)
            or set(item) != {"jobId", "clipId", "expectedClipVersion"}
            for item in clips
        )
    ):
        raise ContractHTTPError(422, "INVALID_BATCH", "Choose between 1 and 20 clips.")
    account_ids = _require_account_ids(body)
    when = (
        _parse_wire_time(body["scheduledFor"])
        if body["scheduledFor"] is not None
        else None
    )
    if when is not None and when <= time.time():
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Choose a future date and time."
        )
    outcomes: list[dict[str, object]] = []
    for item in clips:
        try:
            deliveries, _ = _queue_clip(item, account_ids, when)
        except (HTTPException, ContractHTTPError) as error:
            outcomes.append({"error": error.detail})
        else:
            outcomes.append({"items": deliveries})
    return {"outcomes": outcomes}


def _owned_delivery_or_404(pid: str) -> Any:
    if not pid.isdigit():
        raise ContractHTTPError(
            404, "RESOURCE_NOT_FOUND", "This delivery was not found."
        )
    with db.engine.connect() as conn:
        row = conn.execute(
            db.posts.select().where(
                sa.and_(
                    db.posts.c.id == int(pid),
                    db.posts.c.user_id == ctx.uid(),
                )
            )
        ).fetchone()
    if row is None:
        raise ContractHTTPError(
            404, "RESOURCE_NOT_FOUND", "This delivery was not found."
        )
    return row


def _delivery_policy_target(
    row: Any,
    allow_below_minimum: bool = False,
) -> tuple[str, float | None]:
    job = _job_or_404(str(row.job_id))
    clip = _clip_or_404(job, str(row.clip_id))
    _validate_clip_version({"expectedClipVersion": int(row.clip_version)}, clip)
    if clip.get("status") != "done" or clip.get("rejected"):
        raise ContractHTTPError(
            409, "CLIP_NOT_READY", "This clip is no longer ready for delivery."
        )
    account = _validate_delivery_accounts([str(row.account_id)])[0]
    allowed, reason, veto_until = posting._decide_post_rights(
        job,
        clip,
        account,
        time.time(),
        allow_below_minimum=allow_below_minimum,
        manual=True,
    )
    if not allowed:
        if reason == "score below minimum" and not allow_below_minimum:
            raise ContractHTTPError(
                409,
                "LOW_SCORE_CONFIRMATION_REQUIRED",
                "This clip is below the minimum score. Confirm once to post it anyway.",
            )
        raise ContractHTTPError(
            409,
            "POLICY_BLOCKED",
            f"Cannot post this clip: {reason}.",
            {"reason": reason},
        )
    return reason, veto_until


def _transition(row: Any, conflict_code: str, **values: Any) -> None:
    # A worker may have claimed the delivery since the initial policy check.
    with db.engine.begin() as conn:
        result = conn.execute(
            db.posts.update()
            .where(
                db.posts.c.id == row.id,
                db.posts.c.user_id == ctx.uid(),
                db.posts.c.state == row.state,
            )
            .values(updated_at=time.time(), **values)
        )
        if result.rowcount != 1:
            raise ContractHTTPError(
                409,
                conflict_code,
                "This delivery changed. Refresh the schedule and try again.",
            )
    posting._mirror_post(row.id)


def _schedule_delivery(
    row: Any,
    conflict_code: str,
    scheduled_at: float,
    veto_until: float | None,
    reason: str,
) -> dict[str, Any]:
    _transition(
        row,
        conflict_code,
        state=posting.SCHEDULED,
        manual=True,
        scheduled_at=scheduled_at,
        veto_until=veto_until,
        decision_reason=reason,
    )
    if row.state == posting.PENDING_REVIEW:
        posting._wake.set()
    return _delivery_dto(_owned_delivery_or_404(str(row.id)))


@router.delete("/api/schedule/{pid}", status_code=204)
def cancel_schedule(pid: str) -> Response:
    row = _owned_delivery_or_404(pid)
    if row.state == posting.CANCELLED:
        return Response(status_code=204)
    if row.state != posting.SCHEDULED:
        raise ContractHTTPError(
            409,
            "POST_NOT_CANCELLABLE",
            "Only deliveries that are still waiting can be cancelled.",
        )
    _transition(row, "POST_NOT_CANCELLABLE", state=posting.CANCELLED)
    return Response(status_code=204)


@router.post("/api/schedule/{pid}/approve")
def approve_schedule(
    pid: str, body: dict[str, Any] = Body(default={})
) -> dict[str, Any]:
    if set(body) - {"allowBelowMinimum"} or not isinstance(
        body.get("allowBelowMinimum", False), bool
    ):
        raise ContractHTTPError(
            400, "INVALID_REQUEST", "Choose whether to post below-minimum clips."
        )
    row = _owned_delivery_or_404(pid)
    if row.state != posting.PENDING_REVIEW:
        raise ContractHTTPError(
            409, "DELIVERY_NOT_APPROVABLE", "This delivery is not waiting for approval."
        )
    reason, veto_until = _delivery_policy_target(
        row, allow_below_minimum=body.get("allowBelowMinimum", False)
    )
    if body.get("allowBelowMinimum", False):
        reason = "approved below minimum"
    now = time.time()
    scheduled_at = max(now, veto_until or now)
    return _schedule_delivery(
        row, "DELIVERY_NOT_APPROVABLE", scheduled_at, veto_until, reason
    )


@router.patch("/api/schedule/{pid}")
def reschedule_delivery(pid: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if set(body) != {"scheduledFor"}:
        raise ContractHTTPError(
            400, "INVALID_REQUEST", "Choose a new scheduled date and time."
        )
    requested_at = _parse_wire_time(body["scheduledFor"])
    now = time.time()
    if requested_at <= now:
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Choose a future date and time."
        )
    row = _owned_delivery_or_404(pid)
    if row.state != posting.SCHEDULED:
        raise ContractHTTPError(
            409, "POST_NOT_RESCHEDULABLE", "Only waiting deliveries can be rescheduled."
        )
    reason, veto_until = _delivery_policy_target(row)
    scheduled_at = max(requested_at, veto_until or requested_at)
    return _schedule_delivery(
        row, "POST_NOT_RESCHEDULABLE", scheduled_at, veto_until, reason
    )


@router.get("/api/autopilot/status")
def autopilot_status() -> dict[str, Any]:
    all_creators = creators.all_creators()
    status_rows: list[dict[str, Any]] = []
    for c in all_creators:
        status_rows.append(
            {
                "creatorId": c["id"],
                "creatorName": c["name"],
                "autopost": c.get("autopost", False),
                "autonomy": c.get("autonomy", 1),
                "accounts": c.get("accounts", []),
                "postMinScore": c.get("post_min_score", 0),
                "dailyCap": c.get("daily_cap", 3),
                "postGapMin": c.get("post_gap_min", 120),
                "vetoWindowS": c.get("veto_window_s", 3600),
            }
        )
    settings_data = accounts.settings()
    return {
        "creators": status_rows,
        "globalPaused": bool(settings_data.get("paused", False)),
    }
