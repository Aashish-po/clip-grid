# ClipGrid Contributor & AI Assistant Guide

This guide serves as the primary engineering reference for contributors, maintainers, and AI coding assistants working on ClipGrid. It outlines repository layout, local and frontend workflows, verification steps, engineering invariants, and creator-first product standards.

ClipGrid converts long-form videos and live streams into short-form clips using local-first and AI-assisted pipelines. Every change must prioritize system stability, data safety, and user trust.

---

## Core Engineering Priorities

When designing or reviewing changes, adhere strictly to this hierarchy:

1. **Protect user data** — Never risk data loss, corruption, or cross-user leakage.
2. **Preserve existing functionality** — Avoid breaking working local or multi-user workflows.
3. **Maintain predictable behavior** — Keep state transitions and policy outcomes deterministic.
4. **Keep the codebase clear** — Favor explicit, readable code over clever abstractions.
5. **Optimize performance responsibly** — Improve throughput without sacrificing reliability.
6. **Ship reliable features** — Never compromise stability for convenience.

---

## Installation & Upgrade Protocol

### Ask Before Installing

When installing ClipGrid on behalf of a user, always confirm the target installation path first and report the final location afterward.

**Recommended Root Paths:**

* **Windows:** `C:\clipgrid`
* **Linux / macOS:** `~/clipgrid`

> **Path-Length Warning:** Never install inside temporary AI workspaces, session folders, download directories, or deeply nested paths. Long file paths on Windows frequently trigger `DLL load failed` or `The filename or extension is too long` errors across `sherpa-onnx` speech models, native binaries, and FFmpeg filters.

### Safe Upgrade & Migration Procedure

Before upgrading an existing installation, locate it, verify that it resides in a permanent directory, and check that its total path length does not exceed ~100 characters:

1. Clone or extract the updated release into a clean, short directory.
2. Copy `.env`, `storage.json`, and the entire `data/` directory into the new location.
3. Install updated backend and frontend dependencies.
4. Start the new instance and verify that existing clips, jobs, and settings load properly.
5. **Confirm before cleanup:** Only after verifying data integrity, ask the user before removing the previous installation. Never delete user files without explicit consent.

---

## Local Development Workflow

### Prerequisites

| Component | Requirement |
| --- | --- |
| **Python** | `3.11+` |
| **FFmpeg** | Required (`ffmpeg` & `ffprobe` on `PATH`) |
| **Node.js & npm** | Current LTS release |

### Running the Backend

```bash
python -m app.server

```

Runtime settings are loaded from `.env` (refer to `.env.example` for supported variables).

### Running an Isolated Dev Instance

Use a separate data directory and port during active development or experimentation so production user data remains untouched:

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

### Managing Speech-to-Text Models

* **English Model (`~480 MB`):** Downloads automatically on first run, or pre-fetch manually via `python -m app.fetch_model`.
* **Additional languages** are managed in **Account → Admin → Speech Models**. Arabic is about 107 MB (`python -m app.fetch_model ar`). Hindi, Urdu and Nepali require configured archives.

### Frontend Development

```bash
cd ui
npm install
npm run dev      # Starts Vite dev server proxying API requests to the Python backend
npm run lint     # Runs linter checks
npm run build    # Creates production bundle
npm run preview  # Serves the production build locally

```

### Verification Suite

Run both backend and frontend checks before and after making changes:

```bash
# End-to-end backend tests (runs on an isolated temporary directory and port; requires no API keys)
python tests/run.py

# Frontend lint and production build
cd ui && npm run lint && npm run build

```

---

## Repository Architecture

### Backend Modules (`app/`)

| Module / Group | Responsibilities |
| --- | --- |
| `server.py` | FastAPI entry point, routing, Gate middleware, auth, security headers, upload validation, rate limiting |
| `config.py` | Environment variable parsing, feature flags, runtime configuration, and path resolution |
| `ai.py` | AI provider adapters, model fallback chains, request execution, and local token accounting (`ai.json`) |
| `brain.py` | LLM prompt orchestration: clip discovery, hooks, titles, caption refinement, and live stream evaluation |
| `usage.py` | Token consumption metrics, provider statistics, and usage aggregation |
| `jobs.py` | Asynchronous job queues, worker pools, task lifecycle, and scheduling |
| `live.py` | Rolling stream buffers, live capture, trigger detection (chat spikes, laughter, audio peaks, manual commands) |
| `transcribe.py` / `asr_worker.py` | Local CPU and remote GPU `sherpa-onnx` speech recognition and multi-language handling |
| `fetch_model.py` | Speech model registry (`MODELS`), checksum validation, and model downloads |
| `render.py` | FFmpeg video cutting, `9:16` layouts, facecam compositing, and animated word-by-word captions |
| `media.py` | `yt-dlp` VOD ingestion, stream probing, audio extraction, and file management |
| `auth.py` / `account.py` / `admin.py` | Session management, authentication flows, permissions, and admin controls |
| `db.py` | SQLite and PostgreSQL schema definitions and queries via SQLAlchemy Core |
| `posting.py` | Social platform adapters, upload orchestration, retries, outbox queue, and idempotency |
| `domain/policy.py` | Content ownership classification, authorization checks, autonomy rules, and credit generation |
| `storage.py` | Per-user disk quota enforcement, space monitoring, and retention cleanup |
| `tools.py` | External binary checks (`ffmpeg`, `yt-dlp`, hardware NVENC availability) |
| `ctx.py` | Request/task user context (`ctx.uid()`, `ctx.as_user(...)`) and frontend sync counters (`ctx.bump()`) |
| `safe.py` | Input/output sanitization helpers for untrusted media text and LLM responses |
| **Supporting Modules** | `alerts.py`, `notices.py`, `hashtags.py`, `games.py`, `facecam.py`, `quality.py`, `roman.py`, `creators.py`, `profiles.py`, `accounts.py`, `stages.py`, `updates.py`, `load.py`, `cache.py`, `discover.py`, `campaigns.py` |

