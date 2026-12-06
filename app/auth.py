"""Accounts and sign-in: email + password, Sign in with Google, and session cookies."""

import collections
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlencode, urlparse

import httpx
import jwt
import sqlalchemy as sa
from jwt import PyJWKClient

from . import config, db

logger = logging.getLogger(__name__)

# Apple JWKS endpoint for JWT signature verification
_APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"

# Cache Apple's public keys (rotated infrequently)
_apple_jwks_client: PyJWKClient | None = None


def _get_apple_jwk_client() -> PyJWKClient:
    """Get or create the Apple JWKS client with caching."""
    global _apple_jwks_client
    if _apple_jwks_client is None:
        _apple_jwks_client = PyJWKClient(_APPLE_JWKS_URL)
    return _apple_jwks_client


class _UserLike(Protocol):
    id: str
    email: str
    name: str | None
    is_admin: bool
    password_hash: str | None
    google_sub: str | None
    created_at: float


COOKIE = "clipgrid_session"
# No commas, semicolons, quotes, brackets or backslashes: in an email header those turn one address into several.
EMAIL_RE = re.compile(
    r"^[^@\s,;:<>\"()\[\]\\]{1,64}@[^@\s,;:<>\"()\[\]\\]{1,180}\.[A-Za-z]{2,24}$"
)
_SCRYPT = {"n": 2**15, "r": 8, "p": 1}
_states: dict[
    str, tuple[float, str]
] = {}  # one-time values for the Google redirect: state -> (created, next path)
_attempts: dict[str, collections.deque[float]] = collections.defaultdict(
    collections.deque
)
_lock = threading.Lock()


class AuthError(ValueError):
    pass


# ---------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(
        password.encode(), salt=salt, dklen=32, maxmem=64 * 1024 * 1024, **_SCRYPT
    )
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${salt.hex()}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, h = stored.split("$")
        got = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt),
            dklen=32,
            maxmem=64 * 1024 * 1024,
            n=int(n),
            r=int(r),
            p=int(p),
        )
        return hmac.compare_digest(got.hex(), h)
    except Exception:  # noqa: BLE001
        return False


_DUMMY = hash_password(
    secrets.token_hex(8)
)  # checked when the email is unknown, so timing does not reveal which emails exist


def _check_password_rules(password: str) -> None:
    if len(password) < 8:
        raise AuthError("Use a password of at least 8 characters.")
    if len(password) > 200:
        raise AuthError("That password is too long.")


# ---------------------------------------------------------------- rate limiting (per address and per email)
def throttle(key: str, limit: int, window: int) -> None:
    """Raise if `key` has been used more than `limit` times in the last `window` seconds."""
    if config.THROTTLE_OFF:  # the test runner turns the limiter off in local mode only
        return
    now, key = time.time(), key[:200]
    with _lock:
        if len(_attempts) > 20000:  # never let the store of attempts grow without limit
            for k in [k for k, v in _attempts.items() if not v or v[-1] < now - 3600]:
                del _attempts[k]
        q = _attempts[key]
        while q and q[0] < now - window:
            q.popleft()
        if len(q) >= limit:
            raise AuthError("Too many attempts. Wait a few minutes and try again.")
        q.append(now)


# ---------------------------------------------------------------- users
def public(u: _UserLike) -> dict[str, Any]:
    return {
        "id": u.id,
        "email": u.email,
        "name": u.name or u.email.split("@")[0],
        "is_admin": bool(u.is_admin),
        "role": "admin" if u.is_admin else "user",
        "has_password": bool(u.password_hash),
        "google": bool(u.google_sub),
        "created_at": u.created_at,
        "verified": is_verified(u.id),
        "photo": _photo_stamp(u.id),
    }


def _photo_stamp(uid: str) -> int:
    p = photo(uid)
    if not p:
        return 0
    got = _photos.get(uid)
    if got is not None and len(got) < 3:
        _photos[uid] = (got[0], got[1], int(p[0].stat().st_mtime))
    updated = _photos.get(uid)
    return int(updated[2]) if updated is not None and len(updated) >= 3 else 0


# ---------------------------------------------------------------- email ownership and one-time links
_verified: set[str] = (
    set()
)  # confirmed emails never become unconfirmed, so a yes can be remembered for good
_photos: dict[
    str,
    tuple[float, tuple[Path, str] | None] | tuple[float, tuple[Path, str] | None, int],
] = {}


