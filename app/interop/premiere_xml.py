"""Premiere Pro / Final Cut Pro 7 XML exporter .

Delegates format generation to OpenTimelineIO's ``fcp_xml`` adapter and applies
minimal ClipGrid fixups (media path normalization and handle metadata) so the
XML remains thin and owned by OTIO rather than reimplementing FCP7 XML.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as DefusedET  # type: ignore[import-untyped]

from app.interop import otio_doc
from app.interop.path_guard import resolve_within

logger = logging.getLogger(__name__)

_ADAPTER_CANDIDATES = ("fcp_xml",)


class AdapterUnavailableError(RuntimeError):
    """Raised when the OTIO FCP7 XML adapter is not registered."""


def _pick_adapter(otio: Any) -> str:
    names = set(otio.adapters.available_adapter_names())
    for candidate in _ADAPTER_CANDIDATES:
        if candidate in names:
            return candidate
    raise AdapterUnavailableError(
        f"OTIO FCP7 XML adapter not available (tried {_ADAPTER_CANDIDATES}; "
        f"installed: {sorted(names)})."
    )


def apply_premiere_fixups(
    xml_text: str,
    *,
    media_url: str = "",
    handles: list[dict[str, float]] | None = None,
) -> str:
    """Validate XML well-formedness and apply minimal ClipGrid FCP7 XML fixups."""
    parsed = DefusedET.fromstring(xml_text)
    root = ET.fromstring(ET.tostring(parsed, encoding="unicode"))  # nosec B314
    if media_url:
        for pathurl in root.iter("pathurl"):
            pathurl.text = media_url
    if handles:
        seq = root.find(".//sequence")
        if seq is not None:
            comment = ET.Comment(
                f" clipgrid handles: {len(handles)} clip(s); "
                f"head={handles[0].get('head', 0):.3f}s tail={handles[0].get('tail', 0):.3f}s "
            )
            seq.insert(0, comment)
    return str(ET.tostring(root, encoding="unicode", xml_declaration=True))


def export_premiere_xml(
    doc: Any,
    out_path: Path | str,
    *,
    media_url: str = "",
    handles: list[dict[str, float]] | None = None,
    allowed_root: Path | None = None,
) -> Path:
    """Write *doc* to Premiere-compatible FCP7 XML with ClipGrid fixups."""
    otio = otio_doc.require_otio()
    adapter = _pick_adapter(otio)
    dest = Path(out_path)
    if allowed_root is not None:
        dest = resolve_within(allowed_root, dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = otio.adapters.write_to_string(doc, adapter_name=adapter)
    fixed = apply_premiere_fixups(raw, media_url=media_url, handles=handles)
    dest.write_text(fixed, encoding="utf-8")
    return dest
