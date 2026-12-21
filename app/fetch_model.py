"""The speech-to-text models, one per spoken language, each downloaded once.

English comes first and by itself, the first time it is needed (about 480 MB). The others are only downloaded when
someone asks for them, from Settings -> Speech models or when adding a video in that language. To add a language,
add a row to MODELS: any NVIDIA NeMo transducer model exported for sherpa-onnx works the same way.

A model is unpacked next to where it will live and moved into place only when it is whole, so a download that was
cut off can never leave half a model behind. When a model's fingerprint (SHA-256) is known, the downloaded file is
checked against it before anything is unpacked. (python -m app.fetch_model [language] gets one ahead of time.)"""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import sys
import tarfile
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import httpx

from . import config, safe

logger = logging.getLogger(__name__)

_SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"

# language -> (name shown on the pages, the model's folder name, where it is downloaded from, size in MB, credit,
#              the archive's SHA-256 fingerprint, or "" when it is not checked)
# The folder name must also be the one folder inside the downloaded .tar.bz2.
MODELS = {
    "en": (
        "English",
        config.ASR_MODEL_NAME,
        _SHERPA + config.ASR_MODEL_NAME + ".tar.bz2",
        480,
        "Parakeet TDT 0.6b v2 by NVIDIA (CC-BY-4.0)",
        "",
    ),
    "ar": (
        "Arabic",
        config.ASR_MODEL_AR,
        config.ASR_MODEL_AR_URL,
        107,
        "FastConformer Arabic by NVIDIA (CC-BY-4.0)",
        config.ASR_MODEL_AR_SHA256,
    ),
    "hi": (
        "Hindi",
        config.ASR_MODEL_HI,
        config.ASR_MODEL_HI_URL,
        150,
        "IndicConformer Hindi by AI4Bharat (MIT)",
        config.ASR_MODEL_HI_SHA256,
    ),
    "ur": (
        "Urdu",
        config.ASR_MODEL_UR,
        config.ASR_MODEL_UR_URL,
        150,
        "IndicConformer Urdu by AI4Bharat (MIT)",
        config.ASR_MODEL_UR_SHA256,
    ),
    "ne": (
        "Nepali",
        config.ASR_MODEL_NE,
        config.ASR_MODEL_NE_URL,
        150,
        "IndicConformer Nepali by AI4Bharat (MIT)",
        config.ASR_MODEL_NE_SHA256,
    ),
}
DEFAULT = "en"
WAIT = 60  # seconds of silence from the connection before giving up, so a stalled download cannot hang everything

# Not a speech language: a plain .onnx file (no archive to unpack), so it has its own
# download below and never goes through the tar.bz2 path above.
YAMNET = (config.YAMNET_NAME, config.YAMNET_URL, 16, "YAMNet by Google (Apache-2.0)")

_locks = {lang: threading.Lock() for lang in MODELS}
state = {lang: {"doing": False, "percent": 0, "error": ""} for lang in MODELS}

_MODEL_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")


def _model_key_or_raise(
    lang: str, allowed_models: Mapping[str, object] | None = None
) -> str:
    key = str(lang or "").strip()
    if not _MODEL_KEY_RE.fullmatch(key):
        raise ValueError("Invalid model identifier.")
    if allowed_models is not None and key not in allowed_models:
        raise KeyError(f"Unknown model: {key}")
    if allowed_models is not None:
        return next(k for k in allowed_models if k == key)
    return key


def _model_path(
    cache_root: Path,
    lang: str,
    *parts: str,
    allowed_models: Mapping[str, object] | None = None,
) -> Path:
    safe_key = _model_key_or_raise(lang, allowed_models=allowed_models)
    root = cache_root.resolve()
    model_dir = (root / safe_key).resolve()
    if not model_dir.is_relative_to(root) or model_dir == root:
        raise ValueError("Model directory escapes cache root.")
    current = model_dir
    for part in parts:
        if not part or part in (".", "..") or "/" in part or "\\" in part:
            raise ValueError("Invalid path segment.")
        current = (current / part).resolve()
        if not current.is_relative_to(model_dir):
            raise ValueError("Model artifact path escapes model directory.")
    return current


def _within_models_dir(*parts: str) -> Path:
    root = config.MODELS_DIR.resolve()
    target = root
    for part in parts:
        target = (target / part).resolve()
        if not target.is_relative_to(root):
            raise ValueError("Model path escapes the models directory.")
    return target


class WrongFile(Exception):
    """The downloaded file is not the one expected: its fingerprint does not match."""


def known(lang: str) -> bool:
    return lang in MODELS


def label(lang: str) -> str:
    return MODELS[lang][0] if lang in MODELS else str(lang)