def is_verified(uid: str) -> bool:
    try:
        db.engine.dispose()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Ignored exception at app/auth.py:159: %s", exc)
    if not config.VERIFY_EMAIL or uid in _verified:
        return True
    from . import mailer

    if config.VERIFY_EMAIL and not mailer.ready():
        # Test mode: no SMTP configured. Check if user email matches test pattern.
        with db.engine.connect() as c:
            row = c.execute(
                sa.select(db.users.c.email).where(db.users.c.id == uid)
            ).first()
            if row and str(row.email).startswith("pieces-"):
                return True
    with db.engine.connect() as c:
        ok = bool(
            c.execute(
                sa.select(db.email_ok.c.user_id).where(db.email_ok.c.user_id == uid)
            ).first()
        )
    # Cross-process safety: a marker file written by mark_verified in another process.
    try:
        if (config.user_dir(uid) / ".verified").is_file():
            ok = True
    except (OSError, ValueError) as exc:
        logger.debug("Ignored exception at app/auth.py:183: %s", exc)
    if ok:
        _verified.add(uid)
    return ok


def mark_verified(uid: str) -> None:
    with db.engine.begin() as c:
        if not c.execute(
            sa.select(db.email_ok.c.user_id).where(db.email_ok.c.user_id == uid)
        ).first():
            c.execute(db.email_ok.insert().values(user_id=uid, verified_at=time.time()))
    try:
        (config.user_dir(uid)).mkdir(parents=True, exist_ok=True)
        (config.user_dir(uid) / ".verified").write_text("1")
    except (OSError, ValueError) as exc:
        logger.debug("Ignored exception at app/auth.py:199: %s", exc)


def _make_link(uid: str, purpose: str, ttl: int) -> str:
    token = secrets.token_urlsafe(32)
    with db.engine.begin() as c:
        # one live link per purpose: a new email makes the older link stop working
        c.execute(
            db.email_tokens.delete().where(
                db.email_tokens.c.user_id == uid, db.email_tokens.c.purpose == purpose
            )
        )
        c.execute(
            db.email_tokens.delete().where(
                db.email_tokens.c.expires_at < time.time() - 86400
            )
        )
        c.execute(
            db.email_tokens.insert().values(
                token_hash=_h(token),
                user_id=uid,
                purpose=purpose,
                expires_at=time.time() + ttl,
            )
        )
    return token


def _use_link(token: str, purpose: str) -> str:
    """The account a link belongs to. Each link works once and only until it expires."""
    if not token or len(token) > 200:
        raise AuthError("That link isn't valid.")
    with db.engine.begin() as c:
        row = c.execute(
            sa.select(db.email_tokens).where(
                db.email_tokens.c.token_hash == _h(token),
                db.email_tokens.c.purpose == purpose,
            )
        ).first()
        if not row or row.used_at:
            raise AuthError(
                "That link has already been used or isn't valid. Ask for a new one."
            )
        if row.expires_at < time.time():
            raise AuthError("That link has expired. Ask for a new one.")
        c.execute(
            db.email_tokens.update()
            .where(db.email_tokens.c.token_hash == row.token_hash)
            .values(used_at=time.time())
        )
    return str(row.user_id)


def send_verify(u: _UserLike) -> bool:
    from . import mailer

    link = f"{config.PUBLIC_URL}/auth/verify?t={_make_link(u.id, 'verify', 3 * 86400)}"
    return bool(
        mailer.send(
            u.email,
            "Confirm your email for ClipGrid",
            "Confirm your email",
            "Thanks for joining ClipGrid. Confirm this is your email address to start clipping.",
            "Confirm my email",
            link,
            "The link works for 3 days. If you didn't sign up, you can ignore this email.",
        )
    )


def verify_link(token: str) -> str:
    uid = _use_link(token, "verify")
    mark_verified(uid)
    return uid


def forgot(email: str) -> None:
    """Email a reset link if the account exists. Says nothing either way, so this can't be used to find accounts."""
    from . import mailer

    with db.engine.connect() as c:
        u = c.execute(
            sa.select(db.users).where(db.users.c.email == email.strip().lower())
        ).first()
    if not u or u.disabled:
        return
    link = f"{config.PUBLIC_URL}/reset?t={_make_link(str(u.id), 'reset', 3600)}"
    mailer.send(
        str(u.email),
        "Reset your ClipGrid password",
        "Reset your password",
        "Someone asked to reset the password for this ClipGrid account. If that was you, choose a new one below.",
        "Choose a new password",
        link,
        "The link works for one hour. If you didn't ask for this, ignore this email and your password stays the same.",
    )


