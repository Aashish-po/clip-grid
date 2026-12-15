"""Pydantic request/response models for ClipGrid API."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import config


class JobOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_clips: int | None = Field(default=None, ge=1, le=20)
    min_len: int | None = Field(default=None, ge=5, le=120)
    max_len: int | None = Field(default=None, ge=10, le=180)
    style: str | None = None
    layout: str | None = None
    quality: int | None = Field(default=None, ge=360, le=1080)
    range_start: float | None = Field(default=None, ge=0)
    range_end: float | None = Field(default=None, ge=0)
    captions: bool | None = None
    template: str | None = None
    look: dict[str, Any] | None = None
    hook_text: str | None = None
    description_text: str | None = None
    lang: str | None = None


class CreatorCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)


class CreatorUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    game: str | None = None
    auto_watch: bool | None = None
    live_per_hour: int | None = Field(default=None, ge=1, le=60)
    trigger_words: str | None = None

    name: str | None = Field(default=None, min_length=1, max_length=120)
    channel: str | None = None
    platform: str | None = None
    channels: dict[str, str] | None = None
    autopost: bool | None = None
    autonomy: int | None = Field(default=None, ge=0, le=3)
    post_gap_min: int | None = Field(default=None, ge=5)
    post_min_score: float | None = Field(default=None, ge=0)
    min_score: float | None = Field(default=None, ge=config.CLIP_SCORE_FLOOR, le=100)
    lang: str | None = None
    template: str | None = None
    style: str | None = None
    layout: str | None = None
    quality: int | None = Field(default=None, ge=360, le=1080)
    captions: bool | None = None
    max_clips: int | None = Field(default=None, ge=1, le=20)
    min_len: int | None = Field(default=None, ge=5, le=120)
    max_len: int | None = Field(default=None, ge=10, le=180)
    look: dict[str, Any] | None = None


class CampaignCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=16)
    name: str = Field(min_length=1, max_length=120)
    brand: str | None = None
    url: str | None = None
    rate: float | None = None
    budget: float | None = None
    brief: str | None = None
    hashtags: str | None = None
    color: int | None = None


class CampaignUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    brand: str | None = None
    url: str | None = None
    rate: float | None = None
    budget: float | None = None
    brief: str | None = None
    hashtags: str | None = None
    color: int | None = None


class TemplateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=120)
    style: str
    layout: str
    quality: int = Field(ge=360, le=1080)
    captions: bool = True
    look: dict[str, Any] | None = None


class TemplateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    style: str | None = None
    layout: str | None = None
    quality: int | None = Field(default=None, ge=360, le=1080)
    captions: bool | None = None
    look: dict[str, Any] | None = None


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Alert channels (accounts.SETTING_DEFAULTS; secrets blank = keep saved)
    discord_webhook: str | None = None
    custom_webhook: str | None = None
    webhook_url: str | None = None
    webhook_events: list[str] | None = None
    telegram_token: str | None = None
    telegram_chat: str | None = None
    whatsapp_token: str | None = None
    whatsapp_phone_id: str | None = None
    whatsapp_number: str | None = None
    sms_sid: str | None = None
    sms_token: str | None = None
    sms_from: str | None = None
    sms_number: str | None = None
    paused: bool | None = None
    digest_hour: int | None = Field(default=None, ge=0, le=23)
    last_digest: str | None = None
    # AI settings
    ai_provider: str | None = None
    ai_models: list[str] | None = None
    ai_base_url: str | None = None
    # Posting settings
    posting_interval: int | None = Field(default=None, ge=0)
    daily_cap: int | None = Field(default=None, ge=0)
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None
    # UI settings
    tour_done: bool | None = None
    # Storage settings
    path: str | None = None
    move: bool | None = None


class AICreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    protocol: str | None = None
    models: str | list[str] | None = None
    base_url: str | None = None
    key: str | None = None
    task_routing: dict[str, Any] | None = None
    fallback_models: dict[str, Any] | None = None


class LiveSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    buffer_min: int | None = Field(default=None, ge=1, le=60)
    clip_min: int | None = Field(default=None, ge=5, le=300)
    triggers: dict[str, Any] | None = None


class AutonomyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    autonomy: int = Field(ge=0, le=3)


class PostSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interval: int | None = Field(default=None, ge=0)
    cap: int | None = Field(default=None, ge=0)


class StorageUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    move: bool = True


# Response models
class CreatorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    channel: str | None = None
    platform: str | None = None
    autopost: bool = False
    autonomy: int = 0
    post_gap_min: int = 120
    post_min_score: float = 0
    template: str = "bounce"
    style: str = "bounce"
    layout: str = "blur"
    quality: int = 720
    captions: bool = True
    max_clips: int = 6
    min_len: int = 15
    max_len: int = 60
    look: dict[str, Any]


class TemplateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    style: str
    layout: str
    quality: int
    captions: bool
    look: dict[str, Any]


class CampaignResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    key: str
    name: str
    brand: str = ""
    url: str = ""
    rate: float = 0
    budget: float = 0
    brief: str = ""
    hashtags: str = ""
    color: int = 0
    ready: bool = False
    logo: str = ""
    imported_id: str = ""
    created_at: float
    updated_at: float


class JobResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    user: str
    title: str
    status: str
    stage: str
    progress: float
    created: float
    clips: list[dict[str, Any]]
    source: dict[str, Any]
    ai: dict[str, Any] | None = None
    error: str | None = None


class SettingsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ai_provider: str
    ai_models: list[str]
    ai_base_url: str = ""
    posting_interval: int = 0
    daily_cap: int = 0
    quiet_hours_start: str = ""
    quiet_hours_end: str = ""
    storage_path: str


class AIUpdate(BaseModel):
    """PATCH schema for partial AI provider updates.

    Empty or omitted `key` preserves the existing encrypted key
    (PATCH-safe rotation: clients can update base_url or models without
    overwriting saved credentials).
    """

    model_config = ConfigDict(extra="forbid")

    provider: str | None = None
    protocol: str | None = None
    models: str | list[str] | None = None
    base_url: str | None = None
    key: str | None = None
    task_routing: dict[str, str] | None = None
    fallback_models: dict[str, str] | None = None

    @model_validator(mode="after")
    def validate_distinct_fallbacks_and_inventory(self) -> AIUpdate:
        if self.task_routing and self.fallback_models:
            for task in ("scoring", "captions", "chat"):
                primary = self.task_routing.get(task)
                fallback = self.fallback_models.get(task)
                if primary and fallback and primary == fallback:
                    raise ValueError(f"Fallback for {task} must differ from primary")
        return self


class AIResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    models: list[str]
    base_url: str
    ready: bool


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool


class ErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    detail: str
    meta: dict[str, Any] | None = None
