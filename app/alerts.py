"""Messages to your phone: Discord webhook and/or Telegram bot, WhatsApp, and/or SMS, whichever is set up in Settings."""

import logging
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx

from . import accounts, auth, ctx

logger = logging.getLogger(__name__)


def configured() -> bool:
    s = accounts.settings()
    return bool(
        s.get("discord_webhook")
        or s.get("custom_webhook")
        or (s.get("telegram_token") and s.get("telegram_chat"))
        or (
            s.get("whatsapp_token")
            and s.get("whatsapp_phone_id")
            and s.get("whatsapp_number")
        )
        or (
            s.get("sms_sid")
            and s.get("sms_token")
            and s.get("sms_from")
            and s.get("sms_number")
        )
    )


def send(text: str) -> list[str]:
    """Returns a list of problems (empty when every configured channel accepted the message)."""
    s = accounts.settings()
    problems = []
    # One multi-format payload serves Discord ("content"), Slack/Mattermost
    # ("text"), and custom endpoints ("message"); extra keys are ignored by
    # each receiver.
    for key_name, label in (
        ("discord_webhook", "Discord"),
        ("custom_webhook", "Webhook"),
    ):
        url = str(s.get(key_name) or "").strip()
        if not url:
            continue
        if accounts.webhook_url_is_internal(url):
            # Literal internal destinations are never posted to, even if one
            # was persisted before save_settings started rejecting them.
            problems.append(f"{label}: blocked internal webhook destination")
            continue
        try:
            r = httpx.post(
                url,
                json={
                    "content": text[:1900],
                    "text": text[:1900],
                    "message": text[:1900],
                    "allowed_mentions": {"parse": []},
                },
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "ClipGrid-Webhook/1.0",
                },
                timeout=15,
            )
            if r.status_code >= 400:
                problems.append(f"{label} said {r.status_code}")
        except Exception as e:  # noqa: BLE001 - never echo the webhook URL (it carries a secret) back in an error
            problems.append(f"{label}: {str(e).replace(url, '<webhook>')[:80]}")
    telegram_token = s.get("telegram_token")
    telegram_chat = s.get("telegram_chat")
    if telegram_token and telegram_chat:
        try:
            r = httpx.post(
                f"https://api.telegram.org/bot{telegram_token}/sendMessage",
                json={"chat_id": telegram_chat, "text": text[:3900]},
                timeout=15,
            )
            if r.status_code >= 400:
                problems.append(f"Telegram said {r.status_code}")
        except Exception:  # noqa: BLE001 - never echo the bot token back in an error
            problems.append("Telegram: could not connect")
    whatsapp_token = s.get("whatsapp_token")
    whatsapp_phone_id = s.get("whatsapp_phone_id")
    whatsapp_number = s.get("whatsapp_number")
    if whatsapp_token and whatsapp_phone_id and whatsapp_number:
        try:
            r = httpx.post(
                f"https://graph.facebook.com/v19.0/{whatsapp_phone_id}/messages",
                json={
                    "messaging_product": "whatsapp",
                    "to": whatsapp_number,
                    "type": "text",
                    "text": {"body": text[:4000]},
                },
                headers={"Authorization": f"Bearer {whatsapp_token}"},
                timeout=15,
            )
            if r.status_code >= 400:
                problems.append(f"WhatsApp said {r.status_code}")
        except Exception:  # noqa: BLE001 - never echo the WhatsApp token back in an error
            problems.append("WhatsApp: could not connect")
    sms_sid = s.get("sms_sid")
    sms_token = s.get("sms_token")
    sms_from = s.get("sms_from")
    sms_number = s.get("sms_number")
    if sms_sid and sms_token and sms_from and sms_number:
        try:
            r = httpx.post(
                f"https://api.twilio.com/2010-04-01/Accounts/{sms_sid}/Messages.json",
                data={
                    "From": sms_from,
                    "To": sms_number,
                    "Body": text[:1500],
                },
                auth=(sms_sid, sms_token),
                timeout=15,
            )
            if r.status_code >= 400:
                problems.append(f"SMS said {r.status_code}")
        except Exception:  # noqa: BLE001 - never echo SMS credentials back in an error
            problems.append("SMS: could not connect")
    return problems


def notify(text: str, kind: str = "live", link: str = "") -> None:
    """Fire and forget, so a slow network never holds up recording or posting. Also shows in the app's bell."""
    try:
        from . import notices

        uid = ctx.uid_or_none()
        if uid:
            notices.add(uid, kind, text[:1].upper() + text[1:160], "", link)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Ignored exception at app/alerts.py:94: %s", exc)
    if configured():
        threading.Thread(
            target=ctx.bind(send), args=("ClipGrid: " + text,), daemon=True
        ).start()


_digest_failures = 0


def digest_failures() -> int:
    """Return the count of digest-loop failures for metrics/UI observation."""
    return _digest_failures


def digest_loop(make_summary: Callable[[], str]) -> None:
    global _digest_failures
    while True:
        time.sleep(60)
        for uid in auth.user_ids():
            try:
                with ctx.as_user(uid):
                    s = accounts.settings()
                    today = time.strftime("%Y-%m-%d")
                    if (
                        configured()
                        and time.localtime().tm_hour == s["digest_hour"]
                        and s["last_digest"] != today
                    ):
                        accounts.save_settings({"last_digest": today})
                        send(make_summary())
            except Exception as exc:  # noqa: BLE001
                logger.warning("Digest loop failure for uid=%s: %s", uid, exc)
                _digest_failures += 1


def keep_awake_loop(is_busy: Callable[[], Any]) -> None:
    """Stops Windows going to sleep while something is recording or waiting to post."""
    if sys.platform != "win32":
        return  # servers don't go to sleep
    import ctypes

    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    state = None
    while True:
        want = bool(is_busy())
        if want != state:
            windll.kernel32.SetThreadExecutionState(
                ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if want else 0)
            )
            state = want
        time.sleep(30)