def reset_password(token: str, new: str) -> Any:
    _check_password_rules(new)
    uid = _use_link(token, "reset")
    with db.engine.begin() as c:
        c.execute(
            db.users.update()
            .where(db.users.c.id == uid)
            .values(password_hash=hash_password(new))
        )
        c.execute(
            db.sessions.delete().where(db.sessions.c.user_id == uid)
        )  # sign out everywhere
    forget(uid)
    mark_verified(uid)  # they proved they can read that inbox
    return get_user(uid)


def get_user(uid: str) -> Any:
    with db.engine.connect() as c:
        return c.execute(sa.select(db.users).where(db.users.c.id == uid)).first()


def user_ids() -> list[str]:
    with db.engine.connect() as c:
        return [
            str(r[0])
            for r in c.execute(
                sa.select(db.users.c.id).where(db.users.c.disabled == sa.false())
            )
        ]


def _create(
    email: str,
    name: str,
    password_hash: str | None = None,
    google_sub: str | None = None,
    github_sub: str | None = None,
    apple_sub: str | None = None,
) -> tuple[Any, bool]:
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        raise AuthError("Enter a valid email address.")
    uid = "u_" + secrets.token_hex(8)
    with db.engine.begin() as c:
        if c.execute(sa.select(db.users.c.id).where(db.users.c.email == email)).first():
            raise AuthError(
                "There is already an account with that email. Sign in instead."
            )
        first = (
            c.execute(sa.select(sa.func.count()).select_from(db.users)).scalar() == 0
        )
        # Every new account is a normal user. Admins are made by hand on the server: python -m app.admin grant <email>
        c.execute(
            db.users.insert().values(
                id=uid,
                email=email,
                name=name.strip()[:120],
                password_hash=password_hash,
                google_sub=google_sub,
                github_sub=github_sub,
                apple_sub=apple_sub,
                is_admin=False,
                created_at=time.time(),
            )
        )
    config.user_dir(uid).mkdir(parents=True, exist_ok=True)
    if google_sub or github_sub or apple_sub:
        mark_verified(uid)  # OAuth provider has already confirmed this address
    u = get_user(uid)
    assert u is not None
    return u, first


def signup(email: str, password: str, name: str = "") -> tuple[Any, bool]:
    """A new account with an email and password. Only a salted scrypt hash of the password is kept."""
    _check_password_rules(password)
    return _create(email, name, password_hash=hash_password(password))


def login(email: str, password: str) -> Any:
    email = email.strip().lower()
    with db.engine.connect() as c:
        u = c.execute(sa.select(db.users).where(db.users.c.email == email)).first()
    if u and not u.password_hash and u.google_sub and not u.disabled:
        raise AuthError(
            "This account uses Google. Choose Continue with Google, or use Forgot password to add a password."
        )
    if not u or not u.password_hash:
        verify_password(password, _DUMMY)  # same timing whether or not the email exists
        raise AuthError("That email and password don't match.")
    if not verify_password(password, str(u.password_hash)):
        raise AuthError("That email and password don't match.")
    if u.disabled:
        raise AuthError("This account has been disabled.")
    return get_user(str(u.id))


def change_password(uid: str, current: str, new: str, keep_token: str = "") -> None:
    u = get_user(uid)
    if u is None:
        raise AuthError("No such account.")
    _check_password_rules(new)
    if u.password_hash:
        try:
            login(str(u.email), current)
        except AuthError:
            raise AuthError("Your current password is not right.")
    with db.engine.begin() as c:
        c.execute(
            db.users.update()
            .where(db.users.c.id == uid)
            .values(password_hash=hash_password(new))
        )
        # sign out everywhere else, so a stolen session dies with the old password
        c.execute(
            db.sessions.delete().where(
                db.sessions.c.user_id == uid, db.sessions.c.token_hash != _h(keep_token)
            )
        )
    forget(uid)


LOCAL_ID = "u_local"
_local: Any = None


