# Privacy Policy

**Effective Date:** 2026-12-08

**Last Updated:** 2026-12-08

**Version:** 1.0

---

## Overview

ClipGrid is built with a **local-first** architecture. By default, your videos, generated clips, transcripts, and settings remain entirely on your device. We do not collect, transmit, or store your personal data unless you explicitly enable optional cloud integrations.

* **Repository:** [https://github.com/Aashish-po/clip-grid](https://github.com/Aashish-po/clip-grid)
* **Website:** [https://aashish-po.github.io/clip-grid/](https://aashish-po.github.io/clip-grid/)

This policy outlines what data ClipGrid processes, how it is handled, and how you maintain control over your information.

---

## Data Processed Locally

The following information **never leaves your machine** unless you configure external integrations:

| Data Category | Description | Storage Location |
| --- | --- | --- |
| **Source Videos** | Original long-form video files you import | Your selected media directory |
| **Generated Clips** | Short-form video clips produced by ClipGrid | Your configured output directory |
| **Transcripts** | Speech-to-text outputs (Whisper / `sherpa-onnx`) | Local directory (`data/transcripts/`) |
| **Project Metadata** | Clip timestamps, titles, descriptions, and tags | SQLite database (`storage.db`) |
| **Application Settings** | User preferences, encrypted API keys, and UI state | `config.json`, `.env` |
| **Usage Logs** | Local processing history and error diagnostics | `logs/` |
| **Cache** | Video thumbnails, audio waveforms, and model files | `cache/` |

---

## Optional Cloud & Network Features

You may choose to enable the following features, which communicate with external services:

### AI Providers (Opt-In)

| Feature | Data Transmitted | Supported Providers | Purpose |
| --- | --- | --- | --- |
| **Clip Discovery** | Video transcript segments | OpenAI, Anthropic, Azure OpenAI, or local LLMs | Identify highlight-worthy moments |
| **Title & Hook Generation** | Transcript excerpts | Same as above | Generate titles, hooks, and captions |
| **Caption Refinement** | Draft caption text | Same as above | Polish wording and suggest hashtags |
| **Live Analysis** | Chat messages and audio peak data | Same as above | Detect clip-worthy moments during streams |

**Privacy Controls:**

* Configure or disable providers anytime under **Settings → AI Providers**.
* Connect local inference engines (e.g., Ollama, LM Studio) to ensure zero external network calls.
* API keys are stored encrypted inside `.env` and are never written to logs.
* Token consumption is tracked strictly locally in `data/ai.json`.

### Speech Models (Opt-In Download)

* The default English speech model (~480 MB) downloads upon first use.
* Additional language packs (~107 MB each) can be downloaded via **Settings → Speech Models**.
* All transcription runs locally via `sherpa-onnx`; no audio data ever leaves your device.

### Update Checks (Opt-Out)

* ClipGrid performs an anonymous version check against [GitHub Releases](https://github.com/Aashish-po/clip-grid/releases).
* No hardware identifiers, IP logs, or personal metrics are transmitted by ClipGrid.
* Disable this check completely by setting `CLIPGRID_UPDATE_CHECK=0`.

---

## Data We Do Not Collect

* **No Telemetry:** We do not collect usage analytics, crash reports, or behavioral tracking data.
* **No Required Accounts:** ClipGrid runs in single-user mode by default with no registration required.
* **No Automatic Uploads:** Your videos are never uploaded anywhere unless you explicitly publish them to a connected social platform.
* **No Personal Identifiers:** We do not collect names, email addresses, or device fingerprints.
* **No Third-Party Trackers:** ClipGrid contains zero tracking scripts (such as Google Analytics or Mixpanel).

---

## Multi-User Mode (Optional)

When self-hosting ClipGrid with `CLIPGRID_ACCOUNTS=1` enabled:

| Data Category | Handling & Storage |
| --- | --- |
| **Account Credentials** | Email address, bcrypt-hashed password, and user role stored in the local database. |
| **Active Sessions** | Managed via secure, HTTP-only cookies with a 30-day expiration. |
| **User Storage** | Media, clips, transcripts, and storage quotas are isolated per user account. |
| **Admin Audit Logs** | Security events (logins, clip creation, external posts) are retained locally for 90 days. |

No multi-user data is shared with the ClipGrid maintainers; the local server administrator retains full control over the instance.

---

## Publishing to External Platforms (Opt-In)

When you connect third-party accounts (such as YouTube, TikTok, or Instagram):

* **OAuth Tokens:** Stored locally with encryption and scoped strictly to publishing permissions.
* **Direct Uploads:** Video files are transmitted directly from your machine to the respective platform's API.
* **Video Metadata:** Titles, descriptions, and tags are sent solely as required by the destination platform.
* **Zero Developer Access:** ClipGrid developers never have access to your platform credentials or tokens.
* **Revocation:** You can disconnect accounts and revoke tokens at any time under **Settings → Accounts**.

---

## Data Retention & Deletion

| Data Category | Retention Period | Deletion Method |
| --- | --- | --- |
| **Local Videos & Clips** | Until deleted by you | Manual deletion or automated quota cleanup |
| **Transcripts** | Tied to source video lifecycle | Automatically deleted when the source video is removed |
| **AI Usage Logs (`ai.json`)** | 365 days | Automatically pruned |
| **Application Logs** | 30 days | Rolling overwrite |
| **Multi-User Account Data** | Until account removal | Deleted by instance administrator |
| **Multi-User Audit Logs** | 90 days | Automatically pruned |

**Full Erasure:** Because all data resides locally, deleting your local `data/` directory permanently removes all ClipGrid databases, transcripts, and logs from your system.

---

## Storage Quotas (Multi-User Instances)

* Administrators can configure per-user storage limits (default: **50 GB**).
* Users receive a warning at **80%** capacity, and new uploads/renders are paused at **100%**.
* When enabled by an administrator, the oldest clips can be automatically archived once a quota limit is reached.

---

## Security Practices

* **Encryption at Rest:** API keys and OAuth tokens are encrypted locally using Fernet (AES-256).
* **Encryption in Transit:** HTTPS is enforced for all outbound API requests.
* **Network Isolation:** The local server binds to `127.0.0.1` by default and is only exposed externally if explicitly configured.
* **Authentication Hardening:** Multi-user mode enforces bcrypt password hashing, secure session cookies, and CSRF protection.
* **Abuse Prevention:** Authentication endpoints apply per-IP and per-user rate limiting alongside strict input sanitization.

---

## Your Privacy Rights

Because ClipGrid operates locally on your hardware, you have direct, immediate control over your data:

| Right | How to Exercise |
| --- | --- |
| **Access** | Inspect or copy your files directly from `data/`, `storage.db`, and `.env` at any time. |
| **Rectification** | Edit clip boundaries, transcripts, and metadata directly within the ClipGrid UI. |
| **Erasure** | Delete the `data/` directory on your machine, or delete your account in multi-user mode. |
| **Portability** | Export your clips and associated metadata via **Library → Export**. |
| **Restriction** | Disable AI integrations, external platform connections, and update checks in Settings. |
| **Objection** | ClipGrid performs no automated profiling or behavioral decision-making on your data. |

---

## Children's Privacy

ClipGrid is not intended for or directed at children under the age of 13 (or under 16 in the EU and UK). We do not knowingly collect personal information from children. If you believe a child has submitted personal data through an official channel, please contact us so we can remove it.

---

## International Data Transfers

* **Default Operation:** No cross-border data transfers occur during standard local usage.
* **AI & Cloud Providers:** If you enable external AI providers, transcript text is processed in the server regions configured within your provider account.
* **Social Platforms:** Publishing clips transmits data to the destination platform's servers in accordance with their privacy policies.
* **No Central Infrastructure:** ClipGrid does not operate central cloud servers that store or route user data.

---

## Third-Party Services

We do not sell, rent, or trade your data for advertising or marketing purposes. If you opt into external integrations, data is shared only as follows:

| Service | Purpose | Data Shared | Privacy Policy |
| --- | --- | --- | --- |
| **OpenAI / Anthropic / Azure** | AI clip & text features (opt-in) | Transcript text only | [OpenAI](https://openai.com/policies/privacy-policy) · [Anthropic](https://www.anthropic.com/legal/privacy) · [Azure](https://privacy.microsoft.com/privacystatement) |
| **YouTube / TikTok / Instagram** | Direct video publishing (opt-in) | Video files & metadata | [YouTube](https://policies.google.com/privacy) · [TikTok](https://www.tiktok.com/legal/privacy-policy) · [Instagram](https://privacycenter.instagram.com/policy) |
| **GitHub** | Application update checks (opt-out) | Current version string only | [GitHub Privacy Statement](https://docs.github.com/en/site-policy/privacy-policies/github-privacy-statement) |
| **Hugging Face** | Speech model downloads (opt-in) | None (direct file download) | [Hugging Face Privacy Policy](https://huggingface.co/privacy) |

---

## Legal Basis & Regulatory Compliance

### GDPR & UK GDPR Lawful Bases

| Processing Activity | Lawful Basis |
| --- | --- |
| **Local Video Processing** | Legitimate interest (executing user-initiated software functions) |
| **Opt-In AI Features** | Explicit consent (user-enabled configuration) |
| **External Platform Publishing** | Explicit consent (per-platform OAuth authorization) |
| **Multi-User Authentication** | Contractual necessity (providing requested multi-user access) |
| **Security & Audit Logs** | Legitimate interest (system security and abuse prevention) |
| **Update Checks** | Legitimate interest (software maintenance and security patching) |

*Note: ClipGrid does not engage in large-scale data processing and is not required to appoint a formal Data Protection Officer (DPO). Direct privacy inquiries via GitHub Issues.*

### California Residents (CCPA / CPRA)

* ClipGrid **does not sell** personal information.
* ClipGrid **does not share** personal information for cross-context behavioral advertising.
* Residents may exercise their rights to know, delete, or opt out directly through local data controls or by submitting a request (including via an authorized agent) through GitHub Issues.

### Compliance Overview

| Framework | Status |
| --- | --- |
| **GDPR / UK GDPR** | Compliant by design (local-first data architecture) |
| **CCPA / CPRA** | Compliant (no data sales; full local user control) |
| **SOC 2** | Not applicable (self-hosted software; no central SaaS) |
| **HIPAA** | Not certified (do not use ClipGrid to process Protected Health Information) |

---

## Core Privacy Principles

| Principle | How ClipGrid Implements It |
| --- | --- |
| **Data Minimization** | Only processes the specific files and text you explicitly provide. |
| **Purpose Limitation** | Integrations perform only the exact functions you trigger. |
| **Storage Limitation** | You dictate how long files are kept and when they are purged. |
| **Integrity & Confidentiality** | Local encryption at rest, HTTPS in transit, and zero central operator access. |
| **Accountability** | Fully open-source codebase — [inspect and audit the code](https://github.com/Aashish-po/clip-grid) anytime. |

---

## Policy Updates & Contact

### Changes to This Policy

* **Material Updates:** Announced via GitHub release notes and an in-app notification banner.
* **Minor Revisions:** Documented in the commit history of `PRIVACY.md`.
* Continued use of ClipGrid following notice of changes constitutes acceptance of the updated policy.

### Contact & Requests

* **General Privacy Questions:** Open a [GitHub Issue](https://github.com/Aashish-po/clip-grid/issues/new?template=privacy-request.yml) using the Privacy Request template.
* **Data Inquiries:** Submit a GitHub Issue tagged with the `Privacy Request` label.
* **Security Vulnerabilities:** Report privately via a [GitHub Security Advisory](https://github.com/Aashish-po/clip-grid/security/advisories/new) (refer to `SECURITY.md`).

---

*This Privacy Policy applies exclusively to the official ClipGrid open-source software. If you use a third-party hosted instance of ClipGrid, please review the privacy policy provided by that operator.*
