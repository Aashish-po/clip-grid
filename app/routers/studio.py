"""Support clip editing and previews in Studio.

The editor loads job details, fonts and templates here. Text edits can be
saved separately from visual changes that require a new render.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from fastapi import (
    APIRouter,
    Body,
    HTTPException,
    Request,
)
from fastapi.responses import (
    FileResponse,
)

from app import (
    auth,
    brain,
    ctx,
    hashtags,
    jobs,
    media,
    stages,
    templates,
)
from app.api_contracts import _clip_or_404, _job_or_404
from app.http_helpers import (
    _me,
    _throttle,
)

router = APIRouter()
logger = logging.getLogger(__name__)


def _tpl_err(e: Exception) -> None:
    if isinstance(e, KeyError):
        raise HTTPException(404, "No such style") from e
    if isinstance(e, ValueError):
        raise HTTPException(400, str(e)) from e


@router.get("/api/templates")
def list_templates() -> dict[str, Any]:
    return templates.all_templates()


@router.post("/api/templates")
def create_template(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _throttle(f"template_post:{ctx.uid()}", 60, 600)
    try:
        templates.add(str(body.get("name", "")), body.get("look"))
        jobs.restyle()
        return templates.all_templates()
    except (KeyError, ValueError) as e:
        _tpl_err(e)
        raise


@router.put("/api/templates/{tid}")
def edit_template(tid: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _throttle(f"template_put:{ctx.uid()}", 120, 600)
    try:
        templates.edit(tid, str(body.get("name", "")), body.get("look"))
        jobs.restyle()
        return templates.all_templates()
    except (KeyError, ValueError) as e:
        _tpl_err(e)
        raise


@router.delete("/api/templates/{tid}")
def delete_template(tid: str) -> dict[str, Any]:
    try:
        templates.drop(tid)
        jobs.restyle()
        return templates.all_templates()
    except (KeyError, ValueError) as e:
        _tpl_err(e)
        raise


@router.post("/api/templates/{tid}/default")
def default_template(tid: str) -> dict[str, Any]:
    try:
        return templates.set_default(tid)
    except (KeyError, ValueError) as e:
        _tpl_err(e)
        raise


@router.get("/fonts/{name}")
def template_font(name: str) -> FileResponse:
    allowed = set(templates.FONTS.values())
    if name not in allowed:
        raise HTTPException(404, "No such font")
    path = Path(__file__).resolve().parents[1] / "fonts" / name
    if not path.is_file():
        raise HTTPException(404, "No such font")
    return FileResponse(
        path,
        media_type="font/ttf",
        headers={"Cache-Control": "public, max-age=2592000"},
    )


@router.get("/api/jobs/{jid}")
def get_job(jid: str) -> Any:
    return jobs.public(_job_or_404(jid))


# The look of one clip: its style, layout, captions, big text and trim. Sent by the editor.
# Changing only the post text saves on its own; changing the look makes the clip again.
_LOOK_KEYS = (
    "style",
    "layout",
    "captions",
    "hook",
    "start",
    "end",
    "look",
    "template",
    "aspectRatio",
    "export_mode",
)
_TEXT_KEYS = ("title", "description", "hashtags")


@router.patch("/api/jobs/{jid}/clips/{cid}")
def patch_clip(jid: str, cid: str, body: dict[str, Any]) -> Any:
    job = _job_or_404(jid)
    _clip_or_404(job, cid)
    if not isinstance(body, dict):
        raise HTTPException(400, "Send the changes as a group of settings.")
    look = {k: body[k] for k in _LOOK_KEYS if k in body}
    text = {k: body[k] for k in _TEXT_KEYS if k in body}
    try:
        if text:
            jobs.save_post_text(job, _clip_or_404(job, cid), text)
        if look:
            jobs.request_render(job["id"], cid, look)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return jobs.public(_job_or_404(jid))


def _fallback_post_copy(
    text: str, source_title: str, uploader: str, game: Any
) -> dict[str, Any]:
    """Post copy written without AI (provider unreachable): a title from the first
    spoken sentence, a plain description naming the source, and tags from what was
    actually said and named â€” never just generic filler."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]
    first = sentences[0] if sentences else ""
    title = (first or source_title or "Clip").strip()
    if len(title) > 70:
        title = title[:69].rstrip() + "â€¦"
    intro = ""
    if source_title:
        intro = f'From "{source_title}"'
        if uploader:
            intro += f" by {uploader}"
        intro += ". "
    description = (intro + " ".join(sentences[:2])).strip()
    if len(description) > 300:
        description = description[:297].rsplit(" ", 1)[0].rstrip() + "â€¦"

    # Stored hashtags are bare words (clean_hashtags strips any leading "#").
    tags: list[str] = []
    seen: set[str] = set()

    def add_tag(raw: Any) -> None:
        cleaned = re.sub(r"\W", "", str(raw or ""))[:30]
        if cleaned and cleaned.lower() not in seen:
            tags.append(cleaned)
            seen.add(cleaned.lower())

    for t in hashtags.make(text, source_title, uploader, game, limit=10):
        add_tag(t)
    for w in hashtags.keywords(text, source_title, count=10):
        add_tag(w)
    for t in hashtags.numbered(source_title):
        add_tag(t)
    for t in ("shorts", "clips", "viral", "fyp"):
        if len(tags) >= 8:
            break
        add_tag(t)
    return {"title": title, "description": description, "hashtags": tags[:12]}