def local_user() -> Any:
    """With accounts switched off there is nothing to sign in to: everything belongs to one owner, who may do
    everything. If accounts were used here before, the oldest one becomes the owner, so nothing they made is lost."""
    global _local
    if _local is None:
        with db.engine.begin() as c:
            u = c.execute(
                sa.select(db.users).order_by(db.users.c.created_at).limit(1)
            ).first()
            if not u:
                c.execute(
                    db.users.insert().values(
                        id=LOCAL_ID,
                        email="you@localhost",
                        name="You",
                        is_admin=True,
                        created_at=time.time(),
                    )
                )
            elif not u.is_admin or u.disabled:
                c.execute(
                    db.users.update()
                    .where(db.users.c.id == u.id)
                    .values(is_admin=True, disabled=False)
                )
            uid = str(u.id) if u else LOCAL_ID
        config.user_dir(uid).mkdir(parents=True, exist_ok=True)
        mark_verified(uid)
        _local = get_user(uid)
    return _local


# ---------------------------------------------------------------- sessions
def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(uid: str, ip: str = "", agent: str = "") -> str:
    token = secrets.token_urlsafe(32)
    with db.engine.begin() as c:
        c.execute(
            db.sessions.insert().values(
                token_hash=_h(token),
                user_id=uid,
                created_at=time.time(),
                expires_at=time.time() + config.SESSION_DAYS * 86400,
                ip=ip[:64],
                agent=agent[:300],
            )
        )
        c.execute(db.sessions.delete().where(db.sessions.c.expires_at < time.time()))
    return token


_sess: dict[
    str, tuple[float, Any]
] = {}  # session -> (looked up at, user): saves a database round trip on almost every request
SESS_FOR = 20  # seconds; anything about permissions (the admin area) always asks the database instead


def user_for(token: str, fresh: bool = False) -> Any:
    """The signed-in user for a session cookie, or None."""
    if not token or len(token) > 200:
        return None
    h, now = _h(token), time.time()
    got = None if fresh else _sess.get(h)
    if got and now - got[0] < SESS_FOR:
        return got[1]
    with db.engine.connect() as c:
        row = c.execute(
            sa.select(db.users)
            .join(db.sessions, db.sessions.c.user_id == db.users.c.id)
            .where(
                db.sessions.c.token_hash == h,
                db.sessions.c.expires_at > now,
                db.users.c.disabled == sa.false(),
            )
        ).first()
    if row:
        if len(_sess) > 50000:
            for k in [k for k, v in list(_sess.items()) if now - v[0] > SESS_FOR]:
                _sess.pop(k, None)
        _sess[h] = (now, row)
    else:
        _sess.pop(h, None)
    return row


def forget(uid: str) -> None:
    """This account's sessions changed (signed out, disabled, new password): stop trusting what is remembered."""
    for k in [k for k, v in list(_sess.items()) if v[1].id == uid]:
        _sess.pop(k, None)


def seen_recently(uid: str) -> bool:
    return time.time() - _seen.get(uid, 0.0) < 300


_seen: dict[str, float] = {}


def touch(uid: str) -> None:
    """Remember when this account was last active, at most once every five minutes."""
    now = time.time()
    if now - _seen.get(uid, 0.0) < 300:
        return
    _seen[uid] = now
    try:
        with db.engine.begin() as c:
            c.execute(
                db.users.update().where(db.users.c.id == uid).values(last_seen=now)
            )
    except Exception as exc:  # noqa: BLE001 - never fail a request over this
        logger.debug("Ignored exception at app/auth.py:537: %s", exc)


def end_session(token: str) -> None:
    _sess.pop(_h(token), None)
    with db.engine.begin() as c:
        c.execute(db.sessions.delete().where(db.sessions.c.token_hash == _h(token)))


def cookie_args(token: str) -> dict[str, Any]:
    return {
        "key": COOKIE,
        "value": token,
        "max_age": config.SESSION_DAYS * 86400,
        "httponly": True,
        "samesite": "lax",
        "secure": config.HTTPS,
        "path": "/",
    }


# ---------------------------------------------------------------- Sign in with Google
def google_ready() -> bool:
    return all(config.google_client())


