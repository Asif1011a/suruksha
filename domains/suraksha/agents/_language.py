"""Shared prompt addendum telling a model agent which language the message is
in. Reason codes are language-independent i18n keys, so nothing but the prompt
changes -- the agents' output contract is untouched."""
from __future__ import annotations

_NAMES = {
    "ta": "Tamil",
    "hi": "Hindi",
    "mixed": "romanised or code-mixed Tamil / Hindi / English (for example Tanglish or Hinglish)",
}


def language_note(language: str) -> str:
    """"" for English (and for anything unrecognised); otherwise a short section
    to append to the system prompt."""
    name = _NAMES.get(language)
    if name is None:
        return ""
    return (
        "\n\n## This message's language\n\n"
        f"The message is written in {name} (detected language code `{language}`). Judge it by its meaning, "
        "exactly as you would an English message: the same scam patterns, the same output contract and the "
        "same closed reason-code list apply. Do not treat non-English text, transliteration or mixed scripts "
        "as suspicious in themselves, and do not translate the message in your output."
    )
