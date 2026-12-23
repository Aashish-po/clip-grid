"""Speaker-coloured captions: stable palette assignment and ASS style emission."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

PALETTE_MAX = 4


def hex_to_bgr(colour: str) -> str:
    """Convert a 6-hex RGB colour into ASS's &HBBGGRR ordering."""
    value = colour.strip().upper().lstrip("#")
    if len(value) != 6 or any(c not in "0123456789ABCDEF" for c in value):
        return "FFFFFF"
    return value[4:6] + value[2:4] + value[0:2]


def assign(
    sentences: Sequence[Mapping[str, object]], palette: Sequence[str]
) -> dict[str, int]:
    """Map each speaker id to a palette index by first appearance.

    Reuses palette entries with modulo once the palette is exhausted.
    """
    if not palette:
        return {}
    order: list[str] = []
    for sentence in sentences:
        sid = str(sentence.get("speaker_id", ""))
        if sid and sid not in order:
            order.append(sid)
    return {sid: index % len(palette) for index, sid in enumerate(order)}


def style_lines(assignment: Mapping[str, int], palette: Sequence[str]) -> list[str]:
    """ASS ``Style: Spk{n}`` lines for every palette entry that is used."""
    used = sorted(set(assignment.values()))
    lines: list[str] = []
    for index in used:
        if index >= len(palette):
            continue
        colour = hex_to_bgr(palette[index])
        lines.append(
            f"Style: Spk{index},Poppins ExtraBold,132,&H00{colour},"
            f"&H00{colour},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,7,0,5,0,0,0,1"
        )
    return lines
