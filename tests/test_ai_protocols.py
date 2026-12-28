from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import ai


class FakeResponse:
    def __init__(self, data: dict[str, Any], status_code: int = 200) -> None:
        self.data = data
        self.status_code = status_code
        self.text = json.dumps(data)

    def json(self) -> dict[str, Any]:
        return self.data


class AIProtocolTests(unittest.TestCase):
    def test_remote_http_custom_endpoint_is_rejected_on_save(self) -> None:
        saved = ai._saved.copy()
        try:
            with tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / "ai.json"
                with (
                    patch.object(ai, "_file", return_value=target),
                    self.assertRaisesRegex(ValueError, "Use HTTPS"),
                ):
                    ai.save(
                        "custom",
                        ["sample-model"],
                        "http://api.example.test/v1",
                        "test-key",
                        protocol_id="openai_responses",
                    )
                self.assertFalse(target.exists())
        finally:
            ai._saved.clear()
            ai._saved.update(saved)

    def test_loopback_http_custom_endpoints_are_allowed(self) -> None:
        for address in (
            "http://localhost:1234/v1",
            "http://127.0.0.2:1234/v1",
            "http://[::1]:1234/v1",
        ):
            with self.subTest(address=address):
                self.assertEqual(ai.validate_endpoint_url(address), address)

    def test_call_blocks_legacy_remote_http_endpoint_before_sending_key(self) -> None:
        with (
            patch.object(ai, "base_url", return_value="http://api.example.test/v1"),
            patch.object(ai, "key", return_value="test-key"),
            patch.object(ai, "protocol", return_value="openai_responses"),
            patch.object(httpx, "post") as post,
            self.assertRaisesRegex(ai.AIError, "Use HTTPS"),
        ):
            ai.call("sample-model", "test", {"type": "OBJECT"})
        post.assert_not_called()

    def test_remote_http_model_discovery_is_rejected_before_request(self) -> None:
        with (
            patch.object(httpx, "get") as get,
            self.assertRaisesRegex(ValueError, "Use HTTPS"),
        ):
            ai.list_models(
                "custom",
                address="http://api.example.test/v1",
                with_key="test-key",
                protocol_id="openai_responses",
            )
        get.assert_not_called()

    def test_responses_protocol_posts_to_responses_and_parses_output(self) -> None:
        response = FakeResponse(
            {
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": '{"items":[{"score":7}]}',
                            }
                        ],
                    }
                ],
                "usage": {"input_tokens": 12, "output_tokens": 4},
            }
        )
        with (
            patch.object(ai, "protocol", return_value="openai_responses"),
            patch.object(ai, "base_url", return_value="https://api.example.test/v1"),
            patch.object(ai, "key", return_value="test-key"),
            patch.object(httpx, "post", return_value=response) as post,
        ):
            result = ai.call("sample-model", "score this", {"type": "ARRAY"})

        self.assertEqual(result, ([{"score": 7}], 12, 4))
        self.assertEqual(
            post.call_args.args[0], "https://api.example.test/v1/responses"
        )
        request = post.call_args.kwargs
        self.assertEqual(request["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(request["json"]["text"]["format"]["type"], "json_object")
        self.assertFalse(request["json"]["store"])

    def test_responses_protocol_sends_images(self) -> None:
        response = FakeResponse(
            {
                "output_text": "A person",
                "usage": {"input_tokens": 9, "output_tokens": 2},
            }
        )
        with (
            patch.object(ai, "ready", return_value=True),
            patch.object(ai, "models", return_value=["vision-model"]),
            patch.object(ai, "protocol", return_value="openai_responses"),
            patch.object(ai, "base_url", return_value="https://api.example.test/v1"),
            patch.object(ai, "key", return_value="test-key"),
            patch.object(httpx, "post", return_value=response) as post,
        ):
            result = ai.see("Describe this", b"image")

        self.assertEqual(result, ("A person", 9, 2))
        request = post.call_args.kwargs["json"]
        self.assertEqual(request["input"][0]["content"][0]["type"], "input_text")
        self.assertEqual(request["input"][0]["content"][1]["type"], "input_image")

    def test_custom_anthropic_protocol_posts_to_messages(self) -> None:
        response = FakeResponse(
            {
                "content": [{"type": "text", "text": '{"items":[{"ok":true}]}'}],
                "usage": {"input_tokens": 6, "output_tokens": 3},
            }
        )
        with (
            patch.object(ai, "protocol", return_value="anthropic"),
            patch.object(ai, "base_url", return_value="https://api.example.test/v1"),
            patch.object(ai, "key", return_value="test-key"),
            patch.object(httpx, "post", return_value=response) as post,
        ):
            result = ai.call("sample-model", "check this", {"type": "ARRAY"})

        self.assertEqual(result, ([{"ok": True}], 6, 3))
        self.assertEqual(post.call_args.args[0], "https://api.example.test/v1/messages")
        self.assertEqual(post.call_args.kwargs["headers"]["x-api-key"], "test-key")

    def test_custom_gemini_protocol_uses_generate_content_endpoint(self) -> None:
        response = FakeResponse(
            {
                "candidates": [{"content": {"parts": [{"text": '{"score": 7}'}]}}],
                "usageMetadata": {"promptTokenCount": 5, "totalTokenCount": 8},
            }
        )
        with (
            patch.object(ai, "provider", return_value="custom"),
            patch.object(ai, "protocol", return_value="gemini"),
            patch.object(
                ai, "base_url", return_value="https://gemini.example.test/v1beta"
            ),
            patch.object(ai, "key", return_value="test-key"),
            patch.object(httpx, "post", return_value=response) as post,
        ):
            result = ai.call("gemini-2.5-flash", "score this", {"type": "OBJECT"})

        self.assertEqual(result, ({"score": 7}, 5, 3))
        self.assertEqual(
            post.call_args.args[0],
            "https://gemini.example.test/v1beta/models/gemini-2.5-flash:generateContent",
        )
        self.assertEqual(post.call_args.kwargs["headers"]["x-goog-api-key"], "test-key")

    def test_custom_gemini_model_list_uses_base_url_and_key(self) -> None:
        response = FakeResponse(
            {
                "models": [
                    {
                        "name": "models/gemini-2.5-flash",
                        "supportedGenerationMethods": ["generateContent"],
                    }
                ]
            }
        )
        with patch.object(httpx, "get", return_value=response) as get:
            found = ai.list_models(
                "custom",
                address="https://gemini.example.test/v1beta",
                with_key="test-key",
                protocol_id="gemini",
            )

        self.assertEqual(found, ["gemini-2.5-flash"])
        self.assertEqual(
            get.call_args.args[0], "https://gemini.example.test/v1beta/models"
        )
        self.assertEqual(get.call_args.kwargs["headers"]["x-goog-api-key"], "test-key")

    def test_save_persists_custom_protocol(self) -> None:
        saved = ai._saved.copy()
        fake = FakeKeyring()
        try:
            with tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / "ai.json"
                with (
                    patch.object(ai, "_file", return_value=target),
                    patch.object(ai, "keyring", fake),
                ):
                    result = ai.save(
                        "custom",
                        ["sample-model"],
                        "https://api.example.test/v1",
                        "test-key",
                        protocol_id="openai_responses",
                    )
                    stored = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(stored["protocol"], "openai_responses")
            self.assertEqual(result["protocol"], "openai_responses")
        finally:
            ai._saved.clear()
            ai._saved.update(saved)


class FakeKeyring:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username), None)


