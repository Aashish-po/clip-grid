"""Svix webhook signature verification for campaign events.

Svix signs each delivery with HMAC-SHA256 over `<svix-id>.<svix-timestamp>.<raw body>` and sends the
base64 signature in `svix-signature` (space-separated, each `v1,<b64>`). The endpoint secret is
`whsec_<base64 key>`. We verify natively so the app carries no extra SDK dependency; an installed
`svix` SDK is not required. When `SVIX_WEBHOOK_SECRET` is unset this module is inert and callers fall
back to the plain shared-secret header.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import time

from . import config


def enabled() -> bool:
    return bool(config.SVIX_WEBHOOK_SECRET)


def _key_bytes(secret: str) -> bytes:
    # Svix secrets are `whsec_` + base64. Strip the prefix and decode; fall back to raw bytes.
    raw = secret.removeprefix("whsec_")
    try:
        return base64.b64decode(raw + "=" * (-len(raw) % 4))
    except (ValueError, binascii.Error):
        return raw.encode("utf-8")


def verify(
    body: bytes,
    svix_id: str,
    svix_timestamp: str,
    svix_signature: str,
    *,
    now: float | None = None,
) -> bool:
    """True when the signature matches `body` and the timestamp is within tolerance.

    Returns False (never raises) on any malformed input so a hostile request reads as a rejection.
    """
    if not enabled():
        return False
    if not (svix_id and svix_timestamp and svix_signature):
        return False
    try:
        ts = int(svix_timestamp)
    except (TypeError, ValueError):
        return False
    tolerance = config.SVIX_WEBHOOK_TOLERANCE_SEC
    if tolerance and abs((now if now is not None else time.time()) - ts) > tolerance:
        return False

    signed = b".".join([svix_id.encode("utf-8"), svix_timestamp.encode("utf-8"), body])
    expected = hmac.new(
        _key_bytes(config.SVIX_WEBHOOK_SECRET), signed, hashlib.sha256
    ).digest()

    for candidate in svix_signature.split():
        _, _, sig = candidate.partition(",")
        if not sig:
            continue
        try:
            decoded = base64.b64decode(sig + "=" * (-len(sig) % 4))
        except (ValueError, binascii.Error):
            continue
        if hmac.compare_digest(decoded, expected):
            return True
    return False
