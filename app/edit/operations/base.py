"""Validated editing operations.
Operations are schema-enforced, validated, and applied to a Timeline. They are
designed to be used in a dry run, then committed to a version history. Each op
has a name, an area (cut / camera / captions / text / audio / visual / structure),
and a prose description for the prompt catalogue. Some ops are destructive and
require an intent check before they can be applied."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel


class AppliedOp(BaseModel):
    """Record of one applied operation, exactly as it was attempted."""

    op: str
    args: dict[str, Any]
    ok: bool = True
    code: str | None = None
    message: str | None = None


class Operation(ABC):
    """A validated, schema-enforced editing operation.

    Every operation:
      - has a `name` matching ^[a-z][a-z_]{2,30}$
      - defines an `area` (cut / camera / captions / text / audio / visual / structure)
      - declares `destructive: bool`; if True, intent_ok() must have been called before apply()
      - provides a `describe()` prose string for the prompt catalogue
      - validates its args and produces an AppliedOp
    """

    name: str
    area: str
    destructive: bool = False

    @abstractmethod
    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        """Return (ok, code, message). ok means args are fully valid.
        code is a short error key (UNKNOWN_FIELD, RANGE, etc). message is for UI.
        """

    @abstractmethod
    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        """Return a new Timeline copy with the operation applied.
        Caller guarantees args have passed validate().
        """

    def describe(self) -> str:
        """Prose catalogue entry used in the model prompt."""
        return f"{self.name}: {self._describe_aux()}"

    def _describe_aux(self) -> str:
        return ""

    def apply_check(self, timeline: Any, args: dict[str, Any]) -> tuple[AppliedOp, Any]:
        """Run validate → if valid, apply; else return AppliedOp(ok=False).

        Returns (result, timeline). The timeline is unchanged when ok=False.
        """
        ok, code, message = self.validate(args)
        if not ok:
            return AppliedOp(
                op=self.name, args=args, ok=False, code=code, message=message
            ), timeline
        try:
            new_timeline = self.apply(timeline, args)
        except (ValueError, TypeError, KeyError) as exc:
            return AppliedOp(
                op=self.name, args=args, ok=False, code="APPLY_ERROR", message=str(exc)
            ), timeline
        return AppliedOp(op=self.name, args=args, ok=True), new_timeline
