"""Unit tests for app/alerts.py - Phone notifications via Discord, Telegram, WhatsApp, SMS."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app import accounts, alerts


class AlertsTests(unittest.TestCase):
    def setUp(self) -> None:
        alerts._digest_failures = 0

    @patch("app.alerts.accounts.settings")
    def test_configured_no_channels(self, mock_settings: MagicMock) -> None:
        """configured() returns False when no channels set up."""
        mock_settings.return_value = {}
        self.assertFalse(alerts.configured())

    @patch("app.alerts.accounts.settings")
    def test_configured_discord(self, mock_settings: MagicMock) -> None:
        """configured() returns True with Discord webhook."""
        mock_settings.return_value = {
            "discord_webhook": "https://discord.com/webhook/123"
        }
        self.assertTrue(alerts.configured())

    @patch("app.alerts.accounts.settings")
    def test_configured_telegram(self, mock_settings: MagicMock) -> None:
        """configured() returns True with Telegram token and chat."""
        mock_settings.return_value = {
            "telegram_token": "bot123",
            "telegram_chat": "456",
        }
        self.assertTrue(alerts.configured())

    @patch("app.alerts.accounts.settings")
    def test_configured_whatsapp(self, mock_settings: MagicMock) -> None:
        """configured() returns True with WhatsApp credentials."""
        mock_settings.return_value = {
            "whatsapp_token": "token",
            "whatsapp_phone_id": "phone_id",
            "whatsapp_number": "+1234567890",
        }
        self.assertTrue(alerts.configured())

    @patch("app.alerts.accounts.settings")
    def test_configured_sms(self, mock_settings: MagicMock) -> None:
        """configured() returns True with SMS credentials."""
        mock_settings.return_value = {
            "sms_sid": "sid",
            "sms_token": "token",
            "sms_from": "+1234567890",
            "sms_number": "+0987654321",
        }
        self.assertTrue(alerts.configured())

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_discord_success(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() returns no problems when Discord succeeds."""
        mock_settings.return_value = {
            "discord_webhook": "https://discord.com/webhook/123"
        }
        mock_post.return_value = MagicMock(status_code=200)

        problems = alerts.send("Test message")
        self.assertEqual(problems, [])

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_discord_failure(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() returns problem when Discord fails."""
        mock_settings.return_value = {
            "discord_webhook": "https://discord.com/webhook/123"
        }
        mock_post.return_value = MagicMock(status_code=400)

        problems = alerts.send("Test message")
        self.assertIn("Discord said 400", problems)

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_discord_exception(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() returns problem when Discord raises exception."""
        mock_settings.return_value = {
            "discord_webhook": "https://discord.com/webhook/123"
        }
        mock_post.side_effect = ConnectionError("network error")

        problems = alerts.send("Test message")
        self.assertTrue(any("Discord" in p for p in problems))

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_telegram_success(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() works with Telegram."""
        mock_settings.return_value = {
            "telegram_token": "bot123",
            "telegram_chat": "456",
        }
        mock_post.return_value = MagicMock(status_code=200)

        problems = alerts.send("Test message")
        self.assertEqual(problems, [])

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_telegram_hides_token_in_error(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() doesn't leak Telegram token in error messages."""
        mock_settings.return_value = {
            "telegram_token": "secret_token",
            "telegram_chat": "456",
        }
        mock_post.side_effect = ConnectionError("network error with secret_token")

        problems = alerts.send("Test message")
        self.assertTrue(any("Telegram" in p for p in problems))
        self.assertNotIn("secret_token", str(problems))

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_whatsapp_success(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() works with WhatsApp."""
        mock_settings.return_value = {
            "whatsapp_token": "token",
            "whatsapp_phone_id": "phone_id",
            "whatsapp_number": "+1234567890",
        }
        mock_post.return_value = MagicMock(status_code=200)

        problems = alerts.send("Test message")
        self.assertEqual(problems, [])

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_sms_success(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() works with SMS."""
        mock_settings.return_value = {
            "sms_sid": "sid",
            "sms_token": "token",
            "sms_from": "+1234567890",
            "sms_number": "+0987654321",
        }
        mock_post.return_value = MagicMock(status_code=200)

        problems = alerts.send("Test message")
        self.assertEqual(problems, [])

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_multiple_channels(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() tries all configured channels."""
        mock_settings.return_value = {
            "discord_webhook": "https://discord.com/webhook/123",
            "telegram_token": "bot123",
            "telegram_chat": "456",
        }
        mock_post.return_value = MagicMock(status_code=200)

        problems = alerts.send("Test message")
        self.assertEqual(problems, [])
        self.assertEqual(mock_post.call_count, 2)

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_blocks_internal_custom_webhook(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() never posts to a literal internal destination."""
        for url in (
            "http://127.0.0.1:8765/hook",
            "http://169.254.169.254/latest/meta-data/",
            "http://localhost:8765/hook",
            "http://192.168.1.50/hook",
        ):
            mock_settings.return_value = {"custom_webhook": url}
            problems = alerts.send("Test message")
            self.assertTrue(any("blocked internal" in p for p in problems), url)
        mock_post.assert_not_called()

    def test_webhook_url_is_internal_literals(self) -> None:
        """Literal internal hosts are internal; public hosts/IPs are not."""
        for url in (
            "http://127.0.0.1/hook",
            "http://10.0.0.5/hook",
            "http://[::1]/hook",
            "https://localhost/hook",
            "http://nas/hook",
            "http://printer.local/hook",
        ):
            self.assertTrue(accounts.webhook_url_is_internal(url), url)
        for url in (
            "https://discord.com/api/webhooks/123",
            "https://hooks.example.com/hook",
            "http://8.8.8.8/hook",
        ):
            self.assertFalse(accounts.webhook_url_is_internal(url), url)

    def test_validate_public_webhook_rejects_dns_to_private(self) -> None:
        """A public name resolving to a private address is rejected."""
        with (
            patch("app.ai_security.resolve_hostname", return_value=[("10.0.0.5", 4)]),
            self.assertRaises(ValueError),
        ):
            accounts._validate_public_webhook_url("https://hooks.example.com/hook")

    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.httpx.post")
    def test_send_truncates_long_message(
        self, mock_post: MagicMock, mock_settings: MagicMock
    ) -> None:
        """send() truncates messages to channel limits."""
        mock_settings.return_value = {
            "discord_webhook": "https://discord.com/webhook/123"
        }
        mock_post.return_value = MagicMock(status_code=200)

        long_msg = "x" * 5000
        alerts.send(long_msg)

        # Discord limit is 1900
        call_args = mock_post.call_args
        sent_content = call_args[1]["json"]["content"]
        self.assertLessEqual(len(sent_content), 1900)

    @patch("app.alerts.configured", return_value=False)
    @patch("app.alerts.ctx.uid_or_none", return_value="user1")
    @patch("app.notices.add")
    def test_notify_no_channels(
        self, mock_add: MagicMock, mock_uid: MagicMock, mock_configured: MagicMock
    ) -> None:
        """notify() adds in-app notice even when no external channels."""
        alerts.notify("Test notification")
        mock_add.assert_called_once()

    @patch("app.alerts.configured", return_value=True)
    @patch("app.alerts.send")
    @patch("app.alerts.ctx.bind")
    def test_notify_fire_and_forget(
        self, mock_bind: MagicMock, mock_send: MagicMock, mock_configured: MagicMock
    ) -> None:
        """notify() runs send in background thread."""
        mock_send.return_value = []

        alerts.notify("Test")
        # Should have started a thread
        mock_bind.assert_called()

    def test_digest_failures_counter(self) -> None:
        """digest_failures() returns failure count."""
        self.assertEqual(alerts.digest_failures(), 0)
        alerts._digest_failures = 5
        self.assertEqual(alerts.digest_failures(), 5)

    @patch("app.alerts.auth.user_ids", return_value=["user1", "user2"])
    @patch("app.alerts.accounts.settings")
    @patch("app.alerts.configured", return_value=True)
    @patch("app.alerts.send")
    @patch("app.alerts.ctx.as_user")
    def test_digest_loop_runs_for_each_user(
        self,
        mock_as_user: MagicMock,
        mock_send: MagicMock,
        mock_configured: MagicMock,
        mock_settings: MagicMock,
        mock_user_ids: MagicMock,
    ) -> None:
        """digest_loop() iterates over all users."""
        mock_settings.return_value = {"digest_hour": 12, "last_digest": "2024-01-01"}
        mock_send.return_value = []

        # Run one iteration by mocking time.sleep to raise
        with (
            patch("app.alerts.time.sleep", side_effect=[None, KeyboardInterrupt]),
            self.assertRaises(KeyboardInterrupt),
        ):
            alerts.digest_loop(lambda: "summary")

        # Should have been called for each user
        self.assertEqual(mock_as_user.call_count, 2)

    def test_keep_awake_loop_exits_on_keyboard_interrupt(self) -> None:
        """keep_awake_loop() exits on KeyboardInterrupt."""
        # The loop is Windows-only and needs ctypes.windll, neither of which
        # exists on the Linux/macOS test runners, so fake both.
        with (
            patch("sys.platform", "win32"),
            patch("ctypes.windll", MagicMock(), create=True),
            patch("app.alerts.time.sleep", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            alerts.keep_awake_loop(lambda: True)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
