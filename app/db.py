"""The database: accounts, sign-in sessions, notifications and the record of AI use.

PostgreSQL on a server (DATABASE_URL=postgresql+psycopg://...). With no DATABASE_URL it uses a SQLite file,
which is fine for one machine."""

from __future__ import annotations

import time
from typing import Any

import sqlalchemy as sa
from sqlalchemy import event  # instead of accessing sqlalchemy.event

from . import config
from .ai_telemetry import TelemetryBase

_SQLITE = config.DATABASE_URL.startswith("sqlite")
_engine_kwargs: dict[str, Any] = (
    {"connect_args": {"timeout": 30}}
    if _SQLITE
    else {"pool_size": 20, "max_overflow": 40}
)
engine = sa.create_engine(
    config.DATABASE_URL,
    pool_pre_ping=True,
    future=True,
    **_engine_kwargs,
)

if _SQLITE:

    @event.listens_for(engine, "connect")
    def _fast_sqlite(conn: Any, _record: Any) -> None:
        # WAL: people reading are never held up by someone writing. NORMAL: safe against crashes of the app,
        # without waiting for the disk on every single write.
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


meta = sa.MetaData()

live_streams_table = sa.Table(
    "live_streams",
    meta,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.String(40), nullable=True, index=True),
    sa.Column("title", sa.String(256), nullable=False),
    sa.Column("creator_name", sa.String(120), nullable=False),
    sa.Column("platform", sa.String(32), nullable=False, server_default="youtube"),
    sa.Column("source_url", sa.String(512), unique=True, nullable=False, index=True),
    sa.Column("hls_url", sa.String(1024), nullable=False),
    sa.Column("thumbnail_url", sa.String(512), nullable=True),
    sa.Column("viewer_count", sa.Integer, nullable=True),
    sa.Column(
        "status", sa.String(32), nullable=False, server_default="live", index=True
    ),
    sa.Column(
        "started_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

creators_table = sa.Table(
    "creators",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), nullable=True, index=True),
    sa.Column("name", sa.String(120), nullable=False),
    sa.Column("platform", sa.String(32), nullable=False, server_default="youtube"),
    sa.Column("channel_url", sa.String(512), unique=True, nullable=False, index=True),
    sa.Column("auto_clip_live", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column(
        "workflow_stage",
        sa.String(32),
        nullable=False,
        server_default="idle",
        index=True,
    ),
    sa.Column("is_live", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("clips_generated", sa.Integer, nullable=False, server_default="0"),
    sa.Column("active_job_id", sa.String(64), nullable=True),
    sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

users = sa.Table(
    "users",
    meta,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column(
        "email", sa.String(254), nullable=False, unique=True
    ),  # always lower case
    sa.Column("name", sa.String(120), nullable=False, server_default=""),
    sa.Column("password_hash", sa.String(300)),  # empty for OAuth-only accounts
    sa.Column("google_sub", sa.String(64), unique=True),
    sa.Column("github_sub", sa.String(64), unique=True),
    sa.Column("apple_sub", sa.String(64), unique=True),
    sa.Column("is_admin", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("disabled", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("last_seen", sa.Float),
    sa.Column("pw_hash", sa.String(300)),
    sa.Column("created", sa.Float, nullable=False, server_default="0"),
    sa.Column("verified", sa.Integer, nullable=False, server_default="0"),
    sa.Column("role", sa.String(32), nullable=False, server_default="user"),
)

sessions = sa.Table(
    "sessions",
    meta,
    sa.Column(
        "token_hash", sa.String(64), primary_key=True
    ),  # sha256 of the cookie; the cookie itself is never stored
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("expires_at", sa.Float, nullable=False),
    sa.Column("ip", sa.String(64)),
    sa.Column("agent", sa.String(300)),
)

usage = sa.Table(  # one row per AI call
    "usage",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column(
        "tokens_in", sa.Integer, nullable=False, server_default="0"
    ),  # text sent to the AI
    sa.Column(
        "tokens_out", sa.Integer, nullable=False, server_default="0"
    ),  # text it wrote back
    sa.Column("purpose", sa.String(60), nullable=False),
    sa.Column("creator", sa.String(80)),
    sa.Column("place", sa.String(200)),
    sa.Index("usage_user_t", "user_id", "t"),
)


email_ok = sa.Table(
    "email_ok",
    meta,
    sa.Column(
        "user_id", sa.String(40), primary_key=True
    ),  # "_existing" marks that older accounts were counted
    sa.Column("verified_at", sa.Float, nullable=False),
)

email_tokens = sa.Table(  # one-time links: verify an email, reset a password
    "email_tokens",
    meta,
    sa.Column(
        "token_hash", sa.String(64), primary_key=True
    ),  # sha256 of the link token; the token itself is never stored
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("purpose", sa.String(10), nullable=False),  # verify | reset
    sa.Column("expires_at", sa.Float, nullable=False),
    sa.Column("used_at", sa.Float),
)


feedback = sa.Table(  # bug reports and ideas, read by admins
    "feedback",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="SET NULL")),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("kind", sa.String(10), nullable=False),  # bug | idea | other
    sa.Column("message", sa.Text, nullable=False),
    sa.Column(
        "page", sa.String(200), nullable=False, server_default=""
    ),  # where in the app they were
    sa.Column(
        "context", sa.String(1000), nullable=False, server_default=""
    ),  # e.g. the error they were looking at
    sa.Column(
        "status", sa.String(10), nullable=False, server_default="new", index=True
    ),  # new | seen | done
    sa.Column("updated_at", sa.Float, nullable=False),
)


notices = sa.Table(  # the bell: things worth telling someone about
    "notices",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column(
        "kind", sa.String(20), nullable=False
    ),  # live | clips | post | account | feedback
    sa.Column("title", sa.String(160), nullable=False),
    sa.Column("body", sa.String(400), nullable=False, server_default=""),
    sa.Column("link", sa.String(200), nullable=False, server_default=""),
    sa.Column("ref", sa.String(80)),  # set when it must only be sent once
    sa.Column("read_at", sa.Float, nullable=True),
    sa.Index("notices_user_t", "user_id", "t"),
)


admin_log = sa.Table(  # what admins did, never edited
    "admin_log",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("admin_id", sa.String(40), nullable=False),
    sa.Column(
        "action", sa.String(30), nullable=False
    ),  # disable | enable | delete | role:admin | role:user
    sa.Column("target_id", sa.String(40)),
    sa.Column("detail", sa.String(300), nullable=False, server_default=""),
)


posts = sa.Table(  # posting outbox with exactly-once guarantees
    "posts",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("job_id", sa.String(40), nullable=False),
    sa.Column("clip_id", sa.String(40), nullable=False),
    sa.Column("clip_version", sa.Integer, nullable=False, server_default="0"),
    sa.Column("creator_id", sa.String(80), nullable=False),
    sa.Column("account_id", sa.String(40), nullable=False),
    sa.Column("account_name", sa.String(120), nullable=False),
    sa.Column("platform", sa.String(20), nullable=False),
    sa.Column(
        "state", sa.String(20), nullable=False, server_default="pending_review"
    ),  # pending_review | scheduled | uploading | processing | published | failed | retry_wait | cancelled | deleted
    sa.Column("idempotency_key", sa.String(64), nullable=False, unique=True),
    sa.Column(
        "remote_handle", sa.String(200)
    ),  # platform upload ID / handle for reconciliation
    sa.Column("platform_post_id", sa.String(200)),  # final platform post ID
    sa.Column("scheduled_at", sa.Float),
    sa.Column("veto_until", sa.Float),
    sa.Column("attempt", sa.Integer, nullable=False, server_default="0"),
    sa.Column("error_class", sa.String(20)),  # transient | permanent
    sa.Column("decision_reason", sa.String(300), server_default=""),
    sa.Column("manual", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("title", sa.String(200)),
    sa.Column("score", sa.Float, nullable=False, server_default="0"),
    sa.Column("views", sa.Integer),
    sa.Column("posted_at", sa.Float),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.Column("publish_mode", sa.String(20)),  # persisted publish mode
    sa.Column("remote_url", sa.String(500)),  # platform-reported URL
    sa.Index("posts_user_state", "user_id", "state"),
    sa.Index("posts_due", "state", "scheduled_at"),
    sa.Index("posts_idempotency", "idempotency_key", unique=True),
)

campaigns = sa.Table(
    "campaigns",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("key", sa.String(16), nullable=False),
    sa.Column("name", sa.String(120), nullable=False),
    sa.Column("brand", sa.String(120), server_default=""),
    sa.Column("url", sa.String(500), server_default=""),
    sa.Column("rate", sa.Float, server_default="0"),
    sa.Column("budget", sa.Float, server_default="0"),
    sa.Column("brief", sa.Text, server_default=""),
    sa.Column("hashtags", sa.String(400), server_default=""),
    sa.Column("color", sa.Integer, server_default="0"),
    sa.Column("ready", sa.Boolean, server_default=sa.false()),
    sa.Column("logo", sa.String(200), server_default=""),
    sa.Column("imported_id", sa.String(64), server_default=""),
    sa.Column("suggested_sources", sa.Text, server_default="[]"),
    sa.Column("allowed_channels", sa.Text, server_default="[]"),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.UniqueConstraint("user_id", "key", name="campaign_key_per_user"),
)


campaign_memberships = sa.Table(
    "campaign_memberships",
    meta,
    sa.Column("id", sa.String(32), primary_key=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("campaign_key", sa.String(64), nullable=False, index=True),
    sa.Column("status", sa.String(20), nullable=False, server_default="joined"),
    sa.Column("joined_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.UniqueConstraint("user_id", "campaign_key", name="campaign_membership_per_user"),
)


campaign_submissions = sa.Table(
    "campaign_submissions",
    meta,
    sa.Column("id", sa.String(32), primary_key=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("campaign_key", sa.String(16), nullable=False, index=True),
    sa.Column("source_kind", sa.String(20), nullable=False, server_default="upload"),
    sa.Column("job_id", sa.String(40), nullable=True),
    sa.Column("clip_id", sa.String(40), nullable=True),
    sa.Column("file_name", sa.String(200), nullable=True),
    sa.Column("source_url", sa.String(500), nullable=True),
    sa.Column("platform", sa.String(20), nullable=True),
    sa.Column("post_url", sa.String(500), nullable=True),
    sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
    sa.Column(
        "earnings_status", sa.String(20), nullable=False, server_default="estimated"
    ),
    sa.Column(
        "earnings_source", sa.String(20), nullable=False, server_default="manual"
    ),
    sa.Column("render_vertical", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("width", sa.Integer, nullable=True),
    sa.Column("height", sa.Integer, nullable=True),
    sa.Column("duration", sa.Float, nullable=True),
    sa.Column("views", sa.Integer, nullable=False, server_default="0"),
    sa.Column("estimated_cents", sa.Integer, nullable=False, server_default="0"),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.Index("campaign_submissions_user_key", "user_id", "campaign_key"),
)


campaign_ledger = sa.Table(
    "campaign_ledger",
    meta,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("campaign_key", sa.String(64), nullable=False, index=True),
    sa.Column("submission_id", sa.String(32), nullable=True, index=True),
    sa.Column(
        "source_provider", sa.String(32), nullable=False, server_default="manual"
    ),
    sa.Column("external_event_id", sa.String(128), nullable=True),
    sa.Column("amount_cents", sa.Integer, nullable=False, server_default="0"),
    sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
    sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
    sa.Column("views", sa.Integer, nullable=False, server_default="0"),
    sa.Column("recorded_at", sa.Float, nullable=False),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Index("campaign_ledger_user_recorded", "user_id", "recorded_at"),
    sa.UniqueConstraint(
        "user_id",
        "source_provider",
        "external_event_id",
        name="campaign_ledger_dedup_event",
    ),
)


connected_accounts = sa.Table(
    "connected_accounts",
    meta,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("provider", sa.String(32), nullable=False),
    sa.Column("external_user_id", sa.String(128), nullable=False),
    sa.Column("handle", sa.String(120), server_default=""),
    sa.Column("access_token_enc", sa.Text, server_default=""),
    sa.Column("webhook_secret", sa.String(128), server_default=""),
    sa.Column("verification_code", sa.String(64), server_default=""),
    sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.UniqueConstraint(
        "user_id",
        "provider",
        "external_user_id",
        name="connected_accounts_user_provider_ext",
    ),
)


ingest_connections = sa.Table(
    "ingest_connections",
    meta,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("provider", sa.String(32), nullable=False),
    sa.Column("external_user_id", sa.String(128), nullable=False),
    sa.Column("handle", sa.String(120), server_default=""),
    sa.Column("access_token_enc", sa.Text, server_default=""),
    sa.Column("refresh_token_enc", sa.Text, server_default=""),
    sa.Column("scopes", sa.Text, server_default="[]"),
    sa.Column("status", sa.String(20), nullable=False, server_default="active"),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.UniqueConstraint(
        "user_id",
        "provider",
        "external_user_id",
        name="ingest_connections_user_provider_ext",
    ),
)


api_keys = sa.Table(
    "api_keys",
    meta,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column(
        "user_id",
        sa.String(40),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    sa.Column("name", sa.String(120), nullable=False, server_default=""),
    sa.Column("prefix", sa.String(32), nullable=False, index=True),
    sa.Column("key_hash", sa.String(128), nullable=False, unique=True),
    sa.Column("scopes", sa.Text, nullable=False, server_default="[]"),
    sa.Column("expires_at", sa.Float, nullable=True),
    sa.Column("revoked_at", sa.Float, nullable=True),
    sa.Column("last_used_at", sa.Float, nullable=True),
    sa.Column("created_at", sa.Float, nullable=False),
)


api_idempotency = sa.Table(
    "api_idempotency",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), nullable=False, index=True),
    sa.Column("idem_key", sa.String(128), nullable=False, index=True),
    sa.Column("status_code", sa.Integer, nullable=False),
    sa.Column("response_json", sa.Text, nullable=False),
    sa.Column("fingerprint", sa.String(64), nullable=False),
    sa.Column("created_at", sa.Float, nullable=False),
)


webhook_endpoints = sa.Table(
    "webhook_endpoints",
    meta,
    sa.Column("id", sa.String(32), primary_key=True),
    sa.Column("user_id", sa.String(40), nullable=False, index=True),
    sa.Column("url", sa.String(500), nullable=False),
    sa.Column("secret_hash", sa.String(64), nullable=False),
    sa.Column("secret_enc", sa.String(500), nullable=False, server_default=""),
    sa.Column("events", sa.Text, nullable=False, server_default="[]"),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("disabled_at", sa.Float, nullable=True),
)


webhook_deliveries = sa.Table(
    "webhook_deliveries",
    meta,
    sa.Column("id", sa.String(32), primary_key=True),
    sa.Column("endpoint_id", sa.String(32), nullable=False, index=True),
    sa.Column("event_id", sa.String(32), nullable=False),
    sa.Column("event_type", sa.String(64), nullable=False),
    sa.Column("payload", sa.Text, nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False, server_default="0"),
    sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
    sa.Column("next_attempt_at", sa.Float, nullable=False),
    sa.Column("created_at", sa.Float, nullable=False),
)


schema_versions = sa.Table(
    "schema_versions",
    meta,
    sa.Column("version", sa.String(32), primary_key=True),
    sa.Column("applied_at", sa.Float, nullable=False),
    sa.Column("description", sa.String(200), server_default=""),
)


stage_runs = sa.Table(
    "stage_runs",
    meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("job_id", sa.String(40), nullable=False, index=True),
    sa.Column("stage", sa.String(80), nullable=False),
    sa.Column("cache_key", sa.String(64), nullable=False),
    sa.Column("metrics", sa.Text, server_default="{}"),
    sa.Column("completed_at", sa.Float, nullable=False),
    sa.Index("stage_runs_job_stage", "job_id", "stage", unique=True),
)


# Cross-process concurrency leases: one row per job that is currently running.
# Every worker shares this table, so per-user and global job caps hold across
# Gunicorn/Uvicorn workers without Redis. A lease expires after JOB_LEASE_SECONDS
# so a crashed worker cannot permanently lock a user's quota slot.
job_leases = sa.Table(
    "job_leases",
    meta,
    sa.Column("id", sa.String(40), primary_key=True),  # job id
    sa.Column("user_id", sa.String(80), nullable=False, index=True),
    sa.Column("worker_id", sa.String(128), nullable=False),
    sa.Column("acquired_at", sa.Float, nullable=False),
    sa.Column("expires_at", sa.Float, nullable=False, index=True),
)

SCHEMA_VERSION = "1.0"


def init() -> None:
    meta.create_all(engine)
    TelemetryBase.metadata.create_all(engine)
    _migrate_to(SCHEMA_VERSION)
    if "manual" not in {c["name"] for c in sa.inspect(engine).get_columns("posts")}:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "ALTER TABLE posts ADD COLUMN manual BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )

    #  publish_mode / remote_url columns (additive migration)
    _insp = sa.inspect(engine)
    if _insp.has_table("posts"):
        _pc = {str(c["name"]) for c in _insp.get_columns("posts")}
        with engine.begin() as conn:
            if "publish_mode" not in _pc:
                conn.execute(
                    sa.text("ALTER TABLE posts ADD COLUMN publish_mode VARCHAR(20)")
                )
            if "remote_url" not in _pc:
                conn.execute(
                    sa.text("ALTER TABLE posts ADD COLUMN remote_url VARCHAR(500)")
                )

    insp = sa.inspect(engine)
    with engine.begin() as conn:
        if insp.has_table("users"):
            ucols = {str(c["name"]) for c in insp.get_columns("users")}
            if "role" not in ucols:
                conn.execute(
                    sa.text(
                        "ALTER TABLE users ADD COLUMN role VARCHAR(32) NOT NULL DEFAULT 'user'"
                    )
                )
            if "created" not in ucols:
                conn.execute(
                    sa.text(
                        "ALTER TABLE users ADD COLUMN created FLOAT NOT NULL DEFAULT 0"
                    )
                )
            if "verified" not in ucols:
                conn.execute(
                    sa.text(
                        "ALTER TABLE users ADD COLUMN verified INTEGER NOT NULL DEFAULT 0"
                    )
                )
            if "pw_hash" not in ucols:
                conn.execute(
                    sa.text("ALTER TABLE users ADD COLUMN pw_hash VARCHAR(300)")
                )

            if "github_sub" not in ucols:
                conn.execute(
                    sa.text("ALTER TABLE users ADD COLUMN github_sub VARCHAR(64)")
                )
            if "apple_sub" not in ucols:
                conn.execute(
                    sa.text("ALTER TABLE users ADD COLUMN apple_sub VARCHAR(64)")
                )
            conn.execute(
                sa.text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_github_sub ON users (github_sub)"
                )
            )
            conn.execute(
                sa.text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_apple_sub ON users (apple_sub)"
                )
            )

        if insp.has_table("creators"):
            ccols = {str(c["name"]) for c in insp.get_columns("creators")}
            creator_migrations = {
                "user_id": "ALTER TABLE creators ADD COLUMN user_id VARCHAR(40)",
                "auto_clip_live": "ALTER TABLE creators ADD COLUMN auto_clip_live BOOLEAN NOT NULL DEFAULT 0",
                "workflow_stage": "ALTER TABLE creators ADD COLUMN workflow_stage VARCHAR(32) NOT NULL DEFAULT 'idle'",
                "is_live": "ALTER TABLE creators ADD COLUMN is_live BOOLEAN NOT NULL DEFAULT 0",
                "clips_generated": "ALTER TABLE creators ADD COLUMN clips_generated INTEGER NOT NULL DEFAULT 0",
                "active_job_id": "ALTER TABLE creators ADD COLUMN active_job_id VARCHAR(64)",
                "last_checked_at": "ALTER TABLE creators ADD COLUMN last_checked_at TIMESTAMP",
            }
            for col_name, ddl in creator_migrations.items():
                if col_name not in ccols:
                    conn.execute(sa.text(ddl))
            conn.execute(
                sa.text(
                    "CREATE INDEX IF NOT EXISTS ix_creators_workflow_stage ON creators (workflow_stage)"
                )
            )
            conn.execute(
                sa.text(
                    "CREATE INDEX IF NOT EXISTS ix_creators_user_id ON creators (user_id)"
                )
            )
            # Rows created before ownership existed belong to the oldest account
            # (the same rule auth.local_user uses), or the local owner if there
            # are no accounts yet.
            conn.execute(
                sa.text(
                    "UPDATE creators SET user_id = COALESCE("
                    "(SELECT id FROM users ORDER BY created_at ASC LIMIT 1), 'u_local')"
                    " WHERE user_id IS NULL"
                )
            )

        if insp.has_table("campaigns"):
            camp_cols = {str(c["name"]) for c in insp.get_columns("campaigns")}
            if "suggested_sources" not in camp_cols:
                conn.execute(
                    sa.text(
                        "ALTER TABLE campaigns ADD COLUMN suggested_sources TEXT DEFAULT '[]'"
                    )
                )
            if "allowed_channels" not in camp_cols:
                conn.execute(
                    sa.text(
                        "ALTER TABLE campaigns ADD COLUMN allowed_channels TEXT DEFAULT '[]'"
                    )
                )

        if insp.has_table("campaign_submissions"):
            sub_cols = {
                str(c["name"]) for c in insp.get_columns("campaign_submissions")
            }
            if "earnings_status" not in sub_cols:
                conn.execute(
                    sa.text(
                        "ALTER TABLE campaign_submissions ADD COLUMN earnings_status VARCHAR(20) NOT NULL DEFAULT 'estimated'"
                    )
                )
            if "earnings_source" not in sub_cols:
                conn.execute(
                    sa.text(
                        "ALTER TABLE campaign_submissions ADD COLUMN earnings_source VARCHAR(20) NOT NULL DEFAULT 'manual'"
                    )
                )

        if insp.has_table("live_streams"):
            lcols = {str(c["name"]) for c in insp.get_columns("live_streams")}
            if "user_id" not in lcols:
                conn.execute(
                    sa.text("ALTER TABLE live_streams ADD COLUMN user_id VARCHAR(40)")
                )
            conn.execute(
                sa.text(
                    "CREATE INDEX IF NOT EXISTS ix_live_streams_user_id ON live_streams (user_id)"
                )
            )
            conn.execute(
                sa.text(
                    "UPDATE live_streams SET user_id = COALESCE("
                    "(SELECT id FROM users ORDER BY created_at ASC LIMIT 1), 'u_local')"
                    " WHERE user_id IS NULL"
                )
            )


def _migrate_to(version: str) -> None:
    """Record applied schema version idempotently."""
    with engine.begin() as conn:
        exists = conn.execute(
            sa.select(schema_versions.c.version).where(
                schema_versions.c.version == version
            )
        ).fetchone()
        if exists is None:
            conn.execute(
                schema_versions.insert().values(
                    version=version,
                    applied_at=time.time(),
                    description=f"Schema v{version}",
                )
            )


def now() -> float:
    return time.time()
