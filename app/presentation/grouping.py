"""Caption word grouping: word, phrase and sentence modes, plus an orphan guard."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

FUNCTION_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "but",
        "or",
        "nor",
        "so",
        "yet",
        "of",
        "in",
        "on",
        "at",
        "to",
        "from",
        "by",
        "with",
        "about",
        "as",
        "into",
        "like",
        "through",
        "after",
        "over",
        "between",
        "out",
        "against",
        "during",
        "without",
        "before",
        "under",
        "around",
        "among",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "will",
        "would",
        "can",
        "could",
        "should",
        "may",
        "might",
        "must",
        "i",
        "you",
        "he",
        "she",
        "it",
        "we",
        "they",
        "this",
        "that",
        "these",
        "those",
        "my",
        "your",
        "his",
        "her",
        "its",
        "our",
        "their",
        "me",
        "him",
        "us",
        "them",
        "if",
        "then",
        "than",
        "when",
        "while",
        "where",
        "what",
        "who",
        "how",
        "why",
        "all",
        "any",
        "some",
        "no",
        "not",
        "very",
        "just",
        "too",
    }
)


def _is_function_word(word: str) -> bool:
    return word.strip().lower() in FUNCTION_WORDS


def _is_terminal(word: str) -> bool:
    return word.strip()[-1:] in ".?!"


def _chars(words: Sequence[Mapping[str, Any]]) -> int:
    # Legacy _groups() counts the characters of the words themselves, no spaces.
    return sum(len(str(w.get("w", ""))) for w in words)


def _group_phrase(
    words: Sequence[Mapping[str, Any]],
    max_words: int,
    max_chars: int,
    gap_s: float,
) -> list[list[dict[str, Any]]]:
    groups: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for w in words:
        item = dict(w)
        w_start = float(item.get("s", 0.0))
        last_end = float(cur[-1].get("e", 0.0)) if cur else w_start
        cur_chars = _chars(cur)
        item_chars = len(str(item.get("w", "")))
        full = len(cur) >= max_words or cur_chars > max_chars
        if cur and (
            full
            or w_start - last_end > gap_s
            or _is_terminal(str(cur[-1].get("w", "")))
        ):
            if (
                full
                and _is_function_word(str(item.get("w", "")))
                and cur_chars + item_chars < max_chars + 6
                and item_chars <= max_chars
            ):
                # Carry the function word forward so no group opens with an orphan.
                cur.append(item)
                continue
            groups.append(cur)
            cur = []
        cur.append(item)
    if cur:
        groups.append(cur)
    return groups


def _group_sentence(
    words: Sequence[Mapping[str, Any]], gap_s: float
) -> list[list[dict[str, Any]]]:
    groups: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    limit = max(gap_s, 0.8)
    for w in words:
        item = dict(w)
        w_start = float(item.get("s", 0.0))
        last_end = float(cur[-1].get("e", 0.0)) if cur else w_start
        if cur and (
            _is_terminal(str(cur[-1].get("w", ""))) or w_start - last_end > limit
        ):
            groups.append(cur)
            cur = []
        cur.append(item)
    if cur:
        groups.append(cur)
    return groups


def group(
    words: Sequence[Mapping[str, Any]],
    mode: str = "phrase",
    max_words: int = 3,
    max_chars: int = 18,
    gap_s: float = 0.5,
) -> list[list[dict[str, Any]]]:
    """Split words into caption groups according to the mode."""
    if mode == "word":
        return [[dict(w)] for w in words]
    if mode == "phrase":
        return _group_phrase(words, max_words, max_chars, gap_s)
    if mode == "sentence":
        return _group_sentence(words, gap_s)
    raise ValueError(f"Unknown caption grouping mode: {mode!r}")