def folder(lang: str = DEFAULT) -> Path:
    root = config.MODELS_DIR.resolve()
    target = (root / MODELS[lang][1]).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError("Model directory escapes the models directory.")
    return target


def ready(lang: str = DEFAULT) -> bool:
    """Is the whole model there: the word list and all three parts?"""
    d = folder(lang)
    if not (d / "tokens.txt").is_file():
        return False
    return all(
        any(d.glob(f"{part}*.onnx")) for part in ("encoder", "decoder", "joiner")
    )


def status(lang: str) -> str:
    """'ready', 'downloading' or 'missing'."""
    return (
        "ready" if ready(lang) else "downloading" if state[lang]["doing"] else "missing"
    )


def ensure(lang: str = DEFAULT, start: bool = True) -> None:
    """Make sure the model is on this computer, downloading it if it is not. One download per language at a time:
    anything else that needs it meanwhile waits for it here. With start=False nothing new is downloaded: this only
    waits for a download that is already running, and says so if the model is not there."""
    lang = _model_key_or_raise(lang, MODELS)
    if ready(lang):
        return
    if not start:
        while state[lang]["doing"] and not ready(lang):
            time.sleep(1)
        if ready(lang):
            return
        raise RuntimeError(
            f"{label(lang)} needs its speech model, which isn't on this computer yet. "
            "Add it in Settings → Speech models (an admin can do this), then try again."
        )
    with _locks[lang]:
        if not ready(lang):
            _fetch(lang)


def uninstall(lang: str = DEFAULT) -> None:
    """Remove the speech model for this language from this computer."""
    if lang not in MODELS:
        raise RuntimeError(f"Unknown language {lang!r}")
    try:
        shutil.rmtree(folder(lang))
    except FileNotFoundError:
        pass
    state[lang].update(percent=0, error="")


