"""Worker protocol carries token probabilities ."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app import transcribe


class RemoteProbTests(unittest.TestCase):
    def test_remote_probs_reach_words(self) -> None:
        response = {
            "lang": "en",
            "pieces": [
                {
                    "tokens": ["▁hi", "▁there"],
                    "timestamps": [0.0, 1.0],
                    "probs": [0.9, 0.4],
                },
            ],
        }

        class R:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return response

        import numpy as np

        with (
            patch.object(transcribe, "REMOTE", "http://gpu"),
            patch("httpx.post", return_value=R()),
        ):
            got = transcribe._decode_remote([np.zeros(16000, dtype=np.float32)])
        _words = transcribe._words(got[0][0], got[0][1], 0, 16000, got[0][2])
        self.assertAlmostEqual(_words[0]["p"], 0.9)
        self.assertAlmostEqual(_words[1]["p"], 0.4)

    def test_older_server_without_probs_still_works(self) -> None:
        response = {
            "lang": "en",
            "pieces": [{"tokens": ["▁hi"], "timestamps": [0.0]}],
        }

        class R:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return response

        import numpy as np

        with (
            patch.object(transcribe, "REMOTE", "http://gpu"),
            patch("httpx.post", return_value=R()),
        ):
            got = transcribe._decode_remote([np.zeros(16000, dtype=np.float32)])
        self.assertIsNone(got[0][2])
        self.assertEqual(
            transcribe._words(got[0][0], got[0][1], 0, 16000, got[0][2])[0]["p"], None
        )


if __name__ == "__main__":
    unittest.main()
