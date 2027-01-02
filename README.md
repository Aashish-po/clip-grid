# ClipGrid

![FastAPI](https://img.shields.io/badge/FastAPI-005571?style=flat&logo=fastapi)
![React](https://img.shields.io/badge/React-20232A?style=flat&logo=react)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?style=flat&logo=typescript)
![Python](https://img.shields.io/badge/Python-3.11%2B-blue?style=flat&logo=python)
![npm](https://img.shields.io/badge/npm-CB3837?style=flat&logo=npm)
[![Issues](https://img.shields.io/github/issues/Aashish-po/Clip-forge?style=flat&logo=github)](https://github.com/Aashish-po/Clip-forge/issues)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat)](LICENSE)

![ClipGrid App Preview](ui/public/preview.png)

[Watch the ClipGrid promo video](clipgrid-promo.mp4)

ClipGrid turns recordings and live streams into short vertical videos. Drop a file on the Dashboard or paste a YouTube, Twitch or Kick link. Review highlights in the Inbox, choose a caption style and download an MP4. You can do this on your own computer without a cloud AI key or a social account.

Read the [creator guides](https://aashish-po.github.io/clip-grid/#guide) or open `index.html` locally. For a shared installation, start with the [deployment guide](DEPLOY.md).

---

## Table of Contents

1. [Why ClipGrid?](#why-clipgrid)
2. [Core Features](#core-features)
3. [How It Works](#how-it-works)
4. [Quick Start (Local Setup)](#quick-start-local-setup)
5. [Deployment Topologies](#deployment-topologies)
6. [Supported AI Providers](#supported-ai-providers)
7. [Layouts & Caption Styles](#layouts--caption-styles)
8. [Gaming Mode & Live Stream Governor](#gaming-mode--live-stream-governor)
9. [Rights & Policy-Controlled Publishing](#rights--policy-controlled-publishing)
10. [Privacy, Security & Trust Boundaries](#privacy-security--trust-boundaries)
11. [Architecture & Repository Layout](#architecture--repository-layout)
12. [Configuration Reference](#configuration-reference)
13. [Documentation Index](#documentation-index)
14. [Contributing & Verification](#contributing--verification)
15. [License, Brand Assets & Responsible Use](#license-brand-assets--responsible-use)

---

## Why ClipGrid?

If you missed a moment while streaming, use **Clip Last 30s** in Live Console while the recording is still running. If you already have a recording, start with a short section that has clear speech. Listen to the first and last sentences of each suggestion before you publish it.

## Core Features

- **Recording** keeps a rolling buffer for live captures. A longer buffer needs more space on disk.
- **Speech recognition** runs on the host or a configured GPU worker. ClipGrid can also use available YouTube transcripts.
- **Highlight selection** uses audio and speech cues. A local or cloud language model can help choose moments and write titles. Check suggestions for missing context and sponsor segments.
- **Editor & Styles** lets you choose a layout, captions and opening text. Select **Update video** to render your changes.
- **Publishing** connects to YouTube, Instagram and TikTok. Check scheduled deliveries in **Scheduler**.

## How It Works

For video links, a selected range downloads only that part's audio plus up to 29.5 seconds of alignment context on each side. Sources longer than 40 minutes and explicitly selected ranges fetch video only for the clips that are made. Fractional cut times and transcript timestamps stay relative to the original source. Downloads use limited retries and 20-second network read timeouts; these limits do not impose a total job deadline. Stage timing logs help distinguish downloading, audio decoding, alignment, and encoding delays.

### End-to-End Pipeline

```mermaid
flowchart LR
    A[1. Ingest<br/>URL / Upload / Live Buffer] --> B[2. Transcribe<br/>sherpa-onnx Local or GPU]
    B --> C[3. Score & Rerank<br/>Signals + Optional LLM]
    C --> D[4. Render 9:16<br/>Layouts + Word Captions]
    D --> E{5. Policy Engine<br/>Rights × Autonomy × Caps}
    E -->|Review| F[Clip Inbox]
    E -->|Approved / Auto| G[Idempotent Outbox<br/>YT / IG / TikTok]

```

### Live Stream Clipping Loop

```mermaid
sequenceDiagram
    participant Stream as Live Stream (Twitch/YT/Kick)
    participant Buffer as Disk Ring Buffer
    participant Governor as Resource Governor
    participant Signals as Loudness + Unique Chat + Quality
    participant Judge as Background AI Thread
    participant Render as 9:16 Renderer & Outbox

    Stream->>Buffer: Record rolling segments (default 10–30 min)
    Stream->>Signals: Audio levels & unique chatter names
    Signals->>Judge: Trigger on spike or interval (non-blocking)
    Judge-->>Render: Candidate timestamps, hook & layout
    Render->>Governor: Request render slot
    alt System Load Normal
        Governor-->>Render: Approved (low-priority render)
        Render-->>Stream: Queue in Inbox or Auto-Post
    else Heavy Fullscreen Game Load
        Governor-->>Render: Defer until POST_STREAM
        Render-->>Stream: Save metadata placeholder
    end

```

---

## Quick Start (Local Setup)

### Requirements

- **Python 3.11+**
- **FFmpeg** (`ffmpeg` and `ffprobe` on `PATH`; NVIDIA NVENC optional for hardware-accelerated rendering)
- **Git** & **Node.js LTS** with npm to build the frontend from a fresh clone

> **Windows Path-Length Warning:** Always install ClipGrid into a short root path such as `C:\clipgrid` (or `~/clipgrid` on Linux/macOS). Deeply nested paths can exceed Windows' 260-character limit and cause `DLL load failed` or FFmpeg subtitle rendering errors.

### 1. Clone & Run Setup

```bash
# Windows (Git Bash) — install prerequisites if needed:
# winget install Gyan.FFmpeg Python.Python.3.11 Git.Git

git clone https://github.com/Aashish-po/clip-grid.git C:/clipgrid
cd C:/clipgrid
bash scripts/setup.sh

```

On macOS or Linux, use `~/clipgrid` in place of `C:/clipgrid`. The setup script prepares Python and the English speech model. Build the web app before launching the server.

### 2. Launch ClipGrid

```bash
source .venv/Scripts/activate  # Windows Git Bash
# On macOS or Linux use source .venv/bin/activate instead
npm --prefix ui ci
npm --prefix ui run build
python -m app.server --open-browser
```

Open the [Dashboard](http://127.0.0.1:8090/app) and choose **Ingest & clip** for a single video link. For a local recording, drop the file onto the page. Check the Inbox when processing finishes.

### 3. Optional Additional Speech Languages

Open **Account → Admin → Speech Models** or run `python -m app.fetch_model ar` for Arabic. Hindi, Urdu and Nepali require configured model archives and checksums. Installing a language leaves the Dashboard default unchanged.

## Deployment Topologies

ClipGrid runs the exact same codebase across three deployment setups:

| Mode | Database | Auth & Network | Best For |
| --- | --- | --- | --- |
| **Local Mode (Default)** | SQLite (WAL mode) | Bound to `127.0.0.1`, single owner | Individual creators running on one PC |
| **Local + GPU ASR Worker** | SQLite (WAL mode) | Token-authenticated `asr_worker` over private LAN/VPN | Gaming PC offloading transcription to a second GPU machine |
| **Server / Production** | PostgreSQL 16 | Multi-user auth (`CLIPGRID_ACCOUNTS=1`) + Caddy HTTPS | Dedicated Linux servers or multi-user teams (`docker compose`) |

For complete Linux server setup, Nginx/Traefik configs, Cloudflare CDN proxy settings, and GPU worker deployment, see **[DEPLOY.md](DEPLOY.md)**.

---

## Supported AI Providers

Configure your preferred LLM via `CLIPGRID_AI_PROVIDER` in `.env` or under **Settings → AI Provider & Models**:

| Provider ID | Service / Backend | Notes |
| --- | --- | --- |
| `gemini` | Google Gemini | Default provider |
| `openai` | OpenAI | GPT-4 series and compatible models |
| `anthropic` | Anthropic | Claude models |
| `xai` | xAI | Grok models |
| `groq` | Groq | High-speed inference |
| `openrouter` | OpenRouter | Multi-model routing with a single API key |
| `ollama` | Local Ollama Instance | 100% on-device inference; no API key required |
| `custom` | OpenAI-Compatible Endpoint | Requires `CLIPGRID_AI_BASE_URL` |

---

## Layouts & Caption Styles

### Vertical Frame Layouts (`1080 × 1920`)

| Layout ID | Visual Behavior | Recommended Use |
| --- | --- | --- |
| `blur` | Centers the `16:9` frame with a blurred background fill above and below *(default)* | Talking heads, podcasts, interviews |
| `gameplay` | Center-crops gameplay to fill `9:16` and pins the detected webcam to the top corner | Gaming streams with facecams |
| `crop` | Full-bleed center crop filling the vertical screen | Action footage or facecam-free games |
| `zoom` | Scaled center punch-in | Single-speaker close-ups |
| `left` / `right` | Crops to the left or right half of the source frame | Side-by-side panels |
| `split` | Dual-pane vertical split screen | Two-person reactions or comparisons |
| `fit` | Preserves full source aspect ratio with black letterbox bars | Widescreen cinematics |

### Word-Synchronized Caption Styles

| Style ID | Typeface (OFL) | Active Highlight Color | Text Casing |
| --- | --- | --- | --- |
| `bounce` | Archivo Black | `#FFFF00` (Yellow) | `UPPERCASE` |
| `hype` | Anton | `#FF3C3C` (Red) | `UPPERCASE` |
| `clean` | Poppins ExtraBold | `#6BD7FF` (Cyan) | Sentence case |

---

## Gaming Mode & Live Stream Governor

- **Automatic Game Recognition (`app/games.py`):** Identifies **23 titles** (*GTA VI*, *GTA V*, *GTA IV*, *GTA: San Andreas*, *Fortnite*, *Minecraft*, *Valorant*, *League of Legends*, *Counter-Strike*, *Elden Ring*, *Palworld*, *Call of Duty*, *Helldivers 2*, *Cyberpunk 2077*, *Starfield*, *Black Myth: Wukong*, *Marvel Rivals*, *Overwatch 2*, *ARK*, *Dead by Daylight*, *Rocket League*, *Apex Legends*, and *PUBG*) from creator settings, stream titles, filenames, or channel names—automatically injecting game-specific AI rules and hashtags.
- **Stationary-Border Facecam Detection (`app/facecam.py`):** Detects webcam overlays by measuring stationary straight edges and low interior pixel variance across frames (with optional single-frame AI confirmation), automatically falling back to `crop` if no webcam is present.
- **Zero-Impact Resource Governor:** Continuously samples CPU, GPU, and fullscreen game state with 30-second hysteresis:
- `IDLE` / `STREAM_LIGHT`: Executes signal extraction, live ASR, and low-priority rendering.
- `STREAM_HEAVY`: Collects lightweight audio/chat triggers only and defers heavy ASR/rendering until `POST_STREAM`.

*(See [GAMING.md](GAMING.md) for full details and recommended launch-night presets.)*

---

## Rights & Policy-Controlled Publishing

- **Autonomy Tiers (`L0`–`L3`):**
- `L0` (**Manual**): Clips stay in the local library only.
- `L1` (**Review**): Clips queue in the Clip Inbox for manual approval.
- `L2` (**Auto + Veto**): Schedules posts automatically with a configurable veto window (`CLIPGRID_DEFAULT_VETO_WINDOW_S`).
- `L3` (**Full Autopilot**): Publishes automatically within daily caps, minimum spacing, and quiet hours.

- **Hard Rights Ceilings:** Maximum autonomy is enforced in code by `(source_rights, platform)` pairs—`unverified` sources are restricted to `L0`, `authorized` sources cap at `L1` (or `L0` on TikTok), and `owned` sources unlock up to `L3` where permitted.
- **Idempotent Outbox:** Tracks unique `idempotency_key` values and reconciles `remote_handle` states across **YouTube Shorts**, **Instagram Reels**, and **TikTok** to reduce duplicate posts during retries.

---

## Measured Baseline

Clip selection is measured, not asserted. The numbers below come from the committed golden set with the local scoring path (no AI key), and anyone can regenerate them:

```bash
python scripts/eval.py            # writes eval/out/eval.json
python scripts/eval.py --strict   # same, and fails if a metric regressed
```

| | |
| --- | --- |
| Date | 2026-12-21 |
| Commit | `aab3332` (working tree dirty) |
| Dataset | [eval/dataset.json](eval/dataset.json), 12 labelled clips, 1 video, rubric v1 ([eval/rubric.md](eval/rubric.md)) |
| Dataset SHA-256 | `16ae1b579ffb841df5d9fc3e915d23d56fb8d3a68a5e5f0c7f19930a4aa5e41c` |
| k | 3 (k = 1 and 5 are also computed) |
| P@1 / P@3 / P@5 | 0.00 / 0.00 / 0.00 |
| R@1 / R@3 / R@5 | 0.00 / 0.00 / 0.00 |
| Mid-sentence boundary rate | 0.00 |
| Tokens per video-hour | 0 |
| Seconds per video-hour | 1.89 (p50 = p95 = max on one video) |

| Vertical | P@3 | MSR |
| --- | --- | --- |
| podcast | 0.00 | 0.00 |
| gameplay | 0.00 | 0.00 |
| vlog | 0.00 | 0.00 |
| talking_head | 0.00 | 0.00 |

Read this honestly: it is a starter set, not a quality claim. With no AI configured, selection falls back to loudness, which returns one long clip that fails the two-sided hit rule for every labelled window, so P@k is 0. The set holds 12 hand-labelled windows over one 10 s fixture, and the full 50-clip set across four verticals needs human labelling (see [eval/rubric.md](eval/rubric.md)). The zero is the point of publishing early: it makes every later improvement a delta against a number that can be checked.

---

## Privacy, Security & Trust Boundaries

- **Local by Default:** Source videos, extracted audio, transcripts, signal tracks, and SQLite databases never leave your device unless you opt into cloud integrations.
- **Zero Telemetry:** Collects no usage analytics, crash reports, or tracking identifiers. Optional anonymous GitHub release checks can be disabled via `CLIPGRID_UPDATE_CHECK=0`.
- Keep `.env`, saved credentials, data directories and backups private. A remote speech worker receives audio. Cloud AI can receive transcript excerpts and selected frames.
- Untrusted video and chat text passes through `brain._safe()` and `brain._text()` before and after LLM evaluation.
- URL ingestion is restricted to `CLIPGRID_ALLOWED_SITES` with private/loopback IP ranges blocked.
- Mutating requests (`POST`, `PUT`, `DELETE`) enforce same-origin checks via Gate middleware, and admin privileges (admin role) can **only** be granted via server CLI (`python -m app.admin grant <email>`).

*(See [PRIVACY.md](PRIVACY.md) and [SECURITY.md](SECURITY.md) for complete details and private vulnerability reporting.)*

---

## Architecture & Repository Layout

```text
clipgrid/
├── app/                    # Python backend (FastAPI server, ingest, ASR, live loop, brain, render, posting)
│   ├── api/                # Versioned public /api/v1 surface: keys, deps, quotas, idempotency, webhooks
│   ├── domain/             # Ownership rights & deterministic publishing policy engine
│   ├── fonts/              # Bundled OFL typefaces (Anton, Archivo Black, Poppins)
│   ├── mcp/                # MCP server (Streamable HTTP): credit machine, approval, tool registry
│   ├── routers/            # HTTP route handlers (Dashboard, Studio, Library, Scheduler, Creators, Campaigns, ...)
│   ├── reframe/            # Auto-reframe camera plan (shots, track, speaker, camera, plan)
│   ├── speech/             # Typed word/sentence contract, diarization, envelope, edit, timemap, master
│   ├── understand/         # Evidence channels & measurement harness (audio, frames, vision, judges, metrics)
│   ├── scoring/            # Leaf scoring package (fuse, normalize, rank, weights)
│   ├── ingest/             # yt-dlp VOD ingestion & stream probing
│   ├── edit/               # Clip edit intents, planner, timeline, versions
│   ├── interop/            # FCPXML, Premiere XML, subtitles, manifest handling
│   ├── publish/            # Social platform adapters & upload orchestration
│   ├── presentation/       # Aspects, grouping, keywords, speakers, styles
│   ├── server.py           # FastAPI entry point, routing, Gate middleware, auth, rate limiting
│   ├── config.py           # Environment parsing, feature flags, runtime configuration
│   ├── ai.py               # AI provider adapters, fallback chains, token accounting
│   ├── brain.py            # LLM prompt orchestration
│   ├── db.py               # SQLite / PostgreSQL schema & queries
│   ├── render.py           # FFmpeg 9:16 layouts, word captions, thumbnails
│   ├── live.py             # Rolling stream buffers, live capture, trigger detection
│   ├── media.py            # yt-dlp ingestion, stream probing, audio extraction
│   ├── jobs.py             # Job queues, worker pools, task lifecycle
│   ├── storage.py          # Per-user disk quotas & retention cleanup
│   ├── ctx.py              # Request/user context & frontend sync counters
│   ├── safe.py             # Input/output sanitization
│   └── ...                 # accounts, admin, campaigns, creators, discover, hooks, notices, quality, tools, updates, usage
├── ui/                     # Frontend application (React, TypeScript, Vite)
│   ├── brand/              # Proprietary brand marks (excluded from MIT License)
│   └── src/                # Pages, reusable components, typed API clients, CSS design tokens
├── infra/                  # Reverse proxy configs (Nginx, Traefik) and GPU ASR worker Docker setup
├── scripts/                # Local setup and environment verification scripts
├── tests/                  # End-to-end, unit, golden-set scoring, and game detection test suites
├── Dockerfile              # Application container build definition
├── docker-compose.yml      # Production multi-service stack (app, PostgreSQL 16, Caddy)
├── .env.example            # Documented environment configuration template
├── architecture.md         # Internal module map, DB schema, queue & failure recovery reference
├── AGENTS.md               # Contributor & AI assistant engineering invariants
├── CODE_OF_CONDUCT.md      # Community standards and enforcement guidelines
├── CONTRIBUTING.md         # Branch naming, Conventional Commits, and PR checklist
├── DEPLOY.md               # Linux server & Docker production deployment guide
├── GAMING.md               # Gaming Mode detection, facecam heuristics & launch-night presets
├── PRIVACY.md              # Local-first data handling & compliance policy
├── SECURITY.md             # Vulnerability disclosure policy & research scope
├── TRADEMARKS.md           # Brand asset & logo usage guidelines
├── NOTICE.md               # Upstream and third-party attribution
├── THIRD-PARTY-NOTICES.md  # Every shipped model, wheel, font and binary with its licence
├── docs/                   # Licence policy, forbidden dependencies, claims register
└── LICENSE                 # MIT License (source code)

```

---

## Configuration Reference

Copy `.env.example` to `.env` to customize runtime behavior:

```bash
cp .env.example .env

```

| Category | Key Variables | Default | Description |
| --- | --- | --- | --- |
| **Runtime & Auth** | `CLIPGRID_ACCOUNTS`, `CLIPGRID_HOST`, `CLIPGRID_PORT` | `0`, `127.0.0.1`, `8090` | Toggle multi-user login (`1` on servers) and network bind address |
| **Storage & DB** | `CLIPGRID_DATA`, `DATABASE_URL` | `./data`, SQLite | Media root and database connection |
| **Workers & Live** | `CLIPGRID_JOB_WORKERS`, `CLIPGRID_MAX_LIVE` | CPU dependent | Worker and stream limits |
| **Discovery** | `CLIPGRID_DISCOVER`, `CLIPGRID_CAMPAIGNS` | `1`, `1` | Show Live now and Campaigns |
| **Public API & MCP** | `CLIPGRID_API`, `CLIPGRID_API_DOCS`, `CLIPGRID_API_KEY_PEPPER`, `CLIPGRID_MCP` | `0`, `0`, *(empty)*, `0` | Mount `/api/v1` (off by default), expose OpenAPI docs, set the key-hash pepper, mount the MCP server |

See [app/config.py](app/config.py) for current defaults and [.env.example](.env.example) for configuration examples.

## Documentation Index

| Document | Purpose |
| --- | --- |
| **[architecture.md](architecture.md)** | Full internal architecture: module boundaries, database schemas, thread pools, and failure recovery |
| **[docs/api-versioning.md](docs/api-versioning.md)** | Public `/api/v1` versioning, deprecation policy, and OpenAPI docs gating |
| **[DEPLOY.md](DEPLOY.md)** | Production Linux deployment with Docker Compose, PostgreSQL, Caddy HTTPS, BYO OAuth, and GPU workers |
| **[GAMING.md](GAMING.md)** | Game detection across 23 titles, bot-resistant chat counting, facecam detection, and stream presets |
| **[AGENTS.md](AGENTS.md)** | Core engineering priorities, path-length rules, security invariants, and AI assistant guidelines |
| **[CONTRIBUTING.md](CONTRIBUTING.md)** | Development workflow, branch naming, Conventional Commits, and pull request checklist |
| **[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)** | Contributor Covenant community standards and enforcement guidelines |
| **[PRIVACY.md](PRIVACY.md)** | Local-first data retention, opt-in cloud integrations, and GDPR/CCPA compliance |
| **[SECURITY.md](SECURITY.md)** | Supported versions, private vulnerability reporting SLAs, and safe harbor scope |
| **[TRADEMARKS.md](TRADEMARKS.md)** | Permitted and prohibited uses of the ClipGrid name, logo, and brand assets |

---

## Contributing & Verification

Contributions are welcome! Please review [CONTRIBUTING.md](CONTRIBUTING.md), [AGENTS.md](AGENTS.md), and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) before submitting a pull request, and verify that all checks pass locally:

```bash
# 1. Run end-to-end backend test suite (uses isolated temp folder & port; no API keys needed)
python tests/run.py

# Or run the full audit (backend tests + lint, typecheck, build, secret scan, etc.)
bash scripts/audit.sh

# 2. Run the pure unit tests (no server)
python -m unittest discover -s tests -p "test_*_unit.py"

# 3. Run frontend lint and production build (if modifying ui/)
cd ui && npm run lint && npm run build

```

### Engineering Priorities

1. **Protect user data** — Never risk data loss, corruption, or cross-user leakage.
2. **Preserve existing functionality** — Ensure features work in both single-user local mode and `CLIPGRID_ACCOUNTS=1` server mode.
3. **Maintain predictable behavior** — Keep policy decisions deterministic and restarts crash-safe.
4. **Keep the codebase understandable** — Favor explicit, readable modules over unnecessary complexity.
5. **Optimize performance responsibly** — Improve throughput without sacrificing stability.

---

## License, Brand Assets & Responsible Use

- **Source Code:** Open-source under the [MIT License](LICENSE). You are free to use, modify, distribute, and self-host the software under its terms. Upstream attribution is in [NOTICE](NOTICE); third-party components in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
- **Brand Assets:** The **ClipGrid** name, winking play-button mark, and files inside `ui/brand/` and `ui/public/brand/` are proprietary trademarks and are **not** covered by the MIT License. See [TRADEMARKS.md](TRADEMARKS.md) for usage rules.
- **Responsible Use:** Only clip, repurpose, or publish content that you own or have explicit authorization to use. Always comply with platform Terms of Service and copyright laws—responsibility for published content remains with the user.

---

*Built for creators who would rather create than spend hours searching for clips.*
