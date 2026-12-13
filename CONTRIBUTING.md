# Contributing to ClipGrid

Welcome to ClipGrid! ClipGrid is a local-first AI clip generator designed to transform long-form videos and live streams into captioned 9:16 vertical shorts with automated, policy-controlled publishing.

We appreciate your interest in contributing. Follow the guidelines below to set up your environment and submit changes.

---

## Ways to Contribute

* **Bug Reports:** If you encounter an error or unexpected behavior, open a [GitHub Issue](https://github.com/Aashish-po/clip-grid/issues) with clear steps to reproduce the problem, expected vs. actual behavior, and environment details.
* **Pull Requests:** Looking to add a feature, improve speech-to-text/captioning, or optimize FFmpeg and pipeline performance? Fork the repository and submit a pull request.
* **Feature Requests & Feedback:** Have ideas to streamline the workflow? Open an issue or start a discussion to share your suggestions before writing code for major features.

---

## Development Setup

1. **Clone the repository:**

```bash
git clone https://github.com/Aashish-po/clip-grid.git
cd clip-grid

```

*(Note: On Windows, cloning to a short root path like `C:/clipgrid` is recommended to avoid path-length issues.)*
2. **Run the setup script:**

```bash
bash scripts/setup.sh

```

### Start the backend

```bash
source .venv/bin/activate  # In Windows Git Bash use .venv/Scripts/activate
python -m app.server

```

### Start Vite in a second terminal

```bash
cd ui
npm ci
npm run dev

```

---

## Update the documentation site

Edit the original Markdown for repository pages or the corresponding `handbook/*.inc` fragment for a creator guide. The page list and home page live in `scripts/build_handbook.py`. The shared styles live in `handbook/site.css`.

From the project root, install the documentation dependency with `python -m pip install markdown-it-py==4.3.0`. Run `python scripts/build_handbook.py` to regenerate `index.html` and `handbook/*.html`. Open `index.html` directly to preview the result. Include the generated pages with your changes. Run `python scripts/build_handbook.py --check` to check for stale pages and broken local links.

## Git & Code Conventions

### Branch Naming

Create a new branch from `main` using one of the following prefixes:

* `feat/<short-description>` — New features or enhancements
* `fix/<short-description>` — Bug fixes
* `docs/<short-description>` — Documentation updates
* `chore/<short-description>` — Maintenance, dependency updates, or tooling

### Commit Messages

Follow the [Conventional Commits](https://www.conventionalcommits.org/) specification:

* `feat:` — New user-facing feature
* `fix:` — Bug fix
* `docs:` — Documentation-only changes
* `refactor:` — Code restructuring without changing behavior
* `test:` — Adding or updating tests
* `chore:` — Build scripts, config, or routine maintenance

---

## Running Tests

Before submitting a pull request, ensure both the backend test suite and frontend checks pass locally:

* **Backend Tests:**

```bash
python tests/run.py

```

* **Frontend Lint & Build:**

```bash
cd ui && npm run lint && npm run build

```

---

## Pull Request Checklist

Please verify that your PR meets all of the following criteria before requesting a review:

* [ ] **Tests Pass:** All backend tests (`python tests/run.py`) run cleanly without regressions.
* [ ] **Frontend Builds:** The UI passes linting and builds without errors (`npm run lint && npm run build`).
* [ ] **No Secrets Committed:** No API keys, tokens, `.env` files, or credentials are included in the diff.
* [ ] **Input Sanitization:** All untrusted text is sanitized using the `brain` helper functions.
* [ ] **State Synchronization:** Any UI state mutations properly invoke `ctx.bump()`.
* [ ] **User Identity Handling:** User context and permissions use `ctx.uid()` and `ctx.as_user(...)`.
* [ ] **Brand Compliance:** No unauthorized trademarked assets are added (see `TRADEMARK.md` if applicable).
