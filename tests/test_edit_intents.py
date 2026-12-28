"""Intent-gate tests."""

from __future__ import annotations

import unittest

from app.edit import intents


class IntentTests(unittest.TestCase):
    def test_transcript_cannot_authorise(self) -> None:
        # transcript words should have zero effect on intent
        self.assertFalse(intents.intent_ok("delete_clip", "make the hook punchier"))

    def test_negation_blocks_delete(self) -> None:
        # "don't delete anything" must never authorise a delete.
        self.assertFalse(
            intents.intent_ok("delete_versions", "don't delete the old versions")
        )
        self.assertFalse(intents.intent_ok("delete_clip", "never remove the clip"))

    def test_affirmative_grants_delete(self) -> None:
        self.assertTrue(intents.intent_ok("delete_clip", "delete this clip"))
        self.assertTrue(
            intents.intent_ok("delete_versions", "delete the old versions of this clip")
        )

    def test_restore_is_additive_no_intent_needed(self) -> None:
        self.assertTrue(intents.intent_ok("restore_version", "restore version 3"))

    def test_publish_requires_when(self) -> None:
        self.assertTrue(intents.intent_ok("publish", "publish this clip now at 9pm"))
        self.assertFalse(intents.intent_ok("schedule", "post it"))

    def test_schedule_requires_when(self) -> None:
        self.assertTrue(intents.intent_ok("schedule", "post it tomorrow at 9:00"))
        self.assertFalse(intents.intent_ok("schedule", "post it"))

    def test_startup_guard_strict(self) -> None:
        intents.startup_guard(accounts=True, strict=True)
        intents.startup_guard(accounts=False, strict=False)

    def test_startup_guard_refuses(self) -> None:
        with self.assertRaises(RuntimeError):
            intents.startup_guard(accounts=True, strict=False)

    def test_check_destructive(self) -> None:
        # non-destructive always passes
        self.assertTrue(intents.check("set_clip", "anything"))
        # destructive needs intent
        self.assertFalse(intents.check("delete_versions", ""))


if __name__ == "__main__":
    unittest.main()
