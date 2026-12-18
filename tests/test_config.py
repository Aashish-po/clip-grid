"""Unit tests for app/config.py - Configuration and environment handling."""

from __future__ import annotations

import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import config


class ConfigTests(unittest.TestCase):
    def _reload_isolated(self) -> None:
        """Reload config as if no CLIPGRID_* env vars and no .env file existed.

        Default-value assertions must not depend on the developer's shell, their
        local .env, the test runner's env (tests/run.py sets CLIPGRID_PORT etc.),
        or values leaked by an earlier test's reload. _load_dotenv() cannot simply
        be patched out: reloading re-executes its `def` and the module-level call,
        so the .env file check itself is guarded for the duration of the reload.
        """
        clean_env = {
            k: v for k, v in os.environ.items() if not k.startswith("CLIPGRID_")
        }
        real_exists = Path.exists

        def _exists(path: Path) -> bool:
            return False if path.name == ".env" else real_exists(path)

        with (
            patch.dict(os.environ, clean_env, clear=True),
            patch.object(Path, "exists", _exists),
        ):
            importlib.reload(config)

    def setUp(self) -> None:
        super().setUp()
        self._reload_isolated()

    def tearDown(self) -> None:
        self._reload_isolated()
        super().tearDown()

    def test_root_path(self) -> None:
        """ROOT is the project root directory."""
        self.assertTrue(config.ROOT.is_dir())
        self.assertTrue((config.ROOT / "app").is_dir())

    def test_load_dotenv_reads_file(self) -> None:
        """_load_dotenv() reads .env file if it exists."""
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("TEST_VAR=hello\n# comment\nEMPTY_VAR=\n")
            with patch("app.config.ROOT", Path(tmp)):
                config._load_dotenv()
                self.assertEqual(os.environ.get("TEST_VAR"), "hello")
                self.assertEqual(os.environ.get("EMPTY_VAR"), "")

    def test_load_dotenv_ignores_missing(self) -> None:
        """_load_dotenv() handles missing .env gracefully."""
        with tempfile.TemporaryDirectory() as tmp, patch("app.config.ROOT", Path(tmp)):
            config._load_dotenv()  # Should not raise

    def test_load_dotenv_strips_quotes(self) -> None:
        """_load_dotenv() strips quotes from values."""
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("QUOTED=\"value\"\nSINGLE='value'\n")
            with patch("app.config.ROOT", Path(tmp)):
                config._load_dotenv()
                self.assertEqual(os.environ.get("QUOTED"), "value")
                self.assertEqual(os.environ.get("SINGLE"), "value")

    def test_keep_caches_for_seconds(self) -> None:
        """_keep() caches value for specified seconds."""
        call_count = 0

        def make() -> int:
            nonlocal call_count
            call_count += 1
            return call_count

        with patch("app.config._kept", {}):
            result1 = config._keep("key", make, seconds=60)
            result2 = config._keep("key", make, seconds=60)
            self.assertEqual(result1, 1)
            self.assertEqual(result2, 1)
            self.assertEqual(call_count, 1)

    def test_keep_expires_after_seconds(self) -> None:
        """_keep() re-evaluates after TTL expires."""
        call_count = 0

        def make() -> int:
            nonlocal call_count
            call_count += 1
            return call_count

        with patch("app.config._kept", {}):
            # time.time() called: 1st call (store), 2nd call (cond), 3rd call (cond), 3rd call (store)
            with patch("time.time", side_effect=[0, 0, 70, 70]):
                result1 = config._keep("key", make, seconds=60)
                result2 = config._keep("key", make, seconds=60)
                result3 = config._keep("key", make, seconds=60)
            self.assertEqual(result1, 1)
            self.assertEqual(result2, 1)
            self.assertEqual(result3, 2)

    def test_secret_from_env(self) -> None:
        """_secret() reads from environment variable."""
        with (
            patch.dict(os.environ, {"TEST_SECRET": "from_env"}),
            patch("app.config._kept", {}),
        ):
            result = config._secret("TEST_SECRET", "TEST_SECRET_FILE")
            self.assertEqual(result, "from_env")

    def test_secret_from_file(self) -> None:
        """_secret() reads from file when env var not set."""
        with tempfile.TemporaryDirectory() as tmp:
            secret_file = Path(tmp) / "secret.txt"
            secret_file.write_text("from_file")
            with (
                patch.dict(
                    os.environ, {"TEST_SECRET_FILE": str(secret_file)}, clear=True
                ),
                patch("app.config._kept", {}),
            ):
                result = config._secret("TEST_SECRET", "TEST_SECRET_FILE")
                self.assertEqual(result, "from_file")

    def test_secret_prefers_env_over_file(self) -> None:
        """_secret() prefers direct env var over file."""
        with tempfile.TemporaryDirectory() as tmp:
            secret_file = Path(tmp) / "secret.txt"
            secret_file.write_text("from_file")
            with (
                patch.dict(
                    os.environ,
                    {"TEST_SECRET": "from_env", "TEST_SECRET_FILE": str(secret_file)},
                ),
                patch("app.config._kept", {}),
            ):
                result = config._secret("TEST_SECRET", "TEST_SECRET_FILE")
                self.assertEqual(result, "from_env")

    def test_secret_uses_regex(self) -> None:
        """_secret() extracts secret using regex from file."""
        with tempfile.TemporaryDirectory() as tmp:
            secret_file = Path(tmp) / "secret.txt"
            secret_file.write_text("junk\nreal_secret_123\nmore")
            with (
                patch.dict(
                    os.environ, {"TEST_SECRET_FILE": str(secret_file)}, clear=True
                ),
                patch("app.config._kept", {}),
            ):
                result = config._secret(
                    "TEST_SECRET", "TEST_SECRET_FILE", r"real_secret_\d+"
                )
                self.assertEqual(result, "real_secret_123")

    def test_user_dir_valid(self) -> None:
        """user_dir() returns path for valid user ID."""
        with patch("app.config.USERS_DIR", Path("/tmp/users")):
            path = config.user_dir("user_123")
            self.assertEqual(path, Path("/tmp/users/user_123"))

    def test_user_dir_invalid_format(self) -> None:
        """user_dir() raises ValueError for invalid user ID."""
        with patch("app.config.USERS_DIR", Path("/tmp/users")):
            with self.assertRaises(ValueError):
                config.user_dir("bad id")
            with self.assertRaises(ValueError):
                config.user_dir("short")
            with self.assertRaises(ValueError):
                config.user_dir("x" * 50)

    def test_limit_none_for_zero(self) -> None:
        """_limit() returns _NONE for zero or negative values."""
        with patch.dict(os.environ, {"TEST_LIMIT": "0"}):
            result = config._limit("TEST_LIMIT")
            self.assertEqual(result, config._NONE)

    def test_limit_none_for_negative(self) -> None:
        """_limit() returns _NONE for negative values."""
        with patch.dict(os.environ, {"TEST_LIMIT": "-5"}):
            result = config._limit("TEST_LIMIT")
            self.assertEqual(result, config._NONE)

    def test_limit_returns_value(self) -> None:
        """_limit() returns the value for positive numbers."""
        with patch.dict(os.environ, {"TEST_LIMIT": "100"}):
            result = config._limit("TEST_LIMIT")
            self.assertEqual(result, 100.0)

    def test_limit_default(self) -> None:
        """_limit() uses default when env var not set."""
        with patch.dict(os.environ, {}, clear=True):
            result = config._limit("TEST_LIMIT", "42")
            self.assertEqual(result, 42.0)

    def test_allowed_sites_parsing(self) -> None:
        """ALLOWED_SITES parses comma-separated list from environment."""
        with patch.dict(os.environ, {"CLIPGRID_ALLOWED_SITES": "a.com, b.com ,c.com"}):
            importlib.reload(config)
            self.assertEqual(config.ALLOWED_SITES, ("a.com", "b.com", "c.com"))

    def test_allowed_sites_defaults_cover_video_sources(self) -> None:
        """Default allowlist covers every supported video source."""
        with patch.dict(os.environ, {}, clear=True):
            importlib.reload(config)
            for domain in (
                "youtube.com",
                "twitch.tv",
                "kick.com",
                "tiktok.com",
                "instagram.com",
                "facebook.com",
                "x.com",
                "rumble.com",
                "vimeo.com",
            ):
                self.assertIn(domain, config.ALLOWED_SITES)
        importlib.reload(config)

    def test_cookie_site_for_hosts(self) -> None:
        """Cookie files are chosen by the video site, including legacy hosts."""
        self.assertEqual(config.cookie_site_for("www.instagram.com"), "instagram")
        self.assertEqual(config.cookie_site_for("m.facebook.com"), "facebook")
        self.assertEqual(config.cookie_site_for("twitter.com"), "x")
        self.assertEqual(config.cookie_site_for("youtu.be"), "youtube")
        self.assertIsNone(config.cookie_site_for("example.com"))

    def test_cookie_paths_are_separate_per_site(self) -> None:
        """Each site stores its own cookies file; YouTube keeps its legacy path."""
        self.assertEqual(config.cookie_path("youtube"), config.YT_COOKIES)
        self.assertEqual(config.cookie_path("instagram").name, "instagram-cookies.txt")
        self.assertEqual(config.cookie_path("x").name, "x-cookies.txt")

    def test_max_upload_mb(self) -> None:
        """MAX_UPLOAD_MB uses _limit."""
        # Just verify it's defined and uses _limit logic
        self.assertIsInstance(config.MAX_UPLOAD_MB, int)

    def test_job_workers_default(self) -> None:
        """JOB_WORKERS defaults to max(2, cpu_count)."""
        # Just verify it's a positive integer
        self.assertIsInstance(config.JOB_WORKERS, int)
        self.assertGreater(config.JOB_WORKERS, 0)

    def test_database_url_default(self) -> None:
        """DATABASE_URL defaults to sqlite in DATA_DIR."""
        self.assertTrue(config.DATABASE_URL.startswith("sqlite:///"))

    def test_skip_static_default(self) -> None:
        """SKIP_STATIC defaults to False."""
        self.assertFalse(config.SKIP_STATIC)

    def test_hq_source_default(self) -> None:
        """HQ_SOURCE defaults to False."""
        self.assertFalse(config.HQ_SOURCE)

    def test_static_threshold_default(self) -> None:
        """STATIC_THRESHOLD defaults to 0.4."""
        self.assertEqual(config.STATIC_THRESHOLD, 0.4)

    def test_static_min_seconds_default(self) -> None:
        """STATIC_MIN_SECONDS defaults to 6."""
        self.assertEqual(config.STATIC_MIN_SECONDS, 6.0)

    def test_live_ai_timeout_default(self) -> None:
        """LIVE_AI_TIMEOUT defaults to 45."""
        self.assertEqual(config.LIVE_AI_TIMEOUT, 45.0)

    def test_host_port_defaults(self) -> None:
        """HOST and PORT have defaults."""
        self.assertEqual(config.HOST, "127.0.0.1")
        self.assertEqual(config.PORT, 8090)

    def test_public_url_construction(self) -> None:
        """PUBLIC_URL falls back to http://127.0.0.1:<CLIPGRID_PORT> when unset."""
        clean_env = {
            k: v for k, v in os.environ.items() if not k.startswith("CLIPGRID_")
        }
        clean_env.update(
            {
                "CLIPGRID_HOST": "0.0.0.0",
                "CLIPGRID_PORT": "8765",
                "CLIPGRID_PUBLIC_URL": "",
            }
        )
        real_exists = Path.exists

        def _exists(path: Path) -> bool:
            return False if path.name == ".env" else real_exists(path)

        with (
            patch.dict(os.environ, clean_env, clear=True),
            patch.object(Path, "exists", _exists),
        ):
            importlib.reload(config)
            self.assertEqual(config.PUBLIC_URL, "http://127.0.0.1:8765")

    def test_https_detection(self) -> None:
        """HTTPS is True for https URLs."""
        with patch.dict(os.environ, {"CLIPGRID_PUBLIC_URL": "https://example.com"}):
            importlib.reload(config)
            self.assertTrue(config.HTTPS)
        with patch.dict(os.environ, {"CLIPGRID_PUBLIC_URL": "http://example.com"}):
            importlib.reload(config)
            self.assertFalse(config.HTTPS)

    def test_accounts_default(self) -> None:
        """ACCOUNTS defaults to False."""
        self.assertFalse(config.ACCOUNTS)

    def test_repo_follow_urls(self) -> None:
        """REPO_URL and FOLLOW_URL have defaults."""
        self.assertTrue(config.REPO_URL.startswith("http"))
        self.assertTrue(config.FOLLOW_URL.startswith("http"))

    def test_ai_provider_defaults(self) -> None:
        """AI_PROVIDER defaults to gemini."""
        self.assertEqual(config.AI_PROVIDER, "gemini")

    def test_ai_models_parsing(self) -> None:
        """AI_MODELS parses comma-separated list from environment."""
        with patch.dict(os.environ, {"CLIPGRID_AI_MODELS": "model1, model2 ,model3"}):
            importlib.reload(config)
            self.assertEqual(config.AI_MODELS, ["model1", "model2", "model3"])

    def test_ai_protocol_default(self) -> None:
        """AI_PROTOCOL defaults to openai_chat."""
        self.assertEqual(config.AI_PROTOCOL, "openai_chat")

    def test_ai_base_url_strips_slash(self) -> None:
        """AI_BASE_URL strips trailing slash."""
        with patch.dict(os.environ, {"CLIPGRID_AI_BASE_URL": "http://example.com/"}):
            importlib.reload(config)
            self.assertEqual(config.AI_BASE_URL, "http://example.com")

    def test_smtp_defaults(self) -> None:
        """SMTP settings have defaults."""
        self.assertEqual(config.SMTP_PORT, 587)

    def test_verify_email_default(self) -> None:
        """VERIFY_EMAIL defaults to False."""
        self.assertFalse(config.VERIFY_EMAIL)

    def test_throttle_off_default(self) -> None:
        """THROTTLE_OFF defaults to False."""
        self.assertFalse(config.THROTTLE_OFF)

    def test_max_logo_mb_bounds(self) -> None:
        """MAX_LOGO_MB is clamped between 1 and 26."""
        self.assertGreaterEqual(config.MAX_LOGO_MB, 1)
        self.assertLessEqual(config.MAX_LOGO_MB, 26)

    def test_discover_campaigns_defaults(self) -> None:
        """DISCOVER and CAMPAIGNS default to True."""
        self.assertTrue(config.DISCOVER)
        self.assertTrue(config.CAMPAIGNS)

    def test_fixtures_none_by_default(self) -> None:
        """FIXTURES is None by default."""
        self.assertIsNone(config.FIXTURES)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
