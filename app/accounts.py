"""Manages connected social accounts and personal settings per user."""

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from . import config, ctx
from .publish import registry as _publish_registry

logger = logging.getLogger(__name__)

_lock = threading.RLock()
_states: dict[
    str, tuple[str, float, str]
] = {}  # one-time values for the connect redirects: state -> (user id, when, platform)
SETTING_DEFAULTS: dict[str, Any] = {
    "discord_webhook": "",
    "custom_webhook": "",
    "telegram_token": "",
    "telegram_chat": "",
    "whatsapp_token": "",
    "whatsapp_phone_id": "",
    "whatsapp_number": "",
    "sms_sid": "",
    "sms_token": "",
    "sms_from": "",
    "sms_number": "",
    "paused": False,
    "digest_hour": 8,
    "last_digest": "",
    "tour_done": False,
    "webhook_url": "",
    "webhook_events": ["clip.created", "job.completed"],
}
SECRET_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "refresh_token",
        "client_secret",
        "api_key",
        "secret",
        "token",
        "discord_webhook",
        "custom_webhook",
        "telegram_token",
        "whatsapp_token",
        "sms_sid",
        "sms_token",
        "webhook_url",
    }
)

YT_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
IG = "https://graph.instagram.com"
IG_UPLOAD = "https://rupload.facebook.com/ig-api-upload/v21.0"
IG_GRAPH = "https://graph.facebook.com/v27.0"
TT = "https://open.tiktokapis.com/v2"
TT_SCOPES = "user.info.basic,video.publish"
X_SCOPES = "tweet.read tweet.write users.read media.write offline.access"
LI_SCOPES = "openid profile w_member_social"
MAX_ACCOUNTS_PER_PLATFORM = 5

# Derive PLATFORM_NAMES and APP_FOR from the publish adapter registry.
_DISPLAY = {
    "youtube": "YouTube",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "facebook": "Facebook",
    "x": "X",
    "linkedin": "LinkedIn",
}
_APP_MAP = {
    "youtube": "google",
    "instagram": "instagram",
    "tiktok": "tiktok",
    "x": "x",
    "linkedin": "linkedin",
    "facebook": "facebook",
}
_PUBLISH_ADAPTERS = _publish_registry.all()
PLATFORM_NAMES = {p: _DISPLAY.get(p, p.title()) for p in _PUBLISH_ADAPTERS}
APP_FOR = {p: _APP_MAP.get(p, p) for p in _PUBLISH_ADAPTERS}


def _dir() -> Path:
    d = config.user_dir(ctx.uid()) / "accounts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read(name: str, default: Any) -> Any:
    f = _dir() / name
    if not f.exists():
        return default
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return default


