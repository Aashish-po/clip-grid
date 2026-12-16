"""Small helpers for what is safe to show a user."""

import re
from typing import Any

_PATH = re.compile(r"(?:[A-Za-z]:)?[\\/][^\s'\"]*[\\/][^\s'\"]+")


def friendly(e: Any, limit: int = 600) -> str:
    """An error message for the user: trimmed, with any server file paths removed. A missing ffmpeg, which Windows
    reports only as "the system cannot find the file specified", is said in plain words with what to do."""
    from . import tools

    explained = tools.explain(e)
    if explained:
        return explained
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(e))
    if re.search(
        r"(?:channel is not currently live|channel is not live right now)",
        text,
        re.IGNORECASE,
    ):
        return (
            "This channel is offline. Start recording when it goes live, "
            "or use a recorded-video link or upload instead."
        )
    if "No speech model files" in text:
        return "The speech model is missing. Install it under Account, Admin, Speech Models, then try again."
    if isinstance(e, FileNotFoundError) or (
        "[Errno 2]" in text and "No such file or directory" in text
    ):
        return (
            "A file needed to process this video is missing. Check that your storage drive "
            "is connected, then submit the video link or upload the original video again."
        )
    return _PATH.sub("[file]", text[-limit:])
