# Deploying ClipGrid (Server & Production Guide)

This guide covers deploying ClipGrid on a Linux server using Docker Compose—including automatic HTTPS, PostgreSQL, Bring-Your-Own (BYO) OAuth credentials, transactional email, Cloudflare proxy support, and optional GPU transcription offloading.

While ClipGrid defaults to **Local Mode** (SQLite + OS Keychain) for single-user desktop setups, **Server Mode** runs the exact same pipeline code on Linux with PostgreSQL, multi-user authentication (`CLIPGRID_ACCOUNTS=1`), and Caddy HTTPS.

For most production deployments, a single, appropriately sized Linux host is the recommended topology.

---

## System Architecture

```mermaid
flowchart TD
    Internet([Internet / Clients]) --> Caddy[Caddy Reverse Proxy<br/>TLS & Security Headers]
    Caddy --> App[ClipGrid App<br/>FastAPI, Pipeline & Renderer]
    App --> DB[(PostgreSQL 16<br/>Users, Jobs & Audit Logs)]
    App -.->|Optional Offload| GPU[Remote GPU ASR Worker<br/>Port 9000 / Private Network]

```

### Core Services

| Service | Container | Responsibilities |
| --- | --- | --- |
| **ClipGrid App** | `app` | FastAPI web UI/API, media ingest, AI scoring/reranking, `9:16` FFmpeg rendering, policy engine, and outbox publisher |
| **PostgreSQL** | `db` | Persistent storage for users, jobs, clips, settings, egress records, and audit logs |
| **Caddy Proxy** | `caddy` | Automatic TLS certificate provisioning, reverse proxying, and HTTP security headers *(enabled via `own-https` profile)* |

---

## Hardware & Performance Sizing

ClipGrid performs compute-intensive audio transcription, signal extraction, vertical video composition, and LLM evaluation.

| Tier | CPU | RAM | Storage | Recommended For |
| --- | --- | --- | --- | --- |
| **Personal** | 4 Cores | 8 GB | 100 GB | Single creator or light daily usage |
| **Small Team** | 8+ Cores | 16 GB | 200+ GB | Multiple creators or concurrent jobs |
| **Heavy Usage** | 16+ Cores | 32+ GB | 500+ GB | High-volume VODs and live stream monitoring |

### Speech Recognition Throughput

Baseline CPU transcription performance:

* **Throughput:** `4 CPU cores ≈ 10× real-time`
* **Example:** A `60-minute` video transcribes in roughly `6 minutes`.

*Actual speeds depend on CPU architecture, active ASR model, worker concurrency, and whether a dedicated GPU worker is attached.*

---

## Prerequisites

1. **Linux Server:** Ubuntu `24.04 LTS` (recommended), Ubuntu `22.04 LTS`, Debian `12`, or Rocky Linux `9`.
2. **Docker Engine & Compose:** Confirm both are installed and active:

```bash
docker --version
docker compose version

```

1. **Public Domain Name:** Required for HTTPS certificates, OAuth redirect callbacks, platform webhooks, and signed media URLs. Point an `A` record to your server's IP:

```text
clips.example.com -> YOUR_SERVER_IP

```

1. **AI Provider (Optional):** API key for Google Gemini, OpenAI, Anthropic, xAI, Groq, OpenRouter, or a local/custom OpenAI-compatible endpoint. Without an AI key, ClipGrid still generates clips using acoustic and transcript scoring heuristics.
2. **Optional External Services:**

* **Google Cloud Project:** Required for Google Sign-In and YouTube Shorts publishing.
* **SMTP Provider:** Required for email verification and password resets (e.g., Amazon SES, Postmark, Mailgun, SendGrid, or SMTP2GO).

---

## Initial Deployment

### 1. Clone the Repository

```bash
git clone https://github.com/Aashish-po/clip-grid.git clipgrid
cd clipgrid

```

### 2. Initialize Environment Configuration

```bash
cp .env.example .env
nano .env

```

Set your domain, database password, and AI provider credentials:

```env
CLIPGRID_DOMAIN=clips.example.com
POSTGRES_PASSWORD=replace-with-strong-password

# Example AI Configuration
CLIPGRID_AI_PROVIDER=gemini
CLIPGRID_AI_KEY=your-api-key

```

Review source and privacy controls such as `CLIPGRID_ALLOWED_SITES` and `CLIPGRID_UPDATE_CHECK` before launching.

### 3. Enable Built-In HTTPS (Standalone Server)