def _write(name: str, data: Any) -> None:
    with _lock:
        d = _dir()
        tmp = d / (name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        try:
            tmp.chmod(0o600)  # these hold posting tokens: readable by the app only
        except OSError as exc:
            logger.warning("Could not set secure permissions on %s: %s", tmp, exc)
        tmp.replace(d / name)
        if name == "settings.json":
            _settings_mem[ctx.uid()] = {**SETTING_DEFAULTS, **data}
    ctx.bump()


# ------------------------------------------------------------------ the server's apps with each platform
# name -> (what the platform calls the id, what it calls the secret, .env names for both)
APPS = {
    "google": (
        "Client ID",
        "Client secret",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
    ),
    "instagram": (
        "Instagram app ID",
        "Instagram app secret",
        "CLIPGRID_IG_APP_ID",
        "CLIPGRID_IG_APP_SECRET",
    ),
    "tiktok": (
        "Client key",
        "Client secret",
        "CLIPGRID_TIKTOK_CLIENT_KEY",
        "CLIPGRID_TIKTOK_CLIENT_SECRET",
    ),
    "x": (
        "Client ID",
        "Client secret",
        "CLIPGRID_X_CLIENT_ID",
        "CLIPGRID_X_CLIENT_SECRET",
    ),
    "linkedin": (
        "Client ID",
        "Client secret",
        "CLIPGRID_LINKEDIN_CLIENT_ID",
        "CLIPGRID_LINKEDIN_CLIENT_SECRET",
    ),
    "facebook": (
        "Facebook app ID",
        "Facebook app secret",
        "CLIPGRID_FB_APP_ID",
        "CLIPGRID_FB_SECRET",
    ),
}
_apps_seen: dict[str, Any] = {"at": None, "data": {}}


def _apps_file() -> Path:
    return config.DATA_DIR / "apps.json"


def _apps_saved() -> dict[str, Any]:
    f = _apps_file()
    try:
        at: int | None = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _apps_seen["at"] != at:
        try:
            data = json.loads(f.read_text(encoding="utf-8")) if at else {}
        except (OSError, ValueError):
            data = {}
        _apps_seen.update(at=at, data=data if isinstance(data, dict) else {})
    saved: dict[str, Any] = _apps_seen["data"]
    return saved


def app_keys(name: str) -> tuple[str, str]:
    """(id, secret) of the server's app with this platform: what the dashboard saved, or else .env."""
    saved = _apps_saved().get(name) or {}
    if saved.get("id") and saved.get("secret"):
        return str(saved["id"]), str(saved["secret"])
    if name == "google":
        return config.google_client()
    _l1, _l2, id_env, secret_env = APPS[name]
    return (config.env(id_env) or "").strip(), (config.env(secret_env) or "").strip()


def instagram_login_config_id() -> str:
    saved = _apps_saved().get("instagram") or {}
    return str(
        saved.get("login_config_id") or config.env("CLIPGRID_IG_LOGIN_CONFIG_ID") or ""
    ).strip()


def can_connect(platform: str) -> bool:
    if platform not in APP_FOR:
        return False
    ready = all(app_keys(APP_FOR[platform]))
    if platform == "instagram":
        return (
            ready
            and bool(instagram_login_config_id())
            and config.PUBLIC_URL.startswith("https://")
        )
    return ready


def redirect_for(platform: str) -> str:
    return f"{config.PUBLIC_URL}/oauth/{platform}/callback"


def apps_public() -> dict[str, dict[str, Any]]:
    """For the setup panel: whether each app is set, never its secret."""
    out: dict[str, dict[str, Any]] = {}
    for platform, name in APP_FOR.items():
        cid, secret = app_keys(name)
        login_config_id = instagram_login_config_id() if platform == "instagram" else ""
        out[platform] = {
            "ready": bool(
                cid and secret and (platform != "instagram" or login_config_id)
            ),
            "id_label": APPS[name][0],
            "secret_label": APPS[name][1],
            "id_hint": cid[:6] + "…" if len(cid) > 10 else cid,
            "login_config_id_hint": (
                login_config_id[:6] + "…"
                if len(login_config_id) > 10
                else login_config_id
            ),
            "redirect": redirect_for(platform),
            "https": config.PUBLIC_URL.startswith("https://"),
            "from_dashboard": bool((_apps_saved().get(name) or {}).get("id")),
        }
    return out


def save_app(
    platform: str, cid: str, secret: str, login_config_id: str = ""
) -> dict[str, dict[str, Any]]:
    """Save platform credentials. Blank values keep existing settings."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    name = APP_FOR[platform]
    cid, secret = str(cid or "").strip()[:200], str(secret or "").strip()[:300]
    login_config_id = str(login_config_id or "").strip()[:200]
    old = _apps_saved().get(name) or {}
    if not cid and not secret:
        raise ValueError(f"Paste the {APPS[name][0]} and {APPS[name][1]}.")
    cid = cid or str(old.get("id", ""))  # only a new secret typed: keep the saved id
    if not re.fullmatch(r"[\w.\-]{4,200}", cid):
        raise ValueError(f"Paste the {APPS[name][0]} exactly as the platform shows it.")
    if not secret and old.get("id") == cid:
        secret = str(old.get("secret") or "")
    if not secret:
        raise ValueError(f"Paste the {APPS[name][1]} too.")
    if platform == "instagram":
        login_config_id = login_config_id or instagram_login_config_id()
        if not login_config_id:
            raise ValueError("Paste the Facebook Login for Business configuration ID.")
        if not re.fullmatch(r"\d{4,200}", login_config_id):
            raise ValueError(
                "Paste the numeric configuration ID from Meta for Developers."
            )
    with _lock:
        data = dict(_apps_saved())
        data[name] = {"id": cid, "secret": secret}
        if platform == "instagram":
            data[name]["login_config_id"] = login_config_id
        tmp = _apps_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError as exc:
            logger.warning("Could not set secure permissions on %s: %s", tmp, exc)
        tmp.replace(_apps_file())
        _apps_seen["at"] = None
    return apps_public()


_x_verifiers: dict[str, str] = {}


def _new_state(platform: str) -> str:
    state = secrets.token_urlsafe(16)
    with _lock:
        for k in [k for k, v in list(_states.items()) if time.time() - v[1] > 900]:
            _states.pop(k, None)
            _instagram_choices.pop(k, None)
            _x_verifiers.pop(k, None)
        _states[state] = (ctx.uid(), time.time(), platform)
    return state


def _take_state(state: str, platform: str) -> None:
    with _lock:
        got = _states.get(state)
        if (
            not got
            or got[0] != ctx.uid()
            or got[2] != platform
            or time.time() - got[1] > 900
        ):
            raise ValueError("This sign-in has expired. Press Connect again.")
        del _states[state]


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    return verifier, challenge


def connect_url(platform: str) -> str:
    """Where the Connect button sends the browser: the platform's own sign-in page."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    if platform == "instagram" and not config.PUBLIC_URL.startswith("https://"):
        raise ValueError(
            "Instagram requires an HTTPS public URL. Set CLIPGRID_PUBLIC_URL to your HTTPS domain or tunnel."
        )
    if not can_connect(platform):
        raise ValueError(
            f"Connecting {PLATFORM_NAMES[platform]} isn't set up on this server yet."
        )
    cid, _ = app_keys(APP_FOR[platform])
    state, redirect = _new_state(platform), redirect_for(platform)
    if platform == "youtube":
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(
            {
                "client_id": cid,
                "redirect_uri": redirect,
                "response_type": "code",
                "scope": YT_SCOPES,
                "access_type": "offline",
                "prompt": "select_account consent",
                "state": state,
            }
        )
    if platform == "instagram":
        return "https://www.facebook.com/v27.0/dialog/oauth?" + urlencode(
            {
                "client_id": cid,
                "redirect_uri": redirect,
                "response_type": "code",
                "config_id": instagram_login_config_id(),
                "override_default_response_type": "true",
                "state": state,
            }
        )
    if platform == "tiktok":
        return "https://www.tiktok.com/v2/auth/authorize/?" + urlencode(
            {
                "client_key": cid,
                "redirect_uri": redirect,
                "response_type": "code",
                "scope": TT_SCOPES,
                "disable_auto_auth": "1",
                "state": state,
            }
        )
    if platform == "x":
        verifier, challenge = _pkce_pair()
        with _lock:
            _x_verifiers[state] = verifier
        return "https://x.com/i/oauth2/authorize?" + urlencode(
            {
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": redirect,
                "scope": X_SCOPES,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    if platform == "linkedin":
        scopes = (config.env("CLIPGRID_LINKEDIN_SCOPES") or LI_SCOPES).strip()
        return "https://www.linkedin.com/oauth/v2/authorization?" + urlencode(
            {
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": redirect,
                "scope": scopes,
                "state": state,
            }
        )
    raise ValueError(
        f"Connecting {PLATFORM_NAMES.get(platform, platform)} is not supported."
    )


def _x_finish(code: str, state: str) -> dict[str, Any]:
    with _lock:
        verifier = _x_verifiers.pop(state, "")
    cid, secret = app_keys("x")
    auth_header = base64.b64encode(f"{cid}:{secret}".encode()).decode("ascii")
    data = {
        "code": code,
        "grant_type": "authorization_code",
        "client_id": cid,
        "redirect_uri": redirect_for("x"),
        "code_verifier": verifier,
    }
    tok: dict[str, Any] = _check(
        httpx.post(
            "https://api.x.com/2/oauth2/token",
            data=data,
            headers={"Authorization": f"Basic {auth_header}"},
            timeout=30,
        ),
        "X sign-in",
    ).json()
    access_token = str(tok.get("access_token") or "").strip()
    if not access_token:
        raise ValueError("X did not return an access token.")
    me: dict[str, Any] = _check(
        httpx.get(
            "https://api.x.com/2/users/me",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30,
        ),
        "Reading the X account",
    ).json()
    user = me.get("data") if isinstance(me, dict) else {}
    uid = str((user or {}).get("id") or "").strip()
    username = str(
        (user or {}).get("username") or (user or {}).get("name") or uid
    ).strip()
    if not uid:
        raise ValueError("X did not return a user ID.")
    acc: dict[str, Any] = {
        "id": f"x_{uid}",
        "platform": "x",
        "name": f"@{username}"
        if username and not username.startswith("@")
        else username,
        "added": time.time(),
        "external_id": uid,
        "access_token": access_token,
        "refresh_token": str(tok.get("refresh_token") or ""),
        "expires": time.time() + int(tok.get("expires_in", 7200)) - 60,
        "scopes": str(tok.get("scope") or X_SCOPES).split(),
    }
    _put(acc)
    return acc


def _linkedin_finish(code: str) -> dict[str, Any]:
    cid, secret = app_keys("linkedin")
    tok: dict[str, Any] = _check(
        httpx.post(
            "https://www.linkedin.com/oauth/v2/accessToken",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_for("linkedin"),
                "client_id": cid,
                "client_secret": secret,
            },
            timeout=30,
        ),
        "LinkedIn sign-in",
    ).json()
    access_token = str(tok.get("access_token") or "").strip()
    if not access_token:
        raise ValueError("LinkedIn did not return an access token.")
    me: dict[str, Any] = _check(
        httpx.get(
            "https://api.linkedin.com/v2/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=30,
        ),
        "Reading the LinkedIn profile",
    ).json()
    member_id = str(me.get("sub") or "").strip()
    if not member_id:
        raise ValueError("LinkedIn did not return a member ID.")
    display_name = str(me.get("name") or me.get("email") or member_id).strip()
    raw_scope = str(
        tok.get("scope") or config.env("CLIPGRID_LINKEDIN_SCOPES") or LI_SCOPES
    )
    scopes = [s.strip() for s in raw_scope.replace(",", " ").split() if s.strip()]
    acc: dict[str, Any] = {
        "id": f"li_{member_id}",
        "platform": "linkedin",
        "name": display_name,
        "added": time.time(),
        "member_id": member_id,
        "author_urn": f"urn:li:person:{member_id}",
        "target_type": "member",
        "access_token": access_token,
        "refresh_token": str(tok.get("refresh_token") or ""),
        "expires": time.time() + int(tok.get("expires_in", 3600)) - 60,
        "scopes": scopes,
    }
    _put(acc)
    return acc


def connect_finish(platform: str, code: str, state: str) -> dict[str, Any]:
    _take_state(state, platform)
    code = (code or "").split("#")[0]  # Instagram adds "#_" to the code
    if not code:
        raise ValueError("The platform did not send a sign-in code. Try again.")
    if platform == "x":
        return _x_finish(code, state)
    handlers = {
        "youtube": _youtube_finish,
        "instagram": _instagram_finish,
        "tiktok": _tiktok_finish,
        "linkedin": _linkedin_finish,
    }
    if platform not in handlers:
        raise ValueError(
            f"Connecting {PLATFORM_NAMES.get(platform, platform)} is not supported."
        )
    return handlers[platform](code)


# ------------------------------------------------------------------ links the platforms can fetch a clip from
# Instagram takes a video by address, not as an upload. Each address works for one clip, for one hour, and is
# signed, so it cannot be guessed or changed to reach anything else.
def _link_key() -> bytes:
    f = config.DATA_DIR / "link.key"
    if not f.exists():
        with _lock:
            if not f.exists():
                tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
                tmp.write_bytes(secrets.token_bytes(32))
                try:
                    tmp.chmod(0o600)
                except OSError as exc:
                    logger.warning(
                        "Could not set secure permissions on %s: %s", tmp, exc
                    )
                os.replace(tmp, f)
    return f.read_bytes()


def clip_link(job_id: str, file_name: str, seconds: int = 3600) -> str:
    body = json.dumps(
        [ctx.uid(), job_id, file_name, int(time.time() + seconds)],
        separators=(",", ":"),
    ).encode()
    b = base64.urlsafe_b64encode(body).decode().rstrip("=")
    sig = (
        base64.urlsafe_b64encode(
            hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]
        )
        .decode()
        .rstrip("=")
    )
    return f"{config.PUBLIC_URL}/pub/{b}.{sig}.mp4"


def read_clip_link(token: str) -> tuple[str, str, str] | None:
    """(user id, job id, file name) for a valid, unexpired link, else None."""
    try:
        b, sig = token.split(".")
        want = (
            base64.urlsafe_b64encode(
                hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]
            )
            .decode()
            .rstrip("=")
        )
        if not hmac.compare_digest(sig, want):
            return None
        uid, job_id, name, until = json.loads(
            base64.urlsafe_b64decode(b + "=" * (-len(b) % 4))
        )
        if time.time() > until or not re.fullmatch(r"[\w\-]+\.mp4", name):
            return None
        return str(uid), str(job_id), str(name)
    except (ValueError, TypeError):
        return None


