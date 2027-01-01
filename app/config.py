"""All settings come from environment variables (or a .env file next to the project), so the same code runs
on a laptop and on a server. Nothing here is specific to one machine."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    f = ROOT / ".env"
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()
env = os.environ.get


def _env_bool(key: str, default: bool = False) -> bool:
    raw = (env(key) or ("1" if default else "0")).strip().lower()
    return raw in {"1", "true", "yes", "on"}


_kept: dict[Any, Any] = {}


def _keep(key: Any, make: Any, seconds: float = 60) -> Any:
    """Settings read from files (keys, the Google client) are looked at once a minute, not on every request."""
    import time

    got = _kept.get(key)
    if not got or time.time() - got[0] > seconds:
        got = _kept[key] = (time.time(), make())
    return got[1]


def _secret(var: str, file_var: str, pattern: str = r"\S{16,}") -> str:
    """A secret given directly (VAR) or as a path to a file holding it (VAR_FILE)."""
    return cast(
        str,
        _keep(("secret", var, file_var), lambda: _read_secret(var, file_var, pattern)),
    )


def _read_secret(var: str, file_var: str, pattern: str) -> str:
    v = env(var)
    if v:
        return v.strip()
    path = env(file_var)
    if path and Path(path).exists():
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
        m = re.search(pattern, text)
        return m.group(0) if m else text.strip().strip('"')
    return ""


# ---------------------------------------------------------------- where things live
# Everything ClipGrid keeps is in one folder. Which one: CLIPGRID_DATA in .env if it is set; otherwise the folder the
# owner chose in Settings, Storage (kept in storage.json); otherwise "data" inside ClipGrid's own folder.
STORAGE_FILE = Path(env("CLIPGRID_STORAGE_FILE") or ROOT / "storage.json")


def _move_folder(old: Path, new: Path) -> bool:
    """Move everything from the old folder into the new one. Done at start, before anything is open. True when
    nothing is left behind; anything that could not be moved stays where it was and is tried again next start."""
    import shutil

    if not old.is_dir() or old.resolve() == new.resolve():
        return True
    items = list(old.iterdir())
    if items:
        print(
            f"\n  Moving ClipGrid's folder to {new} ({len(items)} things). This is done once and can take a while...",
            flush=True,
        )
    done = True
    for item in items:
        target = new / item.name
        try:
            if target.exists() and item.is_dir():
                for sub in (
                    item.iterdir()
                ):  # the folder is already there (made empty, or half moved): fill it
                    if not (target / sub.name).exists():
                        shutil.move(str(sub), str(target / sub.name))
                if not any(item.iterdir()):
                    item.rmdir()
                else:
                    done = False
            elif not target.exists():
                shutil.move(str(item), str(target))
            else:
                done = False
        except OSError as e:
            print(f"  Could not move {item.name}: {e}", flush=True)
            done = False
    if done:
        try:
            old.rmdir()
        except OSError:
            pass
        print("  Moved.\n", flush=True)
    return done


def _data_folder() -> tuple[Path, str]:
    folder = env("CLIPGRID_DATA")
    if folder:
        return Path(folder), "env"
    try:
        chosen = json.loads(STORAGE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        chosen = {}
    if not chosen.get("path"):
        return ROOT / "data", "default"
    new = Path(chosen["path"])
    try:
        new.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise SystemExit(
            f"\n  ClipGrid's folder is set to {new}, and that can't be reached right now.\n"
            f"  Connect that drive and start ClipGrid again, or delete {STORAGE_FILE} to go back to the\n"
            f"  folder inside ClipGrid (your videos and clips stay where they are).\n"
        ) from None
    if chosen.get("move_from") and _move_folder(Path(chosen["move_from"]), new):
        STORAGE_FILE.write_text(
            json.dumps({"path": str(new)}, indent=1), encoding="utf-8"
        )
    return new, "chosen"


DATA_DIR, DATA_FROM = _data_folder()
USERS_DIR = DATA_DIR / "users"  # users/<user id>/{creators,jobs,accounts}
MODELS_DIR = Path(env("CLIPGRID_MODELS") or DATA_DIR / "models")
TMP_DIR = DATA_DIR / "tmp"
FONTS_DIR = (
    DATA_DIR / "fonts"
)  # caption fonts, copied from app/fonts so every server renders the same
# YouTube already has a word-by-word transcript of most videos. With this on, that is what the AI reads to find the
# clips (seconds instead of transcribing hours), and our own model is run only on the clips themselves.
YT_TRANSCRIPT = env("CLIPGRID_YT_TRANSCRIPT", "1") != "0"
# YouTube often refuses servers in data centres ("sign in to confirm you're not a bot"). Cookies from a signed-in
# YouTube account get past that: an admin pastes them under Settings, Connected apps, and they are kept in this file.
YT_COOKIES = Path(env("CLIPGRID_YT_COOKIES") or DATA_DIR / "youtube-cookies.txt")
# Sites that may ask for a sign-in before yt-dlp can read a video. An admin can paste browser cookies for any of
# them under Settings; each site keeps its own file so cookies never leak between sites.
COOKIE_DOMAINS: dict[str, tuple[str, ...]] = {
    "youtube": ("youtube.com", "youtu.be"),
    "twitch": ("twitch.tv",),
    "kick": ("kick.com",),
    "tiktok": ("tiktok.com",),
    "instagram": ("instagram.com",),
    "facebook": ("facebook.com", "fb.watch"),
    "x": ("x.com", "twitter.com"),
    "rumble": ("rumble.com",),
    "vimeo": ("vimeo.com",),
}
COOKIE_SITES = tuple(COOKIE_DOMAINS)
# Literal filenames, so no user-supplied text ever reaches a path expression.
_COOKIE_FILENAMES: dict[str, str] = {
    "twitch": "twitch-cookies.txt",
    "kick": "kick-cookies.txt",
    "tiktok": "tiktok-cookies.txt",
    "instagram": "instagram-cookies.txt",
    "facebook": "facebook-cookies.txt",
    "x": "x-cookies.txt",
    "rumble": "rumble-cookies.txt",
    "vimeo": "vimeo-cookies.txt",
}


def cookie_path(site: str) -> Path:
    """Return the cookies.txt path for site, keeping the legacy YouTube override."""
    site = (site or "").strip().lower()
    if site not in COOKIE_DOMAINS:
        raise ValueError(f"Unknown cookie site: {site}")
    if site == "youtube":
        return YT_COOKIES
    return DATA_DIR / _COOKIE_FILENAMES[site]


def cookie_site_for(host: str) -> str | None:
    """Return the cookie site whose domain covers host, or None."""
    host = (host or "").lower()
    for site, domains in COOKIE_DOMAINS.items():
        if any(host == d or host.endswith("." + d) for d in domains):
            return site
    return None


# the compact model for processors; a machine with a graphics card sets CLIPGRID_ASR_MODEL to the full-precision one
ASR_MODEL_NAME = env("CLIPGRID_ASR_MODEL", "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8")
ASR_MODEL_DIR = MODELS_DIR / ASR_MODEL_NAME
# Arabic: NVIDIA's FastConformer, converted for ClipGrid with tools/export_arabic_model.py. Downloaded only when asked for.
ASR_MODEL_AR = env("CLIPGRID_ASR_MODEL_AR", "sherpa-onnx-nemo-fastconformer-ar-int8")
# The address names one fixed version of the file (a commit), not "the latest", and the file's fingerprint (SHA-256)
# is checked before it is unpacked, so what is downloaded can't change unless this code changes. A mirror set with
# CLIPGRID_ASR_MODEL_AR_URL must hold the very same file; a different model needs its own CLIPGRID_ASR_MODEL_AR_SHA256.
ASR_MODEL_AR_URL = env("CLIPGRID_ASR_MODEL_AR_URL") or (
    "https://huggingface.co/madwezza/clipgrid-arabic-speech/resolve/"
    f"3ae1fba562d68ce5299ea32659e5973cf464e034/{ASR_MODEL_AR}.tar.bz2"
)
ASR_MODEL_AR_SHA256 = (
    (
        env("CLIPGRID_ASR_MODEL_AR_SHA256")
        or "033ac7d886b3a4f04f66f3b8959456d7f4aa28ad4dae9da96a9cc716448efff9"
    )
    .strip()
    .lower()
)
# Hindi, Urdu and Nepali: AI4Bharat's IndicConformer hybrid models, converted for ClipGrid with
# tools/export_indic_model.py. Downloaded only when asked for. The download address is a mirror the
# publisher sets with CLIPGRID_ASR_MODEL_{HI,UR,NE}_URL; empty here until an archive exists.
ASR_MODEL_HI = env("CLIPGRID_ASR_MODEL_HI", "sherpa-onnx-nemo-indicconformer-hi-int8")
ASR_MODEL_HI_URL = env("CLIPGRID_ASR_MODEL_HI_URL", "")
ASR_MODEL_HI_SHA256 = (env("CLIPGRID_ASR_MODEL_HI_SHA256") or "").strip().lower()
ASR_MODEL_UR = env("CLIPGRID_ASR_MODEL_UR", "sherpa-onnx-nemo-indicconformer-ur-int8")
ASR_MODEL_UR_URL = env("CLIPGRID_ASR_MODEL_UR_URL", "")
ASR_MODEL_UR_SHA256 = (env("CLIPGRID_ASR_MODEL_UR_SHA256") or "").strip().lower()
ASR_MODEL_NE = env("CLIPGRID_ASR_MODEL_NE", "sherpa-onnx-nemo-indicconformer-ne-int8")
ASR_MODEL_NE_URL = env("CLIPGRID_ASR_MODEL_NE_URL", "")
ASR_MODEL_NE_SHA256 = (env("CLIPGRID_ASR_MODEL_NE_SHA256") or "").strip().lower()
DATABASE_URL = (
    env("DATABASE_URL") or f"sqlite:///{(DATA_DIR / 'clipgrid.db').as_posix()}"
)
# The example .env ships POSTGRES_PASSWORD=change-me. A database reachable by anyone
# behind a guessable password is worse than a server that refuses to start.
if not DATABASE_URL.startswith("sqlite") and "change-me" in DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL still uses the example password 'change-me'. "
        "Set a strong password in .env before starting the server."
    )
# Commercials and "be right back" screens are stitched into streams. A clip taken from one is worthless, so those
# seconds can be found and left out. It is off by default: it reads the whole video once, which is not free, and
# a video that is meant to be still must not lose its clips. CLIPGRID_SKIP_STATIC=1 turns it on.
# The threshold is the mean luma difference between frames: under it, nothing moved.
SKIP_STATIC = env("CLIPGRID_SKIP_STATIC", "0") == "1"
HQ_SOURCE = env("CLIPGRID_HQ_SOURCE", "0") == "1"
STATIC_THRESHOLD = float(env("CLIPGRID_STATIC_THRESHOLD", "0.4"))
STATIC_MIN_SECONDS = float(env("CLIPGRID_STATIC_MIN_SECONDS", "6"))
# How long one AI answer may take on a live stream. It is short on purpose: while the AI thinks, the
# recording carries on, so a slow answer costs a check, not the stream.
CLIP_SCORE_FLOOR = 40
LIVE_AI_TIMEOUT = float(env("CLIPGRID_LIVE_AI_TIMEOUT", "45"))

for d in (USERS_DIR, MODELS_DIR, TMP_DIR, FONTS_DIR):
    d.mkdir(parents=True, exist_ok=True)


def user_dir(uid: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_]{6,40}", uid or ""):
        raise ValueError("bad user id")
    return USERS_DIR / uid


# ---------------------------------------------------------------- the site
HOST = env("CLIPGRID_HOST", "127.0.0.1")
PORT = int(env("CLIPGRID_PORT") or "8090")
PUBLIC_URL = (env("CLIPGRID_PUBLIC_URL") or f"http://127.0.0.1:{PORT}").rstrip(
    "/"
)  # e.g. https://clipgrid.com
HTTPS = PUBLIC_URL.startswith("https://")
SESSION_DAYS = int(env("CLIPGRID_SESSION_DAYS", "30"))
# Accounts are off by default: ClipGrid opens straight into the dashboard, with no sign-in, which is what you want
# on your own computer. On a server that other people can reach, set CLIPGRID_ACCOUNTS=1: everyone then signs up
# and signs in, and each person only sees their own videos.
ACCOUNTS = env("CLIPGRID_ACCOUNTS", "0") == "1"
# The two buttons along the top of the dashboard: the project's code, and where to follow its maker (feedback goes
# there too). Set either to an empty value to hide that button, or point them at your own pages in a fork.
REPO_URL = env("CLIPGRID_REPO_URL", "https://github.com/aashish-po/clipgrid").strip()
FOLLOW_URL = env(
    "CLIPGRID_FOLLOW_URL", "https://www.instagram.com/aa_shish_007_/"
).strip()

# ---------------------------------------------------------------- limits (per user, and for the whole server)
# Your own ClipGrid has no limits unless you set them: 0 (the default) means "none" for every limit below. The
# machine still protects itself: new work waits while the processor, memory or disk are nearly full (load.py).
_NONE = (
    10**7
)  # what "no limit" becomes: far beyond anything real, and still a plain number


def _limit(name: str, default: str = "0") -> float:
    v = float(env(name) or default)
    return _NONE if v <= 0 else v


MAX_UPLOAD_MB = int(
    _limit("CLIPGRID_MAX_UPLOAD_MB")
)  # the largest video file someone may upload
# A big file is sent in pieces of this size and joined here, because web servers and CDNs in front of the app
# refuse very large single requests (Cloudflare stops at 100 MB).
UPLOAD_PART_MB = max(5, int(env("CLIPGRID_UPLOAD_PART_MB", "40")))
# The most videos that may ever run at once. How many actually run is decided by how busy the machine is (load.py).
JOB_WORKERS = int(env("CLIPGRID_JOB_WORKERS") or max(2, os.cpu_count() or 4))
# Shared per-process stage ceilings, independent of the number of video jobs.
DOWNLOAD_WORKERS = max(1, int(env("CLIPGRID_DOWNLOAD_WORKERS", "2")))
RENDER_WORKERS = max(1, int(env("CLIPGRID_RENDER_WORKERS", "1")))
MAX_ACTIVE_JOBS_PER_USER = int(
    _limit("CLIPGRID_MAX_JOBS_PER_USER", "5")
)  # videos sent and worked on at once
# How long a cross-process job lease survives before a crashed worker's slot is
# reclaimed. FFmpeg/sherpa-onnx runs should finish well within this on one box.
JOB_LEASE_SECONDS = int(_limit("CLIPGRID_JOB_LEASE_SECONDS", "1800"))
MAX_LIVE_TOTAL = int(
    env("CLIPGRID_MAX_LIVE") or max(4, 2 * (os.cpu_count() or 4))
)  # ceiling; real load decides below it
MAX_LIVE_PER_USER = int(
    _limit("CLIPGRID_MAX_LIVE_PER_USER")
)  # streams one person records at once
MAX_VIDEO_HOURS = _limit(
    "CLIPGRID_MAX_VIDEO_HOURS"
)  # longest video (or chosen part of one) that is processed
MAX_LIVE_HOURS = _limit(
    "CLIPGRID_MAX_LIVE_HOURS"
)  # a recording stops by itself after this long
MAX_USER_GB = _limit("CLIPGRID_MAX_USER_GB")  # disk space one account may fill
MAX_CREATORS = int(_limit("CLIPGRID_MAX_CREATORS"))  # creators one account may add
ALLOWED_SITES = tuple(
    s.strip().lower()
    for s in env(
        "CLIPGRID_ALLOWED_SITES",
        "youtube.com,youtu.be,twitch.tv,kick.com,tiktok.com,"
        "instagram.com,facebook.com,fb.watch,x.com,twitter.com,rumble.com,vimeo.com",
    ).split(",")
    if s.strip()
)

# ---------------------------------------------------------------- ingestion adapters
# Enabled source kinds, comma-separated. Default: the four yt-dlp/upload kinds.
# Provider kinds (drive,vimeo,zoom,dropbox,loom,riverside,frameio,public_mp4) are opt-in.
INGEST_SOURCES: tuple[str, ...] = tuple(
    s.strip().lower()
    for s in (env("CLIPGRID_INGEST_SOURCES") or "youtube,twitch,kick,upload").split(",")
    if s.strip()
)
# Public MP4 URLs are allowed only when this opt-in flag is 1.
INGEST_ALLOW_PUBLIC_MP4 = _env_bool("CLIPGRID_INGEST_ALLOW_PUBLIC_MP4", False)
# Per-source cap in GB; 0 = unlimited.
INGEST_MAX_GB_PER_SOURCE = float(env("CLIPGRID_INGEST_MAX_GB_PER_SOURCE", "10") or "10")

# ---------------------------------------------------------------- Live now and Campaigns
# Both pages are on by default. They can be switched off per deployment, because a service they read from
# being unavailable must never take the rest of the dashboard down with it.
DISCOVER = env("CLIPGRID_DISCOVER", "1") != "0"
CAMPAIGNS = env("CLIPGRID_CAMPAIGNS", "1") != "0"
# V2 write/submission, auto-submit, and webhook ledger surfaces can be dark-launched behind this flag.
CAMPAIGNS_V2 = env("CLIPGRID_CAMPAIGNS_V2", "0") == "1"
# Optional API keys for curated campaign stream/VOD lookups (falls back to public endpoints when unset).
YOUTUBE_API_KEY = env("YOUTUBE_API_KEY", "").strip()
TWITCH_CLIENT_ID = env("TWITCH_CLIENT_ID", "").strip()
TWITCH_CLIENT_SECRET = env("TWITCH_CLIENT_SECRET", "").strip()
CAMPAIGN_WEBHOOK_SECRET = env("CLIPGRID_CAMPAIGN_WEBHOOK_SECRET", "").strip()
# When set, campaign webhooks are verified with Svix signing (svix-id/svix-timestamp/svix-signature)
# using this endpoint secret, instead of the plain shared-secret header. Both sign with HMAC-SHA256.
SVIX_WEBHOOK_SECRET = env("CLIPGRID_SVIX_WEBHOOK_SECRET", "").strip()
SVIX_WEBHOOK_TOLERANCE_SEC = max(
    0, int(env("CLIPGRID_SVIX_WEBHOOK_TOLERANCE_SEC", "300"))
)
# ---------------------------------------------------------------- public API v1
# Master switch: 0 = the /api/v1 router is not mounted at all.
API = env("CLIPGRID_API", "0") == "1"
API_V1_PREFIX = (env("CLIPGRID_API_V1_PREFIX") or "/api/v1").rstrip("/")
# 1 exposes /api/v1/openapi.json and the docs route.
API_DOCS = env("CLIPGRID_API_DOCS", "0") == "1"
MCP = env("CLIPGRID_MCP", "0") == "1"
MCP_COMMIT = (env("CLIPGRID_MCP_COMMIT") or "ide").strip().lower()
MCP_TOOLS = (env("CLIPGRID_MCP_TOOLS") or "read").strip().lower()
MCP_MAX_CREDITS_DEFAULT = max(0, int(env("CLIPGRID_MCP_MAX_CREDITS_DEFAULT", "0")))
MCP_APPROVAL = (env("CLIPGRID_MCP_APPROVAL") or "always").strip().lower()
MCP_HOLD_TTL_S = max(1, int(env("CLIPGRID_MCP_HOLD_TTL_S", "900")))
API_KEY_MAX_PER_USER = max(1, int(env("CLIPGRID_API_KEY_MAX_PER_USER", "25")))
# 0 = no expiry.
API_KEY_DEFAULT_TTL_DAYS = max(0, int(env("CLIPGRID_API_KEY_DEFAULT_TTL_DAYS", "0")))
# Per-key request rate per minute; 0 = unlimited.
API_RATE_PER_MIN = max(0, int(env("CLIPGRID_API_RATE_PER_MIN", "30")))
# Monthly credit cap; 0 = unlimited (current behaviour).
API_CREDIT_CAP_MONTHLY = max(0, int(env("CLIPGRID_API_CREDIT_CAP_MONTHLY", "0")))
# In-flight jobs per key.
API_CONCURRENCY = max(0, int(env("CLIPGRID_API_CONCURRENCY", "2")))
API_IDEMPOTENCY_TTL_H = max(1, int(env("CLIPGRID_API_IDEMPOTENCY_TTL_H", "24")))
# Outbound webhook delivery.
API_WEBHOOKS = env("CLIPGRID_API_WEBHOOKS", "0") == "1"
API_WEBHOOK_RETRIES = max(0, int(env("CLIPGRID_API_WEBHOOK_RETRIES", "3")))
API_WEBHOOK_TOLERANCE_S = max(0, int(env("CLIPGRID_API_WEBHOOK_TOLERANCE_S", "300")))


def api_key_pepper() -> str:
    return _secret(
        "CLIPGRID_API_KEY_PEPPER", "CLIPGRID_API_KEY_PEPPER_FILE", r"\S{16,}"
    )


# The largest logo a campaign may upload. The Gate allows this much (plus a little for the multipart
# envelope) through for a campaign logo; every other request stays at its normal cap.
MAX_LOGO_MB = max(1, min(26, int(env("CLIPGRID_MAX_LOGO_MB", "8"))))
# Largest direct clip upload for a campaign submission.
MAX_CLIP_MB = max(1, min(500, int(env("CLIPGRID_MAX_CLIP_MB", "100"))))
# Read Live now and Campaigns from snapshot files in this folder instead of the internet. Used by the
# test suite and by an offline demo. Unset (the default) means "ask the real services".
_fixtures = env("CLIPGRID_FIXTURES")
FIXTURES: Path | None
if _fixtures is not None:
    FIXTURES = Path(_fixtures)
else:
    FIXTURES = None

# ---------------------------------------------------------------- AI (bring your own key: see app/ai.py)
# These are the starting values. Whatever is saved from the dashboard (Settings, AI) is used instead.
AI_PROVIDER = (
    env("CLIPGRID_AI_PROVIDER", "gemini").strip().lower()
)  # gemini, openai, xai, groq, openrouter, anthropic, ollama, custom
AI_MODELS = [
    m.strip() for m in env("CLIPGRID_AI_MODELS", "").split(",") if m.strip()
]  # tried in this order
AI_PROTOCOL = env("CLIPGRID_AI_PROTOCOL", "openai_chat").strip().lower()
AI_BASE_URL = env("CLIPGRID_AI_BASE_URL", "").rstrip(
    "/"
)  # only for "custom", or to override a provider's address


def ai_key() -> str:
    return _secret("CLIPGRID_AI_KEY", "CLIPGRID_AI_KEY_FILE", r"\S{8,}")


# ---------------------------------------------------------------- account emails (see mailer.py)
SMTP_HOST = env("CLIPGRID_SMTP_HOST", "")
SMTP_PORT = int(env("CLIPGRID_SMTP_PORT", "587"))
SMTP_USER = env("CLIPGRID_SMTP_USER", "")
MAIL_FROM = env("CLIPGRID_MAIL_FROM", "")
CONTACT_EMAIL = env("CLIPGRID_CONTACT_EMAIL", "")
LEGAL_NAME = env(
    "CLIPGRID_LEGAL_NAME", ""
)  # the business that runs ClipGrid, for the legal pages
LEGAL_COUNTRY = env("CLIPGRID_LEGAL_COUNTRY", "")  # whose law applies, for the terms
# Set to 1 on a public site with email set up: password sign-ups must then confirm their address before clipping.
VERIFY_EMAIL = env("CLIPGRID_VERIFY_EMAIL", "0") == "1"

# Test-only: the throwaway test server runs many requests from one address in a single
# minute, which would trip the per-user rate limit. Set to 1 (only by the test runner,
# only in local mode) to turn the rate limiter off. Off by default, so real servers and
# the accounts-mode tests keep the limiter on.
THROTTLE_OFF = env("CLIPGRID_TEST_NO_THROTTLE", "0") == "1"


def smtp_password() -> str:
    return _secret("CLIPGRID_SMTP_PASSWORD", "CLIPGRID_SMTP_PASSWORD_FILE", r"\S{4,}")


# ---------------------------------------------------------------- Google (sign in with Google, and connecting YouTube)
def google_client() -> tuple[Any, ...]:
    """(client id, client secret). Either GOOGLE_CLIENT_ID/SECRET, or GOOGLE_CLIENT_FILE = the JSON Google lets you download."""
    return cast("tuple[Any, ...]", _keep("google", _read_google_client))


def _read_google_client() -> tuple[Any, ...]:
    cid = env("GOOGLE_CLIENT_ID")
    secret = env("GOOGLE_CLIENT_SECRET")
    if cid and secret:
        return cid.strip(), secret.strip()
    path = env("GOOGLE_CLIENT_FILE")
    if path and Path(path).exists():
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            ui = data.get("ui") or data.get("installed") or {}
            return ui.get("client_id", ""), ui.get("client_secret", "")
        except ValueError:
            pass
    return "", ""


# ---------------------------------------------------------------- GitHub (Sign in with GitHub)
def github_client() -> tuple[Any, ...]:
    """(client id, client secret). GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET."""
    return cast("tuple[Any, ...]", _keep("github", _read_github_client))


def _read_github_client() -> tuple[Any, ...]:
    cid = env("GITHUB_CLIENT_ID")
    secret = env("GITHUB_CLIENT_SECRET")
    if cid and secret:
        return cid.strip(), secret.strip()
    return "", ""


# ---------------------------------------------------------------- Apple (Sign in with Apple)
def apple_client() -> tuple[Any, ...]:
    """(client id, team id). APPLE_CLIENT_ID / APPLE_TEAM_ID. Apple private keys are handled separately."""
    return cast("tuple[Any, ...]", _keep("apple", _read_apple_client))


def _read_apple_client() -> tuple[Any, ...]:
    cid = env("APPLE_CLIENT_ID")
    team = env("APPLE_TEAM_ID")
    if cid and team:
        return cid.strip(), team.strip()
    return "", ""


TIDY = env("CLIPGRID_TIDY", "0") == "1"
KEEP_SOURCE = env("CLIPGRID_KEEP_SOURCE", "1") == "1"
MAX_SOURCE_HEIGHT = int(env("CLIPGRID_MAX_SOURCE_HEIGHT", "2160"))
OUT_W, OUT_H, _unused_out_fps = 1080, 1920, 30

# ---------------------------------------------------------------- scoring & AI budgets
# The named weight set for app/scoring (only "default" exists; a change needs an eval delta).
SCORING_WEIGHTS = (env("CLIPGRID_SCORING_WEIGHTS") or "default").strip()
# The self-contained boundary check is on unless explicitly switched off.
SCORING_SELF_CONTAINED = env("CLIPGRID_SCORING_SELF_CONTAINED", "1").strip() not in (
    "0",
    "false",
    "no",
)
# Seconds: one boundary tolerance for both the check and the MSR metric.
SCORING_BOUNDARY_TOL = float(env("CLIPGRID_SCORING_BOUNDARY_TOL", "0.15"))
# Token budgets for optional AI work: per video and per user per day. 0 = unlimited.
AI_VIDEO_BUDGET_TOKENS = max(0, int(env("CLIPGRID_AI_VIDEO_BUDGET_TOKENS", "0") or 0))
AI_DAY_BUDGET_TOKENS = max(0, int(env("CLIPGRID_AI_DAY_BUDGET_TOKENS", "0") or 0))

# ---------------------------------------------------------------- review & quorum (plan 04 UN-06/UN-07)
# 0 = no vision review calls, single-channel behaviour.
VISION_REVIEW = env("CLIPGRID_VISION_REVIEW", "0") == "1"
# Hard floor: below this coverage the review cannot pass, whatever the model said.
REVIEW_COVERAGE_MIN = float(env("CLIPGRID_REVIEW_COVERAGE_MIN", "0.90"))
# Frames per second in the pass-2 close check (0.5 = 2 s per frame).
REVIEW_CLOSE_RATE = float(env("CLIPGRID_REVIEW_CLOSE_RATE", "0.5"))
# Candidates reviewed per video-hour: the structural cost cap.
REVIEW_MAX_CANDIDATES = max(1, int(env("CLIPGRID_REVIEW_MAX_CANDIDATES", "40")))
# Quorum: 1 = any single channel (today's behaviour); N = N channels must agree.
# "transcript+1" = the transcript plus any one other channel.
QUORUM = (env("CLIPGRID_QUORUM", "1") or "1").strip().lower()
# Fewer available channels than this -> degrade to today's decision, do not vote.
QUORUM_MIN_CHANNELS = max(1, int(env("CLIPGRID_QUORUM_MIN_CHANNELS", "2")))

# ---------------------------------------------------------------- audio events & frames (plan 04 UN-04/UN-05)
# Audio events are off by default: 0 = no events, scoring behaves as today.
AUDIO_EVENTS = env("CLIPGRID_AUDIO_EVENTS", "0") == "1"
AUDIO_EVENTS_MODEL = env("CLIPGRID_AUDIO_EVENTS_MODEL", "yamnet").strip().lower()
# Two consecutive seconds at or above onset start an event; one second below offset ends it.
AUDIO_EVENTS_ONSET = float(env("CLIPGRID_AUDIO_EVENTS_ONSET", "0.30"))
AUDIO_EVENTS_OFFSET = float(env("CLIPGRID_AUDIO_EVENTS_OFFSET", "0.25"))
# Contact sheets are off by default: 0 = none, and no ffmpeg runs.
FRAMES = env("CLIPGRID_FRAMES", "0") == "1"
FRAMES_MAX = max(20, int(env("CLIPGRID_FRAMES_MAX", "100")))  # frames per review set
FRAMES_RATE_MIN = float(env("CLIPGRID_FRAMES_RATE_MIN", "0.5"))
FRAMES_RATE_MAX = float(env("CLIPGRID_FRAMES_RATE_MAX", "4.0"))
FRAMES_TILE = env(
    "CLIPGRID_FRAMES_TILE", "320x180"
).strip()  # cell size; grid is fixed 4x5
# YAMNet's audio event classifier: a plain .onnx file, not a tar.bz2 speech archive.
YAMNET_NAME = "yamnet"
YAMNET_URL = env("CLIPGRID_YAMNET_URL") or (
    "https://huggingface.co/zeropointnine/yamnet-onnx/resolve/main/yamnet.onnx"
)
YAMNET_SHA256 = (
    (
        env("CLIPGRID_YAMNET_SHA256")
        or "1510041dce24a2e9e84ec546807ac408ae496da6d1ed41bc3ccba649623f8e19"
    )
    .strip()
    .lower()
)

# ---------------------------------------------------------------- presentation (captions, aspects, brand)
# 0 = today's render path exactly; 1 = profiles, style catalogue, keyword rules.
PRESENTATION_V2 = env("CLIPGRID_PRESENTATION_V2", "0") == "1"
# Default output profile, and the list offered to the UI. 9:16 is today's shape.
ASPECT_DEFAULT = (env("CLIPGRID_ASPECT", "9:16") or "9:16").strip()
ASPECTS = tuple(
    a.strip()
    for a in (env("CLIPGRID_ASPECTS", "9:16") or "9:16").split(",")
    if a.strip()
)
# Zoom cap basis: source upscale factor allowed at zoom 1.
ASPECT_MAX_UPSCALE = max(1.0, float(env("CLIPGRID_ASPECT_MAX_UPSCALE", "2.0")))
# builtin = the three shipped looks only; extended = the full style catalogue.
CAPTION_STYLES = (env("CLIPGRID_CAPTION_STYLES", "builtin") or "builtin").strip()
CAPTION_STYLE_DIR = (env("CLIPGRID_CAPTION_STYLE_DIR", "") or "").strip()
CAPTION_MODE = (env("CLIPGRID_CAPTION_MODE", "auto") or "auto").strip()
# Legacy grouping defaults; a style's own per/mode fields win when present.
CAPTION_GROUP_WORDS = max(1, int(env("CLIPGRID_CAPTION_GROUP_WORDS", "3")))
CAPTION_GROUP_CHARS = max(6, int(env("CLIPGRID_CAPTION_GROUP_CHARS", "16")))
CAPTION_GROUP_GAP_S = max(0.05, float(env("CLIPGRID_CAPTION_GROUP_GAP_S", "0.45")))
# Keyword highlighting is off by default: only the caller's highlight_words apply.
KEYWORD_HIGHLIGHT = env("CLIPGRID_KEYWORD_HIGHLIGHT", "0") == "1"
SPEAKER_COLOURS = env("CLIPGRID_SPEAKER_COLOURS", "0") == "1"
EMOJI = env("CLIPGRID_EMOJI", "0") == "1"
EMOJI_DIR = (env("CLIPGRID_EMOJI_DIR", "") or "").strip()
INTRO_MAX_S = max(0.0, float(env("CLIPGRID_INTRO_MAX_S", "3")))
OVERLAY_DIR = (env("CLIPGRID_OVERLAY_DIR", "") or "").strip()
TRANSITION_DEFAULT = (env("CLIPGRID_TRANSITION_DEFAULT", "cut") or "cut").strip()
SPEED_MIN = max(0.1, float(env("CLIPGRID_SPEED_MIN", "0.25")))
SPEED_MAX = min(8.0, float(env("CLIPGRID_SPEED_MAX", "4.0")))
LUT = env("CLIPGRID_LUT", "0") == "1"
LUT_DIR = (env("CLIPGRID_LUT_DIR", "") or "").strip()
COVER_VARIANTS = max(1, int(env("CLIPGRID_COVER_VARIANTS", "1")))
BRAND_KIT = env("CLIPGRID_BRAND_KIT", "0") == "1"
# Base-render cache: 1 = reuse the cut/camera pass across caption edits.
RENDER_BASE_CACHE = env("CLIPGRID_RENDER_BASE_CACHE", "1") == "1"
BASE_CACHE_GB = max(0.0, float(env("CLIPGRID_BASE_CACHE_GB", "8")))
BASE_CRF = max(10, min(30, int(env("CLIPGRID_BASE_CRF", "16"))))


# ---------------------------------------------------------------- editing model (immutable timeline, versions, agent)
# 0 = today's PATCH-only path; 1 = timeline document + versions + history.
EDIT_V2 = env("CLIPGRID_EDIT_V2", "0") == "1"
# Natural language -> operations planner.
EDIT_PLANNER = env("CLIPGRID_EDIT_PLANNER", "1") == "1"
# One repair round on invalid ops; 0 = fail on first error.
EDIT_REPAIR = env("CLIPGRID_EDIT_REPAIR", "1") == "1"
# Hard cap per message; more is refused, not truncated.
EDIT_MAX_OPS = max(1, int(env("CLIPGRID_EDIT_MAX_OPS", "12")))
# Empty = first of ai.models().
EDIT_MODEL = (env("CLIPGRID_EDIT_MODEL") or "").strip()
# Dry-run budget guard; exceeding it fails closed.
EDIT_DRYRUN_TIMEOUT_MS = max(50, int(env("CLIPGRID_EDIT_DRYRUN_TIMEOUT_MS", "500")))
# Destructive ops need a matching intent in the user's own message. 0 only for tests.
EDIT_INTENT_STRICT = env("CLIPGRID_EDIT_INTENT_STRICT", "1") == "1"
# Chat surface over the same operations.
EDIT_CHAT = env("CLIPGRID_EDIT_CHAT", "0") == "1"
# Retained versions per clip (first, last and posts-referenced always kept).
CLIP_VERSIONS = max(3, int(env("CLIPGRID_CLIP_VERSIONS", "20")))

# ------------------------------------------------------------------------------
# Distribution & Interop
# ------------------------------------------------------------------------------
PUBLISH_ADAPTERS = tuple(
    s.strip().lower()
    for s in (env("CLIPGRID_PUBLISH_ADAPTERS") or "youtube,instagram,tiktok").split(",")
    if s.strip()
)
PUBLISH_MODE_DEFAULT = (env("CLIPGRID_PUBLISH_MODE_DEFAULT") or "auto").strip().lower()
PUBLISH_HANDLE_S = int(env("CLIPGRID_PUBLISH_HANDLE_S") or "30")
PUBLISH_HANDLE_MAX_S = int(env("CLIPGRID_PUBLISH_HANDLE_MAX_S") or "120")
PUBLISH_KEEP_DRAFT_DEFAULT = _env_bool("CLIPGRID_PUBLISH_KEEP_DRAFT_DEFAULT", True)
PUBLISH_X_BUDGET_USD = float(env("CLIPGRID_PUBLISH_X_BUDGET_USD") or "0")

LIVE_GATEWAY = (env("CLIPGRID_LIVE_GATEWAY") or "off").strip().lower()
LIVE_RTMP_PORT = int(env("CLIPGRID_LIVE_RTMP_PORT") or "1936")
LIVE_SRT_PORT = int(env("CLIPGRID_LIVE_SRT_PORT") or "8890")

INTEROP_OTIO = _env_bool("CLIPGRID_INTEROP_OTIO", True)
INTEROP_PREMIERE_XML = _env_bool("CLIPGRID_INTEROP_PREMIERE_XML", True)
INTEROP_FCPXML = _env_bool("CLIPGRID_INTEROP_FCPXML", False)
SUBTITLE_SIDECAR = _env_bool("CLIPGRID_SUBTITLE_SIDECAR", False)
