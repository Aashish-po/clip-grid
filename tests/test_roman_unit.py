"""Unit tests for app/roman.py - Script transliteration to Roman letters."""

from __future__ import annotations

import unittest

from app import roman


class RomanTests(unittest.TestCase):
    def test_has_hindi_true(self) -> None:
        """has_hindi() returns True for Devanagari text."""
        self.assertTrue(roman.has_hindi("नमस्ते"))
        self.assertTrue(roman.has_hindi("Hello नमस्ते"))
        self.assertTrue(roman.has_hindi("१२३"))

    def test_has_hindi_false(self) -> None:
        """has_hindi() returns False for non-Devanagari text."""
        self.assertFalse(roman.has_hindi("Hello"))
        self.assertFalse(roman.has_hindi("مرحبا"))
        self.assertFalse(roman.has_hindi(""))
        self.assertFalse(roman.has_hindi(None))  # type: ignore[arg-type]

    def test_needs_roman_devanagari(self) -> None:
        """needs_roman() returns True for Devanagari."""
        self.assertTrue(roman.needs_roman("नमस्ते"))

    def test_needs_roman_urdu_arabic(self) -> None:
        """needs_roman() returns True for Urdu/Arabic."""
        self.assertTrue(roman.needs_roman("مرحبا"))
        self.assertTrue(roman.needs_roman("يَا"))

    def test_needs_roman_cyrillic(self) -> None:
        """needs_roman() returns True for Cyrillic."""
        self.assertTrue(roman.needs_roman("Привет"))

    def test_needs_roman_greek(self) -> None:
        """needs_roman() returns True for Greek."""
        self.assertTrue(roman.needs_roman("Γειά"))

    def test_needs_roman_korean(self) -> None:
        """needs_roman() returns True for Korean."""
        self.assertTrue(roman.needs_roman("안녕"))

    def test_needs_roman_latin(self) -> None:
        """needs_roman() returns False for Latin text."""
        self.assertFalse(roman.needs_roman("Hello"))
        self.assertFalse(roman.needs_roman("Héllo"))
        self.assertFalse(roman.needs_roman("123"))
        self.assertFalse(roman.needs_roman(""))

    def test_drawable_latin(self) -> None:
        """drawable() returns True for Latin text."""
        self.assertTrue(roman.drawable("Hello"))
        self.assertTrue(roman.drawable("Héllo"))
        self.assertTrue(roman.drawable("123"))
        self.assertTrue(roman.drawable(""))

    def test_drawable_non_latin(self) -> None:
        """drawable() returns False for non-Latin letters."""
        self.assertFalse(roman.drawable("नमस्ते"))
        self.assertFalse(roman.drawable("Привет"))
        self.assertFalse(roman.drawable("안녕"))

    def test_letters_cyrillic(self) -> None:
        """_letters() transliterates Cyrillic."""
        result = roman._letters("привет")
        self.assertEqual(result, "privet")

    def test_letters_greek(self) -> None:
        """_letters() transliterates Greek."""
        result = roman._letters("γεια")
        self.assertEqual(result, "geia")

    def test_letters_preserves_unknown(self) -> None:
        """_letters() preserves unknown characters."""
        result = roman._letters("привет hello")
        self.assertEqual(result, "privet hello")

    def test_korean(self) -> None:
        """_korean() transliterates Korean syllables."""
        # 안녕 = U+AC00 + U+B123 (approximately)
        result = roman._korean("안녕")
        # Just verify it runs without error and returns string
        self.assertIsInstance(result, str)
        self.assertGreater(len(result), 0)

    def test_word_common_hindi(self) -> None:
        """_word() returns known transliteration for common Hindi words."""
        self.assertEqual(roman._word("में"), "mein")
        self.assertEqual(roman._word("मैं"), "main")
        self.assertEqual(roman._word("नहीं"), "nahi")
        self.assertEqual(roman._word("क्या"), "kya")
        self.assertEqual(roman._word("और"), "aur")

    def test_word_common_nepali(self) -> None:
        """_word() returns known transliteration for common Nepali words."""
        self.assertEqual(roman._word("हाम्रो"), "hamro")
        self.assertEqual(roman._word("तपाईं"), "tapai")
        self.assertEqual(roman._word("राम्रो"), "ramro")

    def test_word_unknown_devanagari(self) -> None:
        """_word() transliterates unknown Devanagari words letter by letter."""
        # This tests the fallback letter-by-letter logic
        result = roman._word("नमस्ते")
        # Should produce something readable
        self.assertIsInstance(result, str)
        self.assertGreater(len(result), 0)

    def test_to_roman_devanagari(self) -> None:
        """to_roman() transliterates Devanagari (Hindi and Nepali) to Roman with none left."""
        cases = [
            # Hindi (exact, stable transliterations)
            ("नमस्ते", "namaste"),  # conjunct (स् + त)
            ("में", "mein"),
            ("मैं", "main"),
            ("है", "hai"),
            ("क्या", "kya"),
            ("और", "aur"),
            ("नहीं", "nahi"),
            # matra (ी)
            ("की", "ki"),
            # nukta (़)
            ("क़", "qa"),
            # Nepali (same script, different everyday spellings)
            ("हाम्रो", "hamro"),
            ("तपाईं", "tapai"),
            ("राम्रो", "ramro"),
        ]
        for devanagari, expected in cases:
            with self.subTest(devanagari=devanagari):
                out = roman.to_roman(devanagari)
                self.assertIsInstance(out, str)
                self.assertGreater(len(out), 0)
                self.assertFalse(roman.has_hindi(out))
                if expected is not None:
                    self.assertEqual(out, expected)

    def test_to_roman_mixed(self) -> None:
        """to_roman() leaves non-Devanagari text unchanged."""
        result = roman.to_roman("Hello नमस्ते World")
        self.assertIn("Hello", result)
        self.assertIn("World", result)
        self.assertFalse(roman.has_hindi(result))

    def test_words_integration(self) -> None:
        """words() integrates transliteration with word records."""
        ws = [
            {"w": "नमस्ते", "s": 0.0, "e": 1.0},
            {"w": "Hello", "s": 1.0, "e": 2.0},
        ]
        result = roman.words(ws)
        self.assertEqual(len(result), 2)
        self.assertFalse(roman.has_hindi(result[0]["w"]))
        self.assertEqual(result[1]["w"], "Hello")
        self.assertEqual(result[0]["s"], 0.0)
        self.assertEqual(result[0]["e"], 1.0)

    def test_ur_word_common(self) -> None:
        """_word() handles Urdu common words."""
        # Test via the Urdu word dict
        self.assertEqual(roman._UR_WORDS["ہے"], "hai")
        self.assertEqual(roman._UR_WORDS["نہیں"], "nahi")
        self.assertEqual(roman._UR_WORDS["یار"], "yaar")
        self.assertEqual(roman._UR_WORDS["پاکستان"], "Pakistan")

    def test_devangari_regex(self) -> None:
        """DEVANAGARI regex matches Devanagari range."""
        self.assertIsNotNone(roman.DEVANAGARI.search("अ"))
        self.assertIsNotNone(roman.DEVANAGARI.search("ॿ"))
        self.assertIsNone(roman.DEVANAGARI.search("a"))

    def test_other_script_regex(self) -> None:
        """OTHER_SCRIPT regex matches Urdu/Arabic range."""
        self.assertIsNotNone(roman.OTHER_SCRIPT.search("ء"))
        self.assertIsNotNone(roman.OTHER_SCRIPT.search("ۿ"))
        self.assertIsNone(roman.OTHER_SCRIPT.search("a"))

    def test_more_scripts_regex(self) -> None:
        """MORE_SCRIPTS regex matches Cyrillic, Greek, Korean."""
        self.assertIsNotNone(roman.MORE_SCRIPTS.search("а"))  # Cyrillic
        self.assertIsNotNone(roman.MORE_SCRIPTS.search("α"))  # Greek
        self.assertIsNotNone(roman.MORE_SCRIPTS.search("가"))  # Korean
        self.assertIsNone(roman.MORE_SCRIPTS.search("a"))

    def test_cyrillic_mapping(self) -> None:
        """_CYR contains expected mappings."""
        self.assertEqual(roman._CYR["а"], "a")
        self.assertEqual(roman._CYR["б"], "b")
        self.assertEqual(roman._CYR["в"], "v")
        self.assertEqual(roman._CYR["г"], "g")
        self.assertEqual(roman._CYR["д"], "d")

    def test_greek_mapping(self) -> None:
        """_GRK contains expected mappings."""
        self.assertEqual(roman._GRK["α"], "a")
        self.assertEqual(roman._GRK["β"], "v")
        self.assertEqual(roman._GRK["γ"], "g")

    def test_korean_tables(self) -> None:
        """Korean decomposition tables have expected sizes."""
        self.assertEqual(len(roman._K_FIRST), 19)
        self.assertEqual(len(roman._K_VOWEL), 21)
        self.assertEqual(len(roman._K_LAST), 28)

    def test_vowels_devanagari(self) -> None:
        """_VOWELS contains Devanagari vowels."""
        self.assertEqual(roman._VOWELS["अ"], "a")
        self.assertEqual(roman._VOWELS["आ"], "aa")
        self.assertEqual(roman._VOWELS["इ"], "i")

    def test_signs_devanagari(self) -> None:
        """_SIGNS contains Devanagari vowel signs."""
        self.assertEqual(roman._SIGNS["ा"], "aa")
        self.assertEqual(roman._SIGNS["ि"], "i")
        self.assertEqual(roman._SIGNS["ी"], "ee")

    def test_cons_devanagari(self) -> None:
        """_CONS contains Devanagari consonants."""
        self.assertEqual(roman._CONS["क"], "k")
        self.assertEqual(roman._CONS["ख"], "kh")
        self.assertEqual(roman._CONS["ग"], "g")

    def test_nukta_devanagari(self) -> None:
        """_NUKTA contains nuqta-modified consonants."""
        self.assertEqual(roman._NUKTA["क"], "q")
        self.assertEqual(roman._NUKTA["ग"], "gh")
        self.assertEqual(roman._NUKTA["ज"], "z")

    def test_nasal_devanagari(self) -> None:
        """_NASAL contains nasal marks."""
        self.assertEqual(roman._NASAL["ं"], "n")
        self.assertEqual(roman._NASAL["ँ"], "n")

    def test_other_devanagari(self) -> None:
        """_OTHER contains punctuation and digits."""
        self.assertEqual(roman._OTHER["।"], ".")
        self.assertEqual(roman._OTHER["॥"], ".")
        self.assertEqual(roman._OTHER["ॐ"], "om")

    def test_virama_nukta_sign(self) -> None:
        """_VIRAMA and _NUKTA_SIGN are correct."""
        self.assertEqual(roman._VIRAMA, "्")
        self.assertEqual(roman._NUKTA_SIGN, "़")


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
