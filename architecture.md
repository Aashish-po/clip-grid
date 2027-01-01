# ClipGrid Architecture

A technical overview of ClipGrid's system design, processing pipelines, storage architecture, and deployment topology for developers and researchers.

Last verified against the code: 2027-01-01.

---

## System Overview

ClipGrid is a local-first video clipping engine that converts long-form videos and live streams into captioned, vertical (`9:16`) short-form clips ready for YouTube Shorts, Instagram Reels, and TikTok. It runs on local hardware or self-hosted servers using user-supplied AI credentials.

| Layer | Technology / Specification |
| --- | --- |
| **Backend & Pipeline** | Python 3.11+ |
| **Frontend UI** | [React, TypeScript and Vite](ui/README.md). Run `npm --prefix ui run build` after installing UI dependencies |
| **Media Processing** | `ffmpeg`, `yt-dlp` |
| **Speech-to-Text (ASR)** | `sherpa-onnx` with the Parakeet model (~480 MB, auto-downloaded) |
| **Persistence** | SQLite (local single-user) or PostgreSQL (multi-user server) via SQLAlchemy Core |
| **License** | MIT |

### Core Workflow

1. **Ingest:** Accepts a YouTube, Twitch, or Kick URL, or a direct local file upload.
2. **Transcribe:** Extracts audio and generates word-level timestamps locally (or via an optional GPU worker).
3. **Analyze:** Evaluates transcripts, audio loudness peaks, and live chat velocity to identify high-retention hooks.
4. **Render:** Crops and composes each highlight into a `9:16` layout with animated word-by-word captions, titles, and hashtags.
5. **Publish:** Stores clips in the local library or publishes automatically to connected social accounts.

---

## Supported AI Providers

The table lists common providers. See [the provider registry](app/ai.py) for the full list. When no AI key is configured, ClipGrid falls back to acoustic loudness peak detection so the pipeline remains functional offline.

| Provider ID | Service / Backend | Notes |
| --- | --- | --- |
| `gemini` | Google Gemini | Default provider |
| `openai` | OpenAI | GPT-4 series and compatible models |
| `xai` | xAI | Grok models |
| `groq` | Groq | High-speed inference |
| `openrouter` | OpenRouter | Multi-model routing via a single API key |
| `anthropic` | Anthropic | Claude models |
| `ollama` | Local Ollama Instance | Fully local inference; requires no API key |
| `custom` | OpenAI-Compatible Endpoint | Requires `CLIPGRID_AI_BASE_URL` |

---

## Video Processing Pipeline

```mermaid
flowchart LR
    A[URL / Upload] --> B[app/media.py<br/>Download & Probe]
    B --> C[app/transcribe.py<br/>Audio & ASR]
    C --> D[app/brain.py<br/>Moment Selection]
    D --> E[app/render.py<br/>9:16 Composition]
    E --> F[Library / Auto-Post]

```

### Stage 1: Media Acquisition (`app/media.py`)

* Downloads VODs from YouTube, Twitch, and Kick via `yt-dlp`, or validates uploaded local video files.
* Probes stream metadata (resolution, frame rate, duration, audio tracks) using `ffmpeg`.

### Stage 2: Speech-to-Text (`app/transcribe.py`)

* Extracts PCM audio and runs word-level transcription using the Parakeet model on `sherpa-onnx`.
* **Distributed Offload:** If `CLIPGRID_ASR_URL` is configured, transcription tasks are dispatched to a remote GPU ASR worker; otherwise, inference executes on the local CPU.

### Stage 3: Highlight Selection (`app/brain.py`)

* Combines word-timed transcripts, audio loudness envelopes, and chat activity into structured prompts for the configured LLM.
* Returns candidate start/end timestamps, viral hooks, titles, and tags. Falls back to loudness-based segmentation when running without an AI provider.

### Stage 4: Composition & Rendering (`app/render.py`)

