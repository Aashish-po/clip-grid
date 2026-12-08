"""Unit tests for roman.py transliteration."""

import re
import sys
from pathlib import Path

# Ensure project root is in path
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.roman import to_roman, words


def test_no_devanagari_leakage() -> None:
    """Ensure no Devanagari characters leak through to_roman output."""
    test_cases = [
        "तपाईँले",
        "धेरै",
        "पटक",
        "सुन्नुभएको",
        "होला",
        "भारतले",
        "नेपाललाई",
        "प्रधानमन्त्री",
        "बालेनशााहको",  # the problematic doubled-matra case
        "मोदीले",
        "खर्ब",
        "८४",
        "नरेन्द्र",
        "हिन्दी",
        "नमस्ते",
        "धन्यवाद",
        "कृपया",
        "स्वागत",
        "शुभकामनाएँ",
        "किताब",
        "पानी",
        "आम",
        "काम",
        "नाम",
    ]

    for case in test_cases:
        result = to_roman(case)
        assert not re.search(r"[\u0900-\u097F]", result), (
            f"Devanagari leaked in '{case}' -> '{result}'"
        )
        assert result != "", f"Empty result for '{case}'"


def test_no_devanagari_leakage_in_words() -> None:
    """Ensure words() function also doesn't leak Devanagari."""
    test_words = [
        {"w": "तपाईँले", "s": 0.0, "e": 0.5},
        {"w": "धेरै", "s": 0.5, "e": 1.0},
        {"w": "पटक", "s": 1.0, "e": 1.5},
        {"w": "बालेनशााहको", "s": 1.5, "e": 2.0},
    ]
    result = words(test_words)
    for w in result:
        assert not re.search(r"[\u0900-\u097F]", w["w"]), (
            f"Devanagari leaked in words: {w}"
        )


def test_basic_transliteration() -> None:
    """Test basic transliteration produces expected output."""
    assert to_roman("नमस्ते") == "namaste"
    assert to_roman("हिन्दी") == "hindi"
    assert to_roman("किताब") == "kitaab"


def test_english_passthrough() -> None:
    """English words should pass through unchanged."""
    assert to_roman("hello world") == "hello world"
    assert to_roman("नमस्ते hello") == "namaste hello"


if __name__ == "__main__":
    test_no_devanagari_leakage()
    test_no_devanagari_leakage_in_words()
    test_basic_transliteration()
    test_english_passthrough()
    print("All tests passed!")
