"""Durable transcript progress. job.json owns discovery results and the block cursor.

stage_runs mirrors the latest transcript checkpoint. A database row alone can
never prove that words or clips were flushed before an interruption.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from pathlib import Path
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from . import db

logger = logging.getLogger(__name__)
STAGE = "transcript"


def cache_key(job: dict[str, Any]) -> str:
    source = job["source"]
    stamp = None
    if source.get("path"):
        stat = Path(source["path"]).stat()
        stamp = (stat.st_size, stat.st_mtime_ns)
    inputs = [
        STAGE,
        job["id"],
        source,
        stamp,
        job["options"],
        job.get("_stage_cache_key"),
    ]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def mirror(job: dict[str, Any]) -> None:
    """A repeated stage replaces its earlier cursor without a duplicate-key error."""
    checkpoint = job["_checkpoint"]
    values = {
        "cache_key": checkpoint["key"],
        "metrics": json.dumps(checkpoint),
        "completed_at": time.time(),
    }
    try:
        with db.engine.begin() as conn:
            insert = sqlite_insert if conn.dialect.name == "sqlite" else pg_insert
            stmt = insert(db.stage_runs).values(job_id=job["id"], stage=STAGE, **values)
            conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=["job_id", "stage"], set_=values
                )
            )
    except (SQLAlchemyError, OSError):
        logger.warning(
            "Could not record checkpoint for job %s stage %s block %s; using job.json",
            job["id"],
            STAGE,
            checkpoint["heard"],
            exc_info=True,
        )


def write_words(
    job: dict[str, Any], words: list[Any], heard: int, total: int, start: int
) -> None:
    path = Path(job["dir"]) / "words.json"
    data = json.dumps(words).encode()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    job["word_count"] = len(words)
    job["_checkpoint"] = {
        "key": job["_checkpoint"]["key"],
        "caption_model": job["_checkpoint"].get("caption_model", ""),
        "digest": hashlib.sha256(data).hexdigest(),
        "heard": heard,
        "total": total,
        "start": start,
    }


def _valid_word(word: Any) -> bool:
    return (
        isinstance(word, dict)
        and isinstance(word.get("w"), str)
        and all(
            isinstance(word.get(k), (int, float)) and math.isfinite(word[k])
            for k in ("s", "e")
        )
        and word["s"] <= word["e"]
    )


def restore(job: dict[str, Any], key: str) -> tuple[list[Any], int]:
    """Old UI-label stage rows have no output digest. Rebuild words once for those jobs.

    Preserve completed discoveries even if words need rebuilding. The renderer
    must wait for the corresponding transcript to be recovered.
    """
    cp = job.get("_checkpoint") or {}
    if cp.get("key") != key or not cp.get("digest"):
        return [], 0
    try:
        data = (Path(job["dir"]) / "words.json").read_bytes()
        if hashlib.sha256(data).hexdigest() != cp["digest"]:
            raise ValueError("transcript changed")
        words = json.loads(data)
        if not isinstance(words, list) or not all(map(_valid_word, words)):
            raise ValueError("invalid words")
        heard, total, start = cp["heard"], cp["total"], cp["start"]
        if not all(type(n) is int for n in (heard, total, start)) or not (
            0 < heard <= total and 0 <= start <= len(words)
        ):
            raise ValueError("invalid transcript cursor")
    except (OSError, ValueError, KeyError, OverflowError) as exc:
        logger.warning("Rebuilding transcript for job %s: %s", job["id"], exc)
        return [], 0
    return words, heard


def needs_render(job: dict[str, Any], clip: dict[str, Any]) -> bool:
    if clip.get("status") != "done":
        return clip.get("status") != "error"
    folder = Path(job["dir"]) / "clips"
    files = [clip.get("file") or f"{clip['id']}.mp4"]
    if clip.get("cover"):
        files.append(clip["cover"])
    try:
        return any(
            not (folder / name).is_file() or not (folder / name).stat().st_size
            for name in files
        )
    except OSError:
        return True