If Caddy on this host will manage TLS directly, activate the `own-https` profile in `.env`:

```env
COMPOSE_PROFILES=own-https

```

### 4. Create the Secrets Directory

Create a git-ignored directory for origin TLS certificates or credential files:

```bash
mkdir -p secrets

```

### 5. Build and Start Services

```bash
docker compose up -d --build

```

> **First Startup Note:** Initial startup takes several minutes while PostgreSQL initializes, database migrations run, and the English speech-to-text model (`~480 MB`) downloads automatically.

---

## Administrator Setup

1. Navigate to `https://your-domain` and register a standard account (`CLIPGRID_ACCOUNTS=1` is active by default in Docker). All newly registered users start with standard permissions.
2. Promote your account to administrator via the server CLI:

```bash
docker compose exec app python -m app.admin grant you@example.com

```

### Security Model

Admin privileges can **only** be granted via direct server CLI execution—never through web forms, browser tools, or HTTP endpoints. Unauthenticated or non-admin requests to `/admin` return `404 Not Found`.

---

## AI, Rights & Publishing Policies

* **AI & Egress Ledger:** Administrators can manage providers and models under **Settings → AI Provider & Models** (or via `.env`). All outbound transcript excerpts and byte counts are logged locally in `egress_log`.
* **Rights & Autonomy Controls:** ClipGrid enforces content ownership tiers (`owned`, `authorized`, `unverified`) alongside autonomy levels (`L0` manual library-only up to `L3` full autopilot), daily posting caps, quiet hours, veto windows, and a global kill switch.
* **Idempotent Publishing:** Automated decisions are recorded in `audit_log`, and outbound posts use idempotency keys plus `remote_handle` reconciliation to prevent duplicate uploads. Users link accounts under **Settings → Connected Social Accounts** using Bring-Your-Own (BYO) developer apps.

---

## Platform Integrations (BYO OAuth Credentials)

### YouTube (YouTube Shorts)

