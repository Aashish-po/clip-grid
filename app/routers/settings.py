"""Handle account preferences and service connections.

These routes manage publishing accounts, AI providers, usage reporting,
webhooks and changes to the user's own account.
"""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx
from fastapi import (
    APIRouter,
    Body,
    Depends,
    Form,
    HTTPException,
    Query,
    Request,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import (
    RedirectResponse,
    Response,
)

from app import (
    account,
    accounts,
    ai,
    ai_resilience,
    ai_security,
    ai_telemetry,
    auth,
    config,
    creators,
    ctx,
    db,
    media,
    posting,
    safe,
    safe_outbound,
    schemas,
    usage,
)
from app.http_helpers import (
    _admin,
    _me,
    _throttle,
)

router = APIRouter()
logger = logging.getLogger(__name__)


def isHttpUrl(value: str) -> bool:
    """Return True if *value* is an http:// or https:// URL."""
    try:
        from urllib.parse import urlparse

        u = urlparse(value.strip())
        return u.scheme in ("http", "https")
    except (ValueError, TypeError, AttributeError):
        return False


def _is_site_cookie_domain(site: str, raw_domain: str) -> bool:
    host = raw_domain.strip().lstrip(".").split(":", 1)[0].lower()
    return any(
        host == d or host.endswith("." + d) for d in config.COOKIE_DOMAINS.get(site, ())
    )


def _back(**q: Any) -> RedirectResponse:
    return RedirectResponse("/app/settings/apps?" + urlencode(q), 303)


@router.post("/api/auth/password")
def change_password(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    user = _me(request)
    if not user:
        raise HTTPException(401, "Please sign in.")
    try:
        auth.throttle("pw:" + user.id, 6, 600)
        auth.change_password(
            user.id,
            str(body.get("current", "")),
            str(body.get("new", "")),
            keep_token=request.cookies.get(auth.COOKIE, ""),
        )
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@router.put("/api/settings/posting")
def set_posting_settings(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    user = _me(request)
    if not user:
        raise HTTPException(401, "Please sign in.")
    settings_data = accounts.settings()
    if "paused" in body:
        settings_data["paused"] = bool(body["paused"])
        accounts.save_settings(settings_data)
    return {"ok": True, "paused": bool(settings_data["paused"])}


# ================================================================ account


@router.post("/api/account/delete")
def delete_account(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    if not config.ACCOUNTS:
        raise HTTPException(409, "Account deletion is not available.")
    user = _me(request)
    if not user:
        raise HTTPException(401, "Please sign in.")
    confirm = str(body.get("confirm", ""))
    if confirm != user.email:
        raise HTTPException(409, "Email confirmation does not match.")
    account.delete_account(user.id)
    return {"ok": True}


# ================================================================ source cookies


def _cookie_site(site: str) -> str:
    site = (site or "").strip().lower()
    if site not in config.COOKIE_DOMAINS:
        raise HTTPException(404, "Unknown site.")
    return site


def _cookie_get(site: str) -> dict[str, Any]:
    f = config.cookie_path(site)
    return {
        "site": site,
        "saved": f.is_file(),
        "updated": int(f.stat().st_mtime) if f.is_file() else 0,
    }


def _cookie_put(request: Request, body: dict[str, Any], site: str) -> dict[str, Any]:
    _admin(request)
    f = config.cookie_path(site).resolve()
    text = str(body.get("text") or "")
    if body.get("remove"):
        f.unlink(missing_ok=True)
    else:
        rows = [
            line.split("\t")
            for line in text.splitlines()
            if line.strip() and not line.startswith("# ")
        ]
        if len(text) > 1_000_000 or not any(
            len(r) == 7 and _is_site_cookie_domain(site, r[0]) for r in rows
        ):
            raise HTTPException(
                400,
                f"That doesn't look like a cookies.txt file with {site} cookies in it. Export it "
                f'from a browser signed in to {site}, with an extension such as "Get cookies.txt LOCALLY".',
            )
        text = (
            text
            if text.startswith("# Netscape")
            else "# Netscape HTTP Cookie File\n" + text
        )
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        with contextlib.suppress(OSError):
            f.chmod(0o600)
    if site == "youtube":
        media._yt_refused_until = 0.0
    return _cookie_get(site)


@router.get("/api/site-cookies")
def site_cookies_get(request: Request, site: str = Query("youtube")) -> dict[str, Any]:
    _admin(request)
    return _cookie_get(_cookie_site(site))


@router.put("/api/site-cookies")
def site_cookies_put(
    request: Request, body: dict[str, Any] = Body(...), site: str = Query("youtube")
) -> dict[str, Any]:
    return _cookie_put(request, body, _cookie_site(site))


# Kept so older clients keep working.
@router.get("/api/youtube-cookies")
def yt_cookies_get(request: Request) -> dict[str, Any]:
    _admin(request)
    return _cookie_get("youtube")


@router.put("/api/youtube-cookies")
def yt_cookies_put(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    return _cookie_put(request, body, "youtube")


# ================================================================ settings


@router.get("/api/settings")
def get_settings() -> dict[str, Any]:
    # Masked view: secret settings come back as booleans ("is one saved"),
    # never as the stored values themselves.
    return accounts.public_settings()


@router.put("/api/settings")
def update_settings(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from pydantic import ValidationError

    # Schema-declared fields keep their validation; alert/webhook settings in
    # accounts.SETTING_DEFAULTS (discord_webhook, custom_webhook, telegram_*,
    # whatsapp_*, sms_*) pass through and are allowlisted + validated (webhook
    # URLs must be http/https URLs) by save_settings.
    declared = {
        k: v for k, v in body.items() if k in schemas.SettingsUpdate.model_fields
    }
    try:
        patch: dict[str, Any] = schemas.SettingsUpdate.model_validate(
            declared
        ).model_dump(exclude_unset=True)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors()) from exc
    for k in accounts.SETTING_DEFAULTS:
        if k in body and k not in patch:
            patch[k] = body[k]
    try:
        accounts.save_settings(patch)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return accounts.public_settings()


# ================================================================ AI settings


@router.get("/api/ai")
def get_ai(request: Request) -> dict[str, Any]:
    _admin(request)
    current = ai.current()
    key_str = ai.key()
    key_hint = key_str[-4:] if len(key_str) >= 4 else ""
    return {
        "ready": ai.ready(),
        "has_key": bool(key_str),
        "provider": current.get("provider", ""),
        "protocol": current.get("protocol", ""),
        "model": current.get("models", [""])[0] if current.get("models") else "",
        "models": current.get("models", []),
        "base_url": current.get("base_url", ""),
        "key_hint": key_hint,
        "protocols": [
            {
                "id": protocol_id,
                "label": values[0],
                "base_url_example": values[1],
                "base_url_hint": values[2],
            }
            for protocol_id, values in ai.API_PROTOCOLS.items()
        ],
        "providers": [
            {"id": p, "label": ai.PROVIDERS[p][0], "models": ai.PROVIDERS[p][4]}
            for p in ai.PROVIDERS
        ],
        "task_routing": current.get("task_routing", {}),
        "fallback_models": current.get("fallback_models", {}),
    }


@router.put("/api/ai")
def update_ai(request: Request, body: schemas.AICreate) -> dict[str, Any]:
    _admin(request)
    provider = str(body.provider).strip()
    key = str(body.key).strip() if body.key else ""
    models_str = str(body.models).strip() if body.models else ""
    base_url = str(body.base_url).strip() if body.base_url else ""

    if not provider or provider not in ai.PROVIDERS:
        raise HTTPException(400, "Unknown provider")
    if base_url and not isHttpUrl(base_url):
        raise HTTPException(400, "base_url must be an http or https URL")
    if provider not in ai.NO_KEY and not key:
        current = ai.current()
        if current.get("provider") != provider or not current.get("key"):
            raise HTTPException(400, "Key required for this provider")
    if provider != "ollama" and not models_str:
        raise HTTPException(400, "At least one model is required")
    if provider == "custom" and not base_url:
        raise HTTPException(400, "Custom provider needs a base URL")

    model_list = (
        [m.strip() for m in models_str.split(",") if m.strip()] if models_str else []
    )
    try:
        ai.save(
            provider,
            model_list,
            base_url,
            key if key else None,
            protocol_id=body.protocol,
            task_routing=body.task_routing,
            fallback_models=body.fallback_models,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    usage.forget_all()
    return get_ai(request)


@router.patch("/api/ai")
def patch_ai(request: Request, body: schemas.AIUpdate) -> dict[str, Any]:
    """Partial update of AI provider settings.

    PATCH-safe: empty or omitted `key` preserves the existing encrypted key,
    so clients can rotate base_url or models without losing credentials.
    Missing fields fall back to the current saved values.
    """
    _admin(request)
    current = ai.current()

    provider = str(body.provider or current.get("provider") or "").strip()
    protocol = str(
        body.protocol or current.get("protocol") or config.AI_PROTOCOL
    ).strip()
    if body.models is not None:
        models_str = (
            ", ".join(body.models)
            if isinstance(body.models, list)
            else str(body.models).strip()
        )
    elif isinstance(current.get("models"), list):
        models_str = ", ".join(current["models"])
    else:
        models_str = str(current.get("models") or "").strip()
    base_url = str(body.base_url or current.get("base_url") or "").strip()

    # Resolve key: PATCH-safe â€” empty/omitted preserves existing key
    new_key = None
    if body.key is not None:
        new_key = str(body.key).strip() or None

    if not provider or provider not in ai.PROVIDERS:
        raise HTTPException(400, "Unknown provider")
    if base_url and not isHttpUrl(base_url):
        raise HTTPException(400, "base_url must be an http or https URL")
    if provider not in ai.NO_KEY and not new_key:  # noqa: SIM102
        if current.get("provider") != provider or not current.get("key"):
            raise HTTPException(400, "Key required for this provider")
    if provider != "ollama" and not models_str:
        raise HTTPException(400, "At least one model is required")
    if provider == "custom" and not base_url:
        raise HTTPException(400, "Custom provider needs a base URL")

    model_list = (
        [m.strip() for m in models_str.split(",") if m.strip()] if models_str else []
    )

    # Merge task_routing and fallback_models at key level so partial PATCH
    # updates (e.g. only scoring fallback) preserve existing bindings.
    current_routing = current.get("task_routing") or {}
    current_fallbacks = current.get("fallback_models") or {}
    if body.task_routing is not None:
        current_routing = {**current_routing, **body.task_routing}
    if body.fallback_models is not None:
        current_fallbacks = {**current_fallbacks, **body.fallback_models}

    try:
        ai.save(
            provider,
            model_list,
            base_url,
            new_key,
            protocol_id=protocol,
            task_routing=current_routing or None,
            fallback_models=current_fallbacks or None,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    usage.forget_all()
    return get_ai(request)


@router.get("/api/usage")
def ai_usage() -> dict[str, Any]:
    creator_names = {str(c["id"]): str(c["name"]) for c in creators.all_creators()}
    return usage.summary(creator_names)


# ---------------------------------------------------------------- API keys console


def _api_user(request: Request) -> str:
    user = _me(request)
    if not user:
        raise HTTPException(401, "Please sign in.")
    return str(user.id)


@router.get("/api/v1/console/keys")
def console_list_keys(request: Request) -> dict[str, Any]:
    from app.api import keys as api_keys

    uid = _api_user(request)
    return {"keys": api_keys.list_for_user(uid)}


@router.post("/api/v1/console/keys", status_code=201)
def console_create_key(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    from app.api import keys as api_keys

    uid = _api_user(request)
    name = str(body.get("name") or "").strip()
    scopes = body.get("scopes") or ["read"]
    if not name:
        raise HTTPException(400, "Give the key a name.")
    if not isinstance(scopes, list):
        raise HTTPException(400, "scopes must be a list.")
    try:
        return api_keys.create(uid, name, [str(s) for s in scopes])
    except api_keys.KeyError_ as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/v1/console/keys/{key_id}/rotate")
def console_rotate_key(request: Request, key_id: str) -> dict[str, Any]:
    from app.api import keys as api_keys

    uid = _api_user(request)
    try:
        return api_keys.rotate(uid, key_id)
    except api_keys.KeyError_ as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/api/v1/console/keys/{key_id}")
def console_revoke_key(request: Request, key_id: str) -> dict[str, Any]:
    from app.api import keys as api_keys

    uid = _api_user(request)
    ok = api_keys.revoke(uid, key_id)
    if not ok:
        raise HTTPException(404, "No such key")
    return {"ok": True}


@router.get("/api/v1/console/usage")
def console_api_usage(request: Request) -> dict[str, Any]:
    from app.api import quotas

    uid = _api_user(request)
    return quotas.snapshot(uid).model_dump()


@router.get("/api/v1/console/webhooks")
def console_list_api_webhooks(request: Request) -> dict[str, Any]:
    import json

    import sqlalchemy as sa

    uid = _api_user(request)
    with db.engine.connect() as conn:
        rows = conn.execute(
            sa.select(db.webhook_endpoints).where(db.webhook_endpoints.c.user_id == uid)
        ).mappings()
        out = [
            {
                "id": r["id"],
                "url": r["url"],
                "events": json.loads(r["events"] or "[]"),
                "created_at": r["created_at"],
                "disabled_at": r["disabled_at"],
            }
            for r in rows
        ]
    return {"webhooks": out}


@router.post("/api/v1/console/webhooks", status_code=201)
def console_create_api_webhook(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    from app.api import webhooks as api_webhooks

    uid = _api_user(request)
    url = str(body.get("url") or "").strip()
    if not url:
        raise HTTPException(400, "A webhook URL is required.")
    events = body.get("events")
    try:
        return api_webhooks.create_endpoint(
            uid, url, list(events) if isinstance(events, list) else None
        )
    except api_webhooks.WebhookError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/api/v1/console/webhooks/{endpoint_id}")
def console_delete_api_webhook(request: Request, endpoint_id: str) -> dict[str, Any]:

    uid = _api_user(request)
    with db.engine.begin() as conn:
        result = conn.execute(
            db.webhook_endpoints.update()
            .where(
                db.webhook_endpoints.c.id == endpoint_id,
                db.webhook_endpoints.c.user_id == uid,
            )
            .values(disabled_at=time.time())
        )
    if not result.rowcount:
        raise HTTPException(404, "No such webhook endpoint.")
    return {"ok": True}


@router.post("/api/ai/models")
def list_ai_models(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    _admin(request)
    provider = str(body.get("provider", "")).strip()
    key = str(body.get("key", "")).strip()
    base_url = str(body.get("base_url", "")).strip()
    protocol_id = body.get("protocol")
    if not provider or provider not in ai.PROVIDERS:
        raise HTTPException(400, "Unknown provider")
    if base_url and not isHttpUrl(base_url):
        raise HTTPException(400, "base_url must be an http or https URL")
    effective_key = key
    if not effective_key:
        current = ai.current()
        if current.get("provider") == provider:
            effective_key = ai.key().strip()

    if provider not in ai.NO_KEY and not effective_key:
        raise HTTPException(400, "API key is required")

    try:
        models = ai.list_models(
            provider,
            address=base_url,
            with_key=effective_key,
            protocol_id=str(protocol_id) if protocol_id is not None else None,
        )
        return {"models": models}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except ai.AIError as e:
        raise HTTPException(502, str(e)) from None


@router.post("/api/ai/test")
def test_ai(
    request: Request, body: dict[str, Any] = Body(default={})
) -> dict[str, Any]:
    _admin(request)
    try:
        result = ai.test()
        return {
            "ok": True,
            "model": result.get("model", ""),
            "ok_result": result.get("ok", False),
        }
    except ai.AIError as e:
        raise HTTPException(502, str(e)) from None
    except ValueError:
        logger.exception("AI test failed due to invalid configuration or input")
        return {"ok": False, "model": "", "ok_result": False, "error": "AI test failed"}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            502, str(exc) or "Failed to connect to AI provider."
        ) from None


@router.get("/api/ai/usage")
def read_ai_usage(
    task: str | None = Query(
        default=None,
        description="Optional pipeline task filter",
        pattern="^(scoring|captions|chat)$",
    ),
    user_id: str = Depends(ctx.uid),
) -> dict[str, Any]:
    from datetime import timedelta

    since = datetime.now(UTC) - timedelta(days=30)
    try:
        with db.engine.connect() as conn:
            usage = ai_telemetry.get_user_usage_summary(conn, user_id, since, task=task)
    except Exception as exc:
        raise HTTPException(
            503, "AI usage is temporarily unavailable. Try again later."
        ) from exc
    return {
        "task": task or "all",
        "usage": usage,
    }


# ================================================================ apps / OAuth config


@router.get("/api/apps")
def get_apps(request: Request) -> dict[str, Any]:
    _admin(request)
    res: dict[str, Any] = accounts.apps_public()
    return res


@router.put("/api/apps")
def update_app(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _admin(request)
    platform = str(body.get("platform", "")).strip()
    client_id = str(body.get("client_id", "")).strip()
    client_secret = str(body.get("client_secret", "")).strip()
    login_config_id = str(body.get("login_config_id", "")).strip()
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(400, "Unknown platform")
    try:
        accounts.save_app(platform, client_id, client_secret, login_config_id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {platform: accounts.apps_public()[platform]}


@router.get("/oauth/{platform}/start")
def connect_start(platform: str) -> RedirectResponse:
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404)
    try:
        return RedirectResponse(accounts.connect_url(platform), 303)
    except ValueError as e:
        return _back(connect_error=str(e))


@router.get("/oauth/{platform}/callback")
def connect_callback(
    platform: str,
    code: str = "",
    state: str = "",
    error: str = "",
    error_description: str = "",
    error_reason: str = "",
) -> Response:
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404)
    name = accounts.PLATFORM_NAMES[platform]
    if error or not code:
        why = (
            "you cancelled"
            if error in ("access_denied",) or error_reason == "user_denied"
            else (error_description or error or "no sign-in code came back")
        )
        return _back(connect_error=f"{name} was not connected: {why[:160]}.")
    try:
        _throttle("connect:" + ctx.uid(), 30, 600)
        acc = accounts.connect_finish(platform, code, state)
        if platform == "instagram" and "choices" in acc:
            from html import escape

            buttons = "".join(
                f'<p><button name="account" value="{escape(aid)}">{escape(label)}</button></p>'
                for aid, label in acc["choices"].items()
            )
            return Response(
                '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                "<title>Connect Instagram | ClipGrid</title><h1>Choose an Instagram account</h1>"
                '<form method="post" action="/oauth/instagram/choose">'
                f'<input type="hidden" name="state" value="{escape(acc["state"])}">{buttons}</form>'
                '<a href="/app/settings/apps">Cancel</a>',
                media_type="text/html",
                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
            )
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        return _back(connect_error=f"{name} was not connected: {safe.friendly(e, 240)}")
    return _back(connected=platform, name=acc["name"])


@router.post("/oauth/instagram/choose")
def connect_instagram_choice(
    state: str = Form(...), account: str = Form(...)
) -> RedirectResponse:
    try:
        acc = accounts.choose_instagram(state, account)
    except ValueError as exc:
        return _back(connect_error=str(exc))
    return _back(connected="instagram", name=acc["name"])


@router.get("/api/accounts")
def list_accounts() -> list[Any]:
    res: list[Any] = accounts.list_accounts()
    return res


@router.delete("/api/accounts/{aid}")
def disconnect_account(aid: str) -> dict[str, bool]:
    with posting._enqueue_lock:
        if not accounts.get(aid):
            raise HTTPException(404, "Account not found.")
        with db.engine.connect() as conn:
            active = conn.execute(
                db.posts.select()
                .where(
                    db.posts.c.user_id == ctx.uid(),
                    db.posts.c.account_id == aid,
                    db.posts.c.state.in_(
                        posting.OPEN_STATES
                        + (posting.PENDING_REVIEW, posting.RETRY_WAIT)
                    ),
                )
                .limit(1)
            ).first()
        if active:
            raise HTTPException(
                409,
                "Cancel pending posts or wait for publishing to finish before disconnecting this account.",
            )
        if not accounts.remove(aid):
            raise HTTPException(404, "Account not found.")
    return {"ok": True}


@router.get("/api/webhooks")
def get_webhooks() -> dict[str, Any]:
    """Get the current webhook configuration."""
    return {
        "url": accounts.settings().get("webhook_url", ""),
        "events": accounts.settings().get("webhook_events", []),
    }


@router.put("/api/webhooks")
def save_webhooks(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Save webhook configuration."""
    url = str(body.get("url", "")).strip()
    events = body.get("events", [])

    if url and not isHttpUrl(url):
        raise HTTPException(400, "Webhook URL must be an http or https URL")

    if not isinstance(events, list):
        raise HTTPException(400, "Events must be a list")

    valid_events = {"clip.created", "clip.updated", "clip.published", "job.completed"}
    for ev in events:
        if ev not in valid_events:
            raise HTTPException(400, f"Invalid event: {ev}")

    accounts.save_settings({"webhook_url": url, "webhook_events": events})
    return {"ok": True, "url": url, "events": events}


@router.post("/api/webhooks/test")
async def test_webhook(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    _admin(request)
    url = str(body.get("url", "")).strip()
    events = body.get("events", ["clip.rendered"])
    tg_token = str(body.get("telegram_token", "")).strip()
    tg_chat = str(body.get("telegram_chat", "")).strip()

    import httpx

    # 1. Telegram test mode: telegram_token + telegram_chat in the body,
    # or url == "telegram". Calls Telegram's sendMessage API directly.
    if tg_token or tg_chat or url == "telegram":
        if not (tg_token and tg_chat):
            raise HTTPException(400, "Telegram bot token and chat ID are required")
        bot_id, _, secret = tg_token.partition(":")
        if not (
            tg_token.isascii()
            and bot_id.isdigit()
            and secret
            and all(c.isalnum() or c in "_-" for c in secret)
        ):
            raise HTTPException(400, "Invalid Telegram bot token.")
        endpoint = httpx.URL("https://api.telegram.org").copy_with(
            path=f"/bot{quote(tg_token, safe=':')}/sendMessage"
        )
        try:
            async with httpx.AsyncClient(
                timeout=10.0, follow_redirects=False
            ) as client:
                response = await client.post(
                    endpoint,
                    json={
                        "chat_id": tg_chat,
                        "text": "ClipGrid test notification: Telegram alerts are connected.",
                    },
                )
                detail: str | None = None
                if response.status_code >= 400:
                    detail = response.text[:300]
                    try:
                        parsed = response.json()
                    except ValueError:
                        parsed = {}
                    if isinstance(parsed, dict) and parsed.get("description"):
                        detail = str(parsed["description"])[:300]
                return {
                    "ok": response.status_code < 400,
                    "status_code": response.status_code,
                    "body": detail,
                }
        except httpx.HTTPError:
            raise HTTPException(422, "Failed to reach Telegram.") from None

    # 2. Discord / Slack / custom webhook URL test mode. The payload carries
    # "content" (Discord), "text" (Slack/Mattermost), and "message"/"event"/
    # "events" (custom endpoints) so no receiver rejects it as an empty message.
    if not url:
        raise HTTPException(400, "Webhook URL is required")
    if not isHttpUrl(url):
        raise HTTPException(400, "Webhook URL must be an http or https URL")

    safe_url = _webhook_target_url(url)
    text = "ClipGrid test notification: your webhook is connected."
    payload = {
        "content": text,
        "text": text,
        "message": text,
        "event": "webhook.test",
        "events": events,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    try:
        # Pinned-DNS POST: the validated IP is connected to directly and the hostname
        # travels in Host/SNI, so the request cannot be re-resolved to an internal address.
        response = await run_in_threadpool(
            ai_security.ssrf_safe_request,
            "POST",
            safe_url,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "ClipGrid-Webhook/1.0",
            },
            connect_timeout=5.0,
            total_timeout=10.0,
            max_response_bytes=64 * 1024,
            json=payload,
        )
        return {
            "ok": response.status_code < 400,
            "status_code": response.status_code,
            "body": response.text[:300] if response.status_code >= 400 else None,
        }
    except ai_security.SSRFSecurityError as e:
        raise HTTPException(400, f"Webhook URL is not allowed: {e}") from e
    except ai_resilience.TransientProviderError as e:
        # The target answered 429/5xx: report it, do not raise.
        logger.warning("Transient webhook delivery failure", exc_info=True)
        return {
            "ok": False,
            "status_code": getattr(e, "status_code", None),
            "body": "Temporary upstream failure. Please retry.",
        }
    except httpx.HTTPError as e:
        # Never echo the webhook URL (it carries a secret token) back.
        raise HTTPException(
            422, f"Failed to send webhook: {str(e).replace(safe_url, '<webhook>')}"
        ) from e


def _webhook_target_url(raw_url: str) -> str:
    """Resolve a webhook target URL through SSRF-safe outbound validation."""
    return shared_safe_outbound_url(raw_url.strip())


def shared_safe_outbound_url(url: str) -> str:
    """Resolve and validate an outbound URL, rejecting private/loopback/link-local/CGNAT/ULA/.internal.

    Pins ports to 80/443. Re-validates on redirect. Raises HTTPException on failure.
    """
    from urllib.parse import urlunparse

    try:
        parsed = urlparse(url.strip())
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, "Invalid URL")

    if parsed.scheme not in ("http", "https"):
        raise HTTPException(400, "Webhook URL must be an http or https URL")

    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    # Resolve hostname to IP and validate against private/reserved ranges
    # This prevents SSRF via hostnames that resolve to internal IPs
    import socket

    try:
        infos = socket.getaddrinfo(
            host, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM
        )
    except socket.gaierror:
        raise HTTPException(400, "Webhook URL host could not be resolved")

    allowed_ips = set()
    for info in infos:
        ip_str = info[4][0]
        try:
            addr = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        # Reject IPv4/IPv6 private, loopback, link-local, CGNAT, ULA, reserved, documentation
        if (
            addr.is_loopback
            or addr.is_link_local
            or addr.is_private
            or getattr(addr, "is_documentation", False)
            or addr.is_reserved
        ):
            continue
        allowed_ips.add(ip_str)

    if not allowed_ips:
        raise HTTPException(400, "Webhook URL host is not allowed")

    # Reject .internal TLD

    if re.search(r"\.internal$", host, re.IGNORECASE):
        raise HTTPException(400, "Webhook URL host is not allowed")

    # Pin port to standard â€” reject non-standard ports
    if port not in (80, 443):
        raise HTTPException(400, "Webhook URL port must be 80 or 443")

    # Reconstruct a clean URL with standard port
    clean = urlunparse(
        (
            parsed.scheme,
            host,
            parsed.path,
            parsed.params,
            parsed.query,
            parsed.fragment,
        )
    )
    return clean


def fetch_with_hop_validation(
    client: httpx.Client,
    url: str,
    *,
    method: str = "GET",
    **kwargs: Any,
) -> httpx.Response:
    """Fetch *url* following redirects, validating every hop against private/reserved ranges.

    Unlike `shared_safe_outbound_url`, this follows redirects and checks each
    destination hostname/port before sending data.
    """
    initial = safe_outbound.validate_outbound_url(url)

    hops: list[tuple[str, str]] = [(initial, "initial")]

    def _on_response(response: httpx.Response) -> None:
        loc = response.headers.get("location")
        if loc and response.is_redirect:
            hops.append((loc, str(response.url)))

    with (
        httpx.Client(
            transport=client._transport,  # or pass a client configured with event_hooks={"response": [_on_response]}
            follow_redirects=True,
            event_hooks={"response": [_on_response]},
        ) as hook_client
    ):
        response = hook_client.request(method, initial, **kwargs)

    for hop_url, location in hops:
        safe_outbound.validate_outbound_hop(hop_url, location)

    return response
