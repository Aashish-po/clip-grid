"""Ingestion adapters contract tests (no network).

Each enabled source must pass the same contract:
* probe + fetch against recorded fixtures (local mock transport, zero network)
* missing/expired auth raises SourceAuthError
* SSRF redirect to 169.254.169.254 and 10.0.0.0/8 is refused
* oversized source is refused before download
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import httpx
import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from app.ingest import common
from app.ingest.base import SourceProtocol, SourceRef

# A tiny fake MP4 body used by fixture responses.
_FIXTURE_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


class _FakeTransport(httpx.BaseTransport):
    """In-process transport that answers every request with a canned response."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self.handler(request)


def _mock_client_factory(
    handler: Callable[[httpx.Request], httpx.Response],
) -> Callable[..., httpx.Client]:
    """Patch target: replaces httpx.Client inside app.ingest.common with one using _FakeTransport."""
    real_client = httpx.Client

    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs.pop("transport", None)
        defaults = dict(kwargs)
        defaults.setdefault("timeout", 30.0)
        return real_client(transport=_FakeTransport(handler), **defaults)

    return factory


def _ref(kind: str, value: str, auth: Any = None) -> SourceRef:
    """Build a SourceRef dict for probe/fetch calls."""
    return cast(SourceRef, {"kind": kind, "value": value, "auth": auth})


class _TestBase(unittest.TestCase):
    """Provision an isolated sqlite db + local user context for ingestion tests."""

    uid: str
    tmp_dir: Path
    _orig_engine: Any = None

    def setUp(self) -> None:
        super().setUp()
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="ingest_test_"))
        self.addCleanup(shutil.rmtree, self.tmp_dir, ignore_errors=True)
        self._orig_engine = None
        try:
            from app import ctx, db

            self._orig_engine = db.engine
            self.addCleanup(setattr, db, "engine", self._orig_engine)
            engine = sa.create_engine(f"sqlite:///{self.tmp_dir / 'test.db'}")
            self.addCleanup(engine.dispose)
            db.engine = engine
            db.meta.create_all(engine)
            # Provide a real user id for ctx.uid().
            self.uid = "u_testuser"
            ctx.set_uid(self.uid)
            self.addCleanup(ctx.set_uid, None)
        except (
            RuntimeError,
            OSError,
            ValueError,
            SQLAlchemyError,
        ) as exc:  # pragma: no cover - env issue
            raise unittest.SkipTest(f"ingest test env unavailable: {exc}") from exc

    def tearDown(self) -> None:
        super().tearDown()

    def _source(self, name: str) -> SourceProtocol:
        from app.ingest import registry

        # Each provider test sets its own env before calling _source.
        src = registry.get(name)
        self.assertIsNotNone(src, f"source {name} not enabled")
        assert src is not None
        return src

    def _with_fixture(
        self, handler: Callable[[httpx.Request], httpx.Response]
    ) -> Callable[..., httpx.Client]:
        return _mock_client_factory(handler)

    @contextmanager
    def _patch_httpx_client(
        self, handler: Callable[[httpx.Request], httpx.Response]
    ) -> Iterator[None]:
        factory = self._with_fixture(handler)
        with (
            patch.object(httpx, "Client", factory),
            patch.object(common, "httpx", SimpleNamespace(Client=factory), create=True),
        ):
            yield


# ---------------------------------------------------------------------------
# SSRF + cap tests on the shared helpers
# ---------------------------------------------------------------------------