@router.post("/api/jobs/{jid}/clips/{cid}/generate-copy")
def generate_copy(jid: str, cid: str) -> dict[str, Any]:
    """Generate rich title, hook, description, transcript, and hashtags via AI and save to the clip."""
    _throttle(f"ai_write:{ctx.uid()}", 20, 60, "Too many AI requests. Wait a moment.")
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)

    text = (
        jobs.spoken_in(job, clip).strip() or str(clip.get("transcript") or "").strip()
    )
    if len(text.split()) < 4:
        has_transcript = bool(
            text
            or job.get("words")
            or clip.get("words")
            or (Path(job["dir"]) / "words.json").is_file()
        )
        if not has_transcript:
            raise HTTPException(503, "Transcript not available")
        raise HTTPException(400, "Too few words in this clip for AI to write about it.")

    game = job.get("game")
    uploader = job.get("uploader") or job.get("creator") or ""
    source_title = job.get("title") or (job.get("source") or {}).get("name") or ""

    prompt = brain._one_prompt(
        "Write compelling social media post metadata for this short clip. "
        "Create an intriguing hook (never 'WAIT FOR IT'), an informative 2-3 sentence description "
        "explaining what happens in the clip, and 10 diverse topic-specific hashtags.",
        text,
        source_title,
        uploader,
        game,
    )

    try:
        out, _model, _tokens = brain.ask_ai(prompt, purpose="Clip: post text")
        raw_item = brain._first(out)
        tidied = brain._tidy(raw_item, 0, 0, game) if raw_item else None
        if not tidied or not (tidied.get("title") or tidied.get("description")):
            tidied = _fallback_post_copy(text, source_title, uploader, game)
    except RuntimeError as e:
        if "not set up" in str(e):
            raise HTTPException(503, "The AI is not set up on this server.") from e
        logger.warning("AI post-copy generation failed (%s); using fallback copy", e)
        tidied = _fallback_post_copy(text, source_title, uploader, game)

    # A generic hook/title is the loudness fallback we are replacing; never save it back.
    if (tidied.get("hook") or "").strip().upper() in {"WAIT FOR IT", "WATCH THIS"} or (
        (tidied.get("title") or "").strip().lower() == "loud moment"
        and not (tidied.get("description") or "").strip()
    ):
        tidied = _fallback_post_copy(text, source_title, uploader, game)

    updates = {
        "title": tidied["title"],
        "hook": tidied.get("hook") or tidied["title"].upper()[:45],
        "description": tidied.get("description", ""),
        "hashtags": tidied.get("hashtags", []),
        "transcript": text,
    }
    try:
        jobs.save_post_text(job, clip, updates)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    return {"ok": True, **updates}


