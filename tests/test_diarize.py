"""Speaker diarization .

MFCC sentence embeddings, average-linkage clustering, a silhouette gate (a
wrong label is worse than no label), one Viterbi smoothing pass, and host
inference from question rate.
"""

from __future__ import annotations

import unittest
from typing import Any

import numpy as np
from numpy.typing import NDArray

from app.speech.diarize import (
    Speaker,
    cluster,
    detect_host,
    diarize,
    mfcc_embedding,
    silhouette,
    viterbi,
)


def _clusters(
    n_per: int,
    centres: list[NDArray[Any]],
    spread: float = 0.05,
    seed: int = 0,
) -> NDArray[Any]:
    rng = np.random.default_rng(seed)
    out = []
    for c in centres:
        out += [c + rng.normal(0, spread, len(c)) for _ in range(n_per)]
    return np.array(out)


class EmbedTests(unittest.TestCase):
    def test_mfcc_shape_and_normalisation(self) -> None:
        t = np.arange(16000 * 2) / 16000
        audio = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        emb = mfcc_embedding(audio)
        self.assertEqual(len(emb), 39)
        self.assertAlmostEqual(float(np.linalg.norm(emb)), 1.0, places=5)

    def test_same_signal_same_embedding(self) -> None:
        rng = np.random.default_rng(2)
        audio = rng.normal(0, 0.1, 16000).astype(np.float32)
        self.assertTrue(np.allclose(mfcc_embedding(audio), mfcc_embedding(audio)))


class ClusterTests(unittest.TestCase):
    def test_two_separated_clusters(self) -> None:
        a, b = np.array([1.0, 0, 0]), np.array([0, 1.0, 0])
        embs = _clusters(10, [a, b])
        labels, _centres = cluster(embs, max_speakers=4, merge_distance=0.45)
        self.assertEqual(len(set(labels)), 2)

    def test_one_blob_is_one_speaker(self) -> None:
        embs = _clusters(15, [np.array([1.0, 0, 0])])
        labels, _ = cluster(embs, max_speakers=4, merge_distance=0.45)
        self.assertEqual(len(set(labels)), 1)

    def test_respects_max_speakers(self) -> None:
        centres = [np.array(c) for c in np.eye(5)]
        embs = _clusters(6, centres)
        labels, _ = cluster(embs, max_speakers=4, merge_distance=1.0)
        self.assertLessEqual(len(set(labels)), 4)

    def test_deterministic(self) -> None:
        embs = _clusters(8, [np.array([1.0, 0, 0]), np.array([0, 1.0, 0])])
        self.assertEqual(cluster(embs, 4, 0.45)[0], cluster(embs, 4, 0.45)[0])

    def test_labels_follow_first_appearance(self) -> None:
        a, b = np.array([1.0, 0, 0]), np.array([0, 1.0, 0])
        embs = np.array([a, b, a, b])
        labels, _ = cluster(embs, 4, 0.45)
        self.assertEqual(labels[0], labels[2])
        self.assertEqual(labels[1], labels[3])
        self.assertNotEqual(labels[0], labels[1])


class SilhouetteTests(unittest.TestCase):
    def test_separated_is_high(self) -> None:
        embs = _clusters(8, [np.array([1.0, 0, 0]), np.array([0, 1.0, 0])])
        labels = [0] * 8 + [1] * 8
        self.assertGreater(silhouette(embs, labels), 0.6)

    def test_single_label_is_zero(self) -> None:
        embs = _clusters(8, [np.array([1.0, 0, 0])])
        self.assertEqual(silhouette(embs, [0] * 8), 0.0)


class ViterbiTests(unittest.TestCase):
    def test_removes_single_sentence_flicker(self) -> None:
        labels = ["S0", "S0", "S1", "S0", "S0"]
        embs = np.array(
            [[1, 0, 0], [1, 0, 0], [0.9, 0.1, 0], [1, 0, 0], [1, 0, 0]], float
        )
        out = viterbi(labels, embs, penalty=0.35)
        self.assertEqual(out, ["S0"] * 5)

    def test_keeps_genuine_turn(self) -> None:
        labels = ["S0", "S1", "S1", "S1"]
        embs = np.array([[1, 0, 0], [0, 1, 0], [0, 1, 0], [0, 1, 0]], float)
        out = viterbi(labels, embs, penalty=0.35)
        self.assertEqual(out, ["S0", "S1", "S1", "S1"])


class HostTests(unittest.TestCase):
    def _sp(self, sentences: int, questions: int) -> Speaker:
        return {
            "id": "S0",
            "sentences": sentences,
            "speech_s": 30.0,
            "question_rate": questions / max(sentences, 1),
            "is_host": False,
        }

    def test_host_by_question_rate(self) -> None:
        out = detect_host([self._sp(20, 8), self._sp(20, 1)])
        self.assertTrue(out[0]["is_host"])
        self.assertFalse(out[1]["is_host"])

    def test_abstains_with_few_sentences(self) -> None:
        out = detect_host([self._sp(2, 2), self._sp(1, 0)])
        self.assertFalse(any(s["is_host"] for s in out))

    def test_abstains_when_ratio_is_close(self) -> None:
        out = detect_host([self._sp(20, 8), self._sp(20, 7)])
        self.assertFalse(any(s["is_host"] for s in out))

    def test_abstains_below_question_floor(self) -> None:
        out = detect_host([self._sp(20, 3), self._sp(20, 0)])
        self.assertFalse(any(s["is_host"] for s in out))


class DiarizeTests(unittest.TestCase):
    def test_single_speaker_gate(self) -> None:
        rng = np.random.default_rng(3)
        sentence_embs = [rng.normal(0, 1, 39) for _ in range(20)]
        sentence_embs = [e / np.linalg.norm(e) for e in sentence_embs]
        d = diarize(sentence_embs, sentences=[f"s{i}" for i in range(20)])
        self.assertIsInstance(d, dict)
        self.assertEqual(d["method"], "single")
        self.assertTrue(d["limitations"])

    def test_two_speakers_labelled_by_appearance(self) -> None:
        a, b = np.eye(39)[0], np.eye(39)[1]
        rng = np.random.default_rng(4)
        # real turns last several sentences; single-sentence alternation is a flicker
        seq = [a, a, a, b, b, b, b, a, a, a]
        embs = [s + rng.normal(0, 0.001, 39) for s in seq]
        embs = [e / np.linalg.norm(e) for e in embs]
        d = diarize(embs, sentences=[f"s{i}" for i in range(10)])
        self.assertEqual(d["method"], "mfcc")
        labels = [s["speaker_id"] for s in d["sentences"]]
        self.assertEqual(labels[0], "S0")  # by first appearance
        self.assertNotEqual(labels[3], labels[0])
        self.assertEqual(d["speakers"][0]["id"], "S0")

    def test_no_embedding_sentences_inherit_neighbour(self) -> None:
        a, b = np.eye(39)[0], np.eye(39)[1]
        rng = np.random.default_rng(5)
        seq = [a, None, b, b, None, a, b, b, a, a]
        embs = [
            None
            if s is None
            else (s + rng.normal(0, 0.001, 39))
            / np.linalg.norm(s + rng.normal(0, 0.001, 39))
            for s in seq
        ]
        d = diarize(embs, sentences=[f"s{i}" for i in range(10)])
        labels = [s["speaker_id"] for s in d["sentences"]]
        self.assertTrue(all(isinstance(x, str) for x in labels))


if __name__ == "__main__":
    unittest.main()