* Cuts target segments and composites them into a `9:16` frame using one of eight spatial layouts.
* Burns in word-synchronized captions (`bounce`, `hype`, or `clean` styles) and generates thumbnails and hashtags.
* Renders inside an isolated temporary directory (`data/tmp/`) before atomically moving finished assets into the user's job directory.

### Stage 5: Library & Distribution

* Saves rendered clips and metadata to the user's library.
* Evaluates `auto_post` rules to schedule or publish clips directly to connected YouTube, Instagram, and TikTok accounts.

---

## Live Stream Clipping

ClipGrid monitors active streams and extracts highlights in real time without waiting for the broadcast to end:

```mermaid
flowchart TD
    A[Stream Ingestion] --> B[Rolling Buffer<br/>Default: 10 min / creator]
    B --> C[Real-Time Signal Monitor<br/>Audio Loudness + Unique Chatters]
    C -->|Periodic Interval or Activity Spike| D[Background AI Thread<br/>Bounded by CLIPGRID_LIVE_AI_TIMEOUT]
    C -->|No AI Configured| E[Loudness Heuristic]
    D --> F[Cut & Render 9:16 Clip]
    E --> F
    F --> G[Library / Publish Queue]

```

* **Rolling Buffer:** Continuously records incoming stream segments into a sliding window (default: 10 minutes per creator).
* **Bot-Resistant Chat Metrics (`app/live.py`):** Tracks unique chat participants rather than raw message counts so spam or bot floods do not trigger false spikes.
* **Non-Blocking AI Evaluation:** Runs AI highlight evaluation on a dedicated background thread governed by `CLIPGRID_LIVE_AI_TIMEOUT` (default: `45s`), ensuring continuous audio transcription while the model generates responses. Evaluation cadence is controlled via `ai_every_min` (default: `3`) or `ai_only_on_spike`.

---

## Gaming Mode & Content Filtering

Gaming broadcasts trigger specialized detection and layout modules:

```mermaid
flowchart TD
    A[Gaming Stream Detected] --> B[app/games.py<br/>23 Supported Titles]
    B --> C[Game-Specific AI Prompts & Hashtags]
    A --> D[app/facecam.py<br/>Static Border & Vision Check]
    D --> E[Gameplay 9:16 Layout]
    A --> F[app/quality.py<br/>Static Frame Detection]
    F --> G[Skip Ad Breaks & Sponsor Reads]

```

1. **Game Recognition (`app/games.py`):** Identifies the active game from creator metadata or stream/video titles across 23 supported titles (including *GTA VI*, *GTA V*, *Fortnite*, *Minecraft*, *Valorant*, *Elden Ring*, *Palworld*, *Helldivers 2*, *Cyberpunk 2077*, *Marvel Rivals*, *The Finals*, and *Rocket League*). Applies title-specific AI prompting rules and appends relevant game hashtags.
2. **Facecam Detection (`app/facecam.py`):** Locates webcam overlays by detecting stationary rectangular borders across video frames, with optional single-frame AI verification. Drives the `gameplay` layout, which center-crops the gameplay feed and pins the facecam to the top corner.
3. **Ad & Sponsor Filtering (`app/quality.py`):** Detects prolonged static frames or repetitive overlays to exclude AFK screens, ad breaks, and sponsor segments from highlight selection.

---

## Layouts & Caption Styles

### Frame Layouts

Configured per creator profile or overridden per job:

| Layout ID | Visual Behavior |
| --- | --- |
| `blur` | Centers the source video with a blurred background fill above and below *(default for talking-head content)* |
| `zoom` | Crops and scales inward on the center of the frame |
| `crop` | Full-bleed center crop filling the `9:16` viewport |
| `left` | Crops to the left side of the source frame |
| `right` | Crops to the right side of the source frame |
| `fit` | Letterboxes the full source frame with black bars |
| `split` | Dual-pane vertical split screen |
| `gameplay` | Full-height center-cropped gameplay paired with a top-corner facecam overlay |

