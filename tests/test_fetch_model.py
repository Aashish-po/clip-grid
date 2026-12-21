"""Unit tests for app/fetch_model.py - Speech model registry and validation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from app import fetch_model


class FetchModelTests(unittest.TestCase):
    def test_model_key_regex_valid(self) -> None:
        """_MODEL_KEY_RE matches valid model identifiers."""
        valid = ["en", "ar", "hi-IN", "model_1", "model-key", "a" * 64]
        for v in valid:
            self.assertTrue(
                fetch_model._MODEL_KEY_RE.fullmatch(v),
                f"Should match: {v}",
            )

    def test_model_key_regex_invalid(self) -> None:
        """_MODEL_KEY_RE rejects invalid model identifiers."""
        invalid = [
            "",
            "-start",
            "has space",
            "has/slash",
            "has\\backslash",
            "a" * 65,
        ]
        for v in invalid:
            self.assertFalse(
                fetch_model._MODEL_KEY_RE.fullmatch(v),
                f"Should not match: {v}",
            )
        # "end-" actually matches the regex (hyphen allowed at end), so test separately
        self.assertTrue(fetch_model._MODEL_KEY_RE.fullmatch("end-"))

    def test_model_key_or_raise_valid(self) -> None:
        """_model_key_or_raise returns key for valid input."""
        self.assertEqual(fetch_model._model_key_or_raise("en"), "en")
        self.assertEqual(fetch_model._model_key_or_raise("  ar  "), "ar")

    def test_model_key_or_raise_invalid_format(self) -> None:
        """_model_key_or_raise raises ValueError for invalid format."""
        with self.assertRaises(ValueError):
            fetch_model._model_key_or_raise("invalid key")

    def test_model_key_or_raise_unknown(self) -> None:
        """_model_key_or_raise raises KeyError for unknown model."""
        with self.assertRaises(KeyError):
            fetch_model._model_key_or_raise("unknown", allowed_models={"en": {}})

    def test_model_key_or_raise_normalizes_key(self) -> None:
        """_model_key_or_raise normalizes key from allowed_models."""
        # This tests the case where allowed_models has different case
        allowed: dict[str, dict[str, Any]] = {"EN": {}}
        # The function does exact match, so this should raise KeyError
        with self.assertRaises(KeyError):
            fetch_model._model_key_or_raise("en", allowed_models=allowed)

    def test_model_path_valid(self) -> None:
        """_model_path returns correct path for valid input."""
        cache_root = Path("/tmp/models")
        path = fetch_model._model_path(cache_root, "en")
        self.assertEqual(path, Path("/tmp/models/en").resolve())

    def test_model_path_with_parts(self) -> None:
        """_model_path joins additional path segments."""
        cache_root = Path("/tmp/models")
        path = fetch_model._model_path(cache_root, "en", "tokens.txt")
        self.assertEqual(path, Path("/tmp/models/en/tokens.txt").resolve())

    def test_model_path_escapes_cache_root(self) -> None:
        """_model_path raises ValueError if path escapes cache root."""
        cache_root = Path("/tmp/models")
        with self.assertRaises(ValueError):
            fetch_model._model_path(cache_root, "en", "..", "escape")

    def test_model_path_invalid_segment(self) -> None:
        """_model_path raises ValueError for invalid path segments."""
        cache_root = Path("/tmp/models")
        with self.assertRaises(ValueError):
            fetch_model._model_path(cache_root, "en", "..")
        with self.assertRaises(ValueError):
            fetch_model._model_path(cache_root, "en", ".")
        with self.assertRaises(ValueError):
            fetch_model._model_path(cache_root, "en", "has/slash")
        with self.assertRaises(ValueError):
            fetch_model._model_path(cache_root, "en", "has\\backslash")

    def test_within_models_dir(self) -> None:
        """_within_models_dir returns path within models directory."""
        with patch("app.fetch_model.config.MODELS_DIR", Path("/tmp/models")):
            path = fetch_model._within_models_dir("speech-model-en.tar.bz2")
            self.assertEqual(
                path, Path("/tmp/models/speech-model-en.tar.bz2").resolve()
            )

    def test_within_models_dir_escapes(self) -> None:
        """_within_models_dir raises ValueError if path escapes."""
        with (
            patch("app.fetch_model.config.MODELS_DIR", Path("/tmp/models")),
            self.assertRaises(ValueError),
        ):
            fetch_model._within_models_dir("..", "escape")

    def test_known_languages(self) -> None:
        """known() returns True for languages in MODELS."""
        for lang in fetch_model.MODELS:
            self.assertTrue(fetch_model.known(lang))
        self.assertFalse(fetch_model.known("xx"))

    def test_label(self) -> None:
        """label() returns display name for known languages."""
        self.assertEqual(fetch_model.label("en"), "English")
        self.assertEqual(fetch_model.label("ar"), "Arabic")
        self.assertEqual(fetch_model.label("unknown"), "unknown")

    def test_folder(self) -> None:
        """folder() returns model directory path."""
        with patch("app.fetch_model.config.MODELS_DIR", Path("/tmp/models")):
            # MODELS["en"][1] is config.ASR_MODEL_NAME at module load time
            expected_folder = fetch_model.MODELS["en"][1]
            path = fetch_model.folder("en")
            # Both paths should resolve to the same location
            self.assertEqual(
                path.resolve(), (Path("/tmp/models") / expected_folder).resolve()
            )

    def test_folder_escapes_raises(self) -> None:
        """folder() raises ValueError if path escapes models directory."""
        english_model = fetch_model.MODELS["en"]
        escaping_model = (english_model[0], "../escape", *english_model[2:])
        with (
            patch("app.fetch_model.config.MODELS_DIR", Path("/tmp/models")),
            patch.dict(fetch_model.MODELS, {"en": escaping_model}),
            self.assertRaises(ValueError),
        ):
            fetch_model.folder("en")

    @patch("app.fetch_model.folder")
    def test_ready_true(self, mock_folder: MagicMock) -> None:
        """ready() returns True when all model files exist."""
        mock_dir = MagicMock()
        mock_dir.is_file.return_value = True
        mock_dir.glob.side_effect = [
            [MagicMock()],  # tokens.txt
            [MagicMock()],  # encoder
            [MagicMock()],  # decoder
            [MagicMock()],  # joiner
        ]
        mock_folder.return_value = mock_dir

        result = fetch_model.ready("en")
        self.assertTrue(result)

    @patch("app.fetch_model.folder")
    def test_ready_false_missing_tokens(self, mock_folder: MagicMock) -> None:
        """ready() returns False when tokens.txt missing."""
        mock_dir = MagicMock()
        mock_dir.is_file.return_value = False
        mock_folder.return_value = mock_dir

        result = fetch_model.ready("en")
        self.assertFalse(result)

    @patch("app.fetch_model.folder")
    def test_ready_false_missing_encoder(self, mock_folder: MagicMock) -> None:
        """ready() returns False when encoder missing."""
        mock_dir = MagicMock()
        mock_dir.is_file.return_value = True
        mock_dir.glob.side_effect = [
            [MagicMock()],  # tokens.txt
            [],  # encoder missing
        ]
        mock_folder.return_value = mock_dir

        result = fetch_model.ready("en")
        self.assertFalse(result)

    def test_status_ready(self) -> None:
        """status() returns 'ready' when model ready."""
        with patch("app.fetch_model.ready", return_value=True):
            self.assertEqual(fetch_model.status("en"), "ready")

    def test_status_downloading(self) -> None:
        """status() returns 'downloading' when download in progress."""
        fetch_model.state["en"]["doing"] = True
        with patch("app.fetch_model.ready", return_value=False):
            self.assertEqual(fetch_model.status("en"), "downloading")
        fetch_model.state["en"]["doing"] = False

    def test_status_missing(self) -> None:
        """status() returns 'missing' when not ready and not downloading."""
        with patch("app.fetch_model.ready", return_value=False):
            self.assertEqual(fetch_model.status("en"), "missing")

    def test_models_dict_structure(self) -> None:
        """MODELS dict has expected structure for each language."""
        for info in fetch_model.MODELS.values():
            self.assertEqual(len(info), 6)
            name, folder_name, url, size_mb, credit, sha256 = info
            self.assertIsInstance(name, str)
            self.assertIsInstance(folder_name, str)
            self.assertIsInstance(url, str)
            self.assertIsInstance(size_mb, int)
            self.assertIsInstance(credit, str)
            self.assertIsInstance(sha256, str)
            self.assertTrue(len(name) > 0)
            self.assertTrue(len(folder_name) > 0)
            # URL can be empty for models without a configured download URL
            self.assertGreater(size_mb, 0)

    def test_default_language(self) -> None:
        """DEFAULT is a known language."""
        self.assertIn(fetch_model.DEFAULT, fetch_model.MODELS)

    def test_state_initialized(self) -> None:
        """state dict is initialized for all languages."""
        for lang in fetch_model.MODELS:
            self.assertIn(lang, fetch_model.state)
            self.assertIn("doing", fetch_model.state[lang])
            self.assertIn("percent", fetch_model.state[lang])
            self.assertIn("error", fetch_model.state[lang])

    def test_locks_initialized(self) -> None:
        """_locks dict has a lock for each language."""
        for lang in fetch_model.MODELS:
            self.assertIn(lang, fetch_model._locks)
            self.assertIsInstance(
                fetch_model._locks[lang], type(fetch_model._locks["en"])
            )

    def test_wrong_file_exception(self) -> None:
        """WrongFile exception can be raised and caught."""
        with self.assertRaises(fetch_model.WrongFile):
            raise fetch_model.WrongFile("test error")

    def test_yamnet_path_is_inside_models_dir(self) -> None:
        """The .onnx lives at models/yamnet/yamnet.onnx, inside the models dir."""
        with patch("app.fetch_model.config.MODELS_DIR", Path("/tmp/models")):
            self.assertEqual(
                fetch_model.yamnet_path(),
                (Path("/tmp/models") / "yamnet" / "yamnet.onnx").resolve(),
            )

    def test_yamnet_ready_false_when_missing(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("app.fetch_model.config.MODELS_DIR", Path(tmp)),
        ):
            self.assertFalse(fetch_model.yamnet_ready())
            p = fetch_model.yamnet_path()
            p.parent.mkdir(parents=True)
            p.write_bytes(b"")
            self.assertFalse(fetch_model.yamnet_ready())  # empty file is not a model
            p.write_bytes(b"onnx")
            self.assertTrue(fetch_model.yamnet_ready())

    def test_yamnet_sha_mismatch_is_wrong_file(self) -> None:
        """A downloaded file whose SHA-256 differs from the pin raises WrongFile, nothing replaces the model."""
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("app.fetch_model.config.MODELS_DIR", Path(tmp)),
            patch("app.fetch_model.config.YAMNET_SHA256", "0" * 64),
            patch("app.fetch_model._save_url", return_value="f" * 64),
        ):
            with self.assertRaises(fetch_model.WrongFile):
                fetch_model.ensure_yamnet()
            self.assertFalse(fetch_model.yamnet_ready())

    def test_yamnet_not_in_speech_models(self) -> None:
        """The speech registry is untouched: yamnet is not a language."""
        self.assertNotIn("yamnet", fetch_model.MODELS)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
