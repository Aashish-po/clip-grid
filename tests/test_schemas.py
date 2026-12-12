"""Unit tests for app/schemas.py - Pydantic request/response models."""

from __future__ import annotations

import unittest
from typing import cast

from pydantic import ValidationError as _PydanticValidationError

from app import schemas

# Pylance may fail to resolve pydantic-core's ValidationError stub (a binary
# extension re-exported through pydantic), making it appear unrelated to
# BaseException and rejecting it in assertRaises. The runtime class is
# unchanged; the cast only widens the static type to its ValueError parent.
ValidationError = cast(type[ValueError], _PydanticValidationError)


class SchemasTests(unittest.TestCase):
    def test_job_options_valid(self) -> None:
        """JobOptions accepts valid parameters."""
        opts = schemas.JobOptions(max_clips=5, min_len=10, max_len=60, style="bounce")
        self.assertEqual(opts.max_clips, 5)
        self.assertEqual(opts.style, "bounce")

    def test_job_options_max_clips_bounds(self) -> None:
        """JobOptions validates max_clips bounds."""
        with self.assertRaises(ValidationError):
            schemas.JobOptions(max_clips=0)
        with self.assertRaises(ValidationError):
            schemas.JobOptions(max_clips=21)
        # Valid
        schemas.JobOptions(max_clips=1)
        schemas.JobOptions(max_clips=20)

    def test_job_options_min_len_bounds(self) -> None:
        """JobOptions validates min_len bounds."""
        with self.assertRaises(ValidationError):
            schemas.JobOptions(min_len=4)
        with self.assertRaises(ValidationError):
            schemas.JobOptions(min_len=121)
        schemas.JobOptions(min_len=5)
        schemas.JobOptions(min_len=120)

    def test_job_options_max_len_bounds(self) -> None:
        """JobOptions validates max_len bounds."""
        with self.assertRaises(ValidationError):
            schemas.JobOptions(max_len=9)
        with self.assertRaises(ValidationError):
            schemas.JobOptions(max_len=181)
        schemas.JobOptions(max_len=10)
        schemas.JobOptions(max_len=180)

    def test_job_options_quality_bounds(self) -> None:
        """JobOptions validates quality bounds."""
        with self.assertRaises(ValidationError):
            schemas.JobOptions(quality=359)
        with self.assertRaises(ValidationError):
            schemas.JobOptions(quality=1081)
        schemas.JobOptions(quality=360)
        schemas.JobOptions(quality=1080)

    def test_job_options_forbids_extra_fields(self) -> None:
        """JobOptions forbids extra fields."""
        with self.assertRaises(ValidationError):
            schemas.JobOptions(unknown_field="value")  # type: ignore[call-arg]

    def test_creator_create_valid(self) -> None:
        """CreatorCreate accepts valid name."""
        creator = schemas.CreatorCreate(name="My Channel")
        self.assertEqual(creator.name, "My Channel")

    def test_creator_create_name_bounds(self) -> None:
        """CreatorCreate validates name length."""
        with self.assertRaises(ValidationError):
            schemas.CreatorCreate(name="")
        with self.assertRaises(ValidationError):
            schemas.CreatorCreate(name="x" * 121)
        schemas.CreatorCreate(name="a")
        schemas.CreatorCreate(name="x" * 120)

    def test_creator_update_optional_fields(self) -> None:
        """CreatorUpdate allows all optional fields."""
        update = schemas.CreatorUpdate(
            name="New Name",
            channel="UC123",
            platform="youtube",
            autopost=True,
            autonomy=2,
        )
        self.assertEqual(update.name, "New Name")
        self.assertEqual(update.autonomy, 2)

    def test_creator_update_autonomy_bounds(self) -> None:
        """CreatorUpdate validates autonomy bounds."""
        with self.assertRaises(ValidationError):
            schemas.CreatorUpdate(autonomy=-1)
        with self.assertRaises(ValidationError):
            schemas.CreatorUpdate(autonomy=4)
        schemas.CreatorUpdate(autonomy=0)
        schemas.CreatorUpdate(autonomy=3)

    def test_campaign_create_valid(self) -> None:
        """CampaignCreate accepts valid parameters."""
        campaign = schemas.CampaignCreate(key="abc", name="Campaign")
        self.assertEqual(campaign.key, "abc")
        self.assertEqual(campaign.name, "Campaign")

    def test_campaign_create_key_bounds(self) -> None:
        """CampaignCreate validates key length."""
        with self.assertRaises(ValidationError):
            schemas.CampaignCreate(key="", name="Test")
        with self.assertRaises(ValidationError):
            schemas.CampaignCreate(key="x" * 17, name="Test")
        schemas.CampaignCreate(key="a", name="Test")
        schemas.CampaignCreate(key="x" * 16, name="Test")

    def test_campaign_update_optional(self) -> None:
        """CampaignUpdate allows optional fields."""
        update = schemas.CampaignUpdate(name="New", rate=1.5, budget=100.0)
        self.assertEqual(update.rate, 1.5)
        self.assertEqual(update.budget, 100.0)

    def test_template_create_valid(self) -> None:
        """TemplateCreate accepts valid parameters."""
        tmpl = schemas.TemplateCreate(
            id="test", name="Test", style="bounce", layout="blur", quality=720
        )
        self.assertEqual(tmpl.id, "test")
        self.assertEqual(tmpl.quality, 720)

    def test_template_create_id_bounds(self) -> None:
        """TemplateCreate validates id length."""
        with self.assertRaises(ValidationError):
            schemas.TemplateCreate(id="", name="T", style="s", layout="l", quality=720)
        with self.assertRaises(ValidationError):
            schemas.TemplateCreate(
                id="x" * 33, name="T", style="s", layout="l", quality=720
            )

    def test_template_create_quality_bounds(self) -> None:
        """TemplateCreate validates quality bounds."""
        with self.assertRaises(ValidationError):
            schemas.TemplateCreate(id="t", name="T", style="s", layout="l", quality=359)
        with self.assertRaises(ValidationError):
            schemas.TemplateCreate(
                id="t", name="T", style="s", layout="l", quality=1081
            )

    def test_settings_update_all_fields(self) -> None:
        """SettingsUpdate accepts all fields."""
        settings = schemas.SettingsUpdate(
            ai_provider="gemini",
            ai_models=["gemini-1.5"],
            posting_interval=60,
            daily_cap=10,
            quiet_hours_start="22:00",
            quiet_hours_end="08:00",
            tour_done=True,
            path="/data",
            move=False,
        )
        self.assertEqual(settings.ai_provider, "gemini")
        self.assertEqual(settings.posting_interval, 60)

    def test_settings_update_posting_bounds(self) -> None:
        """SettingsUpdate validates posting bounds."""
        with self.assertRaises(ValidationError):
            schemas.SettingsUpdate(posting_interval=-1)
        with self.assertRaises(ValidationError):
            schemas.SettingsUpdate(daily_cap=-1)
        schemas.SettingsUpdate(posting_interval=0)
        schemas.SettingsUpdate(daily_cap=0)

    def test_ai_create_valid(self) -> None:
        """AICreate accepts valid parameters."""
        ai = schemas.AICreate(provider="gemini", models=["gemini-1.5"])
        self.assertEqual(ai.provider, "gemini")

    def test_ai_create_models_as_string(self) -> None:
        """AICreate accepts models as string."""
        ai = schemas.AICreate(provider="gemini", models="gemini-1.5,gemini-2.0")
        self.assertEqual(ai.models, "gemini-1.5,gemini-2.0")

    def test_ai_update_fallback_validation(self) -> None:
        """AIUpdate validates fallback differs from primary."""
        # Valid: different primary and fallback
        update = schemas.AIUpdate(
            task_routing={"scoring": "model-a"},
            fallback_models={"scoring": "model-b"},
        )
        assert update.task_routing is not None
        self.assertEqual(update.task_routing["scoring"], "model-a")

        # Invalid: same primary and fallback
        with self.assertRaises(ValidationError):
            schemas.AIUpdate(
                task_routing={"scoring": "model-a"},
                fallback_models={"scoring": "model-a"},
            )

    def test_ai_update_fallback_validation_all_tasks(self) -> None:
        """AIUpdate validates fallback for all task types."""
        for task in ("scoring", "captions", "chat"):
            with self.assertRaises(ValidationError):
                schemas.AIUpdate(
                    task_routing={task: "model-a"},
                    fallback_models={task: "model-a"},
                )

    def test_ai_update_allows_same_for_different_tasks(self) -> None:
        """AIUpdate allows same model for different tasks."""
        update = schemas.AIUpdate(
            task_routing={"scoring": "model-a", "captions": "model-a"},
            fallback_models={"scoring": "model-b", "captions": "model-c"},
        )
        assert update.task_routing is not None
        self.assertEqual(update.task_routing["scoring"], "model-a")

    def test_autonomy_update_bounds(self) -> None:
        """AutonomyUpdate validates autonomy bounds."""
        with self.assertRaises(ValidationError):
            schemas.AutonomyUpdate(autonomy=-1)
        with self.assertRaises(ValidationError):
            schemas.AutonomyUpdate(autonomy=4)
        schemas.AutonomyUpdate(autonomy=0)
        schemas.AutonomyUpdate(autonomy=3)

    def test_post_settings_update_bounds(self) -> None:
        """PostSettingsUpdate validates bounds."""
        with self.assertRaises(ValidationError):
            schemas.PostSettingsUpdate(interval=-1)
        with self.assertRaises(ValidationError):
            schemas.PostSettingsUpdate(cap=-1)
        schemas.PostSettingsUpdate(interval=0, cap=0)

    def test_storage_update_required_path(self) -> None:
        """StorageUpdate requires path."""
        with self.assertRaises(ValidationError):
            schemas.StorageUpdate(move=True)  # type: ignore[call-arg]
        update = schemas.StorageUpdate(path="/data", move=False)
        self.assertEqual(update.path, "/data")
        self.assertFalse(update.move)

    def test_response_models(self) -> None:
        """Response models can be instantiated."""
        creator_resp = schemas.CreatorResponse(id="1", name="Test", look={})
        self.assertEqual(creator_resp.id, "1")

        tmpl_resp = schemas.TemplateResponse(
            id="t", name="T", style="s", layout="l", quality=720, captions=True, look={}
        )
        self.assertEqual(tmpl_resp.id, "t")

        campaign_resp = schemas.CampaignResponse(
            id=1, key="k", name="N", created_at=1.0, updated_at=2.0
        )
        self.assertEqual(campaign_resp.id, 1)

        job_resp = schemas.JobResponse(
            id="j",
            user="u",
            title="T",
            status="done",
            stage="complete",
            progress=1.0,
            created=1.0,
            clips=[],
            source={},
        )
        self.assertEqual(job_resp.id, "j")

        settings_resp = schemas.SettingsResponse(
            ai_provider="p", ai_models=["m"], storage_path="/s"
        )
        self.assertEqual(settings_resp.ai_provider, "p")

        ai_resp = schemas.AIResponse(
            provider="p", models=["m"], base_url="http://x", ready=True
        )
        self.assertEqual(ai_resp.provider, "p")

        health_resp = schemas.HealthResponse(ok=True)
        self.assertTrue(health_resp.ok)

        error_resp = schemas.ErrorResponse(code="err", detail="message")
        self.assertEqual(error_resp.code, "err")


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
