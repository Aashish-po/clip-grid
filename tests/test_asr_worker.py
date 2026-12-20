from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import asr_worker

client = TestClient(asr_worker.app)


@pytest.fixture(autouse=True)
def reset_asr_worker_state(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    monkeypatch.setattr(asr_worker, "TOKEN", "test-secret-token")
    monkeypatch.setattr(asr_worker, "LANGS", ["en"])
    monkeypatch.setattr(asr_worker, "CARD_BATCH", 2)

    with asr_worker._slock:
        asr_worker._stats.update(
            {"pieces": 0, "audio_s": 0.0, "busy_s": 0.0, "since": 1700000000.0}
        )
    yield


def _pcm_bytes_for_lengths(lengths: list[int]) -> bytes:
    total_samples = sum(lengths)
    samples = np.zeros(total_samples, dtype="<i2")
    return samples.tobytes()


@pytest.mark.parametrize(
    "auth_header",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Bearer wrong-token",
        "Token test-secret-token",
    ],
)
def test_decode_rejects_invalid_or_missing_bearer_token(
    auth_header: str | None,
) -> None:
    headers = {"x-lens": "1600"}
    if auth_header is not None:
        headers["authorization"] = auth_header

    res = client.post(
        "/decode",
        headers=headers,
        content=_pcm_bytes_for_lengths([1600]),
    )
    assert res.status_code == 401
    assert res.json()["detail"] == "no"


def test_decode_rejects_requests_when_server_token_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(asr_worker, "TOKEN", "")

    res = client.post(
        "/decode",
        headers={"authorization": "Bearer ", "x-lens": "1600"},
        content=_pcm_bytes_for_lengths([1600]),
    )
    assert res.status_code == 401


def test_decode_returns_409_when_language_not_configured() -> None:
    res = client.post(
        "/decode",
        headers={
            "authorization": "Bearer test-secret-token",
            "x-lang": "ar",
            "x-lens": "1600",
        },
        content=_pcm_bytes_for_lengths([1600]),
    )
    assert res.status_code == 409
    assert "no model for that language" in res.json()["detail"]


def test_decode_returns_409_when_configured_language_model_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(asr_worker, "LANGS", ["en", "es"])

    with patch("app.asr_worker.fetch_model.ready", return_value=False):
        res = client.post(
            "/decode",
            headers={
                "authorization": "Bearer test-secret-token",
                "x-lang": "es",
                "x-lens": "1600",
            },
            content=_pcm_bytes_for_lengths([1600]),
        )
    assert res.status_code == 409


@pytest.mark.parametrize(
    "x_lens",
    [
        "",
        "abc",
        "0",
        "-100",
        str(asr_worker.MAX_PIECE + 1),
        ",".join(["1600"] * 257),
    ],
)
def test_decode_rejects_invalid_x_lens_header(x_lens: str) -> None:
    with patch("app.asr_worker.fetch_model.ready", return_value=True):
        res = client.post(
            "/decode",
            headers={
                "authorization": "Bearer test-secret-token",
                "x-lang": "en",
                "x-lens": x_lens,
            },
            content=b"\x00\x00",
        )
    assert res.status_code == 400
    assert res.json()["detail"] == "bad lengths"


def test_decode_rejects_mismatched_pcm_byte_length() -> None:
    with patch("app.asr_worker.fetch_model.ready", return_value=True):
        res = client.post(
            "/decode",
            headers={
                "authorization": "Bearer test-secret-token",
                "x-lang": "en",
                "x-lens": "1600",
            },
            content=b"\x00" * 3198,
        )
    assert res.status_code == 400
    assert res.json()["detail"] == "lengths do not match the audio"


def test_decode_accepts_valid_chunked_body() -> None:
    def _chunks() -> Any:
        payload = _pcm_bytes_for_lengths([1600])
        yield payload[:1000]
        yield payload[1000:]

    def _fake_decode_pieces(batch: Any, lang: str = "en") -> list[Any]:
        return [(["hello"], [0.1], None) for _ in batch]

    with (
        patch("app.asr_worker.fetch_model.ready", return_value=True),
        patch(
            "app.asr_worker.transcribe.decode_pieces",
            side_effect=_fake_decode_pieces,
        ),
    ):
        res = client.post(
            "/decode",
            headers={
                "authorization": "Bearer test-secret-token",
                "x-lang": "en",
                "x-lens": "1600",
            },
            content=_chunks(),
        )
    assert res.status_code == 200
    assert res.json()["pieces"] == [
        {"tokens": ["hello"], "timestamps": [0.1], "probs": None}
    ]


