# Privacy Policy

**Effective Date:** 2026-12-08

**Last Updated:** 2026-12-08

**Version:** 1.0

---

## Overview

ClipGrid processes recordings on the computer running the app. With a local installation, that is your computer. On a shared instance, the operator controls the server, database and backups. Ask the operator which integrations are active before uploading sensitive footage.

* **Repository:** [https://github.com/Aashish-po/clip-grid](https://github.com/Aashish-po/clip-grid)
* **Website:** [https://aashish-po.github.io/clip-grid/](https://aashish-po.github.io/clip-grid/)

This policy outlines what data ClipGrid processes, how it is handled, and how you maintain control over your information.

---

## Data Processed Locally

The table describes a typical local installation. `CLIPGRID_DATA` selects the data folder. Operators can configure separate model storage and PostgreSQL.

| Data Category | Description | Storage Location |
| --- | --- | --- |
| **Source Videos** | Original long-form video files you import | Your selected media directory |
| **Generated Clips** | Short-form video clips produced by ClipGrid | Your configured output directory |
| **Transcripts** | Speech recognition results | Job data on the host |
| **Project Metadata** | Clip timestamps, titles, descriptions and tags | Job data and database (`clipgrid.db` by default) |
| **Application Settings** | Preferences and provider configuration | Host environment, configuration files and database |
| **Usage Logs** | Processing history and diagnostics | Database and server logs |
| **Cache** | Thumbnails and model files | Job and model directories |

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

* Check **Settings → AI Provider & Models** before processing a recording. Vision features may send selected frames to the provider.
* Run a downloaded model with Ollama or LM Studio to keep inference local. Video links, discovery, campaign listings, model downloads and updates can still use the network.
* Protect `.env`, provider settings, webhook URLs and backups. A webhook can send recording or publishing alerts to a third party.

### Speech models and audio

* The English model usually downloads at first startup (about 480 MB). Install Arabic (about 107 MB) under **Account → Admin → Speech Models**. Hindi, Urdu and Nepali need configured archives.
* Local transcription uses `sherpa-onnx`. If the operator configures a remote speech worker, ClipGrid sends audio to that worker.

### Update Checks (Opt-Out)

* ClipGrid performs an anonymous version check against [GitHub Releases](https://github.com/Aashish-po/clip-grid/releases).
* No hardware identifiers, IP logs, or personal metrics are transmitted by ClipGrid.
* Disable this check completely by setting `CLIPGRID_UPDATE_CHECK=0`.

---

## Data We Do Not Collect

* **No Telemetry:** We do not collect usage analytics, crash reports, or behavioral tracking data.
* **No Required Accounts:** ClipGrid runs in single-user mode by default with no registration required.
* **No Automatic Uploads:** Your videos are never uploaded anywhere unless you explicitly publish them to a connected social platform.
* The default local installation requires no email address. A shared instance stores account information as described below.
* **No Third-Party Trackers:** ClipGrid contains zero tracking scripts (such as Google Analytics or Mixpanel).

---

## Multi-User Mode (Optional)

When self-hosting ClipGrid with `CLIPGRID_ACCOUNTS=1` enabled:

| Data Category | Handling & Storage |
| --- | --- |
| **Account Credentials** | The instance database stores the email address, salted scrypt password hash and role. |
| **Active Sessions** | HTTP-only cookies with a configurable session lifetime (30 days by default). |
| **User Storage** | Media, clips, transcripts, and storage quotas are isolated per user account. |
| **Audit Logs** | The instance can record publishing decisions and outcomes. |

No multi-user data is shared with the ClipGrid maintainers; the local server administrator retains full control over the instance.

---

## Publishing to External Platforms (Opt-In)

When you connect third-party accounts (such as YouTube, TikTok, or Instagram):

* The instance stores the authorization needed to publish to your account. Check the requested permissions when connecting.
* The host uploads videos to the platform or makes them available for the platform to fetch.
* **Video Metadata:** Titles, descriptions, and tags are sent solely as required by the destination platform.
* **Zero Developer Access:** ClipGrid developers never have access to your platform credentials or tokens.
* Review connections in **Settings → Connected Social Accounts**. Revoke access from the platform's account settings.

---

## Data Retention & Deletion

| Data Category | Retention Period | Deletion Method |
| --- | --- | --- |
| **Local Videos & Clips** | Until deleted by you | Manual deletion or automated quota cleanup |
| **Transcripts** | Tied to source video lifecycle | Automatically deleted when the source video is removed |
| **AI usage and server logs** | Depends on host configuration | Check with the operator |
| **Multi-User Account Data** | Until account removal | Deleted by instance administrator |

Before removing data, check the configured storage paths, database and backups. Removing local files does not remove posts or copies held by providers. On a shared server, contact the operator for help with your account.

---

## Storage Quotas (Multi-User Instances)

Operators can set limits on uploads and storage. Check available space and retention settings before a long recording. Keep a separate copy of any clips you want to keep.

---

## Security Practices

* Protect credentials with host access controls and encrypted storage. Use HTTPS for shared instances and remote services.
* **Network Isolation:** The local server binds to `127.0.0.1` by default and is only exposed externally if explicitly configured.
* Multi-user mode uses salted password hashes and session cookies.
* **Abuse Prevention:** Authentication endpoints apply per-IP and per-user rate limiting alongside strict input sanitization.

---

## Your Privacy Rights

On your own installation, you control local storage. On a shared instance, the operator handles requests involving server data.

| Right | How to Exercise |
| --- | --- |
| **Access** | Review your clips in the Library. Contact the operator about stored account data. |
| **Rectification** | Open a clip and select **Edit copy** to update its title or description. |
| **Erasure** | Request account removal from your operator. Review external copies separately. |
| **Portability** | Select **Download** in the Library to keep the rendered MP4. |
| **Restriction** | Disable AI integrations, external platform connections, and update checks in Settings. |
| **Objection** | ClipGrid performs no automated profiling or behavioral decision-making on your data. |

---

## Children's Privacy

ClipGrid is not intended for or directed at children under the age of 13 (or under 16 in the EU and UK). We do not knowingly collect personal information from children. If you believe a child has submitted personal data through an official channel, please contact us so we can remove it.

---

## International Data Transfers

* Model downloads and update checks can contact services in other countries. The service receives connection information such as the requesting IP address.
* **AI & Cloud Providers:** If you enable external AI providers, transcript text is processed in the server regions configured within your provider account.
* **Social Platforms:** Publishing clips transmits data to the destination platform's servers in accordance with their privacy policies.
* **No Central Infrastructure:** ClipGrid does not operate central cloud servers that store or route user data.

---

## Third-Party Services

We do not sell, rent, or trade your data for advertising or marketing purposes. If you opt into external integrations, data is shared only as follows:

| Service | Purpose | Data Shared | Privacy Policy |
| --- | --- | --- | --- |
| **OpenAI / Anthropic / Azure** | AI clip and text features | Prompt text and selected frames for vision requests | [OpenAI](https://openai.com/policies/privacy-policy) · [Anthropic](https://www.anthropic.com/legal/privacy) · [Azure](https://privacy.microsoft.com/privacystatement) |
| **YouTube / TikTok / Instagram** | Direct video publishing (opt-in) | Video files & metadata | [YouTube](https://policies.google.com/privacy) · [TikTok](https://www.tiktok.com/legal/privacy-policy) · [Instagram](https://privacycenter.instagram.com/policy) |
| **GitHub** | Application update checks (opt-out) | Release request and connection information | [GitHub Privacy Statement](https://docs.github.com/en/site-policy/privacy-policies/github-privacy-statement) |
| **Hugging Face** | Speech model downloads | Model request and connection information | [Hugging Face Privacy Policy](https://huggingface.co/privacy) |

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
| **Integrity & Confidentiality** | The operator controls storage, permissions and transport configuration. |
| **Accountability** | Fully open-source codebase — [inspect and audit the code](https://github.com/Aashish-po/clip-grid) anytime. |

---

## Policy Updates & Contact

### Changes to This Policy

* **Material Updates:** Announced via GitHub release notes and an in-app notification banner.
* **Minor Revisions:** Documented in the commit history of `PRIVACY.md`.
* Continued use of ClipGrid following notice of changes constitutes acceptance of the updated policy.

### Contact & Requests

* Use [GitHub Issues](https://github.com/Aashish-po/clip-grid/issues/new) for general questions. Keep personal information and private recordings out of public issues. Contact your instance operator privately about account data.
* **Security Vulnerabilities:** Report privately via a [GitHub Security Advisory](https://github.com/Aashish-po/clip-grid/security/advisories/new) (refer to `SECURITY.md`).

---

*This Privacy Policy applies exclusively to the official ClipGrid open-source software. If you use a third-party hosted instance of ClipGrid, please review the privacy policy provided by that operator.*
