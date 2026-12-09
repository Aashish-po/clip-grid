# Security Policy

ClipGrid takes the security of our local-first software and self-hosted deployments seriously. We appreciate the security community's efforts in responsibly disclosing vulnerabilities.

---

## Supported Versions

Security patches are applied to the `main` branch and the most recent active minor release series. Older versions and pre-release tags do not receive backported security updates.

| Version | Supported |
| --- | --- |
| `1.0.x` | Supported |
| `0.9.x` | Supported |
| `< 0.9` | Unsupported |

---

## Reporting a Vulnerability

Please **do not** disclose security vulnerabilities through public GitHub issues, pull requests, or discussions.

### Submission Channels

1. **GitHub Security Advisories (Preferred):** Navigate to the **Security** tab of the [ClipGrid repository](https://github.com/Aashish-po/clip-grid/security/advisories/new) and select **Report a vulnerability** to submit your findings privately.
2. **Direct Email:** If you are unable to use GitHub's private reporting flow, email `security@clipgrid.example.com` with the subject line `[SECURITY] <brief summary>`.

### What to Include in Your Report

To help us triage and reproduce the issue quickly, please provide:

* **Affected Surface:** Specific module, route, or component (e.g., authentication flows, upload/media processing endpoints, `ffmpeg`/`yt-dlp` command execution, or OAuth token storage).
* **Reproduction Steps:** Clear step-by-step instructions, a proof-of-concept script or HTTP request, and relevant logs or screenshots.
* **Security Impact:** Assessment of what an attacker could achieve (e.g., unauthorized cross-user media access, authentication bypass, SSRF, path traversal, or remote code execution).

---

## Response & Disclosure Process

| Milestone | Target SLA | Details |
| --- | --- | --- |
| **Initial Acknowledgment** | Within **48 hours** | Confirmation that your report has been received. |
| **Triage & Assessment** | Within **5 business days** | Severity evaluation and reproduction verification. |
| **Ongoing Updates** | At least every **7 days** | Regular status updates until a fix is shipped or closed. |

* **Accepted Reports:** We will verify the vulnerability, develop and test a patch, coordinate a public disclosure timeline with you once the release is published, and credit your contribution in the release notes (unless you request anonymity).
* **Declined Reports:** If a report falls outside our threat model, is non-exploitable, or reflects intended behavior, we will provide a clear technical explanation.

---

## Scope & Safe Harbor

### In Scope

* Authentication, session cookies, and multi-user access controls (`/auth/`, `/app`, `/reset`)
* Backend API routes (`/api/`) and media ingestion/rendering pipelines (`/media/`)
* Cross-site scripting (XSS), CSRF, Server-Side Request Forgery (SSRF), SQL injection, shell/command injection (e.g., via `ffmpeg` or `yt-dlp` arguments), path traversal, and credential/secret exposure

### Out of Scope

* Denial-of-Service (DoS/DDoS) attacks or automated high-volume stress testing
* Missing rate limits or best-practice HTTP security headers without a demonstrable exploit
* Vulnerabilities in upstream dependencies that cannot be exploited within ClipGrid
* Social engineering, phishing, or physical attacks against maintainers or infrastructure

### Research Guidelines

We support good-faith security research conducted under these rules:

* Test exclusively against your own local instance, test accounts, and personal media files.
* Never access, modify, or exfiltrate data belonging to other users on shared instances.
* Avoid any testing that degrades service availability or corrupts shared state.