def test_decode_rejects_chunked_body_beyond_declared_lengths() -> None:
    def _chunks() -> Any:
        yield b"\x00" * 3200  # exactly the declared 2 * 1600 bytes
        yield b"\x00" * 100  # anything further must abort the stream read

    with patch("app.asr_worker.fetch_model.ready", return_value=True):
        res = client.post(
            "/decode",
            headers={
                "authorization": "Bearer test-secret-token",
                "x-lang": "en",
                "x-lens": "1600",
            },
            content=_chunks(),
        )
    assert res.status_code == 400
    assert res.json()["detail"] == "lengths do not match the audio"


def test_decode_rejects_oversized_content_length_with_413() -> None:
    with patch("app.asr_worker.fetch_model.ready", return_value=True):
        res = client.post(
            "/decode",
            headers={
                "authorization": "Bearer test-secret-token",
                "x-lang": "en",
                "x-lens": "1600",
                "content-length": str(asr_worker.MAX_BODY + 1),
            },
            content=b"",
        )
    assert res.status_code == 413
    assert res.json()["detail"] == "too much"


def test_decode_rejects_malformed_content_length_with_400() -> None:
    with patch("app.asr_worker.fetch_model.ready", return_value=True):
        res = client.post(
            "/decode",
            headers={
                "authorization": "Bearer test-secret-token",
                "x-lang": "en",
                "x-lens": "1600",
                "content-length": "abc",
            },
            content=b"",
        )
    assert res.status_code == 400
    assert res.json()["detail"] == "bad content-length"


def test_decode_batches_pieces_and_updates_healthz_stats() -> None:
    initial_health = client.get("/healthz")
    assert initial_health.status_code == 200
    assert initial_health.json()["ok"] is True
    assert initial_health.json()["pieces"] == 0
    assert initial_health.json()["speed"] is None

    lengths = [16000, 16000, 16000]
    pcm_payload = _pcm_bytes_for_lengths(lengths)

    def _fake_decode_pieces(batch: Any, lang: str = "en") -> list[Any]:
        return [
            (["hello", f"piece_{idx}"], [0.1, 0.5], None) for idx, _ in enumerate(batch)
        ]

    with (
        patch("app.asr_worker.fetch_model.ready", return_value=True),
        patch(
            "app.asr_worker.transcribe.decode_pieces",
            side_effect=_fake_decode_pieces,
        ) as mock_decode,
    ):
        res = client.post(
            "/decode",
            headers={
                "authorization": "Bearer test-secret-token",
                "x-lang": "en",
                "x-lens": "16000,16000,16000",
            },
            content=pcm_payload,
        )

    assert res.status_code == 200
    body = res.json()
    assert body["lang"] == "en"
    assert len(body["pieces"]) == 3
    assert body["pieces"][0] == {
        "tokens": ["hello", "piece_0"],
        "timestamps": [0.1, 0.5],
        "probs": None,
    }
    assert mock_decode.call_count == 2

    after_health = client.get("/healthz")
    assert after_health.status_code == 200
    stats = after_health.json()
    assert stats["pieces"] == 3
    assert stats["audio_hours"] == round(3.0 / 3600, 2)

    with asr_worker._slock:
        assert asr_worker._stats["audio_s"] == 3.0


def test_main_excludes_failed_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(asr_worker, "LANGS", ["en", "es"])

    def _fail_es(lang: str) -> None:
        if lang == "es":
            raise RuntimeError("no es model")

    with (
        patch("app.asr_worker.fetch_model.ensure", side_effect=_fail_es),
        patch("app.asr_worker.transcribe._recognizer", return_value=object()),
        patch("app.asr_worker.uvicorn.run"),
    ):
        asr_worker.main()
    assert asr_worker.LANGS == ["en"]


def test_main_exits_when_all_languages_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(asr_worker, "LANGS", ["en", "es"])

    def _fail_all(lang: str) -> None:
        raise RuntimeError("no model")

    with (
        patch("app.asr_worker.fetch_model.ensure", side_effect=_fail_all),
        patch("app.asr_worker.transcribe._recognizer", return_value=object()),
        patch("app.asr_worker.uvicorn.run"),
        pytest.raises(SystemExit),
    ):
        asr_worker.main()


if __name__ == "__main__":
    import sys

    sys.exit(pytest.main([__file__, "-q"]))
