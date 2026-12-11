# ClipGrid

![ClipGrid App Preview](ui/public/preview.png)

**ClipGrid** is a local-first, open-source AI video clipping engine that transforms long-form videos and live streams into `1080 × 1920` (`9:16`) vertical shorts with word-timed captions, hooks, titles, and policy-controlled publishing for **YouTube Shorts**, **Instagram Reels**, and **TikTok**.

Run it locally on your own machine or self-host it on a Linux server using your own AI keys and developer credentials—with zero cloud relay, zero usage markups, and complete ownership of your media.

- **Ingest:** Paste a YouTube, Twitch, or Kick URL, upload local recordings, or monitor creator channels live.
- **Transcribe & Score:** Runs local `sherpa-onnx` speech-to-text (or offloads to a remote GPU worker), extracts acoustic and unique-chatter velocity signals, and optionally reranks moments with your chosen LLM.
- **Render 9:16:** Produces `1080 × 1920` vertical videos across 8 spatial layouts (including automatic facecam + gameplay split) with animated word-by-word captions (`bounce`, `hype`, `clean`).
- **Review & Automate:** Refine trims, hooks, and captions in the **Clip Inbox**, or automate publishing under deterministic source-rights tiers, daily caps, quiet hours, and timed veto windows.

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

Most creators record hours of VODs and live streams, yet only a handful of shareable moments ever get published. ClipGrid automates the entire discovery, editing, and publishing pipeline on your own hardware:

- **Highlight Detection:** Fuses acoustic peaks, laughter, unique-chatter velocity, and transcript scoring—with optional LLM reranking that evaluates only top candidate windows to keep token costs minimal.
- **Offline-Capable by Design:** Works out of the box with **zero API keys** by scoring numeric acoustic and transcript signals locally.
- **Zero-Impact Live Stream Governor:** Monitors streams with a disk-backed ring buffer and automatically defers heavy ASR/rendering while you are actively gaming so frame rates stay untouched.
- **Safe Automation & Rights Policy:** Enforces source ownership permissions (`owned`, `authorized`, `unverified`), autonomy tiers (`L0`–`L3`), daily posting caps, minimum spacing, quiet hours, veto windows, and a global kill switch.
- **Bring Your Own AI & Credentials:** Connect your own AI API keys and platform developer apps with zero SaaS middleman fees.
- **Crash-Safe Resume & Idempotency:** Stage-level content-addressed caching and an idempotent outbox ensure restarts resume cleanly without duplicating posts or re-running paid AI/ASR work.

---

## Core Features

### 1. VOD & Live Stream Ingestion

- **Supported Sources:** YouTube videos and live streams, Twitch (EventSub WebSocket + chat), Kick streams, uploaded video files (with automatic 40 MB chunked uploads for reverse proxies), and monitored creator channels.
- **Disk-Backed Live Ring Buffer:** Captures live streams into rolling segments bounded by both byte size (`CLIPGRID_RING_BUFFER_MB`) and duration (`CLIPGRID_RING_BUFFER_MINUTES`), enforcing a free-disk safety margin (`CLIPGRID_MIN_FREE_GB`) and explicitly flagging network gaps rather than silently stitching broken footage.
- **Bot-Resistant Live Triggers:** Combines unique-chatter velocity z-scores (counting distinct participants rather than raw messages to ignore bot/emote spam), audio loudness peaks, laughter detection, broadcaster/mod `!clip` commands, and hotkeys with a 30-second deduplication cooldown.

### 2. Multi-Signal Scoring & Optional LLM Reranking

- **Fast Numeric Extractors:** Scans full-length videos locally, snaps cut boundaries to sentence edges and silence gaps, and verifies that clips are self-contained without needing prior context.
- **Targeted LLM Reranking:** Sends only candidate windows (~30/hour) to your configured LLM for hook generation, title writing, and final ranking.
- **Ad-Break & Dead-Air Filtering (`app/quality.py`):** Computes inter-frame differences to detect black screens, freeze frames, and static sponsor overlays, ensuring clips are never cut from commercial breaks.
- **Evaluation Gate:** Benchmarked against labeled golden sets tracking `precision@k`, recall, mid-sentence boundary rate, token cost, and latency per video-hour.