# ------------------------------------------------------------------ settings
_settings_mem: dict[str, dict[str, Any]] = {}


def settings() -> dict[str, Any]:
    u = ctx.uid()
    if u not in _settings_mem:
        _settings_mem[u] = {**SETTING_DEFAULTS, **_read("settings.json", {})}
    return dict(_settings_mem[u])


def webhook_url_is_internal(v: str) -> bool:
    """True if *v* literally names an internal destination (no DNS lookup):
    a private/reserved/loopback/link-local IP, localhost, an intranet suffix,
    or a single-label hostname (e.g. ``http://nas/hook``)."""
    host = (urlparse(v).hostname or "").lower().rstrip(".")
    if not host:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        from .ai_security import is_private_or_reserved_ip

        return is_private_or_reserved_ip(host)
    return (
        host == "localhost"
        or host.endswith((".localhost", ".local", ".internal"))
        or "." not in host
    )


def _validate_public_webhook_url(v: str) -> None:
    """Reject webhook URLs pointing at internal destinations before persistence.

    The settings route is per-user, not admin-only, so any signed-in user
    could otherwise store e.g. ``http://127.0.0.1:8765/...`` or the cloud
    metadata address and have the server POST to it (SSRF). Also resolves
    the hostname so a public name that resolves to a private address (or
    fails to resolve at all) is rejected fail-closed.
    """
    if webhook_url_is_internal(v):
        raise ValueError("Webhook URL must point to a public host")
    host = (urlparse(v).hostname or "").lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
        return  # public IP literal: already checked above
    except ValueError:
        pass
    from .ai_security import (
        SSRFSecurityError,
        is_private_or_reserved_ip,
        resolve_hostname,
    )

    try:
        records = resolve_hostname(host)
    except SSRFSecurityError as exc:
        raise ValueError("Webhook URL host cannot be resolved") from exc
    if any(is_private_or_reserved_ip(addr) for addr, _family in records):
        raise ValueError("Webhook URL must point to a public host")


