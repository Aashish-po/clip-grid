# ClipGrid Contributor & AI Assistant Guide

This guide is the primary reference for contributors, maintainers, and AI coding assistants working on ClipGrid. It covers repository layout, local and frontend workflows, testing, engineering rules, and creator-first conventions.

ClipGrid transforms long-form videos and live streams into short-form clips using local-first and AI-assisted workflows. Every change should prioritize stability, data safety, and user trust.

---

## Core Principles

Follow these priorities in order when making changes:

1. Protect user data.
2. Preserve existing functionality.
3. Maintain predictable behavior.
4. Keep the codebase understandable.
5. Improve performance where appropriate.
6. Add new features without compromising reliability.

Never sacrifice stability for convenience.

---

## Installation & Upgrade Rules

### Always Ask First

Before installing ClipGrid for someone else, ask where they want it installed.

Recommended locations:

- **Windows:** `C:\clipgrid`
- **Linux:** `~/clipgrid`
- **macOS:** `~/clipgrid`

Do not install inside temporary AI workspaces, session folders, sandboxes, downloads folders, or deeply nested directories. Always tell the user where ClipGrid was installed.

### Why Path Length Matters

Long paths on Windows can trigger `DLL load failed` or `The filename or extension is too long` errors across speech recognition models, native libraries, and FFmpeg integrations. Keep installation and working paths short and predictable.

### Updating Existing Installations

Before updating:

1. Locate the existing installation.
2. Check whether it lives in a permanent location.
3. Check total path length (recommend moving if it is inside a temporary workspace or roughly greater than 100 characters).

#### Safe Migration Procedure

1. Clone or extract the new version into a new short location.
2. Copy `.env`, `storage.json`, and `data/`.
3. Install dependencies.
4. Start the new installation.
5. Verify clips, settings, and data remain available.
6. Only after verification, ask whether the old installation should be removed. Never delete user files without permission.

---

## Development Environment & Running Locally

| Component | Requirement |
| --- | --- |
| **Python** | 3.10+ |
| **FFmpeg** | Required |
| **Node.js & npm** | Current LTS |

### Start the Backend

```bash
python -m app.server

```

Configuration is loaded from `.env` (see `.env.example` for available settings).

### Isolated Development Environment

Run against a separate data directory and port during experiments so primary data stays untouched:

```bash
# Linux / macOS
CLIPGRID_DATA=/tmp/clipgrid-dev CLIPGRID_PORT=8766 python -m app.server

```

```cmd
:: Windows
set CLIPGRID_DATA=C:\temp\clipgrid-dev
set CLIPGRID_PORT=8766
python -m app.server

```

### Speech Models

- **English (~480 MB):** Downloads automatically on first startup, or pre-download with `python -m app.fetch_model`.
- **Additional Languages:** Pre-download with `python -m app.fetch_model <lang>` (for example, `python -m app.fetch_model ar`, `~107 MB`) or install via **Settings -> Speech Models**.

### Testing & Frontend Checks

Run backend and frontend checks before and after changes:

```bash
# End-to-end backend suite (uses isolated data folder and temporary port; no API keys required)
python tests/run.py

# Frontend lint and production build
cd ui && npm run lint && npm run build

```

### Frontend Development

```bash
cd ui
npm install
npm run dev
npm run build
npm run preview
npm run lint

```

The frontend communicates with the Python backend through the Vite development proxy.

---

## Project Structure

### Backend (`app/`)

| Module / Group | Responsibilities |
| --- | --- |
| `server.py` | Application entry point, routing, middleware, authentication, security headers, upload validation, rate limiting |
| `config.py` | Centralized environment variables, feature flags, runtime settings, and path helpers |
| `ai.py` | Direct AI provider integration, model selection, request/response handling, and token tracking (`ai.json` in the data directory) |
| `brain.py` | Prompt and decision-making logic: clip discovery, hooks, titles, caption refinement, and live clip analysis |
| `usage.py` | AI token consumption, provider statistics, and usage metrics |
| `jobs.py` | Background job queues, worker pools, task execution, and scheduling |
| `live.py` | Ring buffer management, live recording, trigger detection (chat spikes, laughter, audio peaks, manual clip commands), and extraction |
| `transcribe.py` / `asr_worker.py` | Local and distributed `sherpa-onnx` speech recognition and multi-language support |
| `fetch_model.py` | Speech model registry (`MODELS`), validation, and downloads |
| `render.py` | FFmpeg rendering, captions, facecam layouts, and video composition |
| `media.py` | `yt-dlp` ingestion, metadata extraction, audio processing, and source downloads |
| `auth.py` / `account.py` / `admin.py` | Login, sessions, permissions, and admin dashboard |
| `db.py` | SQLite and PostgreSQL models and operations via SQLAlchemy Core |
| `posting.py` | Platform adapters, upload orchestration, retries, outbox management, and idempotency |
| `app/domain/policy.py` / `app/posting.py` | Ownership verification, authorization tracking, and credit generation |
| `storage.py` | Per-user disk quotas, usage tracking, and cleanup controls |
| `tools.py` | External tool checks (`ffmpeg`, `yt-dlp`, NVENC) |
| `ctx.py` | Current user, sync counters (`ctx.bump()`), and request/task context (`ctx.uid()`, `ctx.as_user(...)`) |
| `safe.py` | Text sanitization utilities for LLM prompts, UIs, and generated output |
| Supporting modules | `alerts.py`, `notices.py`, `hashtags.py`, `games.py`, `facecam.py`, `quality.py`, `roman.py`, `creators.py`, `profiles.py`, `accounts.py`, `stages.py`, `updates.py`, `load.py`, `cache.py`, `discover.py`, `campaigns.py` |

