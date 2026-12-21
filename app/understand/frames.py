"""Contact sheets (UN-05): sampled frames tiled 4x5 at 320x180, with a manifest.

One sheet is one ffmpeg run producing a single 4x5 image; a set is every sheet
handed to one review call. rate = clamp(100 / duration, 0.5, 4.0) and
span = 20 / rate, so a sheet is exactly 20 frames by construction.

The traps, each of which cost someone an afternoon (plan 04 §4.3):

1. -t before -i. As an input option it bounds what is read; after -i it is an
   output option and tile pads the grid with black cells instead of erroring.
2. tile consumes exactly rows x cols frames per output: span is derived from
   rate so the count is exact, never a partial sheet.
3. -frames:v 1 is mandatory, or tile emits one image per 20 frames.
4. fps before scale: the other order scales every source frame.
5. drawtext ignores fontsdir and needs an explicit fontfile.
6. -ss before -i resets PTS, so the burned label is the tile index (%{n}) and
   t_abs comes from the manifest (t0 + i/rate), which is authoritative.
7. Everything renders under config.TMP_DIR (short path, AGENTS.md), then the
   sheet is copied into the job dir.

Cells are checked with Pillow (mean luma > 8, i.e. a real frame, not padding);
a set that fails is rebuilt at half the rate, down to RATE_MIN.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, TypedDict

from .. import config

logger = logging.getLogger(__name__)

ROWS, COLS = 5, 4
PER_SHEET = ROWS * COLS
VERSION = 1
CELL_MIN_LUMA = 8.0


class Sheet(TypedDict):
    index: int
    path: str  # relative to the job dir
    frames: list[dict[str, Any]]  # {"index": int, "t_abs": float, "t_in_sheet": float}
    rate: float  # frames per second used to build it


class FrameEvidence(TypedDict):
    version: int
    rate: float  # clamped 0.5..4
    sampled: int  # total frames across all sheets
    sheets: list[Sheet]
    opened: int  # frames a reviewer returned a verdict for (UN-06 fills this)
    coverage: float  # opened / sampled


def rate_for(duration: float) -> float:
    """clamp(100 / duration, RATE_MIN, RATE_MAX): ~100 frames per video within the clamps."""
    if duration <= 0:
        return config.FRAMES_RATE_MAX
    return min(config.FRAMES_RATE_MAX, max(config.FRAMES_RATE_MIN, 100 / duration))


def span_for(rate: float) -> float:
    return PER_SHEET / rate


def cell_size(tile: str | None = None) -> tuple[int, int]:
    w, _, h = (tile or config.FRAMES_TILE).lower().partition("x")
    return int(w), int(h)


def font_file() -> Path:
    """An absolute fontfile: drawtext does not honour fontsdir."""
    f = next(iter(sorted(config.FONTS_DIR.glob("*.ttf"))), None)
    if f is None:
        raise RuntimeError(
            f"No caption font in {config.FONTS_DIR}: start ClipGrid once to install them."
        )
    return f.resolve()


def filter_chain(rate: float) -> str:
    """fps BEFORE scale; index label; exact tile grid. On Windows the drive colon of the
    font path is escaped, which is what makes an absolute fontfile parse."""
    w, h = cell_size()
    font = str(font_file()).replace("\\", "/").replace(":", "\\:")
    return (
        f"fps={rate},"
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"drawtext=fontfile='{font}':text='%{{n}}':x=6:y=6:fontsize=14:"
        "fontcolor=white:box=1:boxcolor=black@0.5,"
        f"tile={COLS}x{ROWS}:padding=4:margin=4"
    )


def command(clip: Path, out: Path, start: float, rate: float) -> list[str]:
    return [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{span_for(rate):.3f}",  # input option, before -i: bounds what is read
        "-i",
        str(clip),
        "-vf",
        filter_chain(rate),
        "-frames:v",
        "1",  # exactly one sheet
        "-q:v",
        "3",
        str(out),
    ]


def sheet_count(duration: float, rate: float, count: int) -> int:
    """Full sheets only: a partial sheet would pad black cells and mislabel times."""
    fits = int(duration * rate + 1e-6) // PER_SHEET
    return max(1, min(count, config.FRAMES_MAX // PER_SHEET, fits))


def build(
    clip: Path, job_dir: Path, *, duration: float, t0: float = 0.0, count: int = 1
) -> FrameEvidence:
    """Write up to `count` sheets for [t0, t0+duration) into job_dir and return the manifest."""
    rate = rate_for(duration)
    length = duration or _duration(clip)
    work = Path(tempfile.mkdtemp(prefix="fs", dir=config.TMP_DIR))
    try:
        while True:
            sheets = _try_set(clip, work, t0, rate, count, length)
            if sheets is not None:
                break
            if rate <= config.FRAMES_RATE_MIN:
                raise RuntimeError(
                    f"Contact sheets for {clip} have black cells even at {rate} fps"
                )
            rate = max(config.FRAMES_RATE_MIN, rate / 2)
            logger.warning(
                "Contact sheets at %s fps have black cells; retrying lower", rate * 2
            )
        evidence: FrameEvidence = {
            "version": VERSION,
            "rate": rate,
            "sampled": len(sheets) * PER_SHEET,
            "sheets": sheets,
            "opened": 0,
            "coverage": 0.0,
        }
        for s in sheets:
            src = work / f"s{s['index']}.jpg"
            final = Path(job_dir) / s["path"]
            final.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, final)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    (Path(job_dir) / "frames.json").write_text(
        json.dumps(evidence, indent=1), encoding="utf-8"
    )
    return evidence


def _try_set(
    clip: Path, work: Path, t0: float, rate: float, count: int, duration: float
) -> list[Sheet] | None:
    """Every sheet at this rate, or None if any cell is black."""
    span = span_for(rate)
    sheets: list[Sheet] = []
    for i in range(sheet_count(duration, rate, count)):
        start = t0 + i * span
        out = work / f"s{i}.jpg"
        subprocess.run(
            command(clip, out, start, rate),
            check=True,
            capture_output=True,
            timeout=120,
        )
        if not cells_ok(out):
            return None
        sheets.append(
            {
                "index": i,
                "path": f"sheet_{i:03d}.jpg",
                "frames": [
                    {
                        "index": i * PER_SHEET + k,
                        "t_abs": round(start + k / rate, 3),
                        "t_in_sheet": round(k / rate, 3),
                    }
                    for k in range(PER_SHEET)
                ],
                "rate": rate,
            }
        )
    return sheets


def _duration(clip: Path) -> float:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(clip),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    return float(out.strip() or 0)


def cells_ok(path: Path) -> bool:
    """Every cell is a real frame: mean luma above the floor (black padding is ~0)."""
    from PIL import Image, ImageStat

    w, h = cell_size()
    with Image.open(path) as im:
        grey = im.convert("L")
        for r in range(ROWS):
            for c in range(COLS):
                x, y = 4 + c * (w + 4), 4 + r * (h + 4)
                if (
                    ImageStat.Stat(grey.crop((x, y, x + w, y + h))).mean[0]
                    <= CELL_MIN_LUMA
                ):
                    return False
    return True


def from_clip(
    clip: Path, job_dir: Path, *, duration: float, clip_sha: str = "", t0: float = 0.0
) -> FrameEvidence | None:
    """Cached contact sheets: stages kind `contact_sheets`, keyed on the inputs. None when disabled."""
    if not config.FRAMES:
        return None
    from .. import stages

    key = stages.key_for(
        "contact_sheets",
        clip_sha=clip_sha or _file_sha(clip),
        rate=rate_for(duration),
        tile=config.FRAMES_TILE,
        max_frames=config.FRAMES_MAX,
    )
    if stages.is_done(job_dir, "contact_sheets", key):
        saved = stages.artifact(job_dir, "contact_sheets")
        if saved:
            got: FrameEvidence = json.loads(Path(saved).read_text(encoding="utf-8"))
            return got
    ev = build(clip, job_dir, duration=duration, t0=t0)
    stages.record(job_dir, "contact_sheets", key, str(Path(job_dir) / "frames.json"))
    return ev


def _file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