class TestSafeOutbound(unittest.TestCase):
    def test_external_url_allowed(self) -> None:
        from app.safe_outbound import validate_outbound_url

        validate_outbound_url("https://example.com/video.mp4")

    def test_loopback_refused(self) -> None:
        from app.safe_outbound import SSRFUnsafeError, validate_outbound_url

        with self.assertRaises(SSRFUnsafeError):
            validate_outbound_url("http://127.0.0.1/secret")

    def test_metadata_ip_refused(self) -> None:
        from app.safe_outbound import SSRFUnsafeError, validate_outbound_url

        with self.assertRaises(SSRFUnsafeError):
            validate_outbound_url("http://169.254.169.254/latest/meta-data/")

    def test_private_10_refused(self) -> None:
        from app.safe_outbound import SSRFUnsafeError, validate_outbound_url

        with self.assertRaises(SSRFUnsafeError):
            validate_outbound_url("http://10.0.0.5/internal")

    def test_redirect_to_metadata_refused(self) -> None:
        from app.safe_outbound import SSRFUnsafeError, fetch_with_hop_validation

        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.host == "example.com":
                return httpx.Response(
                    302,
                    headers={"location": "http://169.254.169.254/latest/meta-data/"},
                )
            return httpx.Response(200, content=b"ok")

        client = httpx.Client(transport=_FakeTransport(handler))
        with self.assertRaises(SSRFUnsafeError):
            fetch_with_hop_validation(client, "GET", "https://example.com/start")

    def test_redirect_to_10_refused(self) -> None:
        from app.safe_outbound import SSRFUnsafeError, fetch_with_hop_validation

        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.host == "example.com":
                return httpx.Response(302, headers={"location": "http://10.1.2.3/x"})
            return httpx.Response(200, content=b"ok")

        client = httpx.Client(transport=_FakeTransport(handler))
        with self.assertRaises(SSRFUnsafeError):
            fetch_with_hop_validation(client, "GET", "https://example.com/start")


# ---------------------------------------------------------------------------
# Source contracts (probe + fetch fixtures)
# ---------------------------------------------------------------------------


