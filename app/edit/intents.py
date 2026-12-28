"""prompt-injection hardening / intent gate.

Only the caller's own message is trusted for *intent* (not transcript, title,
description, chat, asset names, or the model's reply text).
Destructive operations require an explicit intent in the user message.
"""

from __future__ import annotations

import re

# Plan §4.6 regexes (case-insensitive word boundaries).
_DELETE = re.compile(r"\b(delete|remove|trash|bin|drop|get rid of)\b", re.IGNORECASE)
_CLIP = re.compile(r"\b(clip|this|it)\b", re.IGNORECASE)
_VERSION = re.compile(r"\b(version|history|old|previous|earlier)\b", re.IGNORECASE)
_PUBLISH = re.compile(r"\b(post|publish|upload|send)\b", re.IGNORECASE)
_WHEN = re.compile(
    r"\b(at|tomorrow|tonight|today)\b"
    r"|\b\d{1,2}:\d{2}\b",
    re.IGNORECASE,
)
_NEGATE = re.compile(
    r"\b(not|never|don'?t|doesn'?t|won'?t|no)\b",
    re.IGNORECASE,
)


def _negated_near(text: str) -> bool:
    """Any negation within 20 characters of a verb match kills intent."""
    for verb_match in _DELETE.finditer(text):
        pos = verb_match.start()
        # Check negation within 20 chars before the verb.
        if pos >= 20:
            before = text[max(0, pos - 20) : pos]
        else:
            before = text[:pos]
        if _NEGATE.search(before):
            return True
    return False


def intent_ok(action: str, user_message: str) -> bool:
    """Return True iff *action* is authorised by the current user message alone.

    - Non-destructive actions always pass (they never need intent).
    - Destructive actions are checked against ``user_message`` only.
    - Transcript, title, description, chat, asset names and model output are NOT consulted.
    - Negation within 20 characters of a verb match kills intent.
    """
    text = user_message[:2000]

    # 1. Negation window: any negation within 20 chars of a verb match kills intent.
    if _negated_near(text):
        return False

    if action == "delete_clip":
        return bool(_DELETE.search(text)) and bool(_CLIP.search(text))
    if action == "delete_versions":
        return (
            bool(_DELETE.search(text))
            and bool(_VERSION.search(text))
            and bool(_CLIP.search(text))
        )
    if action == "restore_version":
        return True  # additive, no intent needed
    if action == "publish":
        return bool(_PUBLISH.search(text)) and bool(_WHEN.search(text))
    if action == "schedule":
        return bool(_WHEN.search(text)) and bool(_PUBLISH.search(text))

    # Default: non-destructive editing never needs intent.
    return True


def check(op_name: str, user_message: str) -> bool:
    """Gate for *op_name*. Returns True when the user message authorises it."""
    return intent_ok(op_name, user_message)


def startup_guard(accounts: bool, strict: bool) -> None:
    """Raise when accounts=True and strict=False (CLIPGRID_EDIT_INTENT_STRICT=0 + CLIPGRID_ACCOUNTS=1)."""
    if accounts and not strict:
        raise RuntimeError(
            "CLIPGRID_EDIT_INTENT_STRICT=0 is refused when CLIPGRID_ACCOUNTS=1 "
            "(multi-user server mode requires strict intent checks)"
        )