def save_settings(patch: Mapping[str, Any]) -> dict[str, Any]:
    with _lock:
        s = settings()
        for k, v in patch.items():
            if k not in SETTING_DEFAULTS:
                continue
            if k in ("paused", "tour_done"):
                v = bool(v)
            elif k == "digest_hour":
                v = max(0, min(23, int(v)))
            elif k == "webhook_events":
                if not isinstance(v, list):
                    raise ValueError("Webhook events must be a list.")
                v = [str(e).strip()[:100] for e in v if str(e).strip()][:20]
            else:
                v = str(v).strip()[:300]
                if (
                    k in ("discord_webhook", "custom_webhook", "webhook_url")
                    and v
                    and not re.match(r"^https?://[^\s]+$", v, re.IGNORECASE)
                ):
                    raise ValueError("Webhook URL must start with http:// or https://")
                if k in ("discord_webhook", "custom_webhook", "webhook_url") and v:
                    _validate_public_webhook_url(v)
                if k in SECRET_KEYS and v == "" and k != "webhook_url":
                    continue  # blank means "keep what is saved" (webhook_url clears explicitly)
            s[k] = v
        _write("settings.json", s)
        return s


def public_settings() -> dict[str, Any]:
    s = settings()
    return {k: (bool(v) if k in SECRET_KEYS else v) for k, v in s.items()}


# ------------------------------------------------------------------ accounts
def _all() -> list[dict[str, Any]]:
    raw = _read("accounts.json", [])
    return [
        a for a in raw if isinstance(a, dict) and a.get("platform") in PLATFORM_NAMES
    ]


def get(aid: str) -> dict[str, Any] | None:
    return next((a for a in _all() if a["id"] == aid), None)


def list_accounts() -> list[dict[str, Any]]:
    return [
        {
            "id": a["id"],
            "platform": a["platform"],
            "label": PLATFORM_NAMES[a["platform"]],
            "name": a["name"],
            "added": a["added"],
            "detail": a.get("detail", ""),
        }
        for a in _all()
    ]


@contextmanager
def _editing_accounts() -> Iterator[list[dict[str, Any]]]:
    # Lock a stable file because the JSON itself is replaced on each write.
    with _lock, (_dir() / "accounts.lock").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        path = _dir() / "accounts.json"
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            rows = []
        except ValueError as exc:
            raise ValueError(
                "Could not read saved accounts. No changes were made."
            ) from exc
        if not isinstance(rows, list) or not all(isinstance(a, dict) for a in rows):
            raise ValueError("Could not read saved accounts. No changes were made.")
        yield rows


def _put(acc: dict[str, Any], *, previous: dict[str, Any] | None = None) -> None:
    platform, aid = acc["platform"], acc["id"]
    if platform not in PLATFORM_NAMES or not aid:
        raise ValueError("Unknown publishing account.")
    with _editing_accounts() as rows:
        old = next((a for a in rows if a.get("id") == aid), None)
        if previous is not None and old != previous:
            # A refresh started before a disconnect or a newer sign-in.
            return
        if old is not None:
            if old.get("platform") != platform:
                raise ValueError("That account ID belongs to another platform.")
            acc["added"] = old.get("added", acc["added"])
            rows[rows.index(old)] = acc
        else:
            ids = {a.get("id") for a in rows if a.get("platform") == platform}
            if len(ids) >= MAX_ACCOUNTS_PER_PLATFORM:
                raise ValueError(
                    f"You can connect up to {MAX_ACCOUNTS_PER_PLATFORM} {PLATFORM_NAMES[platform]} accounts. "
                    "Disconnect one before adding another, or reconnect an existing account."
                )
            rows.append(acc)
        _write("accounts.json", rows)


def remove(aid: str) -> bool:
    with _editing_accounts() as rows:
        rest = [
            a
            for a in rows
            if a.get("id") != aid or a.get("platform") not in PLATFORM_NAMES
        ]
        if len(rest) == len(rows):
            return False
        _write("accounts.json", rest)
        return True


def account_ready(acc: dict[str, Any] | None) -> tuple[bool, str]:
    """Check if an account has valid tokens and can publish.

    Returns (ready, reason). If ready is False, reason explains why.
    """
    if not acc:
        return False, "Account not found."
    if acc.get("status") == "needs_reauth":
        return False, "Reconnect this account before publishing."

    platform = acc.get("platform")
    if platform == "youtube":
        # YouTube uses access_token + refresh_token; access_token must be present,
        # refresh_token is needed for auto-refresh when expired.
        if not acc.get("access_token") or not acc.get("refresh_token"):
            return False, "Reconnect this account before publishing."
        return True, ""
    if platform == "instagram":
        # Instagram uses token (long-lived page/user token). Both auth types use "token".
        if not acc.get("token"):
            return False, "Reconnect this account before publishing."
        # For Facebook Login for Business, need public HTTPS URL
        if acc.get(
            "auth_type"
        ) == "facebook_login_business" and not config.PUBLIC_URL.startswith("https://"):
            return False, "Instagram publishing needs a public HTTPS address."
        return True, ""
    if platform == "tiktok":
        # TikTok uses access_token + refresh_token
        if not acc.get("access_token") or not acc.get("refresh_token"):
            return False, "Reconnect this account before publishing."
        return True, ""
    return False, "Unknown platform."


def _check(r: httpx.Response, what: str) -> httpx.Response:
    if r.status_code >= 400:
        raise RuntimeError(f"{what} failed ({r.status_code}): {r.text[:300]}")
    return r


