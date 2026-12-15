"""Serve public policies and legal information.

Direct links open the appropriate page, while the legal API supplies the
requested document to the frontend.
"""

from __future__ import annotations

from typing import Any

from fastapi import (
    APIRouter,
    HTTPException,
    Request,
)
from fastapi.responses import (
    Response,
)

from app import (
    config,
)
from app.spa import _spa_fallback

router = APIRouter()


LEGAL = {
    "privacy": (
        "Privacy Policy",
        "How ClipGrid collects, uses and protects your data.",
    ),
    "terms": ("Terms of Service", "The terms for using ClipGrid."),
    "acceptable-use": ("Acceptable Use Policy", "What you may do with ClipGrid."),
    "cookie": ("Cookie Policy", "Your browsing cookies on ClipGrid."),
    "dmca": ("DMCA Notice", "Notice under the Digital Millennium Copyright Act."),
    "data-deletion": ("Data Deletion Request", "How to request deletion of your data."),
}


@router.get("/privacy")
@router.get("/terms")
@router.get("/acceptable-use")
def legal_page(request: Request) -> Response:
    return _spa_fallback(request, shared=True)


@router.get("/cookie")
def cookie_page(request: Request) -> Response:
    return _spa_fallback(request, shared=True)


@router.get("/dmca")
def dmca_page(request: Request) -> Response:
    return _spa_fallback(request, shared=True)


@router.get("/data-deletion")
def data_deletion_page(request: Request) -> Response:
    return _spa_fallback(request, shared=True)


@router.get("/api/legal/{page}")
def legal_meta(page: str) -> dict[str, Any]:
    import html as _h

    if page not in LEGAL:
        raise HTTPException(404)
    title, desc = LEGAL[page]
    contact = config.CONTACT_EMAIL
    who = (
        f'<a href="mailto:{_h.escape(contact)}">{_h.escape(contact)}</a>'
        if contact
        else "the contact details on our website"
    )
    return {
        "page": page,
        "title": title,
        "desc": desc,
        "contact": who,
        "site": _h.escape(config.PUBLIC_URL),
        "name": _h.escape(config.LEGAL_NAME or "ClipGrid"),
        "law": (
            f"the laws of {_h.escape(config.LEGAL_COUNTRY)}"
            if config.LEGAL_COUNTRY
            else "the laws of the country where ClipGrid's operator is established"
        ),
    }
