"""Pragmatic language detection for Tamil / Hindi / English / code-mixed text
(see docs/suraksha-completion-prompts.md Phase 2). Domain-agnostic.

Deliberately NOT clever. It answers one question -- which rule variants and
which output language should this message get? -- and is honest about
uncertainty: when it cannot tell, it returns "mixed", never a confident guess.

- Native scripts are easy: Tamil (U+0B80-0BFF) and Devanagari (U+0900-097F) are
  identified by what share of the message's letters fall in each block. One
  script clearly dominating -> "ta" / "hi". An Indic script mixed with Latin or
  with the other Indic script -> "mixed".
- Romanised Tamil/Hindi ("Tanglish"/"Hinglish") is the unsolved case: the
  letters are all Latin, so script inspection says "English". The only signal
  is vocabulary, so this carries a small lexicon of high-frequency romanised
  function words that are essentially never English words. ANY such word makes
  the message "mixed": a false "mixed" costs almost nothing (more rule variants
  are tried, output falls back to English), while a false "en" would skip the
  romanised rule variants entirely.
- The lexicons are short on purpose and will miss creative spellings. That is a
  known limitation (reported per-language by the evals), not something to paper
  over by adding words until the sample set passes.
"""
from __future__ import annotations

import re
from typing import Literal

Language = Literal["en", "ta", "hi", "mixed"]

_TAMIL = range(0x0B80, 0x0C00)
_DEVANAGARI = range(0x0900, 0x0980)

# A script must supply at least this share of the message's letters to be "the"
# script; less than this and an Indic script is merely present alongside others.
_DOMINANT_SHARE = 0.6
# Below this share of Indic letters a message is treated as Latin text that
# happens to contain a stray Indic character (and then goes through the
# romanised-vocabulary check like any other Latin text).
_INDIC_PRESENT_SHARE = 0.05

# Distinctive romanised Hindi words (never ordinary English words).
_HINGLISH = frozenset(
    ["aap", "aapka", "aapke", "aapki", "apna", "apni", "apka", "apke", "hai", "hain", "nahi", "nahin", "karo", "karein", "karen", "kare", "kijiye", "kijiyega", "liye", "paise", "paisa", "rupaye", "bhejo", "bhej", "bhejein", "bhejiye", "bhejna", "abhi", "turant", "jaldi", "khata", "hoga", "hogi", "hoga", "gaya", "gayi", "gaye", "raha", "rahi", "mein", "aur", "kya", "kyun", "kyunki", "warna", "varna", "jayega", "jayegi", "dijiye", "bataiye", "batao", "batayein", "sabhi", "koi", "kuch", "bahut", "wala", "wali", "ghar", "chahiye", "milega", "milegi", "milenge", "daalein", "dalein", "daliye", "shukriya", "dhanyavaad"]
)

# Distinctive romanised Tamil words (never ordinary English words).
_TANGLISH = frozenset(
    ["unga", "ungal", "ungalukku", "ungaloda", "nenga", "neenga", "panam", "kaasu", "kasu", "venum", "venam", "illa", "illai", "seekiram", "seekirama", "udane", "udanae", "pannunga", "pannungal", "pannu", "panni", "kudunga", "anuppunga", "anuppu", "irukku", "irukkum", "aagum", "aagividum", "ippo", "inga", "enna", "epdi", "kidaikum", "kidaikka", "varum", "poguthu", "sollunga", "ennoda", "unakku", "ungalai", "kanakku", "nandri"]
)

_WORD_RE = re.compile(r"[a-z]+")


def _script_counts(text: str) -> tuple[int, int, int, int]:
    """(tamil, devanagari, latin, other) letter counts; non-letters are ignored."""
    ta = hi = latin = other = 0
    for ch in text:
        if not ch.isalpha():
            continue
        cp = ord(ch)
        if cp in _TAMIL:
            ta += 1
        elif cp in _DEVANAGARI:
            hi += 1
        elif ch.isascii():
            latin += 1
        else:
            other += 1
    return ta, hi, latin, other


def romanised_markers(text: str) -> set[str]:
    """The distinct romanised Hindi/Tamil marker words present in `text`."""
    words = set(_WORD_RE.findall(text.lower()))
    return words & (_HINGLISH | _TANGLISH)


def detect_language(text: str) -> Language:
    ta, hi, latin, other = _script_counts(text)
    total = ta + hi + latin + other
    if total == 0:
        return "en"  # digits/symbols only: nothing language-specific to act on

    indic = ta + hi
    if indic / total >= _INDIC_PRESENT_SHARE:
        if ta / total >= _DOMINANT_SHARE:
            return "ta"
        if hi / total >= _DOMINANT_SHARE:
            return "hi"
        return "mixed"  # Indic mixed with Latin, with the other Indic script, or with something else

    if other / total >= _DOMINANT_SHARE:
        return "mixed"  # some script we have no rules or translations for: don't claim English

    return "mixed" if romanised_markers(text) else "en"
