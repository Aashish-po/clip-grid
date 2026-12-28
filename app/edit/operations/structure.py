"""Structure area operations: intro/outro, version restore and deletion."""

from __future__ import annotations

from typing import Any

from .base import Operation


def _valid_float_range(value: Any, lo: float, hi: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and lo <= float(value) <= hi
    )


def _set_meta(timeline: Any, key: str, value: Any) -> Any:
    meta = dict(timeline.meta)
    meta[key] = value
    return timeline.evolve(meta=meta)


class _AssetSpan(Operation):
    """Shared validation for intro/outro: an asset and a short duration."""

    destructive = False

    required_field = ""

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"asset", "duration"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        asset = args.get("asset")
        if not isinstance(asset, str) or not asset.strip():
            return False, "REQUIRED", "asset is required"
        if not _valid_float_range(args.get("duration", 1.0), 0.5, 3.0):
            return False, "RANGE", "duration must be 0.5..3.0"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        return _set_meta(
            timeline,
            self.required_field,
            {
                "asset": str(args["asset"]).strip(),
                "duration": float(args.get("duration", 1.0)),
            },
        )


class SetIntro(_AssetSpan):
    name = "set_intro"
    area = "structure"
    required_field = "intro"

    def _describe_aux(self) -> str:
        return "Set an intro clip: asset name and duration 0.5–3.0 seconds."


class SetOutro(_AssetSpan):
    name = "set_outro"
    area = "structure"
    required_field = "outro"

    def _describe_aux(self) -> str:
        return "Set an outro clip: asset name and duration 0.5–3.0 seconds."


class RestoreVersion(Operation):
    """Additive: records the target version; the service resolves and applies it."""

    name = "restore_version"
    area = "structure"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"n"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        n = args.get("n")
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            return False, "RANGE", "n must be an integer ≥ 1"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        return _set_meta(timeline, "restore_version", int(args["n"]))

    def _describe_aux(self) -> str:
        return "Restore an earlier version's timeline by version number n (≥ 1)."


class DeleteVersions(Operation):
    name = "delete_versions"
    area = "structure"
    destructive = True

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"upto", "keep_last"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        upto = args.get("upto")
        if isinstance(upto, bool) or not isinstance(upto, int) or upto < 1:
            return False, "RANGE", "upto must be an integer ≥ 1"
        keep_last = args.get("keep_last", True)
        if not isinstance(keep_last, bool):
            return False, "RANGE", "keep_last must be a bool"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        return _set_meta(
            timeline,
            "delete_versions",
            {"upto": int(args["upto"]), "keep_last": bool(args.get("keep_last", True))},
        )

    def _describe_aux(self) -> str:
        return (
            "Delete every version up to and including upto (keep_last=true keeps the newest). "
            "Destructive: needs explicit user intent."
        )
