"""Unit tests for app/logging_redaction.py - Secret redaction for logs and audit."""

from __future__ import annotations

import logging
import unittest

from app.logging_redaction import (
    SecretRedactingFilter,
    configure_redacted_logging,
    install_logging_security,
    mask_secret,
    redact_mapping,
    redact_text,
    redact_url,
)


class LoggingRedactionTests(unittest.TestCase):
    def test_mask_secret_short(self) -> None:
        """mask_secret() returns REDACTED for short values."""
        self.assertEqual(mask_secret("abc"), "[REDACTED]")
        self.assertEqual(mask_secret("1234"), "[REDACTED]")

    def test_mask_secret_long(self) -> None:
        """mask_secret() preserves suffix for long values."""
        self.assertEqual(mask_secret("abcdefghij", 4), "****ghij")
        self.assertEqual(mask_secret("sk-1234567890abcdef", 4), "****cdef")

    def test_redact_text_authorization_header(self) -> None:
        """redact_text() redacts Authorization headers."""
        text = "Authorization: Bearer sk-1234567890abcdef"
        result = redact_text(text)
        self.assertIn("[REDACTED]", result)
        self.assertNotIn("sk-1234567890abcdef", result)

    def test_redact_text_bearer_token(self) -> None:
        """redact_text() redacts standalone Bearer tokens."""
        text = 'token = "Bearer abcdefghijklmnop"'
        result = redact_text(text)
        self.assertIn("Bearer [REDACTED]", result)

    def test_redact_text_query_param_key(self) -> None:
        """redact_text() redacts sensitive query parameters."""
        text = 'url = "https://api.example.com?key=AIza1234567890"'
        result = redact_text(text)
        self.assertIn("key=[REDACTED]", result)
        self.assertNotIn("AIza1234567890", result)

    def test_redact_text_openai_key(self) -> None:
        """redact_text() redacts OpenAI API keys."""
        text = 'api_key = "sk-1234567890abcdef1234"'
        result = redact_text(text)
        self.assertEqual(result, 'api_key = "[REDACTED]"')

    def test_redact_text_anthropic_key(self) -> None:
        """redact_text() redacts Anthropic API keys."""
        text = 'key = "sk-ant-1234567890abcdef"'
        result = redact_text(text)
        self.assertEqual(result, 'key = "[REDACTED]"')

    def test_redact_text_google_key(self) -> None:
        """redact_text() redacts Google API keys."""
        text = 'key = "AIza1234567890abcdef1234567890"'
        result = redact_text(text)
        self.assertEqual(result, 'key = "[REDACTED]"')

    def test_redact_url_preserves_path(self) -> None:
        """redact_url() preserves URL path and host."""
        url = "https://api.example.com/v1/chat?key=secret123"
        result = redact_url(url)
        self.assertIn("https://api.example.com/v1/chat", result)
        # [REDACTED] gets URL-encoded
        self.assertIn("key=%5BREDACTED%5D", result)

    def test_redact_url_no_query(self) -> None:
        """redact_url() works on URLs without query."""
        url = "https://api.example.com/v1/chat"
        result = redact_url(url)
        self.assertEqual(result, url)

    def test_redact_url_multiple_sensitive_params(self) -> None:
        """redact_url() redacts all sensitive query params."""
        url = "https://api.example.com?key=abc&token=xyz&normal=keep"
        result = redact_url(url)
        # [REDACTED] gets URL-encoded
        self.assertIn("key=%5BREDACTED%5D", result)
        self.assertIn("token=%5BREDACTED%5D", result)
        self.assertIn("normal=keep", result)

    def test_redact_mapping_sensitive_keys(self) -> None:
        """redact_mapping() redacts sensitive dictionary keys."""
        data = {"authorization": "Bearer secret", "normal": "keep", "api_key": "key123"}
        result = redact_mapping(data)
        self.assertEqual(result["authorization"], "[REDACTED]")
        self.assertEqual(result["api_key"], "[REDACTED]")
        self.assertEqual(result["normal"], "keep")

    def test_redact_mapping_nested(self) -> None:
        """redact_mapping() recurses into nested dicts."""
        data = {"outer": {"authorization": "secret", "keep": "value"}}
        result = redact_mapping(data)
        self.assertEqual(result["outer"]["authorization"], "[REDACTED]")
        self.assertEqual(result["outer"]["keep"], "value")

    def test_redact_mapping_string_values(self) -> None:
        """redact_mapping() redacts secrets in string values."""
        data = {"message": "Bearer token123456789012"}
        result = redact_mapping(data)
        self.assertIn("[REDACTED]", result["message"])

    def test_secret_redacting_filter(self) -> None:
        """SecretRedactingFilter scrubs log records."""
        filter_ = SecretRedactingFilter()
        record = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname="",
            lineno=1,
            msg="Authorization: Bearer secret123",
            args=(),
            exc_info=None,
        )
        filter_.filter(record)
        self.assertIn("[REDACTED]", record.msg)
        self.assertNotIn("secret123", record.msg)

    def test_secret_redacting_filter_exc_text(self) -> None:
        """SecretRedactingFilter scrubs exception text."""
        filter_ = SecretRedactingFilter()
        try:
            raise ValueError("API key: sk-1234567890abcdef")
        except ValueError:
            import sys

            record = logging.LogRecord(
                name="test",
                level=logging.ERROR,
                pathname="",
                lineno=1,
                msg="Error occurred",
                args=(),
                exc_info=sys.exc_info(),
            )
        record.exc_text = "Traceback... API key: sk-1234567890abcdef"
        filter_.filter(record)
        self.assertIn("[REDACTED]", record.exc_text)

    def test_secret_redacting_filter_fresh_exception(self) -> None:
        """SecretRedactingFilter scrubs a fresh exc_info when later formatted."""
        filter_ = SecretRedactingFilter()
        try:
            raise ValueError("API key: sk-1234567890abcdef")
        except ValueError:
            import sys

            record = logging.LogRecord(
                name="test",
                level=logging.ERROR,
                pathname="",
                lineno=1,
                msg="Error occurred",
                args=(),
                exc_info=sys.exc_info(),
            )
        self.assertIsNone(record.exc_text)
        filter_.filter(record)
        formatted = logging.Formatter("%(message)s").format(record)
        self.assertNotIn("sk-1234567890abcdef", formatted)
        self.assertIn("[REDACTED]", formatted)
        self.assertIn("ValueError: API key:", formatted)

    def test_secret_redacting_filter_extra_attrs(self) -> None:
        """SecretRedactingFilter scrubs extra attributes on log record."""
        filter_ = SecretRedactingFilter()
        record = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname="",
            lineno=1,
            msg="test",
            args=(),
            exc_info=None,
        )
        record.extra_data = {"api_key": "secret123", "normal": "keep"}
        filter_.filter(record)
        extra_data = getattr(record, "extra_data", None)
        assert extra_data is not None
        self.assertEqual(extra_data["api_key"], "[REDACTED]")
        self.assertEqual(extra_data["normal"], "keep")

    def test_configure_redacted_logging(self) -> None:
        """configure_redacted_logging() attaches filter to root handlers."""
        configure_redacted_logging(logging.DEBUG)
        root = logging.getLogger()
        self.assertTrue(
            any(
                isinstance(f, SecretRedactingFilter)
                for h in root.handlers
                for f in h.filters
            )
        )
        self.assertEqual(root.level, logging.DEBUG)

    def test_install_logging_security(self) -> None:
        """install_logging_security() adds middleware to FastAPI app."""
        from fastapi import FastAPI

        app = FastAPI()
        # Should not raise
        install_logging_security(app)
        # Middleware should be added
        self.assertTrue(len(app.user_middleware) > 0)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
