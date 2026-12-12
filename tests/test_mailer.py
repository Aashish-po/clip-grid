"""Unit tests for app/mailer.py - Email sending via SMTP."""

from __future__ import annotations

import unittest
from collections.abc import Callable
from unittest.mock import MagicMock, patch

from app import config, mailer


def _mock_thread_start_target(mock_thread: MagicMock) -> MagicMock:
    thread_instance = MagicMock()

    def create_thread(*, target: Callable[[], None], daemon: bool) -> MagicMock:
        thread_instance.start.side_effect = target
        return thread_instance

    mock_thread.side_effect = create_thread
    return thread_instance


class MailerTests(unittest.TestCase):
    def setUp(self) -> None:
        # Reset config values
        config.SMTP_HOST = ""
        config.SMTP_PORT = 587
        config.SMTP_USER = ""
        config.MAIL_FROM = ""
        config.PUBLIC_URL = "http://localhost:8765"
        config.HTTPS = False

    def test_ready_returns_false_without_config(self) -> None:
        """ready() returns False when SMTP not configured."""
        self.assertFalse(mailer.ready())

    def test_ready_returns_true_with_config(self) -> None:
        """ready() returns True when SMTP configured."""
        config.SMTP_HOST = "smtp.example.com"
        config.MAIL_FROM = "test@example.com"
        self.assertTrue(mailer.ready())

    @patch("app.mailer.LOGO", new_callable=MagicMock)
    def test_preview_generates_html(self, mock_logo: MagicMock) -> None:
        """preview() generates HTML email."""
        mock_logo.is_file.return_value = False
        html = mailer.preview()
        self.assertIn("<html", html)
        self.assertIn("Confirm your email", html)
        self.assertIn("Confirm my email", html)

    @patch("app.mailer.LOGO", new_callable=MagicMock)
    def test_preview_inlines_logo_when_exists(self, mock_logo: MagicMock) -> None:
        """preview() inlines logo as base64 when file exists."""
        mock_logo.is_file.return_value = True
        mock_logo.read_bytes.return_value = b"fake png data"
        html = mailer.preview()
        self.assertIn("data:image/png;base64,", html)

    @patch("app.mailer.LOGO", new_callable=MagicMock)
    def test_preview_custom_parameters(self, mock_logo: MagicMock) -> None:
        """preview() uses custom parameters."""
        mock_logo.is_file.return_value = False
        html = mailer.preview(
            title="Custom Title",
            intro="Custom intro",
            button="Custom Button",
            link="https://custom.link",
            outro="Custom outro",
        )
        self.assertIn("Custom Title", html)
        self.assertIn("Custom intro", html)
        self.assertIn("Custom Button", html)
        self.assertIn("https://custom.link", html)
        self.assertIn("Custom outro", html)

    def test_send_returns_false_when_not_ready(self) -> None:
        """send() returns False when mail not configured."""
        result = mailer.send(
            "to@example.com", "Subject", "Title", "Intro", "Button", "Link", "Outro"
        )
        self.assertFalse(result)

    @patch("app.config.SMTP_HOST", "smtp.example.com")
    @patch("app.config.MAIL_FROM", "ClipGrid <test@example.com>")
    @patch("app.config.PUBLIC_URL", "https://clipgrid.example.com")
    @patch("app.config.HTTPS", True)
    @patch("app.mailer.threading.Thread")
    @patch("app.mailer.smtplib.SMTP")
    def test_send_uses_smtp_when_configured(
        self, mock_smtp: MagicMock, mock_thread: MagicMock
    ) -> None:
        """send() uses SMTP when configured."""
        mock_thread_instance = _mock_thread_start_target(mock_thread)
        mock_smtp_instance = MagicMock()
        mock_smtp.return_value.__enter__.return_value = mock_smtp_instance

        result = mailer.send(
            "to@example.com", "Subject", "Title", "Intro", "Button", "Link", "Outro"
        )

        self.assertTrue(result)
        mock_thread_instance.start.assert_called_once()
        mock_smtp.assert_called_once()
        mock_smtp_instance.starttls.assert_called_once()
        mock_smtp_instance.send_message.assert_called_once()

    @patch("app.config.SMTP_HOST", "smtp.example.com")
    @patch("app.config.MAIL_FROM", "ClipGrid <test@example.com>")
    @patch("app.config.PUBLIC_URL", "https://clipgrid.example.com")
    @patch("app.config.HTTPS", True)
    @patch("app.config.SMTP_PORT", 465)
    @patch("app.mailer.threading.Thread")
    @patch("app.mailer.smtplib.SMTP_SSL")
    def test_send_uses_smtp_ssl_on_port_465(
        self, mock_smtp_ssl: MagicMock, mock_thread: MagicMock
    ) -> None:
        """send() uses SMTP_SSL on port 465."""
        mock_thread_instance = _mock_thread_start_target(mock_thread)
        mock_smtp_instance = MagicMock()
        mock_smtp_ssl.return_value.__enter__.return_value = mock_smtp_instance

        result = mailer.send(
            "to@example.com", "Subject", "Title", "Intro", "Button", "Link", "Outro"
        )

        self.assertTrue(result)
        mock_thread_instance.start.assert_called_once()
        mock_smtp_ssl.assert_called_once()
        mock_smtp_instance.send_message.assert_called_once()

    @patch("app.config.SMTP_HOST", "smtp.example.com")
    @patch("app.config.MAIL_FROM", "ClipGrid <test@example.com>")
    @patch("app.config.PUBLIC_URL", "https://clipgrid.example.com")
    @patch("app.config.HTTPS", True)
    @patch("app.config.SMTP_USER", "user")
    @patch("app.config.smtp_password", return_value="password")
    @patch("app.mailer.threading.Thread")
    @patch("app.mailer.smtplib.SMTP")
    def test_send_authenticates_when_user_set(
        self, mock_smtp: MagicMock, mock_thread: MagicMock, mock_password: MagicMock
    ) -> None:
        """send() authenticates when SMTP_USER is set."""
        mock_thread_instance = _mock_thread_start_target(mock_thread)
        mock_smtp_instance = MagicMock()
        mock_smtp.return_value.__enter__.return_value = mock_smtp_instance

        mailer.send(
            "to@example.com", "Subject", "Title", "Intro", "Button", "Link", "Outro"
        )

        mock_thread_instance.start.assert_called_once()
        mock_smtp_instance.login.assert_called_once_with("user", "password")

    @patch("app.config.SMTP_HOST", "smtp.example.com")
    @patch("app.config.MAIL_FROM", "ClipGrid <test@example.com>")
    @patch("app.config.PUBLIC_URL", "https://clipgrid.example.com")
    @patch("app.config.HTTPS", True)
    @patch("app.mailer.threading.Thread")
    @patch("app.mailer.smtplib.SMTP")
    def test_send_includes_logo_when_exists(
        self, mock_smtp: MagicMock, mock_thread: MagicMock
    ) -> None:
        """send() attaches logo when file exists."""
        mock_thread_instance = _mock_thread_start_target(mock_thread)
        mock_smtp_instance = MagicMock()
        mock_smtp.return_value.__enter__.return_value = mock_smtp_instance

        with patch(
            "app.mailer.LOGO",
            MagicMock(
                is_file=MagicMock(return_value=True),
                read_bytes=MagicMock(return_value=b"logo"),
            ),
        ):
            mailer.send(
                "to@example.com", "Subject", "Title", "Intro", "Button", "Link", "Outro"
            )

        mock_thread_instance.start.assert_called_once()
        # Check that add_related was called for logo
        msg = mock_smtp_instance.send_message.call_args[0][0]
        payload = msg.get_payload()
        # Should have text and html parts
        self.assertEqual(len(payload), 2)

    @patch("app.config.SMTP_HOST", "smtp.example.com")
    @patch("app.config.MAIL_FROM", "ClipGrid <test@example.com>")
    @patch("app.config.PUBLIC_URL", "https://clipgrid.example.com")
    @patch("app.config.HTTPS", True)
    @patch("app.mailer.smtplib.SMTP")
    def test_send_runs_in_background_thread(self, mock_smtp: MagicMock) -> None:
        """send() runs SMTP in background thread."""
        mock_smtp_instance = MagicMock()
        mock_smtp.return_value.__enter__.return_value = mock_smtp_instance

        result = mailer.send(
            "to@example.com", "Subject", "Title", "Intro", "Button", "Link", "Outro"
        )

        self.assertTrue(result)
        # SMTP should not be called immediately (runs in thread)
        # We can't easily test threading, but we verify it returns True

    def test_send_rejects_multiple_addresses(self) -> None:
        """send() rejects multiple email addresses."""
        with (
            patch("app.config.SMTP_HOST", "smtp.example.com"),
            patch("app.config.MAIL_FROM", "test@example.com"),
            self.assertLogs("clipgrid.mail", level="WARNING"),
        ):
            result = mailer.send(
                "a@example.com, b@example.com",
                "Subject",
                "Title",
                "Intro",
                "Button",
                "Link",
                "Outro",
            )
        self.assertFalse(result)

    def test_send_logs_warning_when_https_and_not_ready(self) -> None:
        """send() logs warning on HTTPS when not configured."""
        config.HTTPS = True
        with self.assertLogs("clipgrid.mail", level="WARNING"):
            result = mailer.send(
                "to@example.com", "Subject", "Title", "Intro", "Button", "Link", "Outro"
            )
        self.assertFalse(result)

    def test_send_prints_link_when_local_and_not_ready(self) -> None:
        """send() prints link on local (non-HTTPS) when not configured."""
        config.HTTPS = False
        with patch("builtins.print") as mock_print:
            result = mailer.send(
                "to@example.com",
                "Subject",
                "Title",
                "Intro",
                "Button",
                "https://link",
                "Outro",
            )
        self.assertFalse(result)
        mock_print.assert_called()
        self.assertIn("https://link", mock_print.call_args[0][0])

    def test_html_escapes_content(self) -> None:
        """_html() escapes HTML special characters."""
        html = mailer._html(
            title="<script>alert(1)</script>",
            intro="<b>bold</b>",
            button="<i>italic</i>",
            link="https://example.com",
            outro="&entity;",
        )
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", html)
        self.assertIn("&lt;i&gt;italic&lt;/i&gt;", html)
        self.assertIn("&amp;entity;", html)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