class TokenRefreshError(RuntimeError):
    """An OAuth access-token refresh failed.

    ``retryable`` tells callers whether to retry later (network blip, 5xx) or
    surface a reconnect prompt to the user (400/401 invalid_grant).
    """

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


def _oauth_error_body(tok: Any) -> str:
    if isinstance(tok, dict):
        err = tok.get("error") or tok.get("error_description") or tok.get("message")
        if isinstance(err, str):
            return err
        if isinstance(err, dict):
            return str(err.get("code") or err.get("message") or "")
    return str(tok)[:200]


def _is_dead_grant(*parts: Any) -> bool:
    """True when a provider says the refresh grant is dead (revoked/expired),
    across the different shapes Google, Meta and TikTok use."""
    text = " ".join(str(p) for p in parts if p is not None).lower()
    return any(
        marker in text
        for marker in ("invalid_grant", "invalid_client", "session expired")
    ) or ("190" in text and "oauth" in text)


def _mark_needs_reauth(acc: dict[str, Any], platform: str) -> None:
    """Record that this account's refresh token is dead and the user must reconnect.

    Persisted in the same locked write as the rest of the account record, so the
    reconnect prompt can be surfaced straight away.
    """
    previous = acc.copy()
    acc["status"] = "needs_reauth"
    acc.pop("access_token", None)
    _put(acc, previous=previous)


# ------------------------------------------------------------------ YouTube
def youtube_ready() -> bool:
    return can_connect("youtube")


def _youtube_finish(code: str) -> dict[str, Any]:
    cid, secret = app_keys("google")
    tok: dict[str, Any] = _check(
        httpx.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": cid,
                "client_secret": secret,
                "redirect_uri": redirect_for("youtube"),
                "grant_type": "authorization_code",
            },
            timeout=30,
        ),
        "Google sign-in",
    ).json()
    if "refresh_token" not in tok:
        raise ValueError(
            "Google did not return a long-lived sign-in. Remove ClipGrid's access in your Google account and connect again."
        )
    ch: dict[str, Any] = _check(
        httpx.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {tok['access_token']}"},
            timeout=30,
        ),
        "Reading the channel",
    ).json()
    if not ch.get("items"):
        raise ValueError(
            "That Google account has no YouTube channel. Create one on YouTube, then connect again."
        )
    if len(ch["items"]) != 1 or ch.get("nextPageToken"):
        raise ValueError("Choose a single channel in YouTube, then connect again.")
    item = ch["items"][0]
    if not item.get("id"):
        raise ValueError("YouTube did not return a channel ID.")
    acc: dict[str, Any] = {
        "id": f"yt_{item['id']}",
        "platform": "youtube",
        "name": item["snippet"]["title"],
        "added": time.time(),
        "refresh_token": tok["refresh_token"],
        "access_token": tok["access_token"],
        "expires": time.time() + tok.get("expires_in", 3600) - 60,
    }
    _put(acc)
    return acc


def _yt_token(acc: dict[str, Any]) -> str:
    if acc.get("expires", 0) > time.time():
        return str(acc["access_token"])
    cid, secret = app_keys("google")
    try:
        r = httpx.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": cid,
                "client_secret": secret,
                "refresh_token": acc["refresh_token"],
                "grant_type": "refresh_token",
            },
            timeout=30,
        )
        try:
            tok: dict[str, Any] = r.json() if r.text else {}
        except ValueError:
            tok = {}
    except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
        # Transient network blip: leave the account alone so a later retry can recover.
        raise TokenRefreshError(
            f"YouTube token refresh timed out: {exc}", retryable=True
        ) from exc
    if r.status_code >= 400:
        body = _oauth_error_body(tok)
        if _is_dead_grant(body):
            # The refresh token is dead (revoked or expired by the provider).
            # Mark the account so the UI surfaces a clear reconnect prompt.
            _mark_needs_reauth(acc, "youtube")
            raise TokenRefreshError(
                f"YouTube refresh token rejected ({r.status_code}): {body}; reconnect the account.",
                retryable=False,
            ) from None
        # 5xx / other 4xx: transient, keep the account as-is for a retry.
        raise TokenRefreshError(
            f"YouTube token refresh failed ({r.status_code}): {r.text[:300]}",
            retryable=True,
        ) from None
    if not isinstance(tok, dict) or "access_token" not in tok:
        raise TokenRefreshError(
            f"YouTube token refresh returned no access token: {r.text[:300]}",
            retryable=True,
        )
    previous = acc.copy()
    acc.update(
        access_token=tok["access_token"],
        expires=time.time() + tok.get("expires_in", 3600) - 60,
    )
    # A successful refresh clears any previous needs_reauth flag.
    acc.pop("status", None)
    _put(acc, previous=previous)
    return str(acc["access_token"])


def youtube_upload(
    acc: dict[str, Any],
    path: Path,
    title: str,
    description: str,
    tags: list[str],
    privacy: str,
) -> tuple[str, str]:
    token = _yt_token(acc)
    mapped_privacy = {"direct": "public", "draft": "private"}.get(
        str(privacy or "").lower(), str(privacy or "private").lower()
    )
    meta = {
        "snippet": {
            "title": re.sub(r"[<>]", "", title)[:100] or "Clip",
            "description": re.sub(r"[<>]", "", description)[:4900],
            "tags": tags[:15],
            "categoryId": "20",
        },
        "status": {
            "privacyStatus": mapped_privacy,
            "selfDeclaredMadeForKids": False,
            "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
            "containsSyntheticMedia": False,
        },
    }
    size = path.stat().st_size
    start = _check(
        httpx.post(
            "https://www.googleapis.com/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": "snippet,status"},
            json=meta,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Upload-Content-Type": "video/mp4",
                "X-Upload-Content-Length": str(size),
            },
            timeout=60,
        ),
        "Starting the YouTube upload",
    )
    with path.open("rb") as f:
        done: dict[str, Any] = _check(
            httpx.put(
                start.headers["Location"],
                content=f.read(),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "video/mp4",
                },
                timeout=900,
            ),
            "Uploading to YouTube",
        ).json()
    return str(done["id"]), f"https://www.youtube.com/shorts/{done['id']}"


