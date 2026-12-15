"""Handle administration of the ClipGrid installation.

The admin panel uses these routes to manage users, storage settings and
locally installed speech models.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import (
    APIRouter,
    Body,
    HTTPException,
    Request,
)
from fastapi.responses import (
    Response,
)

from app import (
    account,
    auth,
    db,
    safe,
    transcribe,
)
from app import admin as admins
from app.http_helpers import (
    _admin,
    _on_this_computer,
)
from app.spa import _spa_fallback

router = APIRouter()


@router.get("/admin")
@router.get("/admin/{rest:path}")
def admin_page(request: Request, rest: str = "") -> Response:
    _admin(request)
    return _spa_fallback(request, shared=False)


def _uid_ok(uid: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_]{6,40}", uid):
        raise HTTPException(404)
    return uid


@router.get("/api/admin/overview")
def admin_overview(request: Request) -> dict[str, Any]:
    _admin(request)
    try:
        res: dict[str, Any] = admins.overview()
        return res
    except Exception as e:
        raise HTTPException(500, str(e)) from e


@router.get("/api/admin/users/{uid}")
def admin_user(request: Request, uid: str) -> dict[str, Any]:
    _admin(request)
    try:
        res: dict[str, Any] = admins.user_detail(_uid_ok(uid))
        return res
    except admins.Refused as e:
        raise HTTPException(e.status, str(e)) from e


@router.post("/api/admin/users/{uid}/disabled")
def admin_disable(
    request: Request, uid: str, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    me_ = _admin(request)
    disabled = body.get("disabled")
    if not isinstance(disabled, bool):
        raise HTTPException(400, "disabled must be true or false")
    try:
        res: dict[str, Any] = admins.set_disabled(me_, _uid_ok(uid), disabled)
        return res
    except admins.Refused as e:
        raise HTTPException(e.status, str(e)) from e


@router.post("/api/admin/users/{uid}/delete")
def admin_delete_user(
    request: Request, uid: str, body: dict[str, Any] = Body(...)
) -> dict[str, bool]:
    me_ = _admin(request)
    target = auth.get_user(_uid_ok(uid))
    if not target:
        raise HTTPException(404, "No such account")
    if target.id == me_.id:
        raise HTTPException(400, "You can't delete your own account from here.")
    if str(body.get("confirm") or "").strip().lower() != target.email.lower():
        raise HTTPException(400, "Type the account's email address exactly to confirm.")
    try:
        account.delete_account(target.id)
    except account.Busy as e:
        raise HTTPException(409, str(e)) from e
    with db.engine.begin() as c:
        admins._log(c, me_.id, "delete", target.id, "account deleted")
    return {"ok": True}


# ================================================================ storage


@router.get("/api/storage")
def get_storage(request: Request) -> dict[str, Any]:
    from app import storage

    _admin(request)
    res: dict[str, Any] = storage.info(_on_this_computer(request))
    return res


@router.put("/api/storage")
def update_storage(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    from app import storage

    _admin(request)
    if "cancel" in body:
        storage.cancel_change()
        res: dict[str, Any] = storage.info(_on_this_computer(request))
        return res
    if "path" in body:
        try:
            storage.change(str(body["path"]), move=bool(body.get("move", True)))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    res = storage.info(_on_this_computer(request))
    return res


@router.post("/api/storage/open")
def open_storage(request: Request) -> dict[str, bool]:
    from app import storage

    _admin(request)
    if not _on_this_computer(request):
        raise HTTPException(
            400, "The folder can only be opened on the computer ClipGrid runs on."
        )
    try:
        storage.open_folder()
    except OSError as e:
        raise HTTPException(
            500, "Couldn't open the folder: " + safe.friendly(e, 200)
        ) from e
    return {"ok": True}


# ================================================================ speech models


@router.get("/api/speech")
def get_speech(request: Request) -> dict[str, Any]:
    _admin(request)
    from app import fetch_model

    return {
        "models": [
            {"lang": k, "state": fetch_model.status(k), "size_mb": m[3]}
            for k, m in fetch_model.MODELS.items()
        ]
    }


@router.post("/api/speech/{lang}")
def install_speech(request: Request, lang: str) -> dict[str, Any]:
    _admin(request)
    from app import fetch_model

    if lang not in fetch_model.MODELS:
        raise HTTPException(400, "Unknown language")
    fetch_model.ensure(lang)
    return {"state": fetch_model.status(lang)}


@router.delete("/api/speech/{lang}")
def uninstall_speech(request: Request, lang: str) -> dict[str, Any]:
    _admin(request)
    from app import fetch_model

    if lang not in fetch_model.MODELS:
        raise HTTPException(404, "Unknown language")
    if lang == fetch_model.DEFAULT:
        raise HTTPException(400, "The default language model cannot be removed.")
    if not transcribe.unload(lang):
        raise HTTPException(
            409, "This model is in use right now. Try again when it is free."
        )
    fetch_model.uninstall(lang)
    return {"state": fetch_model.status(lang)}