### Frontend Structure (`ui/`)

* `ui/index.html` — Single-page application root HTML.
* `ui/src/` — Application views (`Dashboard`, `Inbox`, `LiveConsole`, `Discover`, `Campaigns`, `Studio`, `Library`, `Scheduler`, `Creators`, `Settings`, `Admin`, `Logout`), reusable components, API clients, and utilities.
* `ui/src/styles/` — Design tokens, CSS custom properties, and shared theme stylesheets.

---

## Critical Engineering Invariants

* **Dual Auth Mode Support:** Authentication is off by default (`config.ACCOUNTS = False`, operating as `auth.local_user()`) and enabled via `CLIPGRID_ACCOUNTS=1`. Every feature must function cleanly in both modes.
* **Strict User Context:** Never trust user IDs supplied in request payloads or query parameters. Always resolve the active user via `ctx.uid()` in HTTP handlers and `ctx.as_user(...)` inside background workers.
* **UI State Synchronization:** Invoke `ctx.bump()` whenever an operation mutates state displayed in the UI so frontend polling/sync counters stay consistent.
* **Sanitizing Untrusted Text:** Always sanitize video titles, transcripts, and chat messages with `brain._safe(...)` before embedding them in LLM prompts, and pass generated output through `brain._text(...)` before rendering in the UI.
* **Registering AI Providers:** When adding an OpenAI-compatible provider, add an entry to `PROVIDERS`, expose its configuration settings, and verify token tracking. Custom adapters must return `(parsed_json, tokens_in, tokens_out)`.
* **Adding ASR Languages:** Register a `sherpa-onnx`-compatible NVIDIA NeMo transducer model (using `▁` word-boundary tokens) in `app/fetch_model.py` and pass the language code via `transcribe.transcribe(..., lang=...)`.
* **Short Render Paths:** Execute FFmpeg rendering inside short temporary paths (`data/tmp/`) before moving final clips into place to prevent Windows path-length failures with subtitle/caption filters.
* **Secret Hygiene:** Store sensitive credentials strictly in environment variables, `*_FILE` secret mounts, or the OS keychain. Never commit API keys, OAuth tokens, personal paths, or email addresses.
* **Dependency Licences:** Before adding a model, wheel, font or binary, check [docs/FORBIDDEN-DEPENDENCIES.md](docs/FORBIDDEN-DEPENDENCIES.md) and add the component to [NOTICE.md](NOTICE.md). The CI licence gate (`scripts/check_licences.py`) rejects copyleft, non-commercial and unknown licences.

---

## Product & Security Policy Rules

* **CSRF & Cross-Origin Defense:** Gate middleware enforces same-origin checks on all state-mutating requests (`POST`, `PUT`, `DELETE`).
* **Upload Bounds:** Enforce size limits across all ingestion endpoints (including the `256 KB` form payload cap and configurable video upload limits).
* **Quota & Ownership Isolation:** Enforce per-user disk quotas; block new allocations when limits are reached, apply retention policies safely, and respect user ownership boundaries during cleanup.
* **Rights & Autonomy Tiers:** Source media is classified as `owned`, `authorized`, or `unverified`, governing allowed autonomy levels (`L0` manual only, `L1` review required, `L2` auto-post with veto window, `L3` full autopilot).
* **Deterministic Policy Engine:** Evaluate posting eligibility deterministically using source rights, quality scores, daily caps, quiet hours, global kill switches, minimum posting intervals, and autonomy caps.
* **Idempotent Outbox:** Attach unique idempotency keys to every outbound publish job and reconcile remote platform state before retrying to eliminate duplicate posts.
* **Audit & Privacy Ledgers:** Log all automated policy evaluations (`trigger`, `decision`, `reason`, `outcome`) to `audit_log`, and record every external network call (`destination`, `purpose`, `size`, `time`) in the user-inspectable privacy ledger.

---

## UI & Copywriting Standards

### Visual Design Language

* Maintain ClipGrid's established color palette, spacing scale, typography, and CSS design tokens.
* Avoid heavy drop shadows, glassmorphism, distracting animations, or visual clutter; restrict hover interactions to subtle color transitions.

### Creator-First Copy

Write UI text in plain, approachable language focused on creator actions rather than system internals:

* **Avoid:** *"The transcription subsystem initialized successfully."*
* **Prefer:** *"Transcription is ready."*

---

## Pre-Merge Verification Checklist

* [ ] Backend test suite passes (`python tests/run.py`)
* [ ] Frontend builds and lints cleanly (`cd ui && npm run lint && npm run build`)
* [ ] Existing clips render properly and legacy user data remains intact
* [ ] Behavior verified in both single-user mode and multi-user mode (`CLIPGRID_ACCOUNTS=1`)
* [ ] State mutations call `ctx.bump()`, and identity relies strictly on `ctx.uid()` / `ctx.as_user(...)`
* [ ] All untrusted media/chat text passes through `brain._safe(...)` and `brain._text(...)`
* [ ] No secrets or local paths committed, and relevant documentation is updated

> When facing ambiguity, choose the approach that best safeguards creator content and user trust. Reliable software always wins over clever software.
