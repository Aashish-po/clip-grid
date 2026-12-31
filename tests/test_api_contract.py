"""Contract fixtures for the /api/v1 response shapes.

Each fixture captures a representative response for a v1 route with volatile
fields normalised (timestamps, ids) so a refactor that changes the contract
fails loudly instead of drifting silently.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config, db
from app.api import errors, keys
from app.api.v1 import router as v1_router

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "api"


def _norm(value: Any) -> Any:
    """Normalise volatile fields (ids, timestamps) for byte-stable comparison."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in (
                "created",
                "created_at",
                "scheduled_at",
                "last_used_at",
                "requests_reset_at",
                "credits_reset_at",
            ) or k.endswith("_reset_at"):
                out[k] = "<ts>" if v else None
            elif k in ("job_id", "id", "secret", "prefix") and isinstance(v, str):
                out[k] = f"<{k}>"
            else:
                out[k] = _norm(v)
        return out
    if isinstance(value, list):
        return [_norm(v) for v in value]
    return value


@pytest.fixture
def contract_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("CLIPGRID_API_KEY_PEPPER", "test-pepper-value-32-chars-long!!!")
    monkeypatch.setattr(config, "API_V1_PREFIX", "/api/v1")
    monkeypatch.setattr(config, "API_RATE_PER_MIN", 0)
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'c.db'}", future=True)
    monkeypatch.setattr(db, "engine", engine)
    db.init()

    app = FastAPI()
    app.add_exception_handler(errors.ApiError, errors.api_error_handler)
    app.include_router(v1_router)
    client = TestClient(app)
    client.headers["Authorization"] = (
        f"Bearer {keys.create('u_contract1', 'c', ['read'])['secret']}"
    )
    return client


def _capture(client: TestClient) -> dict[str, Any]:
    return {
        "list_jobs": _norm(client.get("/api/v1/jobs").json()),
        "list_creators": _norm(client.get("/api/v1/creators").json()),
        "list_templates": _norm(client.get("/api/v1/templates").json()),
        "usage": _norm(client.get("/api/v1/usage").json()),
    }


def test_contract_fixtures_match(contract_client: TestClient) -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    path = FIXTURES / "v1_contract.json"
    got = _capture(contract_client)
    if not path.exists():
        path.write_text(json.dumps(got, indent=2), encoding="utf-8")
    expected = json.loads(path.read_text(encoding="utf-8"))
    assert got == expected