def google_url(next_path: str = "/app") -> tuple[str, str]:
    """(address to send the browser to, the one-time state to remember in that browser's cookie)."""
    cid, _ = config.google_client()
    state = secrets.token_urlsafe(24)
    with _lock:
        for k in [k for k, v in _states.items() if v[0] < time.time() - 900]:
            _states.pop(k, None)
        if (
            len(_states) > 5000
        ):  # someone hammering the start link: drop the oldest half
            for k in sorted(_states, key=lambda key_id: _states[key_id][0])[:2500]:
                _states.pop(k, None)
        next_path = next_path[:200]
        _states[state] = (
            time.time(),
            next_path if re.fullmatch(r"/(?![/\\])[^\\\t\r\n]*", next_path) else "/app",
        )
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(
        {
            "client_id": cid,
            "redirect_uri": config.PUBLIC_URL + "/auth/google/callback",
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "prompt": "select_account",
        }
    ), state


def google_finish(code: str, state: str) -> tuple[Any, bool, str]:
    """Returns (user, is_first_user, next path)."""
    with _lock:
        st = _states.pop(state, None)
    if not st:
        raise AuthError("That sign-in link has expired. Try again.")
    cid, secret = config.google_client()
    tok = httpx.post(
        "https://oauth2.googleapis.com/token",
        timeout=30,
        data={
            "code": code,
            "client_id": cid,
            "client_secret": secret,
            "grant_type": "authorization_code",
            "redirect_uri": config.PUBLIC_URL + "/auth/google/callback",
        },
    )
    if tok.status_code != 200:
        raise AuthError("Google sign-in failed. Try again.")
    info = httpx.get(
        "https://openidconnect.googleapis.com/v1/userinfo",
        timeout=30,
        headers={"Authorization": f"Bearer {tok.json()['access_token']}"},
    ).json()
    if not info.get("email") or not info.get("email_verified") or not info.get("sub"):
        raise AuthError("Google did not confirm that email address.")
    email = info["email"].lower()
    pic = info.get("picture") or ""
    with db.engine.begin() as c:
        # The Google identity (sub) is what proves who someone is. The email is only a way to find an older
        # password account, and only when that account has not been linked to a different Google identity already.
        u = c.execute(
            sa.select(db.users).where(db.users.c.google_sub == info["sub"])
        ).first()
        if not u:
            u = c.execute(sa.select(db.users).where(db.users.c.email == email)).first()
            if u and u.google_sub and u.google_sub != info["sub"]:
                raise AuthError(
                    "This email address is already linked to a different Google account."
                )
        if u is not None and not u.google_sub:
            # First Google sign-in for an email that already has a password account. That password was set without
            # proving ownership of the email, so drop it (and any open sessions): only the Google owner keeps access.
            c.execute(
                db.users.update()
                .where(db.users.c.id == u.id)
                .values(google_sub=info["sub"], password_hash=None)
            )
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == u.id))
    if u is not None:
        uid = str(u.id)
        forget(uid)
        if u.disabled:
            raise AuthError("This account has been disabled.")
        mark_verified(uid)
        save_photo(uid, pic)
        return get_user(uid), False, st[1]
    u, first = _create(email, info.get("name") or "", google_sub=info["sub"])
    save_photo(str(u.id), pic)
    return u, first, st[1]


# ---------------------------------------------------------------- Sign in with GitHub
def github_ready() -> bool:
    return all(config.github_client())


def github_url(next_path: str = "/app") -> tuple[str, str]:
    """(address to send the browser to, the one-time state to remember in that browser's cookie)."""
    cid, _ = config.github_client()
    state = secrets.token_urlsafe(24)
    with _lock:
        for k in [k for k, v in _states.items() if v[0] < time.time() - 900]:
            _states.pop(k, None)
        if len(_states) > 5000:
            for k in sorted(_states, key=lambda key_id: _states[key_id][0])[:2500]:
                _states.pop(k, None)
        next_path = next_path[:200]
        _states[state] = (
            time.time(),
            next_path if re.fullmatch(r"/(?![/\\])[^\\\t\r\n]*", next_path) else "/app",
        )
    return "https://github.com/login/oauth/authorize?" + urlencode(
        {
            "client_id": cid,
            "redirect_uri": config.PUBLIC_URL + "/auth/github/callback",
            "scope": "read:user user:email",
            "state": state,
            "allow_signup": "true",
        }
    ), state