### Frontend (`ui/`)

- `ui/index.html` — Single-page application entry point.
- `ui/src` — Pages (`Dashboard`, `Inbox`, `LiveConsole`, `Discover`, `Campaigns`, `Studio`, `Library`, `Autopilot`, `Settings`, `Admin`, `Logout`), components, API clients, utilities, and styling.
- `ui/src/styles` — CSS variables, design tokens, and shared theme system.

---

## Critical Engineering Rules

- **Authentication:** Disabled by default (`config.ACCOUNTS = False`, actions belong to `auth.local_user()`); enable multi-user mode with `CLIPGRID_ACCOUNTS=1`. All features must work in both modes.
- **User Identity:** Never trust user IDs from requests; always use `ctx.uid()` in request handlers and `ctx.as_user(...)` in background tasks.
- **UI Synchronization:** Call `ctx.bump()` whenever an action changes visible state so frontend sync counters stay accurate.
- **Untrusted Video Text:** Pass video-derived text through `brain._safe(...)` before inserting into prompts and `brain._text(...)` before displaying output. Never bypass these helpers.
- **Adding an AI Provider:** For OpenAI-compatible providers, add a row to `PROVIDERS`, configure settings, and verify token accounting. Custom providers must return `(parsed_json, tokens_in, tokens_out)`.
- **Adding a Language:** Register a `sherpa-onnx`-compatible NVIDIA NeMo transducer model (using `▁` word-start markers) in `app/fetch_model.py` and pass language selection via `transcribe.transcribe(..., lang=...)`.
- **Rendering Paths:** Always render using temporary short paths to avoid Windows path-length issues with FFmpeg caption rendering; never render directly inside deeply nested folders.
- **Secrets:** Keep secrets in environment variables, `*_FILE` references, or OS keychain storage. Never commit API keys, OAuth tokens, email addresses, personal paths, or credentials.

---

## Product & Policy Rules

- **Cross-Origin Protection:** The Gate middleware enforces same-origin validation on `POST`, `PUT`, and `DELETE` requests to block unsafe cross-site writes.
- **Upload Limits:** Respect configured limits across all upload paths (including 256 KB form limits and configurable video upload limits).
- **Storage Quotas:** Enforce storage quotas per user; when exhausted, block new allocations, apply retention policies, and preserve ownership boundaries during cleanup.
- **Autonomy Levels & Rights Model:** Sources are classified as `owned`, `authorized`, or `unverified` and constrain autonomy levels (`L0` manual, `L1` review before posting, `L2` auto-post with veto period, `L3` fully automated).
- **Policy Engine:** Make deterministic, testable posting decisions based on rights, quality scores, daily caps, quiet hours, kill switches, posting intervals, and autonomy limits.
- **Outbox & Idempotency:** Prevent duplicate uploads using unique idempotency keys and always verify platform state before retrying.
- **Audit Logging & Privacy Ledger:** Record automated decisions (`trigger`, `decision`, `reason`, `outcome`) in the audit log, and record outbound requests (`destination`, `purpose`, `size`, `time`) in the privacy ledger inspectable via Settings.

---

## UI & Writing Guidelines

### UI Styling

Preserve ClipGrid's design language (existing color palette, spacing system, typography, and design tokens). Avoid heavy shadows, glassmorphism, large animations, or visual clutter, and keep hover effects limited to color changes.

### Creator-First Copy

Write for creators in simple, human-friendly language with clear actions rather than internal jargon or buzzwords.

- **Avoid:** "The transcription subsystem initialized successfully."
- **Prefer:** "Transcription is ready."

---

## Pull Request Checklist

Before merging:

- [ ] Tests pass (`python tests/run.py`)
- [ ] Frontend builds and lints cleanly (`cd ui && npm run lint && npm run build`)
- [ ] Existing clips still render and user data remains accessible
- [ ] Single-user and `CLIPGRID_ACCOUNTS=1` authentication modes both work
- [ ] UI state changes call `ctx.bump()` and identity uses `ctx.uid()` / `ctx.as_user(...)`
- [ ] Untrusted text passes through sanitization helpers
- [ ] No secrets were added and documentation is updated

When uncertain, choose the option that best protects creator content and user trust. Reliable software is more valuable than clever software.
