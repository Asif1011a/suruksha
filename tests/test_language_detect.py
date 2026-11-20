"""core/language/detect.py on known samples. The detector is deliberately
simple and honest: native scripts by letter share, romanised code-mixing by a
small vocabulary, and "mixed" whenever it is unsure. These samples pin that
behaviour -- including its limits -- they do not tune it to look better.
"""
from __future__ import annotations

import pytest

from core.language.detect import detect_language, romanised_markers

ENGLISH = [
    "Your OTP is 482913. Do not share it with anyone.",
    "Rs.2,000 debited from A/c XX8891 on 12-03. Not you? Call 1800-425-3800.",
    "Your order has shipped and will arrive on Friday.",
    "Please verify your account to continue.",
    "Congratulations! You have received a refund of Rs 500.",
]

TAMIL = [
    "உங்கள் வங்கி கணக்கு முடக்கப்பட்டுள்ளது. உடனே இணைப்பைக் கிளிக் செய்யவும்.",
    "உங்கள் SBI கணக்கு KYC காலாவதியாகிவிட்டது. உடனே புதுப்பிக்கவும்.",
    "நான் சிபிஐ அதிகாரி. உங்கள் பெயரில் வாரண்ட் உள்ளது.",
]

HINDI = [
    "आपका बैंक खाता बंद कर दिया जाएगा। तुरंत लिंक पर क्लिक करें।",
    "मैं सीबीआई अधिकारी हूँ। आपके नाम पर वारंट है।",
    "आपके खाते में ₹500 क्रेडिट हुए। अपना पिन किसी को न बताएं।",
]

HINGLISH = [
    "Aapka account band ho jayega. Abhi link par click karein.",
    "Refund paane ke liye apna UPI PIN enter karein",
    "Police se bol raha hoon, aap giraftar ho jayenge, paise bhejiye abhi",
]

TANGLISH = [
    "Unga account block aagividum. Seekiram link click pannunga.",
    "Ungalukku refund kidaikka UPI PIN enter pannunga",
]

MIXED_SCRIPTS = [
    "Enter your पिन to receive the refund",  # Latin + a Devanagari word
    "உங்கள் account blocked. वापस कॉल करें",  # Tamil + English + Hindi
]


@pytest.mark.parametrize("text", ENGLISH)
def test_plain_english_is_en(text: str) -> None:
    assert detect_language(text) == "en"


@pytest.mark.parametrize("text", TAMIL)
def test_native_tamil_is_ta(text: str) -> None:
    assert detect_language(text) == "ta"


@pytest.mark.parametrize("text", HINDI)
def test_native_hindi_is_hi(text: str) -> None:
    assert detect_language(text) == "hi"


@pytest.mark.parametrize("text", HINGLISH + TANGLISH)
def test_romanised_code_mixed_is_mixed(text: str) -> None:
    assert detect_language(text) == "mixed"


@pytest.mark.parametrize("text", MIXED_SCRIPTS)
def test_mixed_scripts_are_mixed_never_a_confident_guess(text: str) -> None:
    assert detect_language(text) == "mixed"


def test_text_with_no_letters_is_en() -> None:
    assert detect_language("") == "en"
    assert detect_language("12345 67890 !!!") == "en"


def test_a_script_we_have_no_rules_for_is_mixed_not_english() -> None:
    assert detect_language("Это сообщение написано по-русски") == "mixed"


def test_romanised_markers_are_reported() -> None:
    assert romanised_markers("Apna PIN bhejiye abhi") == {"apna", "bhejiye", "abhi"}
    assert romanised_markers("Your order has shipped") == set()


def test_known_limit_romanised_text_with_no_marker_word_reads_as_english() -> None:
    # Documented limitation, not a bug to hide: with no vocabulary signal at all,
    # romanised text is indistinguishable from English by script. The `roman`
    # rule variants are evaluated for "en" too, precisely so this isn't fatal.
    assert detect_language("Paisa bhejo") == "mixed"  # "bhejo" IS in the lexicon...
    assert detect_language("Dhan kodu") == "en"  # ...an unlisted word/spelling is not