### 3. Clip Inbox & Studio Refinement

- Review generated highlights in the **Clip Inbox**, adjust start/end trims, customize hooks, titles, and hashtags, preview frame layouts, and export clips or queue them for publishing.

---

## How It Works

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

- **Python 3.10+** (`3.11` recommended)
- **FFmpeg** (`ffmpeg` and `ffprobe` on `PATH`; NVIDIA NVENC optional for hardware-accelerated rendering)
- **Git** & **Node.js LTS** *(Node.js is only required if building frontend changes from source)*

> **Windows Path-Length Warning:** Always install ClipGrid into a short root path such as `C:\clipgrid` (or `~/clipgrid` on Linux/macOS). Deeply nested paths can exceed Windows' 260-character limit and cause `DLL load failed` or FFmpeg subtitle rendering errors.

### 1. Clone & Run Setup

```bash
# Windows (Git Bash) — install prerequisites if needed:
# winget install Gyan.FFmpeg Python.Python.3.11 Git.Git

git clone [https://github.com/Aashish-po/clip-grid.git](https://github.com/Aashish-po/clip-grid.git) C:/clipgrid
cd C:/clipgrid
bash scripts/setup.sh

```

The setup script creates `.venv`, installs pinned dependencies, downloads the English `sherpa-onnx` Parakeet speech model (`~480 MB`, one-time download), and runs environment self-checks (Python version, FFmpeg/NVENC availability, free disk space, path length, and writable data directory).

*(Manual setup alternative: `python -m venv .venv && pip install -r requirements.txt`)*

### 2. Launch ClipGrid

```bash
python -m app.server

```

Open **`http://127.0.0.1:8090`** in your browser to:

1. **Configure AI (Optional):** Select a provider and API key in **Settings → AI**, or skip this step to run offline using acoustic and transcript scoring.
2. **Connect Social Accounts (Optional):** Add Bring-Your-Own (BYO) developer credentials under **Settings → Connected Apps** for YouTube Data API v3, Instagram Content Publishing API, TikTok, or Twitch.
3. **Set Source Rights & Autonomy:** Classify creator sources (`owned`, `authorized`, `unverified`) and choose your publishing autonomy level (`L0`–`L3`).

### 3. Optional Additional Speech Languages

Pre-download extra `sherpa-onnx` language models (`~107 MB` each) via CLI or install them in **Settings → Speech Models**:

```bash
python -m app.fetch_model <lang>   # Example: python -m app.fetch_model ar

```

---

## Deployment Topologies

ClipGrid runs the exact same codebase across three deployment setups:

| Mode | Database | Auth & Network | Best For |
| --- | --- | --- | --- |
| **Local Mode (Default)** | SQLite (WAL mode) | Bound to `127.0.0.1`, OS Keychain / encrypted `.env` | Individual creators running on one PC |
| **Local + GPU ASR Worker** | SQLite (WAL mode) | Token-authenticated `asr_worker` over private LAN/VPN | Gaming PC offloading transcription to a second GPU machine |
| **Server / Production** | PostgreSQL 16 | Multi-user auth (`CLIPGRID_ACCOUNTS=1`) + Caddy HTTPS | Dedicated Linux servers or multi-user teams (`docker compose`) |

For complete Linux server setup, Nginx/Traefik configs, Cloudflare CDN proxy settings, and GPU worker deployment, see **[DEPLOY.md](DEPLOY.md)**.

---

## Supported AI Providers

Configure your preferred LLM via `CLIPGRID_AI_PROVIDER` in `.env` or under **Settings → AI**:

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