1. In [Google Cloud Console](https://console.cloud.google.com/), enable **YouTube Data API v3** and create an OAuth 2.0 Client ID.
2. Add the authorized redirect URI:

```text
https://your-domain/oauth/youtube/callback

```

1. *Note:* Until Google completes app verification, users will see an unverified-app consent warning during authorization.

### Instagram (Instagram Reels)

1. In the Meta Developer Portal, create an app configured with **Instagram Login** and the **Content Publishing API** (supports Creator and Business accounts).
2. Add the authorized HTTPS redirect URI:

```text
https://your-domain/oauth/instagram/callback

```

1. *Note:* Instagram requires publicly reachable HTTPS URLs to ingest rendered media. While in Development Mode, only designated tester accounts can connect.

### TikTok

1. In TikTok for Developers, create an app with **Login Kit** and the **Content Posting API** (`user.info.basic` and `video.publish` scopes).
2. Add the authorized HTTPS redirect URI:

```text
https://your-domain/oauth/tiktok/callback

```

1. *Note:* Unaudited TikTok apps are restricted by platform policy (e.g., private/self-only post visibility and `L0` restriction on unverified content).

### Google Sign-In

In the same Google Cloud project used for YouTube, register both callback URIs:

```text
https://your-domain/auth/google/callback
https://your-domain/oauth/youtube/callback

```

---

## Transactional Email (SMTP)

Configure SMTP credentials in `.env` to enable account verification and password recovery:

```env
CLIPGRID_SMTP_HOST=smtp.example.com
CLIPGRID_SMTP_PORT=587
CLIPGRID_SMTP_USER=your-smtp-user
CLIPGRID_SMTP_PASSWORD=your-smtp-password
CLIPGRID_MAIL_FROM=noreply@your-domain
CLIPGRID_VERIFY_EMAIL=1

```

*Without SMTP configured, email verification, password resets, and recovery emails remain disabled.*

---

## Data Persistence & Backups

ClipGrid stores stateful data across two Docker volumes:

| Volume | Contents |
| --- | --- |
| `pgdata` | PostgreSQL database files |
| `data` | Uploaded videos, rendered clips, ASR models, and configuration files |

### Creating a Database Dump

```bash
docker compose exec db pg_dump -U clipgrid clipgrid > backup-$(date +%F).sql

```

### Recommended Backup Schedule

* **Daily:** Automated `pg_dump` exports plus snapshots of the `pgdata` and `data` volumes.
* **Weekly:** Offsite backup replication and periodic test restorations.

---

## Concurrency & Scaling Constraints

Tune worker concurrency in `.env` to match available CPU cores, RAM, and disk I/O:

* `CLIPGRID_JOB_WORKERS` — Maximum parallel VOD processing jobs.
* `CLIPGRID_MAX_LIVE` — Maximum concurrent live stream recordings.

> **Single-Server Constraint:** Do not scale the `app` container horizontally against a shared `data` volume or database without distributed locking/leasing, as concurrent writers will cause race conditions and duplicate renders.

### Datacenter IP & YouTube Rate Limits

Cloud provider IP ranges frequently trigger YouTube anti-bot checks (`Sign in to confirm you're not a bot`). When detected, ClipGrid automatically pauses affected URL jobs and retries later while keeping direct file uploads and other sources operational.

---

## Upgrading ClipGrid

Pull the latest changes and rebuild containers:

```bash
git pull
docker compose up -d --build

```

* **VOD Jobs:** In-progress jobs checkpoint cleanly and resume automatically after container restarts.
* **Live Recordings:** Active stream buffers halt during restarts; clips already queued prior to shutdown finish processing once containers are back online.

---

## Reverse Proxies & Access Control

### Restricting Public Sign-Ups

When `CLIPGRID_ACCOUNTS=1` is enabled, open registration is available unless restricted. Configure strict per-user job and storage quotas in `.env`, or place private/team instances behind Cloudflare Access, Tailscale, Authelia, a VPN, or corporate SSO.

### Using an Existing Nginx or Traefik Proxy

For an existing reverse proxy, omit `COMPOSE_PROFILES=own-https`. Compose exposes `app:8090` to its network. For a host proxy, publish `127.0.0.1:8090:8090` under the app service’s `ports` first.

* **Nginx:** `infra/nginx-clipforge.conf`
* **Traefik:** `infra/docker-compose.traefik.yml`

### Proxying Behind Cloudflare

When routing traffic through Cloudflare CDN:

```env
CLIPGRID_CLIENT_IP_HEADER=CF-Connecting-IP
CLIPGRID_UPLOAD_PART_MB=40
CLIPGRID_CADDYFILE=Caddyfile.origin

```

* Set Cloudflare SSL/TLS encryption mode to **Full (Strict)** and place your Cloudflare Origin Certificate and key inside `secrets/`.
* Setting `CLIPGRID_UPLOAD_PART_MB=40` splits large video uploads into chunks to stay safely beneath Cloudflare's 100 MB request limit.

---

## Remote GPU Transcription Worker (Optional)

You can offload speech-to-text processing to a secondary machine equipped with an NVIDIA GPU, NVIDIA drivers, Docker, and the NVIDIA Container Toolkit.

### 1. Launch the Worker on the GPU Host

```bash
CLIPGRID_ASR_TOKEN=replace-with-shared-secret \
docker compose -f infra/gpu/docker-compose.yml up -d --build

```

*Default worker settings: listens on port `9000`, uses the CUDA Parakeet model (`~1.1 GB`), `CLIPGRID_ASR_BATCH=16`, `CLIPGRID_ASR_COPIES=1`.*

### 2. Connect the Main Server

Add the worker endpoint and shared token to `.env` on your primary server:

```env
CLIPGRID_ASR_URL=http://10.0.0.12:9000
CLIPGRID_ASR_TOKEN=replace-with-shared-secret

```

> **Security Warning:** Never expose port `9000` to the public internet. Restrict access strictly to a private VLAN, WireGuard/Tailscale tunnel, or firewall allowlist. If the GPU worker becomes unreachable, ClipGrid automatically falls back to local CPU transcription.

---

## Production Readiness Checklist

* [ ] DNS `A` record points to the server's public IP
* [ ] HTTPS active (Caddy `own-https` or external proxy + Cloudflare Full (Strict))
* [ ] PostgreSQL running with a strong `POSTGRES_PASSWORD`
* [ ] AI provider configured and verified in **Settings → AI Provider & Models**
* [ ] SMTP configured and tested (`CLIPGRID_VERIFY_EMAIL=1`)
* [ ] Automated daily backups configured and test-restored
* [ ] Initial administrator promoted via `python -m app.admin grant`
* [ ] Direct uploads, `9:16` rendering, and OAuth callbacks tested end-to-end
* [ ] Concurrency (`CLIPGRID_JOB_WORKERS`, `CLIPGRID_MAX_LIVE`) and disk quotas tuned