class AIKeyPersistenceTests(unittest.TestCase):
    def test_key_survives_reopen_without_keyring(self) -> None:
        fake = FakeKeyring()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "ai.json"
            with (
                patch.object(ai, "_file", return_value=target),
                patch.object(ai, "keyring", fake),
            ):
                ai._keyring_set("gemini", "test-key-1234")
                self.assertTrue((Path(directory) / "ai.secrets.enc").exists())
                # Reopen under a Python with no keyring module at all.
                with patch.object(ai, "keyring", None):
                    self.assertEqual(ai._keyring_get("gemini"), "test-key-1234")

    def test_fallback_is_newest_after_rotation_without_keyring(self) -> None:
        fake = FakeKeyring()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "ai.json"
            with (
                patch.object(ai, "_file", return_value=target),
                patch.object(ai, "keyring", fake),
            ):
                ai._keyring_set("gemini", "old-key-1111")
                with patch.object(ai, "keyring", None):
                    ai._keyring_set("gemini", "new-key-2222")
                self.assertEqual(ai._keyring_get("gemini"), "new-key-2222")

    def test_vault_only_key_heals_into_fallback(self) -> None:
        fake = FakeKeyring()
        fake.set_password("clipgrid", "ai:gemini", "vault-key-9999")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "ai.json"
            with (
                patch.object(ai, "_file", return_value=target),
                patch.object(ai, "keyring", fake),
            ):
                self.assertEqual(ai._keyring_get("gemini"), "vault-key-9999")
                fake.delete_password("clipgrid", "ai:gemini")
                with patch.object(ai, "keyring", None):
                    self.assertEqual(ai._keyring_get("gemini"), "vault-key-9999")


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
