# Public API Versioning & Deprecation Policy

ClipGrid's public REST API uses explicit URL-prefix versioning so clients can upgrade on their own schedule without unexpected breaking changes.

## Current Version

| Prefix | Status | Configuration |
| --- | --- | --- |
| `/api/v1` | Active (opt-in) | `CLIPGRID_API=1`, prefix overridable via `CLIPGRID_API_V1_PREFIX` |

When `CLIPGRID_API=0` (the default), the `/api/v1` router is not mounted.

## OpenAPI Schema & Interactive Docs

API documentation routes are disabled by default so production instances do not expose their schema unless explicitly opted in.

| Environment Variable | Default | Effect |
| --- | --- | --- |
| `CLIPGRID_API_DOCS` | `0` | `0` disables `/api/v1/openapi.json`, `/api/v1/docs`, and `/api/v1/redoc` (returns `404`). `1` enables them. |

When `CLIPGRID_API_DOCS=1`:

- OpenAPI 3.x JSON schema: `GET /api/v1/openapi.json`
- Swagger UI: `GET /api/v1/docs`
- ReDoc: `GET /api/v1/redoc`

> **Note on CSP:** ClipGrid's global `Content-Security-Policy` intentionally stays strict and does not allow third-party CDN scripts. Prefer consuming `/api/v1/openapi.json` directly or loading it in your own API client / docs viewer.

CI exports the OpenAPI schema with `CLIPGRID_API=1 CLIPGRID_API_DOCS=1` and uploads `api/openapi.json` as the `openapi-spec` workflow artifact.

## Compatibility Policy

### Non-breaking changes (may ship within `v1`)

- Adding new endpoints or optional query/request fields
- Adding new response fields (clients must ignore unknown fields)
- Adding new optional enum values or error `code` values
- Relaxing request validation or increasing rate limits

### Breaking changes (require a new major version, e.g. `/api/v2`)

- Removing or renaming an endpoint, field, or query parameter
- Changing a field's type or meaning
- Tightening required fields or making an optional field required
- Changing authentication requirements or error envelope shape (`{"error": {"code": ..., "message": ...}}`)

## Deprecation Headers & Timeline

Deprecated `/api/v1` routes emit standard HTTP deprecation headers implemented by `app.api.v1.DeprecationMiddleware`:

```http
Deprecation: true
Sunset: Wed, 30 Jun 2027 00:00:00 GMT
```

When a direct replacement exists, a `Link` header may also be included pointing to the successor route (`rel="successor-version"`).

- **Deprecation notice:** At least **90 days** before a route is removed, it is registered in `DEPRECATED_ROUTES` in `app/api/v1/__init__.py` (or marked `deprecated=True` on the FastAPI route) with its `Sunset` date formatted as an HTTP-date (RFC 7231 / IMF-fixdate).
- **Sunset date:** After the `Sunset` date passes, the route may be removed in the next release or major API version.
- **Automated checks:** `tests/test_api_docs.py` verifies both the `CLIPGRID_API_DOCS` gating and the `Deprecation: true` / `Sunset` response headers.

## Legacy Internal Routes

Routes under `/api/*` (outside `/api/v1/*`) are internal endpoints used by the ClipGrid web UI and are not part of the versioned public API stability guarantee.
