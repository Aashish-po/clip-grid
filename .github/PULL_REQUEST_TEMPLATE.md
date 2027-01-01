# Summary

This pull request adds a uniform publish-adapter architecture, six additional publishing targets, eight ingestion source adapters, SSRF-safe outbound fetching, capability metadata surfaced in the UI, and subtitle/NLE interchange exports. Every new capability is gated by configuration flags whose defaults reproduce existing behavior.

- **Closes:** #<!-- issue number -->

---

## Type of Change

- [x] `feat:` New feature or enhancement
- [ ] `fix:` Bug fix
- [ ] `docs:` Documentation update
- [x] `refactor:` Code restructuring (no functional or API changes)
- [x] `test:` Adding or updating tests
- [x] `chore:` Maintenance, dependencies, CI/CD, or build updates

---

## Technical Changes

- **Backend (`app/`):**
  - Added `app/publish/base.py` and `app/publish/registry.py` defining the `Platform`, `PublishMode`, `PublishResult`, `Capabilities`, `PublishAdapter` protocol, and `PublishError` contract, with registry-driven dispatch replacing hardcoded platform branches in `app/posting.py`.
  - Added publish adapters for the original three platforms (`youtube`, `instagram`, `tiktok`) plus six new targets: Facebook Page Reels, X/Twitter (budget-gated), LinkedIn, Pinterest (board required), Threads, and Bluesky.
  - Added `app/publish/capabilities.py`, a single capability matrix covering all nine platforms with OAuth scopes, review consequences, source references, and verification dates; exposed via `/api/publish/capabilities` and reflected in scheduler account readiness.
  - Added `app/safe_outbound.py` with private/reserved IP validation and per-redirect-hop validation; extracted `shared_safe_outbound_url` out of the settings router without changing webhook behavior.
  - Added `app/ingest/` with `SourceKind`, `SourceRef`, `SourceProbe`, `Source` protocol, registry driven by `CLIPGRID_INGEST_SOURCES`, encrypted `ingest_connections` storage, per-source size and per-user quota enforcement, and eight provider adapters (Google Drive, Vimeo, Zoom, Dropbox, Loom, Riverside, Frame.io, public MP4) plus a yt-dlp wrapper for the existing four sources.
  - Wired source resolution into `POST /api/jobs` and `GET /api/v1/sources/probe` with preserved `site_allowed` fallback.
  - Added `app/interop/subtitles.py` with shared caption grouping (`_groups` now imported by `app/render.py`), SRT/VTT serialisers, and on-demand download at `GET /api/jobs/{job_id}/clips/{clip_id}/subtitle?format=srt|vtt`.
  - Added additive database migration for `ingest_connections`.
  - Added configuration flags in `app/config.py` and `.env.example` for publish adapters, ingestion sources, live gateway, interop exporters, and subtitle sidecars — all default to today's behavior.

- **Frontend (`ui/`):**
  - `Library.tsx` gained SRT/VTT subtitle download buttons per clip card.

- **Pipeline / FFmpeg / AI:**
  - Caption grouping rule moved into `app/interop/subtitles.py` and shared with `app/render.py` so burned-in captions and subtitle sidecars use the same word windows.
  - OpenTimelineIO (`opentimelineio>=0.17,<0.18`) added to `requirements.txt` for NLE interchange; `scripts/check_licences.py` gate remains in place.

---

## Verification & Testing

- [x] **Backend tests:** 34 passed, 12 subtests passed (`tests/test_ingest_sources.py`, `tests/test_subtitles.py`, pytest smoke suite); ruff, ruff format, and pytest-smoke pre-commit hooks pass.
- [ ] **Frontend checks:** `cd ui && npm run lint && npm run build` completes without errors or warnings
- [ ] **Local runtime test:** Verified end-to-end behavior in a local ClipGrid instance

### Test Notes / Environment
- Windows 11, Python 3.12.13, pytest 9.2.0.
- Offline fixture tests cover all eight ingestion providers, SSRF redirects to `169.254.169.254` and `10.0.0.0/8`, oversized source rejection, and missing/revoked auth.
- Subtitle parity test asserts SRT/VTT cue windows equal the burned-in caption grouping bit-for-bit.
- Full `python tests/run.py` (both `CLIPGRID_ACCOUNTS=0` and `=1`) and `bash scripts/audit.sh` still to be run before merge.

---

## Visual Preview (UI / Captioning / Rendering Changes)

| Before | After |
| :--- | :--- |
| MP4 download only in Library clip actions | MP4, SRT, and VTT download actions in Library clip card |

---

## Pre-Merge Checklist

### Git & Hygiene

- [x] Branch name follows `feat/<short>` (`feat/distribution-and-interop`).
- [x] Commit messages avoid plan identifiers and describe the change.
- [x] Diff is clean—no secrets, API keys, `.env` files, or unrelated formatting noise.
- [x] No unauthorized trademarked assets or brand files were added (see Trademark Policy).

### Architecture & Security

- [x] All untrusted input text is sanitized using the `brain` helper functions.
- [x] UI state mutations properly trigger `ctx.bump()`.
- [x] User identity and scoping rely strictly on `ctx.uid()` and `ctx.as_user(...)`.
- [x] Outbound ingestion fetches validate initial URL and every redirect hop against private/reserved address ranges.
- [ ] Documentation or inline comments are updated to reflect any changed behavior.

---
