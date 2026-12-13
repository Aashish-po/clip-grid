# ClipGrid frontend

The web app uses React, React Router, TypeScript, Vite, and Tailwind. The Python backend serves the production build. See the [UI audit report](<../docs/UI_AUDIT_REPORT.md>) for file cleanup recommendations, page consolidation options, and current integration gaps.

## Development and build

Run these commands from this directory with a current Node.js LTS release and npm:

```powershell
npm ci
npm run dev
```

The development proxy in [Vite configuration](<vite.config.ts>) forwards `/api`, `/media`, `/fonts`, and `/oauth` to `http://127.0.0.1:8090` by default. Set the target to match an isolated backend when needed:

```powershell
$env:CLIPGRID_DEV_TARGET='http://127.0.0.1:8766'
npm run dev
```

Build the web app before starting the production backend:

```powershell
npm run lint
npm run build
```

The output is generated in `dist/`. The backend chooses its UI directory at startup, so restart it after the first build if it was running with the unbuilt fallback. Open `/app` on the backend URL for the application. `npm run preview` serves the build for static inspection; use the backend URL to exercise API features.

## Page routes

[App](<src/App.tsx>) defines routes and lazy-loads each active page. [Layout](<src/components/Layout.tsx>) supplies the sidebar and a keyboard skip link. [PageBoundary](<src/components/PageBoundary.tsx>) announces loading and offers recovery when a page fails.

| Destination | URL | Access |
| --- | --- | --- |
| Dashboard | `/app` | Sidebar |
| Inbox | `/app/inbox` | Sidebar |
| Library | `/app/library` | Sidebar |
| Live Console | `/app/live-console?streamId=<id>` | Sidebar; recording context in query |
| Live now | `/app/discover` | Sidebar when discovery is enabled |
| Campaigns | `/app/campaigns` | Sidebar when campaigns are enabled |
| Editor & Styles | `/app/studio?job=<id>` | One sidebar destination; Clip editor and Saved styles tabs |
| Saved styles | `/app/studio?tab=styles` | Tab inside Editor; can be used without a clip |
| Scheduler / calendar | `/app/autopilot` | Sidebar |
| Settings | `/app/settings` | Sidebar |
| Admin | `/admin` | Account menu; backend authorization applies |
| Sign in / registration / reset | `/login`, `/signup`, `/reset` | Public account routes; reset also accepts `?token=` |
| Sign out | `/logout` | Account menu; logout action and redirect |
| Policies | `/privacy`, `/terms`, `/acceptable-use` | Shared legal renderer |
| Entry | `/` | Redirects to the app |
| Unknown route | Other client paths | Not-found page; app paths retain the shell |

Compatibility routes preserve existing links:

- `/app/dashboard` redirects to `/app`, retaining query and hash.
- `/app/live` redirects to `/app/live-console`, retaining query and hash.
- `/app/scheduler` redirects to `/app/autopilot`, retaining query and hash.
- `/app/settings/apps` redirects to `/app/settings#apps-title`, retaining OAuth result query parameters.
- `/app/styles` redirects to `/app/studio?tab=styles`, retaining other query parameters and the hash.

There are 20 page modules and 19 routed modules, including the Styles compatibility redirect. The standalone Styles designer now lives in [StyleLibrary](<src/components/StyleLibrary.tsx>) within Editor. Clip/style drafts survive tab switches; Save style changes the library, and Apply style to clip followed by Update video renders the selected clip. [Scheduler prototype](<src/pages/Scheduler.tsx>) is intentionally unrouted: schedules exist only in component memory. The calendar at `/app/autopilot` is a different workflow. Turning the prototype into a production page requires persistence and real ingestion behavior.

In default local mode, the backend redirects account pages to the app. Multi-user mode uses `CLIPGRID_ACCOUNTS=1`; the backend remains responsible for authentication, ownership, and admin permissions.

## Browser route checks

After a build:

```powershell
npm run test:routes
```

The [browser smoke script](<scripts/smoke-routes.mjs>) needs an installed Chromium browser and a Node runtime with the global WebSocket API. It discovers common Edge, Chrome, and Chromium locations. To choose a browser explicitly:

```powershell
$env:CHROMIUM_PATH='C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
npm run test:routes
```

It opens a temporary local fixture server and a disposable browser profile, then closes them. It does not use the normal browser profile or application data. It checks:

- Every active page module, both password-reset modes, and all policy URLs.
- Compatibility redirects and query/hash preservation.
- Every enabled sidebar destination and the persistent app shell.
- Keyboard access to main content and a page opened from the mobile drawer.
- Slow and failed page chunks, error recovery, and the unavailable calendar API.
- Page-file inventory: adding a page without a browser case or an explicit unrouted exception fails the check.
- Merged Editor/Styles: load/retry, persistent drafts, style create/edit/default/delete, keyboard tabs, and explicit style application to a clip.

Set `UI_SMOKE_SCREENSHOTS` to a local output directory to retain desktop, mobile, and page-error screenshots. API fixtures verify rendering and navigation; real publishing, clip rendering, scheduling, OAuth, template mutations, and authorization need integration checks against an isolated backend.

Run the repository backend suite from the repository root with `python tests/run.py`. The latest audit records its existing failures; a passing route smoke run does not override those failures.

## File and asset ownership

| Area | Purpose |
| --- | --- |
| [Entry HTML](<index.html>) and [React entry](<src/main.tsx>) | Active Vite entry and global style imports |
| `src/pages/` | Route-level components; keep heavy pages lazy-loaded |
| `src/components/` | Shared controls, layout, previews, and page boundaries |
| `src/lib/` | Typed API clients, clip/look helpers, theme, and polling |
| `src/styles/` | Design tokens, layout rules, shared controls, and page styling |
| `src/assets/` | Imported assets; Vite emits fingerprinted files under `/assets/` |
| `public/assets/`, `public/brand/` | Stable public files copied into the build; backend routes expose these prefixes |
| `public/` root files | Copied by Vite, but an external static host and the Python backend may expose different URL sets |
| [Legacy landing HTML](<landing.html>) and `assets/index-*.js` / `assets/index-*.css` | Old entry/bundles; retirement requires checking packaging and fallback consumers |
| `brand/` | Contains the favicon used directly by desktop shortcut creation |
| `dist/`, `node_modules/`, `*.tsbuildinfo` | Generated or installed outputs, ignored by Git |

The Python server explicitly serves `/assets/{name}` and `/brand/{name}`; a file copied to the build root is not automatically a supported public URL. The current favicon is rewritten by Vite into a supported fingerprinted asset. Review example hostnames and social-image URLs in metadata before release.

## Maintenance tools

- [Token checker](<scripts/check-tokens.mjs>): run `node scripts/check-tokens.mjs` from this directory to inspect arbitrary hex color utilities. It is an extra check, separate from `npm run lint`.
- [Token migration script](<scripts/tokenize.mjs>): rewrites source files. Review its platform-dependent path handling and intended replacements before using it; it is not part of the normal build.

Keep new styles aligned with existing tokens. Prefer shared controls over a second implementation of the same page header, empty state, or clip action. The audit recommends combining Inbox and Library only after their API contracts and clip identities are corrected.