- **Automatic Game Recognition (`app/games.py`):** Identifies **25 titles** (*GTA VI*, *GTA V*, *GTA IV*, *GTA: San Andreas*, *Fortnite*, *Minecraft*, *Valorant*, *League of Legends*, *Counter-Strike*, *Elden Ring*, *Palworld*, *Call of Duty*, *Helldivers 2*, *Cyberpunk 2077*, *Starfield*, *Black Myth: Wukong*, *Marvel Rivals*, *Overwatch 2*, *ARK*, *Dead by Daylight*, *Rocket League*, *Apex Legends*, and *PUBG*) from creator settings, stream titles, filenames, or channel names—automatically injecting game-specific AI rules and hashtags.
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
- **Idempotent Outbox:** Tracks unique `idempotency_key` values and reconciles `remote_handle` states across **YouTube Shorts**, **Instagram Reels**, and **TikTok** so retries or crashes never double-post.

---

## Privacy, Security & Trust Boundaries

- **Local by Default:** Source videos, extracted audio, transcripts, signal tracks, and SQLite databases never leave your device unless you opt into cloud integrations.
- **Zero Telemetry:** Collects no usage analytics, crash reports, or tracking identifiers. Optional anonymous GitHub release checks can be disabled via `CLIPGRID_UPDATE_CHECK=0`.
- **Inspectable Privacy Ledger (`egress_log`):** Every outbound HTTP call (provider, purpose, and byte count) is recorded locally and inspectable in Settings.
- **Credential & Prompt Hardening:**
- API keys and OAuth tokens are encrypted at rest (Fernet AES-256 / OS Keychain) and never written to logs.
- Untrusted video and chat text passes through `brain._safe()` and `brain._text()` before and after LLM evaluation.
- URL ingestion is restricted to `CLIPGRID_ALLOWED_SITES` with private/loopback IP ranges blocked.
- Mutating requests (`POST`, `PUT`, `DELETE`) enforce same-origin checks via Gate middleware, and admin privileges (`users.is_admin`) can **only** be granted via server CLI (`python -m app.admin grant <email>`).

*(See [PRIVACY.md](PRIVACY.md) and [SECURITY.md](SECURITY.md) for complete details and private vulnerability reporting.)*

---

## Architecture & Repository Layout