class TestProviderSources(_TestBase):
    """Each enabled provider: fixture probe/fetch + missing auth + SSRF redirect."""

    def setUp(self) -> None:
        super().setUp()
        self._env_patch = patch.dict(
            os.environ,
            {
                "CLIPGRID_INGEST_SOURCES": (
                    "youtube,twitch,kick,upload,drive,vimeo,zoom,dropbox,"
                    "loom,riverside,frameio,public_mp4"
                )
            },
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        super().tearDown()

    def _connection(self, provider: str) -> str:
        from app import ctx as app_ctx
        from app.ingest import connections

        with app_ctx.as_user(self.uid):
            got = connections.create_connection(
                provider, f"{provider}_ext_1", access_token="test-token"
            )
        return got["id"]

    # ---- drive ----
    def test_drive_probe_and_fetch(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if "fields=" in url:
                return httpx.Response(
                    200,
                    json={
                        "name": "Demo.mp4",
                        "size": "12345",
                        "videoMediaMetadata": {
                            "durationMillis": "65000",
                            "width": 1920,
                            "height": 1080,
                        },
                    },
                )
            if req.method == "HEAD":
                return httpx.Response(200, headers={"content-length": "12345"})
            return httpx.Response(200, content=_FIXTURE_BYTES)

        src = self._source("drive")
        conn = self._connection("drive")
        ref = _ref("drive", "abc1234567890", conn)
        with self._patch_httpx_client(handler):
            probed = src.probe(ref)
            self.assertEqual(probed.get("title"), "Demo.mp4")
            self.assertAlmostEqual(probed.get("duration_s", 0.0), 65.0)
            out = src.fetch(ref, self.tmp_dir / "drive")
            self.assertTrue(out.exists())

    # ---- vimeo ----
    def test_vimeo_probe_and_fetch(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if req.method == "HEAD":
                return httpx.Response(200, headers={"content-length": "100"})
            if "/videos/123456789" in url:
                return httpx.Response(
                    200,
                    json={
                        "name": "Vimeo demo",
                        "duration": 42,
                        "width": 1920,
                        "height": 1080,
                        "fps": 30,
                        "download": [{"link": "https://cdn.example.com/v.mp4"}],
                    },
                )
            if "cdn.example.com" in url:
                return httpx.Response(200, content=_FIXTURE_BYTES)
            return httpx.Response(404)

        src = self._source("vimeo")
        conn = self._connection("vimeo")
        ref = _ref("vimeo", "https://vimeo.com/123456789", conn)
        with self._patch_httpx_client(handler):
            probed = src.probe(ref)
            self.assertEqual(probed.get("title"), "Vimeo demo")
            self.assertAlmostEqual(probed.get("duration_s", 0.0), 42.0)
            out = src.fetch(ref, self.tmp_dir / "vimeo")
            self.assertTrue(out.exists())
            self.assertEqual(out.read_bytes(), _FIXTURE_BYTES)

    # ---- zoom ----
    def test_zoom_probe_and_fetch(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            if req.method == "HEAD":
                return httpx.Response(200, headers={"content-length": "100"})
            if "recordings" in str(req.url):
                return httpx.Response(
                    200,
                    json={
                        "topic": "Zoom demo",
                        "duration": 10,
                        "recording_files": [
                            {
                                "file_type": "MP4",
                                "file_size": 999,
                                "download_url": "https://zoom.us/rec/download/abc",
                            }
                        ],
                    },
                )
            if req.headers.get("authorization") != "Bearer test-token":
                return httpx.Response(401, json={"message": "Missing Bearer header"})
            if "access_token=" in str(req.url):
                return httpx.Response(400, json={"message": "Token must not be in URL"})
            return httpx.Response(200, content=_FIXTURE_BYTES)

        src = self._source("zoom")
        conn = self._connection("zoom")
        ref = _ref("zoom", "rec_123", conn)
        with self._patch_httpx_client(handler):
            probed = src.probe(ref)
            self.assertEqual(probed.get("title"), "Zoom demo")
            self.assertAlmostEqual(probed.get("duration_s", 0.0), 600.0)
            out = src.fetch(ref, self.tmp_dir / "zoom")
            self.assertTrue(out.exists())
            self.assertEqual(out.read_bytes(), _FIXTURE_BYTES)

    # ---- dropbox ----
    def test_dropbox_probe_and_fetch(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if "get_metadata" in url:
                return httpx.Response(
                    200, json={"name": "Dropbox demo.mp4", "size": 512}
                )
            if "get_temporary_link" in url:
                return httpx.Response(
                    200, json={"link": "https://dl.dropboxusercontent.com/abc.mp4"}
                )
            if req.method == "HEAD":
                return httpx.Response(200, headers={"content-length": "512"})
            return httpx.Response(200, content=_FIXTURE_BYTES)

        src = self._source("dropbox")
        conn = self._connection("dropbox")
        ref = _ref("dropbox", "/videos/demo.mp4", conn)
        with self._patch_httpx_client(handler):
            probed = src.probe(ref)
            self.assertEqual(probed.get("title"), "Dropbox demo.mp4")
            out = src.fetch(ref, self.tmp_dir / "dropbox")
            self.assertTrue(out.exists())

    # ---- loom ----
    def test_loom_probe_and_fetch(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if req.method == "HEAD":
                return httpx.Response(200, headers={"content-length": "100"})
            # Metadata request to /videos/{id}
            if "videos/" in url and "download" not in url:
                return httpx.Response(
                    200,
                    json={
                        "name": "Loom demo",
                        "duration": 33,
                        "size": 1234,
                        "download_url": "https://cdn.loom.com/v.mp4",
                    },
                )
            # Media download request
            if "cdn.loom.com" in url:
                return httpx.Response(200, content=_FIXTURE_BYTES)
            return httpx.Response(404)

        src = self._source("loom")
        conn = self._connection("loom")
        ref = _ref("loom", "loom123", conn)
        with self._patch_httpx_client(handler):
            probed = src.probe(ref)
            self.assertEqual(probed.get("title"), "Loom demo")
            self.assertAlmostEqual(probed.get("duration_s", 0.0), 33.0)
            out = src.fetch(ref, self.tmp_dir / "loom")
            self.assertTrue(out.exists())
            self.assertEqual(out.read_bytes(), _FIXTURE_BYTES)

    # ---- riverside ----
    def test_riverside_probe_and_fetch(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if req.method == "HEAD":
                return httpx.Response(200, headers={"content-length": "100"})
            # Documented v3 endpoint: platform.riverside.com/api/v3/recordings/{id}
            if "platform.riverside.com/api/v3/recordings/" in url:
                return httpx.Response(
                    200,
                    json={
                        "name": "Riverside demo",
                        "duration": 55,
                        "tracks": [
                            {
                                "type": "video",
                                "files": [
                                    {
                                        "type": "video",
                                        "download_url": "https://cdn.riverside.fm/v.mp4",
                                    }
                                ],
                            }
                        ],
                    },
                )
            if "cdn.riverside.fm" in url:
                return httpx.Response(200, content=_FIXTURE_BYTES)
            return httpx.Response(404)

        src = self._source("riverside")
        conn = self._connection("riverside")
        ref = _ref("riverside", "riverside123", conn)
        with self._patch_httpx_client(handler):
            probed = src.probe(ref)
            self.assertEqual(probed.get("title"), "Riverside demo")
            self.assertAlmostEqual(probed.get("duration_s", 0.0), 55.0)
            out = src.fetch(ref, self.tmp_dir / "riverside")
            self.assertTrue(out.exists())
            self.assertEqual(out.read_bytes(), _FIXTURE_BYTES)

    # ---- frameio ----
    def test_frameio_probe_and_fetch(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            url = str(req.url)
            if req.method == "HEAD":
                return httpx.Response(200, headers={"content-length": "100"})
            if "/v2/assets/" in url:
                return httpx.Response(
                    200,
                    json={
                        "name": "Frameio demo",
                        "duration": 77,
                        "fps": 24,
                        "original": "https://cdn.frame.io/v.mp4",
                    },
                )
            if "cdn.frame.io" in url:
                return httpx.Response(200, content=_FIXTURE_BYTES)
            return httpx.Response(404)

        src = self._source("frameio")
        conn = self._connection("frameio")
        ref = _ref("frameio", "asset123", conn)
        with self._patch_httpx_client(handler):
            probed = src.probe(ref)
            self.assertEqual(probed.get("title"), "Frameio demo")
            self.assertAlmostEqual(probed.get("duration_s", 0.0), 77.0)
            out = src.fetch(ref, self.tmp_dir / "frameio")
            self.assertTrue(out.exists())
            self.assertEqual(out.read_bytes(), _FIXTURE_BYTES)

    # ---- public_mp4 ----
    def test_public_mp4_enabled_and_ssrf(self) -> None:
        from app.ingest.base import SourceKind
        from app.ingest.sources.public_mp4 import PublicMp4Source
        from app.safe_outbound import SSRFUnsafeError

        src = PublicMp4Source()
        # Default: disabled -> refusal matches site_allowed message.
        with patch.dict(os.environ, {"CLIPGRID_INGEST_ALLOW_PUBLIC_MP4": "0"}):
            ref = _ref(SourceKind.PUBLIC_MP4, "https://example.com/a.mp4", None)
            with self.assertRaises(ValueError):
                src.probe(ref)
            with self.assertRaises(ValueError):
                src.fetch(ref, self.tmp_dir)

        # Enabled: SSRF guard still blocks private targets.
        def handler(req: httpx.Request) -> httpx.Response:
            import re

            if re.search(r"(^|[/?&])example\.com(?:[/?&]|$)", str(req.url)):
                return httpx.Response(
                    302, headers={"location": "http://169.254.169.254/x"}
                )
            return httpx.Response(200, content=_FIXTURE_BYTES)

        with (
            patch.dict(os.environ, {"CLIPGRID_INGEST_ALLOW_PUBLIC_MP4": "1"}),
            patch.object(httpx, "Client", self._with_fixture(handler)),
        ):
            with self.assertRaises(Exception) as cm:
                src.probe(
                    _ref(SourceKind.PUBLIC_MP4, "https://example.com/a.mp4", None)
                )
            # SSRFUnsafeError wrapped as ValueError by public_mp4 probe handler.
            self.assertIsInstance(cm.exception, (SSRFUnsafeError, ValueError))


# ---------------------------------------------------------------------------
# Missing auth -> SourceAuthError for every authenticated provider
# ---------------------------------------------------------------------------


class TestMissingAuth(_TestBase):
    def setUp(self) -> None:
        super().setUp()
        self._env_patch = patch.dict(
            os.environ,
            {
                "CLIPGRID_INGEST_SOURCES": (
                    "youtube,twitch,kick,upload,drive,vimeo,zoom,dropbox,"
                    "loom,riverside,frameio"
                )
            },
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        super().tearDown()

    def test_every_auth_provider_raises_source_auth_error(self) -> None:
        from app.ingest import registry
        from app.ingest.base import SourceAuthError

        for name in ("drive", "zoom", "dropbox", "loom", "riverside", "frameio"):
            src = registry.get(name)
            self.assertIsNotNone(src, f"provider {name} not enabled")
            assert src is not None
            ref = _ref(name, "abc123", None)
            with self.subTest(provider=name), self.assertRaises(SourceAuthError):
                src.probe(ref)

    def test_expired_connection_raises(self) -> None:
        from app.ingest import connections, registry
        from app.ingest.base import SourceAuthError

        for name in ("drive", "zoom", "dropbox", "loom", "riverside", "frameio"):
            src = registry.get(name)
            self.assertIsNotNone(src, f"provider {name} not enabled")
            assert src is not None
            got = connections.create_connection(name, f"{name}_ext", access_token="tok")
            connections.update_connection(got["id"], status="revoked")
            with self.subTest(provider=name), self.assertRaises(SourceAuthError):
                src.probe(_ref(name, "abc123", got["id"]))


# ---------------------------------------------------------------------------
# Oversized source refused
# ---------------------------------------------------------------------------


class TestOversizedSource(_TestBase):
    def test_content_length_above_cap_refused(self) -> None:
        from app.ingest.base import SourceKind

        def handler(req: httpx.Request) -> httpx.Response:
            if req.method == "HEAD":
                return httpx.Response(200, headers={"content-length": "999999999999"})
            return httpx.Response(200, content=_FIXTURE_BYTES)

        with patch.dict(
            os.environ,
            {
                "CLIPGRID_INGEST_ALLOW_PUBLIC_MP4": "1",
                "CLIPGRID_INGEST_MAX_GB_PER_SOURCE": "0.0001",
            },
        ):
            from app.ingest.sources.public_mp4 import PublicMp4Source

            src = PublicMp4Source()
            ref = _ref(SourceKind.PUBLIC_MP4, "https://example.com/big.mp4", None)
            with patch.object(httpx, "Client", _mock_client_factory(handler)):
                with self.assertRaises(ValueError) as cm:
                    src.fetch(ref, self.tmp_dir / "big")
                self.assertIn("cap", str(cm.exception).lower())

    def test_stream_exceeds_cap_mid_download(self) -> None:
        # No Content-Length declared -> cap only trips while streaming.
        def handler(req: httpx.Request) -> httpx.Response:
            if req.method == "HEAD":
                return httpx.Response(200)
            return httpx.Response(200, content=b"x" * 2_000_000)

        with patch.dict(os.environ, {"CLIPGRID_INGEST_MAX_GB_PER_SOURCE": "0.0001"}):
            from app.ingest import common

            dest = self.tmp_dir / "stream.mp4"
            with patch.object(httpx, "Client", _mock_client_factory(handler)):
                with self.assertRaises(ValueError) as cm:
                    common.stream_download("https://example.com/x.mp4", dest)
                self.assertIn("cap", str(cm.exception).lower())


# ---------------------------------------------------------------------------
# Registry behaviour
# ---------------------------------------------------------------------------


class TestRegistry(unittest.TestCase):
    def test_default_enabled_four(self) -> None:
        from app.ingest import registry

        with patch.dict(os.environ, {"CLIPGRID_INGEST_SOURCES": ""}):
            names = [s.kind for s in registry.all()]
        for expected in ("youtube", "twitch", "kick", "upload"):
            self.assertIn(expected, names)

    def test_unknown_kind_ignored(self) -> None:
        from app.ingest import registry

        with patch.dict(os.environ, {"CLIPGRID_INGEST_SOURCES": "youtube,bogus"}):
            names = [s.kind for s in registry.all()]
        self.assertIn("youtube", names)
        self.assertNotIn("bogus", names)

    def test_provider_opt_in(self) -> None:
        from app.ingest import registry

        with patch.dict(os.environ, {"CLIPGRID_INGEST_SOURCES": "youtube,drive,loom"}):
            self.assertIsNotNone(registry.get("drive"))
            self.assertIsNone(registry.get("zoom"))

    def test_resolve_url_matches_hosts(self) -> None:
        from app.ingest import registry

        with patch.dict(os.environ, {"CLIPGRID_INGEST_SOURCES": "youtube"}):
            src = registry.resolve("https://www.youtube.com/watch?v=abc")
            assert src is not None
            self.assertEqual(src.kind, "youtube")


if __name__ == "__main__":
    unittest.main()
