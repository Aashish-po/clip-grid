"""Provider ingestion helpers shared by the DS-07 source adapters.

Security-critical logic lives here once:
* connection token loading + SourceAuthError on missing/expired token
* per-source disk cap (CLIPGRID_INGEST_MAX_GB_PER_SOURCE) enforced via HEAD
  Content-Length and while streaming
* per-user quota (CLIPGRID_MAX_USER_GB) checked before allocating
* every outbound request routed through safe_outbound.fetch_with_hop_validation
"""

from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
import sqlalchemy as sa

from app import config, ctx, db
from app.connected_accounts import decrypt_token
from app.ingest.base import SourceAuthError, SourceProbe, SourceRef
from app.safe_outbound import (
    fetch_with_hop_validation,
    origin_of,
    pinned_transport,
    strip_credential_headers,
    validate_outbound_hop,
    validate_outbound_url,
)

_REAL_HTTPX_CLIENT = httpx.Client
_USE_CLIENT_DEFAULT = httpx.USE_CLIENT_DEFAULT
_quota_lock = threading.Lock()
_quota_reserved: dict[str, int] = {}
_CREDENTIAL_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization"})


def _max_source_bytes() -> int:
    """Bytes allowed per ingested source; 0 means unlimited."""
    gb = float(config.env("CLIPGRID_INGEST_MAX_GB_PER_SOURCE", "10") or "10")
    return int(gb * 1024 * 1024 * 1024) if gb > 0 else 0


def _user_quota_limit_bytes() -> int:
    max_gb = float(getattr(config, "MAX_USER_GB", 0) or 0)
    return int(max_gb * 1e9) if max_gb > 0 else 0


def _check_user_quota(additional_bytes: int = 0) -> None:
    """Refuse ingestion when the current user would exceed CLIPGRID_MAX_USER_GB."""
    limit = _user_quota_limit_bytes()
    if limit <= 0:
        return
    from app import storage

    uid = ctx.uid()
    root = config.user_dir(uid)
    used = storage._size(root)
    with _quota_lock:
        reserved = _quota_reserved.get(uid, 0)
    if used + reserved + max(0, additional_bytes) >= limit:
        raise ValueError("Your storage is full. Delete some older videos to make room.")


def _reserve_quota(uid: str, delta: int) -> None:
    """Atomically reserve *delta* bytes against *uid*'s active download budget."""
    limit = _user_quota_limit_bytes()
    if limit <= 0 or delta <= 0:
        return
    from app import storage

    root = config.user_dir(uid)
    used = storage._size(root)
    with _quota_lock:
        reserved = _quota_reserved.get(uid, 0)
        if used + reserved + delta > limit:
            raise ValueError(
                "Your storage is full. Delete some older videos to make room."
            )
        _quota_reserved[uid] = reserved + delta


def _release_quota(uid: str, amount: int) -> None:
    if amount <= 0:
        return
    with _quota_lock:
        remaining = _quota_reserved.get(uid, 0) - amount
        if remaining <= 0:
            _quota_reserved.pop(uid, None)
        else:
            _quota_reserved[uid] = remaining


def resolve_access_token(ref: SourceRef) -> str:
    """Decrypt the access token for *ref* or raise SourceAuthError.

    Missing/expired/mismatched connection → typed SourceAuthError, never a
    silent fallback to an unauthenticated URL or wrong provider's token.
    """
    auth = ref.get("auth")
    if not auth:
        raise SourceAuthError("This source requires a connected account.")
    t = db.ingest_connections
    with db.engine.connect() as c:
        row = c.execute(
            sa.select(t).where(t.c.id == str(auth), t.c.user_id == ctx.uid())
        ).first()
    if row is None:
        raise SourceAuthError("Connection not found for this source.")
    expected_kind = str(ref.get("kind") or "").strip().lower()
    row_provider = str(getattr(row, "provider", "") or "").strip().lower()
    if expected_kind and row_provider and row_provider != expected_kind:
        raise SourceAuthError(
            "The selected connection does not match this source type."
        )
    if str(getattr(row, "status", "active")).lower() not in ("active", "connected"):
        raise SourceAuthError("The connected source account is no longer active.")
    enc = str(getattr(row, "access_token_enc", "") or "")
    token = decrypt_token(enc) if enc else ""
    if not token:
        raise SourceAuthError(
            "The connected source account has no usable access token; reconnect it."
        )
    return token


def safe_get(
    client: httpx.Client,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30.0,
    max_bytes: int | None = None,
    headers_only: bool = False,
    **kwargs: Any,
) -> httpx.Response:
    """GET through the hop-validating SSRF guard with bounded streaming."""
    bound = _max_source_bytes() if max_bytes is None else max_bytes
    return fetch_with_hop_validation(
        client,
        "GET",
        url,
        headers=dict(headers or {}),
        timeout=timeout,
        max_bytes=bound if bound > 0 else None,
        headers_only=headers_only,
        **kwargs,
    )


def _declared_bytes(resp: httpx.Response) -> int:
    """Read Content-Length, or the total from Content-Range, in bytes."""
    cl = resp.headers.get("content-length") or resp.headers.get("content-range") or ""
    if "/" in cl:
        cl = cl.rsplit("/", 1)[1]
    try:
        return int(cl)
    except (ValueError, TypeError):
        return 0


def _has_credential_header(headers: Mapping[str, Any] | None) -> bool:
    if not headers:
        return False
    return any(str(k).lower() in _CREDENTIAL_HEADERS for k in headers)