def youtube_video_exists(acc: dict[str, Any], video_id: str) -> bool | None:
    """Does the platform still have this video? None means the check could not be made."""
    try:
        r = httpx.get(
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "id", "id": video_id},
            headers={"Authorization": f"Bearer {_yt_token(acc)}"},
            timeout=30,
        )
    except Exception:  # noqa: BLE001 - a failed check must not fail startup
        return None
    if r.status_code != 200:
        return None
    try:
        items = r.json().get("items") or []
    except ValueError:
        return None
    return bool(items)


def youtube_views(acc: dict[str, Any], ids: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in range(0, len(ids), 50):
        r: dict[str, Any] = _check(
            httpx.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "statistics", "id": ",".join(ids[i : i + 50])},
                headers={"Authorization": f"Bearer {_yt_token(acc)}"},
                timeout=30,
            ),
            "Reading YouTube views",
        ).json()
        for it in r.get("items", []):
            out[str(it["id"])] = int(it["statistics"].get("viewCount", 0))
    return out


# ------------------------------------------------------------------ Instagram (Facebook Login for Business)
_instagram_choices: dict[str, dict[str, dict[str, Any]]] = {}


def choose_instagram(state: str, account: str) -> dict[str, Any]:
    with _lock:
        _take_state(state, "instagram_choice")
        acc = _instagram_choices.pop(state, {}).get(account)
    if not acc:
        raise ValueError("Choose an Instagram account offered by Meta. Connect again.")
    _put(acc)
    return acc


def _instagram_finish(code: str) -> dict[str, Any]:
    cid, secret = app_keys("instagram")
    short: dict[str, Any] = _check(
        httpx.get(
            f"{IG_GRAPH}/oauth/access_token",
            params={
                "client_id": cid,
                "client_secret": secret,
                "redirect_uri": redirect_for("instagram"),
                "code": code,
            },
            timeout=30,
        ),
        "Instagram sign-in",
    ).json()
    short_token = str(short.get("access_token") or "")
    if not short_token:
        raise RuntimeError("Meta did not return an Instagram access token.")
    long: dict[str, Any] = _check(
        httpx.get(
            f"{IG_GRAPH}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": cid,
                "client_secret": secret,
                "fb_exchange_token": short_token,
            },
            timeout=30,
        ),
        "Extending the Instagram sign-in",
    ).json()
    user_token = str(long.get("access_token") or short_token)
    pages: dict[str, Any] = _check(
        httpx.get(
            f"{IG_GRAPH}/me/accounts",
            params={
                "fields": "id,name,access_token,instagram_business_account{id,username}",
                "limit": 100,
            },
            headers={"Authorization": f"Bearer {user_token}"},
            timeout=30,
        ),
        "Finding the Instagram account",
    ).json()
    linked: dict[str, dict[str, Any]] = {}
    page_data = pages.get("data")
    for page in page_data if isinstance(page_data, list) else []:
        instagram = page.get("instagram_business_account")
        if isinstance(instagram, dict) and instagram.get("id"):
            acc = _instagram_business_account(instagram, page, user_token)
            linked.setdefault(acc["id"], acc)
    if not linked:
        raise ValueError(
            "No Instagram professional account is linked to a Facebook Page you can access. Link a Creator or Business account to a Page, then connect again."
        )
    if len(linked) > 1:
        with _lock:
            state = _new_state("instagram_choice")
            _instagram_choices[state] = linked
        return {"state": state, "choices": {k: a["name"] for k, a in linked.items()}}
    acc = next(iter(linked.values()))
    _put(acc)
    return acc


def _instagram_business_account(
    instagram: dict[str, Any],
    page: dict[str, Any],
    user_token: str,
) -> dict[str, Any]:
    account_type = str(instagram.get("account_type") or "")
    user_id = str(instagram["id"])
    username = str(instagram.get("username") or user_id)
    acc: dict[str, Any] = {
        "id": f"ig_{user_id}",
        "platform": "instagram",
        "name": "@" + username,
        "added": time.time(),
        "user_id": user_id,
        "token": str(page.get("access_token") or user_token),
        "token_time": time.time(),
        "auth_type": "facebook_login_business",
        "page_id": str(page.get("id") or ""),
        "detail": {
            "BUSINESS": "Business account",
            "MEDIA_CREATOR": "Creator account",
        }.get(account_type.upper(), "Professional account"),
    }
    return acc


