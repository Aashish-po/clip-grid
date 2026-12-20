# Claims & evidence register

Every public numeric claim about ClipGrid gets a row here with its evidence and method.
A claim with no evidence row is deleted from the README .
`tests/test_claims_register.py` enforces that cited evidence files exist.

| Claim | Value | Evidence | Method | Date | Owner |
| --- | --- | --- | --- | --- | --- |
| Supported game titles | 23 supported game titles | app/games.py | `len(GAMES)`, pinned by tests/test_docs_consistency.py | 2026-12-20 | — |
| Supported speech languages | 5 languages (en, ar, hi, ur, ne) | app/fetch_model.py | `len(MODELS)` | 2026-12-20 | — |
| Caption styles | 3 (bounce, hype, clean) | app/render.py | `len(STYLES)`, pinned by tests/test_docs_consistency.py | 2026-12-20 | — |
| Vertical layouts | 8 | app/render.py | `len(LAYOUTS)`, pinned by tests/test_docs_consistency.py | 2026-12-20 | — |
| AI providers | 20 | app/ai.py | `len(PROVIDERS)` | 2026-12-20 | — |
| Clip boundary accuracy | _pending_ | tests/eval/report.json | UN-02 harness | — | ML |
| Render time per minute of source | _pending_ | scripts/bench_render.py | CI benchmark | — | Media |
| Active-speaker accuracy | _pending_ | tests/fixtures/speaker-labels.json | RF-16 human review | — | CV |
| Multimodal recall delta | _pending_ | tests/eval/golden-set.json | UN-02 harness | — | ML |

Rows marked _pending_ are claims we may make only once the evidence exists. Until then
the README must not state them.
