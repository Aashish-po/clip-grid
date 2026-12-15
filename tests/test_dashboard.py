"""Test dashboard job submission and uploads.

Cover resuming interrupted transfers, cancelling uploads and handling rejected
or expired parts.
"""

import json
import os
from pathlib import Path
from unittest.mock import patch

from app import auth, config, jobs, media
from app.routers import dashboard


def test_submit_and_open(page_client):
    assert page_client.get("/api/jobs").status_code == 200
    assert page_client.get("/api/status").status_code == 200
    with patch.object(media, "check_youtube"), patch.object(jobs._q, "put") as enqueue:
        result = page_client.post(
            "/api/jobs", json={"url": "https://www.youtube.com/watch?v=abcdefghijk"}
        )
        assert result.status_code == 200, result.text
        jid = result.json()["id"]
        assert page_client.get("/api/jobs/" + jid).json()["id"] == jid
        assert jid in [job["id"] for job in page_client.get("/api/jobs").json()]
        enqueue.assert_called_once()


def test_upload_and_resume(page_client, monkeypatch):
    monkeypatch.setattr(dashboard, "_UP_ROOT", None)
    monkeypatch.setattr(config, "UPLOAD_PART_MB", 1)
    client = page_client
    root = config.TMP_DIR / "uploads"
    with patch.object(jobs, "enqueue") as submit:
        result = client.post(
            "/api/upload",
            data={"options": "{}", "creator": ""},
            files={"file": ("a.mp4", b"abc", "video/mp4")},
        )
        assert result.status_code == 200, result.text
        submit.assert_called_once()
        assert Path(submit.call_args.args[0]["source"]["path"]).read_bytes() == b"abc"
        submit.reset_mock()
        start = {"name": "clip.mp4", "size": 1048577}
        upid = client.post("/api/upload/start", json=start).json()["id"]
        url = "/api/upload/" + upid
        folder = root / ("up-" + upid)
        meta = json.loads((folder / "meta.json").read_text())
        assert meta == {
            "user": auth.local_user().id,
            "name": "clip.mp4",
            "ext": ".mp4",
            "size": 1048577,
            "part": 1048576,
            "parts": 2,
            "options": {},
            "creator": "",
            "t": meta["t"],
        }
        first = b"x" * 1048576
        assert client.put(url + "/0", content=first).status_code == 200
        assert (folder / "00000.part").read_bytes() == first
        with monkeypatch.context() as accounts:
            accounts.setattr(config, "ACCOUNTS", True)
            other, _ = auth.signup("other@example.test", "Example-password-72")
            client.cookies.set(auth.COOKIE, auth.start_session(other.id))
            assert client.put(url + "/1", content=b"y").status_code == 404
            assert client.post(url + "/finish").status_code == 404
            denied = client.delete(url)
            assert denied.status_code == 404
            assert (folder / "00000.part").read_bytes() == first
            submit.assert_not_called()
            client.cookies.clear()
        # Recreate the on-disk upload in a fresh root, as after restarting.
        monkeypatch.setattr(config, "TMP_DIR", config.TMP_DIR / "restart")
        monkeypatch.setattr(dashboard, "_UP_ROOT", None)
        restored = config.TMP_DIR / "uploads" / folder.name
        restored.mkdir(parents=True)
        (restored / "meta.json").write_text(json.dumps(meta))
        (restored / "00000.part").write_bytes(first)
        assert client.put(url + "/1", content=b"y").status_code == 200
        assert client.post(url + "/finish").status_code == 200
        assert client.post(url + "/finish").status_code == 404
        submit.assert_called_once()
        assert (
            Path(submit.call_args.args[0]["source"]["path"]).read_bytes()
            == first + b"y"
        )


def test_cancel_reject_and_expire(page_client, monkeypatch):
    monkeypatch.setattr(dashboard, "_UP_ROOT", None)
    client = page_client
    with patch.object(jobs, "enqueue") as submit:

        def start() -> str:
            upload_id = client.post("/api/upload/start", json={"size": 3}).json()["id"]
            assert isinstance(upload_id, str)
            return upload_id

        expired = config.TMP_DIR / "uploads" / ("up-" + start())
        os.utime(expired, (1, 1))
        url = "/api/upload/" + start()
        assert not expired.exists()
        unrelated = config.TMP_DIR / "uploads" / "keep"
        unrelated.write_bytes(b"keep")
        assert client.put(url + "/0", content=b"ab").status_code == 400
        assert client.put(url + "/0", content=b"abc").status_code == 200
        cancelled = client.delete(url)
        assert cancelled.status_code == 200
        assert client.post(url + "/finish").status_code == 404
        assert client.post("/api/upload/start", json={"size": 0}).status_code == 400
        assert unrelated.read_bytes() == b"keep"
        submit.assert_not_called()
