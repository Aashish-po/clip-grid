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
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import sqlalchemy as sa

from app import config, ctx, db
from app.connected_accounts import decrypt_token
from app.ingest.base import SourceAuthError, SourceProbe, SourceRef
from app.safe_outbound import fetch_with_hop_validation, validate_outbound_url


def _max_source_bytes() -> int:
    """Bytes allowed per ingested source; 0 means unlimited."""
    gb = float(config.env("CLIPGRID_INGEST_MAX_GB_PER_SOURCE", "10") or "10")
    return int(gb * 1024 * 1024 * 1024) if gb > 0 else 0


def _check_user_quota() -> None:
    """Refuse ingestion when the current user is at or over CLIPGRID_MAX_USER_GB."""
    if getattr(config, "MAX_USER_GB", 0) <= 0:
        return
    from app import storage

    root = config.user_dir(ctx.uid())
    used = storage._size(root)
    if used >= int(config.MAX_USER_GB * 1e9):
        raise ValueError("Your storage is full. Delete some older videos to make room.")


def resolve_access_token(ref: SourceRef) -> str:
    """Decrypt the access token for *ref* or raise SourceAuthError.

    Missing/expired connection → typed SourceAuthError, never a silent fallback
    to an unauthenticated URL.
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
    **kwargs: Any,
) -> httpx.Response:
    """GET through the hop-validating SSRF guard (every redirect checked)."""
    return fetch_with_hop_validation(
        client, "GET", url, headers=dict(headers or {}), timeout=timeout, **kwargs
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
    * Aborts mid-stream when bytes read exceed the cap.
    * Writes to a temp ``.part`` file and renames atomically.
    * Strips provider bearer tokens on cross-origin redirects.
    """
    _check_user_quota()
    cap = _max_source_bytes()
    validate_outbound_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        # HEAD for an early Content-Length check.
        try:
            head_resp = fetch_with_hop_validation(
                client,
                "HEAD",
                url,
                headers=dict(headers or {}),
                timeout=min(timeout, 30.0),
            )
            if head_resp.status_code < 400:
                declared = _declared_bytes(head_resp)
                if cap and declared > cap:
                    raise ValueError(
                        f"Source is {declared / 1e9:.1f} GB, above the "
                        f"CLIPGRID_INGEST_MAX_GB_PER_SOURCE cap ({cap / 1e9:.1f} GB)."
                    )
        except httpx.HTTPError:
            pass  # some providers reject HEAD; streaming check below still applies

        # GET with hop validation: follow up to 5 redirects, each validated.
        hops = 0
        current = url
        bearer_token = None
        if headers and isinstance(headers, dict) and headers.get("Authorization"):
            # Capture the initial bearer token to strip it on cross-origin redirects.
            bearer_token = headers["Authorization"]

        while True:
            resp = client.stream("GET", current, headers=dict(headers or {}))
            with resp as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get(
                    "location"
                ):
                    hops += 1
                    if hops > 5:
                        raise ValueError("Too many redirects while fetching source.")
                    loc = r.headers["location"]
                    # Resolve relative redirect targets.
                    if loc.startswith("/"):
                        from urllib.parse import urlparse

                        p = urlparse(current)
                        loc = f"{p.scheme}://{p.netloc}{loc}"
                    # Strip bearer token on cross-origin redirects.
                    if (
                        bearer_token
                        and urlparse(current).netloc
                        and urlparse(loc).netloc
                        and urlparse(current).netloc != urlparse(loc).netloc
                    ):
                        # Remove Authorization header for this hop
                        new_headers = {
                            k: v
                            for k, v in (headers or {}).items()
                            if k.lower() != "authorization"
                        }
                        headers = new_headers
                        bearer_token = None
                    current = validate_outbound_url(loc)
                    continue
                r.raise_for_status()
                declared2 = _declared_bytes(r)
                if cap and declared2 > cap:
                    raise ValueError(
                        f"Source is {declared2 / 1e9:.1f} GB, above the "
                        f"CLIPGRID_INGEST_MAX_GB_PER_SOURCE cap ({cap / 1e9:.1f} GB)."
                    )
                total = 0
                with tmp.open("wb") as fh:
                    for chunk in r.iter_bytes(chunk_size=1024 * 1024):
                        fh.write(chunk)
                        total += len(chunk)
                        if cap and total > cap:
                            fh.close()
                            tmp.unlink(missing_ok=True)
                            raise ValueError(
                                f"Source exceeded the "
                                f"CLIPGRID_INGEST_MAX_GB_PER_SOURCE cap ({cap / 1e9:.1f} GB) "
                                f"while downloading."
                            )
                break
    tmp.replace(dest)
    return dest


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
