"""Two-pass loudness normalisation ."""

from __future__ import annotations

import unittest

from app.speech.master import (
    MEASURE_ARGS,
    apply_filter,
    chain,
    parse_measure,
)

STDERR = """
[Parsed_loudnorm_0 @ 000001]
{
	"input_i" : "-19.31",
	"input_tp" : "-2.14",
	"input_lra" : "6.80",
	"input_thresh" : "-29.49",
	"output_i" : "-13.98",
	"output_tp" : "-1.51",
	"output_lra" : "6.50",
	"output_thresh" : "-24.16",
	"normalization_type" : "dynamic",
	"target_offset" : "-0.02"
}
"""


class LoudnessTests(unittest.TestCase):
    def test_parse_measure_reads_the_json_on_stderr(self) -> None:
        m = parse_measure(STDERR)
        self.assertAlmostEqual(m["measured_I"], -19.31)
        self.assertAlmostEqual(m["measured_TP"], -2.14)
        self.assertAlmostEqual(m["measured_LRA"], 6.80)
        self.assertAlmostEqual(m["measured_thresh"], -29.49)
        self.assertAlmostEqual(m["offset"], -0.02)

    def test_parse_measure_rejects_missing_json(self) -> None:
        with self.assertRaises(ValueError):
            parse_measure("no json here")

    def test_apply_filter_uses_measured_values_and_linear(self) -> None:
        f = apply_filter(parse_measure(STDERR))
        self.assertIn("loudnorm=I=-14", f)
        self.assertIn("measured_I=-19.31", f)
        self.assertIn("measured_TP=-2.14", f)
        self.assertIn("offset=-0.02", f)
        self.assertIn("linear=true", f)

    def test_apply_filter_target_is_configurable(self) -> None:
        f = apply_filter(parse_measure(STDERR), target=-16.0, tp=-1.5, lra=9.0)
        self.assertIn("loudnorm=I=-16", f)
        self.assertIn("TP=-1.5", f)
        self.assertIn("LRA=9", f)

    def test_measure_args(self) -> None:
        self.assertEqual(MEASURE_ARGS[-2:], ("null", "-"))
        self.assertIn("loudnorm=I=-14:TP=-1.0:LRA=11:print_format=json", MEASURE_ARGS)

    def test_chain_off_is_empty(self) -> None:
        self.assertEqual(chain("off"), "")

    def test_chain_natural_is_highpass_only(self) -> None:
        c = chain("natural")
        self.assertEqual(c, "highpass=f=75:poles=2")

    def test_chain_broadcast_orders_eq_compress_limit(self) -> None:
        c = chain("broadcast")
        self.assertLess(c.index("highpass"), c.index("equalizer=f=250"))
        self.assertLess(c.index("equalizer=f=250"), c.index("acompressor"))
        self.assertLess(c.index("acompressor"), c.index("alimiter"))
        self.assertEqual(c.count("equalizer"), 3)


if __name__ == "__main__":
    unittest.main()
