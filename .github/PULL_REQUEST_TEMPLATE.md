# Summary

<!-- Briefly describe what this pull request changes and the problem it solves. -->

- **Closes:** #<!-- issue number -->

---

## Type of Change

<!-- Mark all applicable boxes with an [x] -->

- [ ] `feat:` New feature or enhancement
- [ ] `fix:` Bug fix
- [ ] `docs:` Documentation update
- [ ] `refactor:` Code restructuring (no functional or API changes)
- [ ] `test:` Adding or updating tests
- [ ] `chore:` Maintenance, dependencies, CI/CD, or build updates

---

## Technical Changes

<!-- Outline the key changes made across the codebase -->

- **Backend (`app/`):**
- **Frontend (`ui/`):**
- **Pipeline / FFmpeg / AI:**

---

## Verification & Testing

<!-- Detail how you verified these changes locally -->

- [ ] **Backend tests:** `python tests/run.py` passes with zero regressions
- [ ] **Frontend checks:** `cd ui && npm run lint && npm run build` completes without errors or warnings
- [ ] **Local runtime test:** Verified end-to-end behavior in a local ClipGrid instance

### Test Notes / Environment
<!-- Optional: Note OS, Python/Node version, GPU/CPU setup, or specific edge cases tested -->

---

## Visual Preview (UI / Captioning / Rendering Changes)

<!-- Remove this section if the PR contains no visual or output changes -->

| Before | After |
| :---: | :---: |
| <!-- Screenshot / GIF --> | <!-- Screenshot / GIF --> |

---

## Pre-Merge Checklist

Please confirm all items below before requesting a review:

### Git & Hygiene

- [ ] Branch name follows `feat/<short>`, `fix/<short>`, `docs/<short>`, or `chore/<short>`.
- [ ] Commit messages adhere to [Conventional Commits](https://www.conventionalcommits.org/).
- [ ] Diff is clean—no secrets, API keys, `.env` files, or unrelated formatting noise.
- [ ] No unauthorized trademarked assets or brand files were added (see Trademark Policy).

### Architecture & Security

- [ ] All untrusted input text is sanitized using the `brain` helper functions.
- [ ] UI state mutations properly trigger `ctx.bump()`.
- [ ] User identity and scoping rely strictly on `ctx.uid()` and `ctx.as_user(...)`.
- [ ] Documentation or inline comments are updated to reflect any changed behavior.