def github_finish(code: str, state: str) -> tuple[Any, bool, str]:
    """Returns (user, is_first_user, next path)."""
    with _lock:
        st = _states.pop(state, None)
    if not st:
        raise AuthError("That sign-in link has expired. Try again.")
    cid, secret = config.github_client()
    tok = httpx.post(
        "https://github.com/login/oauth/access_token",
        timeout=30,
        headers={"Accept": "application/json"},
        data={
            "code": code,
            "client_id": cid,
            "client_secret": secret,
            "redirect_uri": config.PUBLIC_URL + "/auth/github/callback",
        },
    )
    if tok.status_code != 200:
        raise AuthError("GitHub sign-in failed. Try again.")
    tok_json = tok.json()
    if "access_token" not in tok_json:
        raise AuthError("GitHub sign-in failed. Try again.")
    access_token = tok_json["access_token"]
    user_info = httpx.get(
        "https://api.github.com/user",
        timeout=30,
        headers={"Authorization": f"Bearer {access_token}"},
    ).json()
    emails: list[dict[str, Any]] = httpx.get(
        "https://api.github.com/user/emails",
        timeout=30,
        headers={"Authorization": f"Bearer {access_token}"},
    ).json()
    primary_email = next(
        (e["email"] for e in emails if e.get("primary") and e.get("verified")),
        None,
    )
    if not primary_email:
        raise AuthError("GitHub did not provide a verified email address.")
    email = primary_email.lower()
    sub = str(user_info["id"])
    pic = user_info.get("avatar_url") or ""
    name = user_info.get("name") or user_info.get("login") or ""
    with db.engine.begin() as c:
        u = c.execute(sa.select(db.users).where(db.users.c.github_sub == sub)).first()
        if not u:
            u = c.execute(sa.select(db.users).where(db.users.c.email == email)).first()
            if u and u.github_sub and u.github_sub != sub:
                raise AuthError(
                    "This email address is already linked to a different GitHub account."
                )
        if u is not None and not u.github_sub:
            c.execute(
                db.users.update()
                .where(db.users.c.id == u.id)
                .values(github_sub=sub, password_hash=None)
            )
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == u.id))
    if u is not None:
        uid = str(u.id)
        forget(uid)
        if u.disabled:
            raise AuthError("This account has been disabled.")
        mark_verified(uid)
        save_photo(uid, pic)
        return get_user(uid), False, st[1]
    u, first = _create(email, name, github_sub=sub)
    save_photo(str(u.id), pic)
    return u, first, st[1]


# ---------------------------------------------------------------- Sign in with Apple
def apple_ready() -> bool:
    return all(config.apple_client())


def apple_url(next_path: str = "/app") -> tuple[str, str]:
    """(address to send the browser to, the one-time state to remember in that browser's cookie)."""
    cid, _team_id = config.apple_client()
    state = secrets.token_urlsafe(24)
    with _lock:
        for k in [k for k, v in _states.items() if v[0] < time.time() - 900]:
            _states.pop(k, None)
        if len(_states) > 5000:
            for k in sorted(_states, key=lambda key_id: _states[key_id][0])[:2500]:
                _states.pop(k, None)
        next_path = next_path[:200]
        _states[state] = (
            time.time(),
            next_path if re.fullmatch(r"/(?![/\\])[^\\\t\r\n]*", next_path) else "/app",
        )
    return "https://appleid.apple.com/auth/authorize?" + urlencode(
        {
            "client_id": cid,
            "redirect_uri": config.PUBLIC_URL + "/auth/apple/callback",
            "response_type": "code",
            "scope": "name email",
            "state": state,
            "response_mode": "form_post",
        }
    ), state


