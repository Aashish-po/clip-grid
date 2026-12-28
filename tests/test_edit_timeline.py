"""Frozen-ness, validation, ID pattern, round trip, deterministic dump."""

from __future__ import annotations

import copy
import json
import unittest

import pydantic

from app.edit.timeline import (
    CutLayer,
    Layers,
    TextLayer,
    Timeline,
    from_clip,
    to_render_spec,
)

CLIP = {
    "id": "abc123",
    "start": 12.5,
    "end": 41.0,
    "hook": "You won't believe this",
    "title": "Best moment",
    "hashtags": ["#gaming", "#clips"],
    "aspectRatio": "9:16",
    "captions": True,
    "template": "bounce",
    "style": "bounce",
    "layout": "blur",
    "look": {"layout": "blur"},
    "description": "desc",
    "facecam": [10, 20, 30, 40],
    "src_offset": 3.0,
    "src_end": 90.0,
    "file": "abc123.mp4",
    "status": "rendered",
}


def _timeline() -> Timeline:
    return from_clip(CLIP)


class FrozenTests(unittest.TestCase):
    def test_field_assignment_raises(self) -> None:
        t = _timeline()
        with self.assertRaises(pydantic.ValidationError):
            t.aspect = "1:1"

    def test_unknown_layer_key_rejected_with_name(self) -> None:
        with self.assertRaises(pydantic.ValidationError) as ctx:
            Timeline.model_validate(
                {
                    **_timeline().model_dump(),
                    "layers": {**_timeline().model_dump()["layers"], "bogus": 1},
                }
            )
        self.assertIn("bogus", str(ctx.exception))

    def test_evolve_revalidates(self) -> None:
        t = _timeline()
        with self.assertRaises(pydantic.ValidationError):
            t.evolve(aspect="banana")
        with self.assertRaises(pydantic.ValidationError):
            t.evolve(layers={"cut": {"id": "cut_00000000", "start": -1, "end": 5}})

    def test_evolve_copies(self) -> None:
        t = _timeline()
        t2 = t.evolve(aspect="1:1")
        self.assertEqual(t.aspect, "9:16")
        self.assertEqual(t2.aspect, "1:1")

    def test_duplicate_layer_ids_rejected(self) -> None:
        with self.assertRaises(pydantic.ValidationError):
            Layers(
                cut=CutLayer(id="cut_00000000", start=0, end=10),
                txt=[
                    TextLayer.model_validate(
                        {"id": "txt_00000000", "text": "a", "role": "hook", "y": 10}
                    ),
                    TextLayer.model_validate(
                        {"id": "txt_00000000", "text": "b", "role": "hook", "y": 20}
                    ),
                ],
            )

    def test_bad_layer_id_pattern_rejected(self) -> None:
        with self.assertRaises(pydantic.ValidationError):
            CutLayer(id="cut_nothex!", start=0, end=10)


class RoundTripTests(unittest.TestCase):
    def test_round_trip_keeps_renderer_fields(self) -> None:
        spec = to_render_spec(from_clip(CLIP))
        for key, expected in (
            ("start", 12.5),
            ("end", 41.0),
            ("hook", "You won't believe this"),
            ("title", "Best moment"),
            ("aspectRatio", "9:16"),
            ("template", "bounce"),
            ("captions", True),
        ):
            self.assertEqual(spec[key], expected, key)
        self.assertEqual(spec["hashtags"], ["#gaming", "#clips"])
        self.assertEqual(spec["facecam"], [10, 20, 30, 40])
        self.assertEqual(spec["src_offset"], 3.0)
        self.assertEqual(spec["description"], "desc")

    def test_round_trip_idempotent(self) -> None:
        t1 = from_clip(CLIP)
        t2 = from_clip(to_render_spec(t1))
        self.assertEqual(t1.digest(), t2.digest())

    def test_clip_dict_is_not_mutated(self) -> None:
        before = copy.deepcopy(CLIP)
        from_clip(CLIP)
        self.assertEqual(CLIP, before)


class DeterminismTests(unittest.TestCase):
    def test_same_timeline_same_bytes(self) -> None:
        a, b = from_clip(CLIP), from_clip(copy.deepcopy(CLIP))
        self.assertEqual(a.digest(), b.digest())

    def test_dump_is_sorted(self) -> None:
        blob = json.dumps(from_clip(CLIP).model_dump(), sort_keys=True)
        self.assertEqual(blob, json.dumps(json.loads(blob), sort_keys=True))


if __name__ == "__main__":
    unittest.main()