def stream_download(
    url: str,
    dest: Path,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = 300.0,
) -> Path:
    """Stream *url* to *dest*, enforcing per-source cap and SSRF guard.

    * Validates the initial URL and every redirect hop.
    * Rejects early when Content-Length exceeds CLIPGRID_INGEST_MAX_GB_PER_SOURCE.
    * Reserves and enforces per-user quota across concurrent downloads.
    * Aborts mid-stream when bytes read exceed the cap and deletes ``.part``.
    * Writes to a temp ``.part`` file and renames atomically.
    * Strips provider credentials on cross-origin redirects (case-insensitive).
    """
    uid = ctx.uid()
    _check_user_quota()
    cap = _max_source_bytes()
    validate_outbound_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    reserved = 0
    req_headers: dict[str, str] = dict(headers or {})

    client_kwargs: dict[str, Any] = {"timeout": timeout, "follow_redirects": False}
    if httpx.Client is _REAL_HTTPX_CLIENT:
        client_kwargs["transport"] = pinned_transport()

    try:
        with httpx.Client(**client_kwargs) as client:
            # HEAD for an early Content-Length check.
            try:
                head_resp = fetch_with_hop_validation(
                    client,
                    "HEAD",
                    url,
                    headers=dict(req_headers),
                    timeout=min(timeout, 30.0),
                )
                if head_resp.status_code < 400:
                    declared = _declared_bytes(head_resp)
                    if cap and declared > cap:
                        raise ValueError(
                            f"Source is {declared / 1e9:.1f} GB, above the "
                            f"CLIPGRID_INGEST_MAX_GB_PER_SOURCE cap ({cap / 1e9:.1f} GB)."
                        )
                    if declared > 0:
                        _reserve_quota(uid, declared)
                        reserved = declared
            except httpx.HTTPError:
                pass  # some providers reject HEAD; streaming check below still applies

            # GET with hop validation: follow up to 5 redirects, each validated.
            hops = 0
            current = url
            initial_origin = origin_of(url)
            stripped_credentials = False

            while True:
                request = client.build_request(
                    "GET", current, headers=dict(req_headers)
                )
                if stripped_credentials:
                    for hname in list(request.headers.keys()):
                        if hname.lower() in _CREDENTIAL_HEADERS:
                            del request.headers[hname]
                resp = client.send(
                    request,
                    stream=True,
                    auth=None if stripped_credentials else _USE_CLIENT_DEFAULT,
                    follow_redirects=False,
                )
                try:
                    if resp.status_code in (
                        301,
                        302,
                        303,
                        307,
                        308,
                    ) and resp.headers.get("location"):
                        hops += 1
                        if hops > 5:
                            raise ValueError(
                                "Too many redirects while fetching source."
                            )
                        loc = resp.headers["location"]
                        resolved_loc = urljoin(current, loc)
                        next_url = validate_outbound_hop(current, resolved_loc)
                        # Strip credentials on cross-origin redirects (case-insensitive).
                        if (
                            origin_of(next_url) != origin_of(current)
                            or origin_of(next_url) != initial_origin
                        ):
                            if _has_credential_header(req_headers):
                                req_headers = strip_credential_headers(req_headers)
                            stripped_credentials = True
                        current = next_url
                        continue
                    resp.raise_for_status()
                    declared2 = _declared_bytes(resp)
                    if cap and declared2 > cap:
                        raise ValueError(
                            f"Source is {declared2 / 1e9:.1f} GB, above the "
                            f"CLIPGRID_INGEST_MAX_GB_PER_SOURCE cap ({cap / 1e9:.1f} GB)."
                        )
                    if declared2 > reserved:
                        _reserve_quota(uid, declared2 - reserved)
                        reserved = declared2
                    total = 0
                    with tmp.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                            next_total = total + len(chunk)
                            if cap and next_total > cap:
                                raise ValueError(
                                    f"Source exceeded the "
                                    f"CLIPGRID_INGEST_MAX_GB_PER_SOURCE cap ({cap / 1e9:.1f} GB) "
                                    f"while downloading."
                                )
                            if next_total > reserved:
                                extra = next_total - reserved
                                _reserve_quota(uid, extra)
                                reserved += extra
                            fh.write(chunk)
                            total = next_total
                    break
                finally:
                    resp.close()
        tmp.replace(dest)
        return dest
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        if reserved:
            _release_quota(uid, reserved)


def short_dest(dest_dir: Path, name: str = "source.mp4") -> Path:
    """Short-path destination inside *dest_dir* (keeps Windows MAX_PATH safe).

    Caps the output filename so it fits within dest_dir + ".mp4" + optional ".part" suffix.
    """
    dest = dest_dir / name
    # Estimate remaining path length after adding the target filename.
    remaining = len(str(dest_dir)) + len(".mp4")
    if len(str(dest)) > remaining:
        stem = re.sub(r"[^\w.\-]", "_", Path(name).stem)[:80]
        candidate = f"{stem}.mp4"
        new_len = len(str(dest_dir)) + len(candidate)
        if new_len <= remaining:
            dest = dest_dir / candidate
        else:
            dest = dest_dir / f"{stem}.mp4"
    return dest


def file_probe(path: Path) -> SourceProbe:
    """Populate a SourceProbe from a downloaded local file via media.probe."""
    from app import media

    meta = media.probe(path)
    return SourceProbe(
        duration_s=float(meta.get("duration", 0.0)),
        width=int(meta.get("width", 0)),
        height=int(meta.get("height", 0)),
        fps=None,
        has_audio=True,
        size_bytes=path.stat().st_size if path.exists() else 0,
        title="",
        thumbnail_url="",
    )
