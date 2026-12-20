"""Speech config surface: every knob exists with its documented default."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app.speech import settings


class ConfigTests(unittest.TestCase):
    def test_master_switches_default_off(self) -> None:
        self.assertEqual(settings.AUDIO_MASTER, 0)
        self.assertEqual(settings.AUDIO_TIGHT_EDIT, 0)
        self.assertEqual(settings.DIARIZE, 0)
        self.assertEqual(settings.AUDIO_FILLERS, 0)

    def test_tight_edit_defaults(self) -> None:
        self.assertAlmostEqual(settings.TIGHT_PAD_SENTENCE, 0.30)
        self.assertAlmostEqual(settings.TIGHT_PAD_END, 0.50)
        self.assertAlmostEqual(settings.TIGHT_TAIL, 2.50)
        self.assertAlmostEqual(settings.TIGHT_MIN_KEEP, 0.18)
        self.assertAlmostEqual(settings.TIGHT_MIN_REMOVAL, 0.02)
        self.assertEqual(settings.TIGHT_FADE_MS, 6)
        self.assertEqual(settings.TIGHT_ENVELOPE_MS, 20)

    def test_diarize_defaults(self) -> None:
        self.assertEqual(settings.DIARIZE_MAX_SPEAKERS, 4)
        self.assertAlmostEqual(settings.DIARIZE_SILHOUETTE_MIN, 0.30)
        self.assertAlmostEqual(settings.DIARIZE_MERGE_DISTANCE, 0.45)
        self.assertAlmostEqual(settings.DIARIZE_SWITCH_PENALTY, 0.35)

    def test_mastering_defaults(self) -> None:
        self.assertAlmostEqual(settings.AUDIO_TARGET_LUFS, -14.0)
        self.assertAlmostEqual(settings.AUDIO_TRUE_PEAK, -1.0)
        self.assertEqual(settings.AUDIO_VOICE_CHAIN, "natural")
        self.assertAlmostEqual(settings.AUDIO_DUCK_DB, 9.0)

    def test_filler_default_is_non_lexical(self) -> None:
        self.assertEqual(
            settings.FILLER_WORDS,
            frozenset(
                ["um", "uh", "erm", "uhm", "hmm", "mm", "mhm", "ah", "er", "uh-huh"]
            ),
        )
        for trap in ("like", "so", "right", "well", "actually", "basically"):
            self.assertNotIn(trap, settings.FILLER_WORDS)

    def test_env_overrides(self) -> None:
        with patch.dict("os.environ", {"CLIPGRID_AUDIO_DUCK_DB": "12.0"}):
            self.assertAlmostEqual(
                settings.get_float("CLIPGRID_AUDIO_DUCK_DB", 9.0), 12.0
            )


if __name__ == "__main__":
    unittest.main()