### Word-by-Word Caption Styles

Rendered using bundled SIL Open Font License typefaces located in `app/fonts/`:

| Style ID | Typeface | Active Word Highlight | Text Transform |
| --- | --- | --- | --- |
| `bounce` | Archivo Black | `#FFFF00` (Yellow) | `UPPERCASE` |
| `hype` | Anton | `#FF3C3C` (Red) | `UPPERCASE` |
| `clean` | Poppins ExtraBold | `#6BD7FF` (Cyan) | Sentence case |

---

## Auto-Reframe Engine (`app/reframe/`)

Builds a per-frame camera plan instead of one static geometry per clip. The plan is
normalised 0..1 in source coordinates so other aspect ratios can re-project it.

| Module | Responsibility |
| --- | --- |
| `shots.py` | Shot-cut detection: 64x36 grey thumbnail MAD + 8x8 HSV histogram correlation, adaptive 15-frame median, 0.35 s minimum shot |
| `track.py` | Greedy face identity: IoU > 0.25 or centre distance < 0.5x width; 0.5 s timeout; ids reset per shot |
| `speaker.py` | Mouth-motion scoring (lower third minus 0.8x forehead patch) and the hysteresis selector (1.35x / 0.5 s; 1.05x / 0.15 s near an audio cue; 1.0 s / 1.5 s hold-down) |
| `camera.py` | Dead zone (0.12 crop width), 0.2 s median + box pre-smoothing, critically damped spring, resolution-bound zoom cap |
| `plan.py` | `CameraPlan` assembly, confidence formula, static fallback below 0.5 |

Tracking is **mouth motion, not voice**: a silent listener who moves their mouth can
steal the camera. Low-confidence clips fall back to the configured static layout and are
never blocked or blank.

---

## Speech Contract (`app/speech/`)

The one typed accessor over word dicts, so eight consumers share one definition of a
word and a sentence.

| Module | Responsibility |
| --- | --- |
| `model.py` | `TranscriptWord`/`TranscriptSentence`, `words()` (validates, clamps `0 < e-s <= 0.6`, monotonic `s` without re-sorting), `sentences()` (same grouping rule as `brain.sentence_ends`), `to_raw`/`from_raw` JSON boundary |
| `diarize.py` | MFCC sentence embeddings, deterministic average-linkage clustering (≤4 voices), silhouette gate 0.30 (below it: one speaker, never a guess), one Viterbi pass (switch penalty 0.35), host inference from question rate |
| `envelope.py` | 20 ms RMS / 10 ms hop dBFS envelope and silence runs with a relative floor |
| `plan_edit.py` | Tight-edit cut planner (pads, word-boundary clamp, 2.5 s tail, 2% floor) and safe filler removal |
| `timemap.py` | `TimeMap.out_of`/`src_of`, monotone, validated on construction |
| `edit.py` | Mezzanine builder: per-piece `trim`/`atrim` + `concat`, 6 ms audio fades, CRF 16 video + PCM audio, always in `data/tmp/` |
| `settings.py` | Plan 03 config surface; every master switch defaults to today's behaviour |
| `master.py` | Two-pass `loudnorm`, `off`/`natural`/`broadcast` voice chain, sidechain ducking graph |

`p` is decoder confidence in `[0,1]` or `None` when the runtime does not expose it;
consumers must treat `None` as 1.0.

---

## Understanding & Evaluation (`app/understand/`)

Evidence channels and the measurement harness behind clip selection. Every flag defaults
to today's behaviour; each channel is off until switched on in `.env.example`.

