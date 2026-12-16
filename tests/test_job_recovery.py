"""Restart persisted jobs with temporary storage and deterministic media adapters."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class RecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                CLIPGRID_DATA=str(self.folder),
                DATABASE_URL="sqlite:///:memory:",
            )
        )
        from app import db, jobs

        self.jobs = jobs
        self.engine = sa.create_engine("sqlite:///:memory:")
        self.addCleanup(self.engine.dispose)
        self.enterContext(patch.object(db, "engine", self.engine))
        db.stage_runs.create(self.engine)
        self.table = db.stage_runs
        for name in ("_jobs", "_by_user"):
            self.enterContext(patch.object(jobs, name, {}))
        self.enterContext(patch("app.config.SKIP_STATIC", False))
        for target in (
            "app.jobs.renew_job_slot",
            "app.jobs.tidy_source",
            "app.creators.log",
            "app.notices.add",
            "app.media.extract_audio",
            "app.media.save_thumb",
            "app.usage.set_context",
        ):
            self.enterContext(patch(target))
        self.enterContext(patch("app.transcribe.model_ready", return_value=True))
        self.enterContext(
            patch(
                "app.media.probe",
                return_value={"duration": 10, "width": 1280, "height": 720},
            )
        )
        self.enterContext(patch("app.media.loudness_per_second", return_value=[0] * 10))
        self.load = self.enterContext(
            patch("app.media.load_audio", return_value=bytes(160000))
        )
        self.words = [
            {"w": f"word{i}", "s": i / 2, "e": i / 2 + 0.25} for i in range(8)
        ]
        self.asr = self.enterContext(
            patch("app.transcribe.transcribe", return_value=self.words)
        )
        self.find = self.enterContext(
            patch(
                "app.brain.find_clips",
                return_value=([], {"tokens": 7, "model": "fixture"}),
            )
        )
        self.source = self.folder / "source.mp4"
        self.source.write_bytes(b"source")
        (self.folder / "clips").mkdir(exist_ok=True)
        self.movie = self.folder / "clips" / "clip01.mp4"
        self.job: dict[str, Any] = {
            "id": "testjob",
            "dir": str(self.folder),
            "user": "tester",
            "source": {"type": "file", "path": str(self.source)},
            "creator": None,
            "title": "test",
            "uploader": "",
            "options": {
                "max_clips": 3,
                "min_len": 1,
                "max_len": 5,
                "range_start": 0,
                "range_end": 0,
                "lang": "en",
                "layout": "blur",
                "style": "bounce",
                "captions": True,
                "description_text": "test",
            },
        }

    def restart(self) -> None:
        self.jobs._load_file(self.folder / "job.json", "tester")
        self.job = self.jobs._jobs["testjob"]
        self.assertTrue(self.job["resume"])

    def interrupt_ai(self) -> None:
        with (
            patch("app.brain.find_clips", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.jobs._run_job(self.job)
        self.restart()

    def test_transcript_survives_two_restarts_before_discovery(self) -> None:
        self.interrupt_ai()
        self.interrupt_ai()
        self.jobs._run_job(self.job)
        self.asr.assert_called_once()
        self.assertEqual(self.find.call_args.args[0], self.words)
        self.assertEqual((self.job["status"], self.job["progress"]), ("done", 1))
        with self.engine.connect() as conn:
            row = conn.execute(sa.select(self.table)).one()
            self.assertEqual(row.cache_key, self.job["_checkpoint"]["key"])
            self.assertEqual(row.stage, "transcript")

    def test_progressive_restart_reuses_prior_discovery_and_last_transcript(
        self,
    ) -> None:
        self.enterContext(patch.object(self.jobs, "BLOCK", 5))
        self.enterContext(patch.object(self.jobs, "PROGRESSIVE_FROM", 5))
        self.find.side_effect = [
            ([], {"tokens": 3}),
            InterruptedError,
            ([], {"tokens": 2}),
        ]
        with self.assertRaises(InterruptedError):
            self.jobs._run_job(self.job)
        self.restart()
        self.jobs._run_job(self.job)
        self.assertEqual(self.asr.call_count, 2)
        self.assertEqual(self.find.call_count, 3)
        self.assertEqual(self.find.call_args.args[0], self.words)
        self.assertEqual(self.job["word_count"], 16)
        self.assertEqual(self.job["ai"]["tokens"], 5)
        with self.engine.connect() as conn:
            self.assertEqual(
                json.loads(conn.execute(sa.select(self.table)).one().metrics)["heard"],
                2,
            )

    def test_restart_during_render_then_after_output(self) -> None:
        self.find.return_value = ([{"start": 1, "end": 3}], {"tokens": 5})
        with (
            patch.object(self.jobs, "render_one", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.jobs._run_job(self.job)
        self.restart()

        def render(job: Any, clip: Any, words: Any, began: Any = None) -> None:
            self.assertEqual(words, self.words)
            self.movie.write_bytes(b"video")
            clip.update(status="done", file=self.movie.name)
            self.jobs.save(job)

        with patch.object(self.jobs, "render_one", side_effect=render) as renderer:
            with (
                patch.object(self.jobs, "_finish_job", side_effect=InterruptedError),
                self.assertRaises(InterruptedError),
            ):
                self.jobs._run_job(self.job)
            self.restart()
            self.load.reset_mock()
            self.jobs._run_job(self.job)
            self.load.assert_not_called()
            renderer.assert_called_once()
            self.assertEqual(self.job["status"], "done")
            self.movie.unlink()
            self.jobs._set(self.job, status="running")
            self.restart()
            self.jobs._run_job(self.job)
            self.assertEqual(renderer.call_count, 2)
            self.assertTrue(self.movie.exists())
        self.find.assert_called_once()
        self.asr.assert_called_once()
        self.assertEqual(len(self.job["clips"]), 1)

    def test_missing_or_changed_transcript_is_rebuilt(self) -> None:
        self.interrupt_ai()
        path = self.folder / "words.json"
        path.unlink()
        with self.assertLogs("app.job_recovery", level="WARNING"):
            self.interrupt_ai()
            path.write_text("[]", encoding="utf-8")
            self.jobs._run_job(self.job)
        self.assertEqual(self.asr.call_count, 3)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), self.words)

    def test_changed_options_and_source_invalidate_checkpoint(self) -> None:
        self.interrupt_ai()
        self.job["options"]["min_len"] = 2
        self.interrupt_ai()
        self.source.write_bytes(b"updated source")
        self.jobs._run_job(self.job)
        self.assertEqual(self.asr.call_count, 3)

    def test_changed_options_preserve_existing_clips(self) -> None:
        self.interrupt_ai()
        self.movie.write_bytes(b"kept")
        self.job["clips"] = [{"id": "clip01", "status": "done"}]
        self.job["options"]["min_len"] = 2
        with self.assertRaisesRegex(RuntimeError, "keep the existing clips"):
            self.jobs._run_job(self.job)
        self.assertEqual(self.movie.read_bytes(), b"kept")
        self.assertEqual(len(self.job["clips"]), 1)

    def test_database_outage_keeps_disk_checkpoint(self) -> None:
        self.table.drop(self.engine)
        with self.assertLogs("app.job_recovery", level="WARNING") as logs:
            self.interrupt_ai()
        self.assertIn("job testjob stage transcript block 1", logs.output[0])
        self.jobs._run_job(self.job)
        self.asr.assert_called_once()
        self.assertEqual(self.job["status"], "done")


if __name__ == "__main__":
    unittest.main(verbosity=2)
