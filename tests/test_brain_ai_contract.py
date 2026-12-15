"""Contract test for the brain -> ai call path.

Drives brain.find_clips against a fake httpx transport that returns canned AI JSON
with 3 clips. Asserts 3 clips come back, ai.model is not null, and the AI log is
empty (no degraded fallbacks).

Run: python tests/test_brain_ai_contract.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import ai, brain


class _Response:
    def __init__(self, data: dict[str, Any]) -> None:
        self.status_code = 200
        self.text = json.dumps(data)

    def json(self) -> dict[str, Any]:
        return cast("dict[str, Any]", json.loads(self.text))


CANNED = {
    "candidates": [
        {
            "content": {
                "parts": [
                    {
                        "text": json.dumps(
                            {
                                "items": [
                                    {
                                        "start": 5.0,
                                        "end": 10.0,
                                        "score": 80,
                                        "category": "funny",
                                        "hook": "THE CLUTCH PLAY",
                                        "title": "A great play",
                                        "description": "He won the round.",
                                        "hashtags": ["gaming", "clutch"],
                                        "highlight_words": ["clutch", "won"],
                                        "reason": "A clutch round win.",
                                    },
                                    {
                                        "start": 20.0,
                                        "end": 25.0,
                                        "score": 70,
                                        "category": "fail",
                                        "hook": "OH NO",
                                        "title": "A bad fail",
                                        "description": "He fell.",
                                        "hashtags": ["fail"],
                                        "highlight_words": ["oops"],
                                        "reason": "A silly fail.",
                                    },
                                    {
                                        "start": 40.0,
                                        "end": 45.0,
                                        "score": 60,
                                        "category": "shock",
                                        "hook": "WAIT WHAT",
                                        "title": "Shocking moment",
                                        "description": "Wow.",
                                        "hashtags": ["shock"],
                                        "highlight_words": ["wow"],
                                        "reason": "Shocking.",
                                    },
                                ]
                            }
                        )
                    }
                ]
            }
        }
    ],
    "usageMetadata": {"promptTokenCount": 10, "totalTokenCount": 14},
}


class BrainAiContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.saved = ai._saved.copy()

    def tearDown(self) -> None:
        ai._saved.clear()
        ai._saved.update(self.saved)

    def test_loudness_requires_an_ai_failure(self) -> None:
        words = [{"s": i, "e": i + 0.5, "w": "Hello."} for i in range(0, 60, 3)]
        pick = {"start": 30, "end": 39, "score": 80, "title": "AI pick"}
        for picks in ([], [pick]):
            with (
                self.subTest(picks=picks),
                patch.object(brain, "ask_ai", return_value=(picks, "test", 10)),
            ):
                clips, info = brain.find_clips(
                    words, [0] * 60, 60, min_len=3, max_len=10
                )
                self.assertEqual(len(clips), len(picks))
                self.assertEqual(info["note"], "")
                self.assertEqual(info["model"], "test")

        notes: list[str] = []
        with patch.object(brain, "ask_ai", side_effect=RuntimeError("offline")):
            clips, info = brain.find_clips(
                words, [0] * 60, 60, min_len=3, max_len=10, log=notes.append
            )
        self.assertTrue(clips)
        self.assertIn("loudness", info["note"])
        self.assertIn("offline", notes[0])

    def test_find_clips_returns_all_canned_clips_with_model_and_empty_log(self) -> None:
        # Realistic transcript with clear sentence boundaries and pauses around each canned clip.
        phrases = [
            (0.0, 4.0, ["Intro", "line", "right", "here."]),
            (5.0, 10.0, ["Watch", "this", "clutch", "play", "win."]),
            (12.0, 18.0, ["Moving", "on", "to", "next", "round."]),
            (20.0, 25.0, ["Oh", "no", "that", "was", "bad!"]),
            (28.0, 36.0, ["Another", "setup", "for", "the", "match."]),
            (40.0, 45.0, ["Wait", "what", "just", "happened?"]),
            (48.0, 55.0, ["Closing", "out", "the", "stream", "now."]),
        ]
        words: list[dict[str, float | str]] = []
        for seg_start, seg_end, tokens in phrases:
            step = (seg_end - seg_start) / len(tokens)
            for idx, tok in enumerate(tokens):
                words.append(
                    {
                        "w": tok,
                        "s": round(seg_start + idx * step, 2),
                        "e": round(seg_start + (idx + 1) * step, 2),
                    }
                )
        duration = 55.0
        import numpy as np

        db = np.zeros(int(duration) + 1, dtype=float)

        notes: list[str] = []

        with (
            patch.object(ai, "ready", return_value=True),
            patch.object(ai, "models", return_value=["gemini-2.5-flash"]),
            patch.object(
                ai,
                "base_url",
                return_value="https://generativelanguage.googleapis.com/v1beta/models",
            ),
            patch.object(ai, "key", return_value="test-key"),
            patch.object(ai, "protocol", return_value="gemini"),
            patch.object(ai, "provider", return_value="gemini"),
            patch("app.ai.httpx.post", return_value=_Response(CANNED)),
        ):
            clips, info = brain.find_clips(
                words,
                db,
                duration,
                "Test video",
                "Uploader",
                max_clips=3,
                min_len=3,
                max_len=60,
                log=notes.append,
            )

        self.assertEqual(len(clips), 3, f"expected 3 canned clips, got {len(clips)}")
        self.assertIsNotNone(info.get("model"), "ai.model must not be null")
        self.assertEqual(notes, [], "ai.log must be empty when the AI answers")
        self.assertEqual(
            info.get("note"), "", "no degradation note when the AI answers"
        )
        # The clips keep the AI's chosen titles.
        self.assertEqual(
            [c["title"] for c in clips],
            ["A great play", "A bad fail", "Shocking moment"],
        )

        candidates = [dict(c, score=s) for c, s in zip(clips, (39, 40, 60))]
        with patch.object(brain, "ask_ai", return_value=(candidates, "test", 0)):
            selected, _ = brain.find_clips(
                words, db, duration, "Test video", "Uploader", 3, 3, 60, notes.append
            )
        self.assertEqual([c["score"] for c in selected], [40, 60])


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