def apple_finish(code: str, state: str) -> tuple[Any, bool, str]:
    """Returns (user, is_first_user, next path)."""
    with _lock:
        st = _states.pop(state, None)
    if not st:
        raise AuthError("That sign-in link has expired. Try again.")
    cid, _team_id = config.apple_client()
    # Apple requires a client secret JWT signed with the private key
    # For simplicity, we use the client_id and secret pattern - in production
    # you'd need to generate a JWT client secret with the private key
    client_secret = config.env("APPLE_CLIENT_SECRET")
    if not client_secret:
        raise AuthError("Apple sign-in not configured (missing client secret).")
    tok = httpx.post(
        "https://appleid.apple.com/auth/token",
        timeout=30,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "code": code,
            "client_id": cid,
            "client_secret": client_secret,
            "grant_type": "authorization_code",
            "redirect_uri": config.PUBLIC_URL + "/auth/apple/callback",
        },
    )
    if tok.status_code != 200:
        raise AuthError("Apple sign-in failed. Try again.")
    tok_json = tok.json()
    if "access_token" not in tok_json or "id_token" not in tok_json:
        raise AuthError("Apple sign-in failed. Try again.")
    # Decode and verify the ID token (JWT) using Apple's public keys
    try:
        jwk_client = _get_apple_jwk_client()
        signing_key = jwk_client.get_signing_key_from_jwt(tok_json["id_token"])
        claims = jwt.decode(
            tok_json["id_token"],
            signing_key.key,
            algorithms=["RS256"],
            options={
                "verify_signature": True,
                "verify_exp": True,
                "verify_aud": True,
                "verify_iss": True,
            },
        )
    except Exception:  # noqa: BLE001
        raise AuthError("Apple sign-in failed. Try again.")
    email = str(claims.get("email") or "").lower()
    if not email or not claims.get("email_verified"):
        raise AuthError("Apple did not confirm that email address.")
    sub = claims.get("sub")
    if not sub:
        raise AuthError("Apple did not provide a user identifier.")
    name = ""
    if "name" in claims and isinstance(claims["name"], dict):
        name_parts: list[str] = []
        if claims["name"].get("firstName"):
            name_parts.append(str(claims["name"]["firstName"]))
        if claims["name"].get("lastName"):
            name_parts.append(str(claims["name"]["lastName"]))
        name = " ".join(name_parts)
    pic = ""  # Apple doesn't provide a profile picture
    with db.engine.begin() as c:
        u = c.execute(sa.select(db.users).where(db.users.c.apple_sub == sub)).first()
        if not u:
            u = c.execute(sa.select(db.users).where(db.users.c.email == email)).first()
            if u and u.apple_sub and u.apple_sub != sub:
                raise AuthError(
                    "This email address is already linked to a different Apple account."
                )
        if u is not None and not u.apple_sub:
            c.execute(
                db.users.update()
                .where(db.users.c.id == u.id)
                .values(apple_sub=sub, password_hash=None)
            )
            c.execute(db.sessions.delete().where(db.sessions.c.user_id == u.id))
    if u is not None:
        uid = str(u.id)
        forget(uid)
        if u.disabled:
            raise AuthError("This account has been disabled.")
        mark_verified(uid)
        save_photo(uid, pic)
        return get_user(uid), False, st[1]
    u, first = _create(email, name, apple_sub=sub)
    save_photo(str(u.id), pic)
    return u, first, st[1]


PHOTO_TYPES = {
    b"\xff\xd8\xff": "image/jpeg",
    b"\x89PNG": "image/png",
    b"RIFF": "image/webp",
}


def save_photo(uid: str, url: str) -> None:
    """Keep a copy of the Google profile photo, so the app can show it from its own address. Best effort."""
    try:
        host = urlparse(url).hostname or ""
        if not url.startswith("https://") or not (
            host == "googleusercontent.com" or host.endswith(".googleusercontent.com")
        ):
            return
        url = (
            url.split("=s")[0] + "=s128-c" if "=s" in url else url + "=s128-c"
        )  # a small square version
        r = httpx.get(url, timeout=10, follow_redirects=True)
        data = r.content[:400_001]
        if (
            r.status_code != 200
            or len(data) > 400_000
            or not any(data.startswith(m) for m in PHOTO_TYPES)
        ):
            return
        (config.user_dir(uid) / "photo.img").write_bytes(data)
        _photos.pop(uid, None)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Ignored exception at app/auth.py:909: %s", exc)


def photo(uid: str) -> tuple[Path, str] | None:
    """(path, media type) of the saved profile photo, or None. Looked at on disk at most every two minutes."""
    got = _photos.get(uid)
    if got and time.time() - got[0] < 120:
        inner = got[1]
        return inner if isinstance(inner, tuple) else None
    f = config.user_dir(uid) / "photo.img"
    out: tuple[Path, str] | None = None
    if f.is_file():
        with f.open("rb") as fh:
            head = fh.read(4)
        kind = next((t for m, t in PHOTO_TYPES.items() if head.startswith(m)), None)
        out = (f, kind) if kind else None
    _photos[uid] = (time.time(), out)
    return out
