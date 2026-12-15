"""Check the metadata for public legal documents.

Run the same assertions for each supported page slug.
"""

import pytest


@pytest.mark.parametrize(
    "slug", ["terms", "privacy", "acceptable-use", "cookie", "dmca", "data-deletion"]
)
def test_legal_metadata(page_client, slug):
    assert page_client.get("/" + slug).status_code == 200
    meta = page_client.get("/api/legal/" + slug).json()
    assert meta["page"] == slug and meta["title"] and meta["desc"]
