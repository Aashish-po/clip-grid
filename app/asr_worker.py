import hmac
import os
import threading
import time
from typing import Any

import anyio
import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException, Request

from . import fetch_model, transcribe

TOKEN = os.environ.get("CLIPGRID_ASR_TOKEN", "").strip()
PORT = int(os.environ.get("CLIPGRID_ASR_PORT", "9000"))
CARD_BATCH = int(os.environ.get("CLIPGRID_ASR_BATCH", "16"))
MAX_BODY = (
    64 * 1024 * 1024
)  # about 33 minutes of sound in one request: far more than is ever sent
MAX_PIECE = 16000 * 40  # a piece is 12 to 24 seconds; 40 is the ceiling
LANGS = [
    x
    for x in (s.strip() for s in os.environ.get("CLIPGRID_ASR_LANGS", "en").split(","))
    if fetch_model.known(x)
] or ["en"]

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_stats = {"pieces": 0, "audio_s": 0.0, "busy_s": 0.0, "since": time.time()}
_slock = threading.Lock()
_gpu_lock = threading.Lock()


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    with _slock:
        s = dict(_stats)
    return {
        "ok": True,
        "provider": transcribe.PROVIDER,
        "langs": LANGS,
        "pieces": s["pieces"],
        "audio_hours": round(s["audio_s"] / 3600, 2),
        "speed": round(s["audio_s"] / s["busy_s"], 1) if s["busy_s"] else None,
    }


@app.post("/decode")
async def decode(request: Request) -> dict[str, Any]:
    if not TOKEN or not hmac.compare_digest(
        request.headers.get("authorization", ""), "Bearer " + TOKEN
    ):
        raise HTTPException(401, "no")

    lang = request.headers.get("x-lang", "").strip() or fetch_model.DEFAULT
    if lang not in LANGS or not fetch_model.ready(lang):
        raise HTTPException(409, "no model for that language here")

    try:
        lens = [int(x) for x in request.headers.get("x-lens", "").split(",") if x]
    except ValueError:
        raise HTTPException(400, "bad lengths")

    if not lens or len(lens) > 256 or any(n <= 0 or n > MAX_PIECE for n in lens):
        raise HTTPException(400, "bad lengths")

    raw_cl = request.headers.get("content-length")
    expected_bytes = 2 * sum(lens)
    if raw_cl is not None:
        try:
            cl_val = int(raw_cl)
            if cl_val > MAX_BODY:
                raise HTTPException(413, "too much")
            if cl_val != expected_bytes:
                raise HTTPException(400, "lengths do not match the audio")
        except ValueError:
            raise HTTPException(400, "bad content-length")

    body = bytearray()
    received = 0
    async for chunk in request.stream():
        body.extend(chunk)
        received += len(chunk)
        if received > expected_bytes or received > MAX_BODY:
            raise HTTPException(400, "lengths do not match the audio")
    if received != expected_bytes or received > MAX_BODY:
        raise HTTPException(400, "lengths do not match the audio")

    audio = np.frombuffer(body, dtype="<i2").astype(np.float32) / 32768.0
    pieces, pos = [], 0
    for n in lens:
        pieces.append(audio[pos : pos + n])
        pos += n

    batch_size = max(1, CARD_BATCH)
    total_samples = sum(lens)

    def work() -> list[Any]:
        out: list[Any] = []
        busy_s = 0.0
        # The recognizer is not thread-safe, so each decode call holds the lock;
        # acquiring per batch (not per request) lets other requests interleave
        # between batches instead of queueing behind a whole request.
        for i in range(0, len(pieces), batch_size):
            with _gpu_lock:
                t0 = time.time()
                out += transcribe.decode_pieces(pieces[i : i + batch_size], lang=lang)
                busy_s += time.time() - t0
        with _slock:
            _stats["pieces"] += len(pieces)
            _stats["audio_s"] += total_samples / 16000
            _stats["busy_s"] += busy_s
        return out

    got = await anyio.to_thread.run_sync(work)
    # probs is optional: older servers omit it and the client then gets p=None
    return {
        "lang": lang,
        "pieces": [
            {"tokens": tok, "timestamps": ts, "probs": probs} for tok, ts, probs in got
        ],
    }


def main() -> None:
    if not TOKEN:
        raise SystemExit(
            "Set CLIPGRID_ASR_TOKEN: the speech machine refuses to start without a shared secret."
        )
    loaded_langs: list[str] = []
    for lang in LANGS:
        try:
            fetch_model.ensure(lang)
            transcribe._recognizer(lang)
            loaded_langs.append(lang)
        except Exception as exc:  # noqa: BLE001 - startup boundary: never crash on model preload
            print(
                f"Warning: failed to preload ASR model for '{lang}': {exc}", flush=True
            )

    if not loaded_langs:
        raise SystemExit("No ASR models could be loaded; aborting startup.")

    LANGS[:] = loaded_langs
    print(
        f"Speech machine ready on port {PORT} ({transcribe.PROVIDER}, {', '.join(LANGS)})",
        flush=True,
    )
    uvicorn.run(
        app,
        host=os.environ.get("CLIPGRID_ASR_HOST", "127.0.0.1"),
        port=PORT,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