| Module | Responsibility |
| --- | --- |
| `model.py` | Contract types (`GoldenClip`, `EvalReport`) and dataset validation; Cohen's kappa over the double-labelled subset |
| `metrics.py` | Pure metric functions: two-sided `hit`, macro-averaged `precision_at_k`/`recall_at_k`, `mid_sentence_rate`, tokens and seconds per video-hour |
| `audio_events.py` | YAMNet ONNX per-second scores for six classes (laughter, applause, cheering, shout, gasp, music), max over frame centres, hysteresis 0.30/0.25, cached in `stages` |
| `frames.py` | Contact sheets, 4x5 at 320x180, rate clamped 0.5-4 fps, cell-luma sanity check, manifest with absolute times |
| `vision.py` | Review gate: pass 1 tile review with the 0.9 coverage floor, pass 2 boundary close check; only two approvals promote a clip |
| `judges.py` | One judge per channel (transcript, audio, visual) with closed inputs, and the pure `arbitrate(verdicts, q, min_channels)` quorum |

`app/scoring/` stays a leaf package with no `app.*` imports: `fuse`, `normalize`, `rank`,
`weights`, and `__version__`. `scripts/eval.py` is the single command for the golden-set
numbers; `eval/baseline.json` is the committed baseline and `README.md` quotes it.

---

## Storage Architecture

The default installation keeps media, models and the SQLite database together (default: `./data`, configurable via `CLIPGRID_DATA`):

```text
data/
├── users/<user-id>/
│   ├── creators/       # Per-creator configuration and live buffer profiles
│   ├── jobs/           # Ingested media, transcripts, and rendered clips
│   └── accounts.json   # OAuth credentials for connected social platforms
├── models/             # Downloaded sherpa-onnx Parakeet speech model (~480 MB) and YAMNet ONNX (~16 MB)
├── tmp/                # Ephemeral working directory for active FFmpeg renders
├── ai.json             # AI provider settings persisted from the web UI
└── clipgrid.db         # Default SQLite database

```

* **Disk Monitoring:** **Admin → Storage** shows disk usage. The project-level `storage.json` can point to a separate data folder. Ingestion automatically pauses when free disk space drops below safe thresholds.
* **Database Engine:** Uses SQLite inside the data directory by default, or an external PostgreSQL instance when `DATABASE_URL` is set.

---

## Deployment Topologies

### 1. Single-Server Docker Deployment

Deploys three services: `app` (ClipGrid + `ffmpeg`), `db` (PostgreSQL 16), and `caddy` (automatic HTTPS via optional profile).

```bash
cp .env.example .env
# Configure CLIPGRID_AI_PROVIDER, CLIPGRID_AI_MODELS, CLIPGRID_AI_KEY,
# CLIPGRID_DOMAIN, and POSTGRES_PASSWORD.
# Add COMPOSE_PROFILES=own-https if ClipGrid manages TLS directly.
docker compose up -d --build

```

* Multi-user authentication (`CLIPGRID_ACCOUNTS=1`) is enabled by default in Docker.
* Grant admin privileges via CLI:

```bash
docker compose exec app python -m app.admin grant you@example.com

```

* Access the admin console at `https://your-domain/admin`.

### 2. Reverse Proxy Integration (Nginx / Traefik)

Without the `own-https` profile, Compose exposes `app:8090` inside its network. A host proxy needs an explicit loopback port mapping such as `127.0.0.1:8090:8090`.

* **Nginx:** Route traffic using `infra/nginx-clipforge.conf`.
* **Traefik:** Launch with `COMPOSE_FILE=docker-compose.yml:infra/docker-compose.traefik.yml`.

### 3. Cloudflare CDN Configuration

* Set `CLIPGRID_CLIENT_IP_HEADER=CF-Connecting-IP` to preserve accurate per-client rate limiting.
* Set `CLIPGRID_CADDYFILE=Caddyfile.origin` and mount your Cloudflare Origin Certificate in `secrets/`.
* To stay within Cloudflare's 100 MB request body cap, ClipGrid automatically chunks large uploads into 40 MB parts (`CLIPGRID_UPLOAD_PART_MB`).

