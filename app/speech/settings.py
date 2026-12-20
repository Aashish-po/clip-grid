"""Speech config surface, read once from the environment .

Every default reproduces today's behaviour: the master switches are off, so
the inline ``loudnorm`` in ``render.py`` stays in charge until someone opts in.
"""

from __future__ import annotations

import os


def get_float(key: str, default: float) -> float:
    try:
        return float(os.environ.get(key, default))
    except (TypeError, ValueError):
        return default


def get_int(key: str, default: int) -> int:
    try:
        return int(os.environ.get(key, default))
    except (TypeError, ValueError):
        return default


# master switches: 0 = today's behaviour, byte for byte
AUDIO_MASTER = get_int("CLIPGRID_AUDIO_MASTER", 0)
AUDIO_TIGHT_EDIT = get_int("CLIPGRID_AUDIO_TIGHT_EDIT", 0)
DIARIZE = get_int("CLIPGRID_DIARIZE", 0)
AUDIO_FILLERS = get_int("CLIPGRID_AUDIO_FILLERS", 0)

# SP-04 tight edit
TIGHT_PAD_SENTENCE = get_float("CLIPGRID_TIGHT_PAD_SENTENCE", 0.30)
TIGHT_PAD_END = get_float("CLIPGRID_TIGHT_PAD_END", 0.50)
TIGHT_TAIL = get_float("CLIPGRID_TIGHT_TAIL", 2.50)
TIGHT_MIN_KEEP = get_float("CLIPGRID_TIGHT_MIN_KEEP", 0.18)
TIGHT_MIN_REMOVAL = get_float("CLIPGRID_TIGHT_MIN_REMOVAL", 0.02)
TIGHT_FADE_MS = get_int("CLIPGRID_TIGHT_FADE_MS", 6)
TIGHT_ENVELOPE_MS = get_int("CLIPGRID_TIGHT_ENVELOPE_MS", 20)
TIGHT_SILENCE_DB = get_float("CLIPGRID_TIGHT_SILENCE_DB", 8.0)

# SP-05 fillers: non-lexical only. Do not add like/so/right/well: they carry meaning.
FILLER_WORDS = frozenset(
    w.strip().lower()
    for w in os.environ.get(
        "CLIPGRID_FILLER_WORDS", "um,uh,erm,uhm,hmm,mm,mhm,ah,er,uh-huh"
    ).split(",")
    if w.strip()
)

# SP-02/03 diarization
DIARIZE_MODEL = os.environ.get("CLIPGRID_DIARIZE_MODEL", "wespeaker-resnet34")
DIARIZE_MAX_SPEAKERS = get_int("CLIPGRID_DIARIZE_MAX_SPEAKERS", 4)
DIARIZE_SILHOUETTE_MIN = get_float("CLIPGRID_DIARIZE_SILHOUETTE_MIN", 0.30)
DIARIZE_MERGE_DISTANCE = get_float("CLIPGRID_DIARIZE_MERGE_DISTANCE", 0.45)
DIARIZE_SWITCH_PENALTY = get_float("CLIPGRID_DIARIZE_SWITCH_PENALTY", 0.35)
DIARIZE_HOST = get_int("CLIPGRID_DIARIZE_HOST", 0)

# SP-06/07/08 mastering
AUDIO_TARGET_LUFS = get_float("CLIPGRID_AUDIO_TARGET_LUFS", -14.0)
AUDIO_TRUE_PEAK = get_float("CLIPGRID_AUDIO_TRUE_PEAK", -1.0)
AUDIO_LRA = get_float("CLIPGRID_AUDIO_LRA", 11.0)
AUDIO_TOLERANCE_LU = get_float("CLIPGRID_AUDIO_TOLERANCE_LU", 0.5)
AUDIO_VOICE_CHAIN = os.environ.get("CLIPGRID_AUDIO_VOICE_CHAIN", "natural")
AUDIO_BED_PATH = os.environ.get("CLIPGRID_AUDIO_BED_PATH", "")
AUDIO_DUCK_DB = get_float("CLIPGRID_AUDIO_DUCK_DB", 9.0)
AUDIO_BED_LUFS = get_float("CLIPGRID_AUDIO_BED_LUFS", -28.0)

# SP-09 remote worker
ASR_HEALTH_PATH = os.environ.get("CLIPGRID_ASR_HEALTH_PATH", "/healthz")
ASR_RETRIES = get_int("CLIPGRID_ASR_RETRIES", 3)
ASR_RETRY_BASE_MS = get_int("CLIPGRID_ASR_RETRY_BASE_MS", 500)
ASR_DOWN_MS = get_int("CLIPGRID_ASR_DOWN_MS", 60000)