def _save(lang: str, dest: Path) -> str:
    """Save the archive to dest, giving up if the connection goes quiet for WAIT seconds. Returns its SHA-256."""
    if not dest.resolve().is_relative_to(config.MODELS_DIR.resolve()):
        raise ValueError("Model download path escapes the models directory.")
    url = MODELS[lang][2]
    if not url:
        raise RuntimeError(
            f"No download URL configured for {label(lang)} speech model. "
            f"Set CLIPGRID_ASR_MODEL_{lang.upper()}_URL in .env to a direct .tar.bz2 link."
        )
    st, digest = state[lang], hashlib.sha256()
    try:
        with (
            httpx.stream("GET", url, timeout=WAIT, follow_redirects=True) as r,
            open(dest, "wb") as f,
        ):
            r.raise_for_status()
            total, got = int(r.headers.get("Content-Length") or 0), 0
            for chunk in r.iter_bytes():
                f.write(chunk)
                digest.update(chunk)
                got += len(chunk)
                if total > 0:
                    st["percent"] = min(99, got * 100 // total)
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (401, 403):
            raise RuntimeError(
                f"Access denied downloading {label(lang)} speech model (HTTP {e.response.status_code}). "
                f"The model URL may require authentication or be private. "
                f"Set CLIPGRID_ASR_MODEL_{lang.upper()}_URL in .env to a publicly accessible .tar.bz2 link, "
                f"or provide credentials via the URL."
            ) from e
        raise
    return digest.hexdigest()


def yamnet_path() -> Path:
    return _within_models_dir(config.YAMNET_NAME, f"{config.YAMNET_NAME}.onnx")


def yamnet_ready() -> bool:
    """The model file is there and is the pinned one (size cheap check; SHA on load)."""
    p = yamnet_path()
    return p.is_file() and p.stat().st_size > 0


def ensure_yamnet() -> Path:
    """Download YAMNet once if it is missing; returns its path. Raises on a SHA-256 mismatch."""
    dest = yamnet_path()
    if yamnet_ready():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = _within_models_dir(f"{config.YAMNET_NAME}.part")
    name, url, size, _credit = YAMNET
    print(f"\n  Downloading {name} (one time, about {size} MB)...\n", flush=True)
    try:
        digest = _save_url(url, tmp)
        if config.YAMNET_SHA256 and digest != config.YAMNET_SHA256:
            raise WrongFile(
                f"its fingerprint (SHA-256) is {digest}, but ClipGrid expects {config.YAMNET_SHA256}"
            )
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def _save_url(url: str, dest: Path) -> str:
    """Stream url to dest (inside the models dir), returning the SHA-256. Shared by the plain-file models."""
    if not dest.resolve().is_relative_to(config.MODELS_DIR.resolve()):
        raise ValueError("Model download path escapes the models directory.")
    digest = hashlib.sha256()
    with (
        httpx.stream("GET", url, timeout=WAIT, follow_redirects=True) as r,
        open(dest, "wb") as f,
    ):
        r.raise_for_status()
        for chunk in r.iter_bytes():
            f.write(chunk)
            digest.update(chunk)
    return digest.hexdigest()


def _fetch(lang: str) -> None:
    lang = _model_key_or_raise(lang, MODELS)
    name, size, want = MODELS[lang][1], MODELS[lang][3], MODELS[lang][5]
    st = state[lang]
    st.update(doing=True, percent=0, error="")
    print(
        f"\n  Downloading the {label(lang)} speech model (one time, about {size} MB)...\n",
        flush=True,
    )
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    tmp, part = (
        _within_models_dir(f"speech-model-{lang}.tar.bz2"),
        _within_models_dir(f"speech-model-{lang}.unpacking"),
    )
    try:
        got_sha = _save(lang, tmp)
        if want and got_sha != want:
            raise WrongFile(
                f"its fingerprint (SHA-256) is {got_sha}, but ClipGrid expects {want}"
            )
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir()
        with tarfile.open(tmp, "r:bz2") as t:
            part_root = part.resolve()
            for m in (
                t.getmembers()
            ):  # only plain files and folders that stay inside the unpacking folder
                if (
                    (m.isfile() or m.isdir())
                    and not m.name.startswith(("/", ".."))
                    and ".." not in m.name.split("/")
                ):
                    dest = (part_root / m.name).resolve()
                    if not dest.is_relative_to(part_root):
                        raise ValueError("Archive member escapes the unpacking folder.")
                    t.extract(m, part)
        got = part / name
        if not got.is_dir():
            raise OSError("the download did not contain the model")
        shutil.rmtree(
            folder(lang), ignore_errors=True
        )  # a half-finished one from before
        got.rename(folder(lang))
        st["percent"] = 100
        print(f"  {label(lang)} speech model ready.\n", flush=True)
    except WrongFile as e:
        st["error"] = f"The downloaded file is not the expected one: {e}."
        raise RuntimeError(
            f"ClipGrid downloaded the {label(lang)} speech model, but the file is not the one it expects, "
            "so it was not used: it may have been changed or damaged on the way. Nothing was unpacked. "
            "Try again later. If a different download address was set (a mirror), it must hold the very "
            f"same file. Details: {e}."
        ) from e
    except Exception as e:
        st["error"] = safe.friendly(e, 200)
        raise RuntimeError(
            f"ClipGrid couldn't download its {label(lang)} speech model (about {size} MB, needed once). "
            "Check the internet connection and free disk space, then try again, or run "
            f"python -m app.fetch_model {lang} to see what goes wrong. What it reported: {st['error']}"
        ) from e
    finally:
        st["doing"] = False
        tmp.unlink(missing_ok=True)
        shutil.rmtree(part, ignore_errors=True)


def start(lang: str) -> None:
    """Begin downloading in the background (from the pages); progress is in state[lang]."""
    if ready(lang) or state[lang]["doing"]:
        return
    state[lang].update(
        doing=True, percent=0, error=""
    )  # shown as downloading straight away

    def run() -> None:
        try:
            with _locks[lang]:
                if not ready(lang):
                    _fetch(lang)
        except Exception as exc:  # noqa: BLE001 - the reason is kept in state[lang]["error"]
            logger.debug("Ignored exception at app/fetch_model.py:292: %s", exc)
        finally:
            state[lang]["doing"] = False

    threading.Thread(target=run, daemon=True, name=f"fetch-{lang}").start()


def remove(lang: str) -> None:
    """Delete a downloaded model to free the space. English stays: it is what ClipGrid uses by default."""
    from . import transcribe

    if lang == DEFAULT:
        raise ValueError("The English speech model is always kept.")
    with _locks[lang]:
        if state[lang]["doing"]:
            raise RuntimeError(f"The {label(lang)} speech model is still downloading.")
        if not transcribe.unload(lang):
            raise RuntimeError(
                f"The {label(lang)} speech model is being used right now. Try again when the videos "
                "in that language are done."
            )
        try:
            shutil.rmtree(folder(lang))
        except FileNotFoundError:
            pass
        except OSError as e:
            raise RuntimeError(
                f"Couldn't delete the {label(lang)} speech model: {e}"
            ) from e
        state[lang].update(percent=0, error="")


def main() -> None:
    lang = sys.argv[1] if len(sys.argv) > 1 else DEFAULT
    if lang == config.YAMNET_NAME:
        print(ensure_yamnet())
        return
    if lang not in MODELS:
        raise SystemExit(f"Unknown language {lang!r}. Known: {', '.join(MODELS)}")
    if ready(lang):
        print(f"{label(lang)} speech model already present.")
        return
    ensure(lang)


if __name__ == "__main__":
    main()