### 4. Remote GPU ASR Worker

Offload speech-to-text processing to a dedicated machine with an NVIDIA GPU:

* Deploy the worker stack using `infra/gpu/docker-compose.yml`.
* Configure `CLIPGRID_ASR_URL` and `CLIPGRID_ASR_TOKEN` on the primary server, keeping the GPU worker port firewalled from public internet access.
* If the remote worker becomes unreachable, ClipGrid seamlessly falls back to local CPU transcription.
* **Protocol:** `GET /healthz` reports readiness and loaded languages; `POST /decode` returns `{"lang", "pieces": [{"tokens", "timestamps", "probs"}]}`. `probs` is optional: an older worker omits it and the client then records `p: null` (treated as 1.0 by consumers). Retries use bounded exponential backoff before the fallback.

---

## Environment Variables Reference

| Category | Variable | Default | Description |
| --- | --- | --- | --- |
| **AI Engine** | `CLIPGRID_AI_PROVIDER` | `gemini` | Active LLM backend (`gemini`, `openai`, `xai`, `groq`, `openrouter`, `anthropic`, `ollama`, `custom`) |
| | `CLIPGRID_AI_MODELS` | *(empty)* | Comma-separated model IDs evaluated in fallback order |
| | `CLIPGRID_AI_KEY` | *(empty)* | API key for the selected AI provider |
| **Auth** | `CLIPGRID_ACCOUNTS` | `0` | Set to `1` to enforce multi-user login (required for shared servers) |
| **Storage & Web** | `CLIPGRID_DATA` | `./data` | Root directory for media, models, and local database |
| | `CLIPGRID_PORT` | `8090` | HTTP server listening port |
| | `CLIPGRID_HOST` | `127.0.0.1` | Network bind address (`0.0.0.0` inside Docker) |
| | `CLIPGRID_PUBLIC_URL` | `http://127.0.0.1:8090` | External base URL (set to `https://your-domain` in production) |
| | `DATABASE_URL` | *(SQLite in data dir)* | Database connection string (e.g., `postgresql+psycopg://user:pass@host/db`) |
| **Quotas** | `CLIPGRID_MAX_JOBS_PER_USER` | `5` | Maximum concurrent video jobs per user |
| | `CLIPGRID_MAX_UPLOAD_MB` | `0` *(unlimited)* | Maximum allowed upload file size in megabytes |
| | `CLIPGRID_MAX_VIDEO_HOURS` | `0` *(unlimited)* | Maximum source video duration in hours |
| **GPU Offload** | `CLIPGRID_ASR_URL` | *(unset)* | Endpoint URL of a remote GPU ASR worker |
| | `CLIPGRID_ASR_TOKEN` | *(unset)* | Shared authentication token for the ASR worker |
| **Public API v1** | `CLIPGRID_API` | `0` | Set to `1` to mount the versioned `/api/v1` router (off by default) |
| | `CLIPGRID_API_DOCS` | `0` | Set to `1` to expose `/api/v1/openapi.json`, `/api/v1/docs`, `/api/v1/redoc` |
| | `CLIPGRID_API_KEY_PEPPER` | *(empty)* | Required when `CLIPGRID_API=1`; HMAC pepper for API key hashes |
| | `CLIPGRID_API_RATE_PER_MIN` | `30` | Per-key request rate; `0` = unlimited |
| | `CLIPGRID_API_WEBHOOKS` | `0` | Set to `1` to enable signed outbound webhook delivery |
| **MCP server** | `CLIPGRID_MCP` | `0` | Set to `1` to mount the Streamable HTTP MCP surface at `/api/v1/mcp` |
| | `CLIPGRID_MCP_TOOLS` | `read` | Tool groups allowed (`read`, `read,write`, `all`) |
| | `CLIPGRID_MCP_COMMIT` | `ide` | Commit mode: `ide`, `none`, `all` |