def _instagram_save(token: str) -> dict[str, Any]:
    me: dict[str, Any] = _check(
        httpx.get(
            f"{IG}/me",
            params={"fields": "user_id,username,account_type"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        ),
        "Reading the Instagram account",
    ).json()
    kind = str(me.get("account_type") or "")
    if not me.get("user_id"):
        raise ValueError("Instagram did not return an account ID.")
    acc: dict[str, Any] = {
        "id": f"ig_{me['user_id']}",
        "platform": "instagram",
        "name": "@" + str(me["username"]),
        "added": time.time(),
        "user_id": str(me["user_id"]),
        "token": token,
        "token_time": time.time(),
        "auth_type": "instagram_login",
        "detail": {
            "BUSINESS": "Business account",
            "MEDIA_CREATOR": "Creator account",
        }.get(kind.upper(), ""),
    }
    _put(acc)
    return acc


def instagram_add(token: str) -> dict[str, Any]:
    """An account added with a token pasted from the Meta app dashboard (older way; Connect is the normal one)."""
    return _instagram_save(token.strip())


def _ig_token(acc: dict[str, Any]) -> str:
    if acc.get("auth_type") == "facebook_login_business":
        return str(acc["token"])
    if (
        time.time() - acc.get("token_time", 0) > 7 * 86400
    ):  # tokens last 60 days; refresh weekly
        try:
            r: dict[str, Any] = _check(
                httpx.get(
                    f"{IG}/refresh_access_token",
                    params={"grant_type": "ig_refresh_token"},
                    headers={"Authorization": f"Bearer {acc['token']}"},
                    timeout=30,
                ),
                "Refreshing",
            ).json()
            previous = acc.copy()
            acc.update(token=r["access_token"], token_time=time.time())
            _put(acc, previous=previous)
        except Exception as exc:
            if _is_dead_grant(exc):
                _mark_needs_reauth(acc, "instagram")
                raise TokenRefreshError(
                    f"Instagram token refresh rejected: {exc}; reconnect the account.",
                    retryable=False,
                ) from exc
            # Transient blip: keep the current token and try again next week.
            logger.debug("Ignored exception at app/accounts.py:745: %s", exc)
    return str(acc["token"])


def _ig_api(acc: dict[str, Any]) -> str:
    return IG_GRAPH if acc.get("auth_type") == "facebook_login_business" else IG


def instagram_upload(
    acc: dict[str, Any], path: Path, caption: str, job_id: str = ""
) -> tuple[str, str]:
    """A Reel. On a public site Instagram fetches the clip from a one-hour signed link; on a computer it cannot
    reach, the file is sent instead (only possible for some app types)."""
    token = _ig_token(acc)
    auth = {"Authorization": f"Bearer {token}"}
    uid = acc["user_id"]
    api = _ig_api(acc)
    business_login = acc.get("auth_type") == "facebook_login_business"
    if business_login and (not config.PUBLIC_URL.startswith("https://") or not job_id):
        raise ValueError(
            "Instagram publishing needs a public HTTPS URL and a clip job. Set CLIPGRID_PUBLIC_URL to your HTTPS domain or tunnel."
        )
    box: dict[str, Any]
    if config.PUBLIC_URL.startswith("https://") and job_id:
        box = _check(
            httpx.post(
                f"{api}/{uid}/media",
                data={
                    "media_type": "REELS",
                    "video_url": clip_link(job_id, path.name),
                    "caption": caption[:2200],
                    "share_to_feed": "true",
                },
                headers=auth,
                timeout=60,
            ),
            "Starting the Instagram post",
        ).json()
    else:
        box = _check(
            httpx.post(
                f"{api}/{uid}/media",
                data={
                    "media_type": "REELS",
                    "upload_type": "resumable",
                    "caption": caption[:2200],
                    "share_to_feed": "true",
                },
                headers=auth,
                timeout=60,
            ),
            "Starting the Instagram upload",
        ).json()
        with path.open("rb") as f:
            _check(
                httpx.post(
                    f"{IG_UPLOAD}/{box['id']}",
                    content=f.read(),
                    headers={
                        "Authorization": f"OAuth {token}",
                        "offset": "0",
                        "file_size": str(path.stat().st_size),
                    },
                    timeout=900,
                ),
                "Uploading to Instagram (posting from a computer needs a public https address)",
            )
    st: dict[str, Any] = {}
    for _ in range(90):
        st = _check(
            httpx.get(
                f"{api}/{box['id']}",
                params={"fields": "status_code,status"},
                headers=auth,
                timeout=30,
            ),
            "Checking the Instagram upload",
        ).json()
        if st.get("status_code") in ("FINISHED", "PUBLISHED"):
            break
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(
                f"Instagram rejected the video: {st.get('status', st['status_code'])}"
            )
        time.sleep(6)
    else:
        raise RuntimeError("Instagram took too long to process the video.")
    pub: dict[str, Any] = _check(
        httpx.post(
            f"{api}/{uid}/media_publish",
            data={"creation_id": box["id"]},
            headers=auth,
            timeout=60,
        ),
        "Publishing on Instagram",
    ).json()
    link = ""
    try:
        link = str(
            httpx.get(
                f"{api}/{pub['id']}",
                params={"fields": "permalink"},
                headers=auth,
                timeout=30,
            )
            .json()
            .get("permalink", "")
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Ignored exception at app/accounts.py:854: %s", exc)
    return str(pub["id"]), link


def instagram_views(acc: dict[str, Any], media_id: str) -> int | None:
    r = httpx.get(
        f"{_ig_api(acc)}/{media_id}/insights",
        params={"metric": "views"},
        headers={"Authorization": f"Bearer {_ig_token(acc)}"},
        timeout=30,
    )
    if r.status_code != 200:
        return None
    data = r.json().get("data", [])
    return int(data[0]["values"][0]["value"]) if data else None


# ------------------------------------------------------------------ TikTok (Login Kit + Content Posting API)
class TikTokError(RuntimeError):
    """A TikTok API failure, with the platform's own error code attached."""

    def __init__(self, message: str, code: Any) -> None:
        super().__init__(message)
        self.code = code


def _tt(r: httpx.Response, what: str) -> dict[str, Any]:
    """TikTok answers with an "error" object even on success; anything but "ok" is a failure."""
    data: dict[str, Any]
    try:
        parsed = r.json()
        data = parsed if isinstance(parsed, dict) else {}
    except ValueError:
        data = {}
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    if (
        r.status_code >= 400
        or (err and err.get("code") not in (None, "ok"))
        or (isinstance(data.get("error"), str))
    ):
        code = (err or {}).get("code") or data.get("error") or r.status_code
        msg = (
            (err or {}).get("message") or data.get("error_description") or r.text[:200]
        )
        raise TikTokError(f"{what} failed ({code}): {msg}", code)
    return data


def _tt_tokens(form: Mapping[str, Any]) -> dict[str, Any]:
    cid, secret = app_keys("tiktok")
    return _tt(
        httpx.post(
            f"{TT}/oauth/token/",
            data={"client_key": cid, "client_secret": secret, **form},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=30,
        ),
        "TikTok sign-in",
    )


def _tiktok_finish(code: str) -> dict[str, Any]:
    tok = _tt_tokens(
        {
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_for("tiktok"),
        }
    )
    if not tok.get("open_id"):
        raise ValueError("TikTok did not return an account ID.")
    if "video.publish" not in str(tok.get("scope", "")):
        raise ValueError(
            "ClipGrid needs permission to post videos. Connect again and allow posting."
        )
    acc: dict[str, Any] = {
        "id": f"tt_{tok['open_id']}",
        "platform": "tiktok",
        "name": "TikTok account",
        "added": time.time(),
        "open_id": tok["open_id"],
        "access_token": tok["access_token"],
        "refresh_token": tok["refresh_token"],
        "expires": time.time() + int(tok.get("expires_in", 7200)) - 120,
    }
    try:
        info = _tiktok_creator(acc)
        acc["name"] = (
            "@" + str(info["creator_username"])
            if info.get("creator_username")
            else str(info.get("creator_nickname") or acc["name"])
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        logger.warning(
            "Could not fetch TikTok creator profile for open_id=%s: %s",
            acc["open_id"],
            exc,
        )
    _put(acc)
    return acc


def _tt_token(acc: dict[str, Any]) -> str:
    if acc.get("expires", 0) > time.time():
        return str(acc["access_token"])
    try:
        tok = _tt_tokens(
            {"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]}
        )
    except (httpx.TimeoutException, httpx.ConnectError, httpx.NetworkError) as exc:
        # Transient network blip: leave the account alone so a later retry can recover.
        raise TokenRefreshError(
            f"TikTok token refresh timed out: {exc}", retryable=True
        ) from exc
    except TikTokError as exc:
        code = exc.code
        is_fatal = (isinstance(code, int) and code in (400, 401)) or _is_dead_grant(
            code, exc
        )
        if is_fatal:
            _mark_needs_reauth(acc, "tiktok")
            raise TokenRefreshError(
                f"TikTok refresh token rejected ({code}): {exc}; reconnect the account.",
                retryable=False,
            ) from exc
        # 5xx / other 4xx: transient, keep the account as-is for a retry.
        raise TokenRefreshError(
            f"TikTok token refresh failed ({code}): {exc}", retryable=True
        ) from exc
    # every refresh hands out a new refresh token and retires the old one: keep the new one straight away
    if not isinstance(tok, dict) or "access_token" not in tok:
        raise TokenRefreshError(
            f"TikTok token refresh returned no access token: {tok}",
            retryable=True,
        )
    previous = acc.copy()
    acc.update(
        access_token=tok["access_token"],
        refresh_token=tok.get("refresh_token", acc["refresh_token"]),
        expires=time.time() + int(tok.get("expires_in", 7200)) - 120,
    )
    # A successful refresh clears any previous needs_reauth flag.
    acc.pop("status", None)
    _put(acc, previous=previous)
    return str(acc["access_token"])


def _tt_post(
    acc: dict[str, Any], path_: str, body: Mapping[str, Any], what: str
) -> dict[str, Any]:
    raw_data = _tt(
        httpx.post(
            f"{TT}{path_}",
            json=body,
            timeout=60,
            headers={
                "Authorization": f"Bearer {_tt_token(acc)}",
                "Content-Type": "application/json; charset=UTF-8",
            },
        ),
        what,
    ).get("data")
    return raw_data if isinstance(raw_data, dict) else {}


def _tiktok_creator(acc: dict[str, Any]) -> dict[str, Any]:
    return _tt_post(
        acc, "/post/publish/creator_info/query/", {}, "Reading the TikTok account"
    )


# ClipGrid's visibility setting -> what TikTok calls it, best first
TT_PRIVACY = {
    "public": ["PUBLIC_TO_EVERYONE", "FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS"],
    "unlisted": ["MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"],
    "private": ["SELF_ONLY"],
}


def _tt_chunks(size: int) -> tuple[int, int]:
    """(chunk size, how many). Up to 64 MB goes in one piece; bigger files in 10 MB pieces, the last one taking the rest."""
    if size <= 64_000_000:
        return size, 1
    return 10_000_000, (size + 10_000_000 - 1) // 10_000_000


def tiktok_upload(
    acc: dict[str, Any], path: Path, caption: str, privacy: str = "public"
) -> tuple[str, str]:
    info = _tiktok_creator(acc)
    raw_options = info.get("privacy_level_options")
    options: list[str] = (
        [str(o) for o in raw_options]
        if isinstance(raw_options, list) and raw_options
        else ["SELF_ONLY"]
    )
    level = next(
        (p for p in TT_PRIVACY.get(privacy, ["SELF_ONLY"]) if p in options),
        "SELF_ONLY" if "SELF_ONLY" in options else options[0],
    )
    size = path.stat().st_size
    chunk, count = _tt_chunks(size)

    def init(lv: str) -> dict[str, Any]:
        return _tt_post(
            acc,
            "/post/publish/video/init/",
            {
                "post_info": {
                    "title": caption[:2200],
                    "privacy_level": lv,
                    "disable_duet": False,
                    "disable_comment": False,
                    "disable_stitch": False,
                    "video_cover_timestamp_ms": 1000,
                },
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": size,
                    "chunk_size": chunk,
                    "total_chunk_count": count,
                },
            },
            "Starting the TikTok post",
        )

    note = ""
    try:
        box = init(level)
    except RuntimeError as e:
        # A TikTok app that has not passed TikTok's review can only post privately: post privately, and say so.
        if (
            "unaudited" not in str(getattr(e, "code", ""))
            or level == "SELF_ONLY"
            or "SELF_ONLY" not in options
        ):
            raise
        level, note = (
            "SELF_ONLY",
            "Posted as private: this server's TikTok app hasn't passed TikTok's review yet.",
        )
        box = init(level)
    with path.open("rb") as f:
        for n in range(count):
            first = n * chunk
            last = size - 1 if n == count - 1 else first + chunk - 1
            part = f.read(last - first + 1)
            r = httpx.put(
                str(box["upload_url"]),
                content=part,
                timeout=900,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(part)),
                    "Content-Range": f"bytes {first}-{last}/{size}",
                },
            )
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(
                    f"Uploading to TikTok failed ({r.status_code}): {r.text[:200]}"
                )
    st: dict[str, Any] = {}
    for _ in range(120):
        st = _tt_post(
            acc,
            "/post/publish/status/fetch/",
            {"publish_id": box["publish_id"]},
            "Checking the TikTok post",
        )
        if st.get("status") == "PUBLISH_COMPLETE":
            break
        if st.get("status") == "FAILED":
            raise RuntimeError(
                f"TikTok did not publish the video: {st.get('fail_reason') or 'no reason given'}"
            )
        time.sleep(5)
    else:
        raise RuntimeError("TikTok took too long to publish the video.")
    ids = (
        st.get("publicaly_available_post_id")
        or st.get("publicly_available_post_id")
        or []
    )
    user = str(info.get("creator_username") or "")
    url = f"https://www.tiktok.com/@{user}/video/{ids[0]}" if ids and user else ""
    if note:
        previous = acc.copy()
        acc["detail"] = "Posts are private until this server's TikTok app is reviewed"
        _put(acc, previous=previous)
    return str(ids[0]) if ids else str(box["publish_id"]), url