_TEXT_SAVE_KEYS = ("title", "description", "hook", "hashtags", "transcript")


@router.post("/api/jobs/{jid}/clips/{cid}/text")
@router.patch("/api/jobs/{jid}/clips/{cid}/text")
def save_clip_text(
    jid: str, cid: str, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    """Save manually entered hook/title/description/hashtags for a clip.

    No AI call and no transcript/word-count requirement, so short or
    music-heavy clips that generate-copy rejects (400/503) can still be
    given copy by hand. Saves to the clip and its sidecar .json without
    re-rendering the video.
    """
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)
    if not isinstance(body, dict):
        raise HTTPException(400, "Send the changes as a group of settings.")
    changes = {k: body[k] for k in _TEXT_SAVE_KEYS if k in body}
    if not changes:
        raise HTTPException(
            400,
            "Send at least one of title, description, hook, hashtags, transcript.",
        )
    try:
        jobs.save_post_text(job, clip, changes)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {
        "ok": True,
        "title": clip.get("title"),
        "hook": clip.get("hook"),
        "description": clip.get("description"),
        "hashtags": clip.get("hashtags"),
        "transcript": clip.get("transcript"),
    }


@router.patch("/api/jobs/{jid}/transcript")
def edit_transcript(jid: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Edit the master transcript once; overlapping clips are marked for a caption re-render."""
    _throttle(
        f"transcript_edit:{ctx.uid()}",
        20,
        60,
        "Too many transcript edits. Wait a moment.",
    )
    job = _job_or_404(jid)
    if not isinstance(body, dict):
        raise HTTPException(400, "Send the changes as a group of settings.")
    try:
        return jobs.edit_transcript(job, body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/api/jobs/{jid}/clips/{cid}/captions")
def clip_captions(jid: str, cid: str) -> dict[str, Any]:
    """Words on screen for this clip, resolved from the master transcript: preview without a render."""
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)
    words = jobs.clip_captions(job, clip)
    return {
        "ok": True,
        "words": words,
        "dirty": bool(clip.get("captions_dirty")),
        "text": " ".join(str(w.get("w", "")) for w in words),
    }


@router.post("/api/jobs/{jid}/clips/sync-renders")
def sync_renders(jid: str) -> dict[str, Any]:
    """Make again only the clips whose captions are out of date with the master transcript."""
    _throttle(
        f"sync_renders:{ctx.uid()}", 10, 60, "Too many re-renders. Wait a moment."
    )
    job = _job_or_404(jid)
    dirty = [
        c["id"]
        for c in job["clips"]
        if c.get("captions_dirty") and c.get("status") not in ("queued", "rendering")
    ]
    for cid in dirty:
        jobs.request_render(jid, cid, {})
    return {"ok": True, "queued": dirty}


@router.get("/api/jobs/{jid}/stages")
def get_job_stages(jid: str) -> dict[str, Any]:
    job = _job_or_404(jid)
    return stages.load(jobs.job_dir(job["id"]))


@router.delete("/api/jobs/{jid}/stages")
def clear_job_stages(jid: str, stage: str | None = None) -> dict[str, Any]:
    job = _job_or_404(jid)
    stages.forget(jobs.job_dir(job["id"]), stage)
    ctx.bump()
    return {"ok": True}


@router.get("/api/preview")
def link_preview(request: Request, url: str = "") -> Any:
    url = url.strip()[:500]
    if not media.site_allowed(url):
        raise HTTPException(400, "Paste a full link to a supported video.")
    me_user = _me(request)
    if not me_user:
        raise HTTPException(401, "Please sign in.")
    try:
        auth.throttle(f"preview:{me_user.id}", 12, 60)
    except auth.AuthError as e:
        raise HTTPException(429, "Too many links at once.") from e
    try:
        return media.preview(url)
    except media.YouTubeBlocked as e:
        raise HTTPException(503, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(422, "Couldn't open that video.") from e