```text
clipgrid/
├── app/                    # Python backend (FastAPI server, ingest, ASR, live loop, brain, render, posting)
│   ├── core/               # Typed config, error hierarchy, structured logging, per-stage metrics
│   ├── domain/             # Ownership rights & deterministic publishing policy engine
│   ├── fonts/              # Bundled OFL typefaces (Anton, Archivo Black, Poppins)
│   └── workers/            # Thread pools (CPU, GPU, IO) and user-aware job queues
├── ui/                     # Frontend application (React, TypeScript, Vite)
│   ├── brand/              # Proprietary brand marks (excluded from MIT License)
│   └── src/                # Pages, reusable components, typed API clients, CSS design tokens
├── infra/                  # Reverse proxy configs (Nginx, Traefik) and GPU ASR worker Docker setup
├── scripts/                # Local setup and environment verification scripts
├── tests/                  # End-to-end, unit, golden-set scoring, and game detection test suites
├── Dockerfile              # Application container build definition
├── docker-compose.yml      # Production multi-service stack (app, PostgreSQL 16, Caddy)
├── .env.example            # Documented environment configuration template
├── ARCHITECTURE.md         # Internal module map, DB schema, queue & failure recovery reference
├── AGENTS.md               # Contributor & AI assistant engineering invariants
├── CODE_OF_CONDUCT.md      # Community standards and enforcement guidelines
├── CONTRIBUTING.md         # Branch naming, Conventional Commits, and PR checklist
├── DEPLOY.md               # Linux server & Docker production deployment guide
├── GAMING.md               # Gaming Mode detection, facecam heuristics & launch-night presets
├── PRIVACY.md              # Local-first data handling & compliance policy
├── SECURITY.md             # Vulnerability disclosure policy & research scope
├── TRADEMARK.md            # Brand asset & logo usage guidelines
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
| **Storage & DB** | `CLIPGRID_DATA`, `DATABASE_URL`, `CLIPGRID_MIN_FREE_GB` | `./data`, *(SQLite)*, `10` | Data root directory, PostgreSQL URI, and free-disk safety threshold |
| **AI Providers** | `CLIPGRID_AI_PROVIDER`, `CLIPGRID_AI_MODELS`, `CLIPGRID_AI_KEY` | `gemini`, *(empty)*, *(empty)* | Configure Gemini, OpenAI, Anthropic, xAI, Groq, OpenRouter, Ollama, or custom endpoints |
| **Workers & Live** | `CLIPGRID_JOB_WORKERS`, `CLIPGRID_MAX_LIVE`, `CLIPGRID_ASR_URL` | `2`, `2`, *(unset)* | Concurrency limits and optional remote GPU transcription offload |
| **Resource Governor** | `CLIPGRID_GOVERNOR_MAX_CPU`, `CLIPGRID_GOVERNOR_MAX_GPU` | `0.80`, `0.85` | Hardware utilization thresholds for throttling heavy background renders |
| **Security & Egress** | `CLIPGRID_ALLOWED_SITES`, `CLIPGRID_UPDATE_CHECK`, `CLIPGRID_STRICT_EGRESS` | `youtube.com,...`, `1`, `0` | URL domain allowlist, update check toggle, and strict outbound host enforcement |
| **Publishing Policy** | `CLIPGRID_DEFAULT_AUTONOMY`, `CLIPGRID_DEFAULT_DAILY_CAP`, `CLIPGRID_KILL_SWITCH` | `1`, `3`, `0` | Default autonomy level (`0`–`3`), daily post limit, and global kill switch |

---

## Documentation Index

| Document | Purpose |
| --- | --- |
| **[ARCHITECTURE.md](ARCHITECTURE.md)** | Full internal architecture: module boundaries, database schemas, thread pools, and failure recovery |
| **[DEPLOY.md](DEPLOY.md)** | Production Linux deployment with Docker Compose, PostgreSQL, Caddy HTTPS, BYO OAuth, and GPU workers |
| **[GAMING.md](GAMING.md)** | Game detection across 25 titles, bot-resistant chat counting, facecam detection, and stream presets |
| **[AGENTS.md](AGENTS.md)** | Core engineering priorities, path-length rules, security invariants, and AI assistant guidelines |
| **[CONTRIBUTING.md](CONTRIBUTING.md)** | Development workflow, branch naming, Conventional Commits, and pull request checklist |
| **[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)** | Contributor Covenant community standards and enforcement guidelines |
| **[PRIVACY.md](PRIVACY.md)** | Local-first data retention, opt-in cloud integrations, and GDPR/CCPA compliance |
| **[SECURITY.md](SECURITY.md)** | Supported versions, private vulnerability reporting SLAs, and safe harbor scope |
| **[TRADEMARK.md](TRADEMARK.md)** | Permitted and prohibited uses of the ClipGrid name, logo, and brand assets |

---

## Contributing & Verification

Contributions are welcome! Please review [CONTRIBUTING.md](CONTRIBUTING.md), [AGENTS.md](AGENTS.md), and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) before submitting a pull request, and verify that all checks pass locally:

```bash
# 1. Run end-to-end backend test suite (uses isolated temp folder & port; no API keys needed)
python tests/run.py

# Or run the full audit (backend tests + lint, typecheck, build, secret scan, etc.)
bash scripts/audit.sh

# 2. Run pure scoring & policy unit tests
pytest tests/unit

# 3. Verify architectural layer boundaries
lint-imports

# 4. Run frontend lint and production build (if modifying ui/)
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

- **Source Code:** Open-source under the [MIT License](https://www.google.com/search?q=LICENSE). You are free to use, modify, distribute, and self-host the software under its terms.
- **Brand Assets:** The **ClipGrid** name, winking play-button mark, and files inside `ui/brand/` and `ui/public/brand/` are proprietary trademarks and are **not** covered by the MIT License. See [TRADEMARK.md](TRADEMARK.md) for usage rules.
- **Responsible Use:** Only clip, repurpose, or publish content that you own or have explicit authorization to use. Always comply with platform Terms of Service and copyright laws—responsibility for published content remains with the user.

---

*Built for creators who would rather create than spend hours searching for clips.*
