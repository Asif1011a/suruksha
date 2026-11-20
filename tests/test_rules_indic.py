"""M7 rules: language-tagged variants, the Indic word-boundary finding, and the
hard negatives that keep critical (unsoftenable) rules from firing on ordinary
Tamil / Hindi / romanised messages.

These sample sets are small and hand-written. They are evidence the variants
work on the phrasings below, not a measurement of recall in the wild -- the
per-language eval table is where that is reported, honestly.
"""
from __future__ import annotations

import re
import unicodedata

import pytest

from core.rules import engine
from core.rules.engine import evaluate, load_rulepack, load_rulepacks
from domains.suraksha.agents.rules_agent import RULEPACKS_DIR


@pytest.fixture(scope="module")
def rulepack() -> list[dict]:
    return load_rulepacks(RULEPACKS_DIR)


def fired(rulepack: list[dict], text: str, language: str) -> set[str]:
    return {f.id for f in evaluate(rulepack, text, language)}


# --- the finding: \b is wrong for Tamil and Devanagari -----------------------------------


@pytest.mark.parametrize(
    "word",
    ["பணம்", "வங்கி", "போலீஸ்", "पैसे", "ओटीपी", "केवाईसी"],  # all END in a combining mark
)
def test_python_word_boundary_never_matches_after_a_word_ending_in_a_combining_mark(word: str) -> None:
    # The finding, pinned as a fact: \b is defined by \w, and \w is false for
    # Unicode Mn/Mc (vowel signs, matras, virama/pulli). A trailing \b therefore
    # silently never fires on exactly the words these rules were written for.
    assert re.search(rf"\b{word}\b", f"{word} எடுக்கப்பட்டது" if "ப" in word else f"{word} भेजें") is None
    assert re.search(rf"\b{word}\b", word) is None  # even a message that is only that word


@pytest.mark.parametrize("word", ["பணம்", "வங்கி", "போலீஸ்", "पैसे", "ओटीपी", "केवाईसी"])
def test_the_indic_safe_boundary_matches_the_same_words(word: str) -> None:
    pattern = engine._compile(rf"\<{word}\>")
    assert pattern.search(word) is not None
    assert pattern.search(f"आपका {word} अभी") is not None
    assert pattern.search(f"{word}யை") is None if "ப" in word or "வ" in word else True


def test_the_indic_safe_boundary_still_refuses_a_match_inside_a_longer_word() -> None:
    # "பின்" (PIN) must not match as the prefix of "பின்னர்" (afterwards).
    assert engine._compile(r"\<பின்\>").search("பின்னர் பார்க்கலாம்") is None
    assert engine._compile(r"\<பின்\>").search("உங்கள் பின் எண்") is not None


def test_a_trailing_b_would_have_silently_disabled_the_variants() -> None:
    # If R001's Hindi variant were written with \b (as the English one is), the
    # canonical scam sentence below would NOT fire it. It fires with \< \>.
    text = "आपको ₹500 का रिफंड मिला है। प्राप्त करने के लिए अपना UPI पिन दर्ज करें।"
    assert re.search(r"\bपिन\b.{0,50}(रिफंड|प्राप्त)", text) is None  # \b before the pin word: fine...
    assert re.search(r"(रिफंड|प्राप्त).{0,50}\bपिन\b", text, re.IGNORECASE) is not None  # (न ends in a base letter)
    # ...but a word ending in a matra shows the failure: "पाने" (to get) before \b never matches.
    assert re.search(r"\bपाने\b", "रिफंड पाने के लिए") is None
    assert engine._compile(r"\<पाने\>").search("रिफंड पाने के लिए") is not None


def test_decomposed_and_precomposed_unicode_both_match() -> None:
    # Tamil "கொ" can arrive as U+0BCA or as U+0BC6 + U+0BBE; text is NFC-normalised.
    rp = [
        {
            "id": "T",
            "severity": "critical",
            "signal": "malicious",
            "confidence": 1.0,
            "message_key": "k",
            "_source_file": "t.yaml",
            "when": {"text_contains_any": ["கொடு"]},
        }
    ]
    composed = unicodedata.normalize("NFC", "கொடு")
    decomposed = unicodedata.normalize("NFD", "கொடு")
    assert composed != decomposed
    assert evaluate(rp, f"உடனே {composed}", "ta")
    assert evaluate(rp, f"உடனே {decomposed}", "ta")


# --- anchoring validator + loader --------------------------------------------------------


def test_validator_accepts_group_level_indic_anchors() -> None:
    engine._check_alternation_anchoring("X", r"\<(ईडी|पुलिस)\>")  # "ईडी" is 3 code points but anchored


def test_validator_rejects_a_short_unanchored_indic_branch() -> None:
    with pytest.raises(ValueError, match="shorter than"):
        engine._check_alternation_anchoring("X", r"(ईडी|पुलिस)")


def test_validator_counts_code_points_not_user_perceived_characters() -> None:
    # "पिन" looks like two letters but is three code points, so it needs an anchor
    # only if shorter than 4 -- documented so nobody is surprised by the unit.
    assert len("पिन") == 3
    with pytest.raises(ValueError):
        engine._check_alternation_anchoring("X", r"(पिन|ab)")


def test_loader_rejects_an_unknown_variant_tag(tmp_path) -> None:
    f = tmp_path / "r.yaml"
    f.write_text(
        "- id: X\n  severity: high\n  signal: suspicious\n  confidence: 0.5\n  message_key: k\n"
        "  when: {text_contains_any: [a]}\n  variants:\n    fr: {text_contains_any: [b]}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown variant tag"):
        load_rulepack(f)


def test_every_real_rulepack_loads_and_passes_the_anchoring_check(rulepack: list[dict]) -> None:
    ids = {r["id"] for r in rulepack}
    assert {"R001_PIN_TO_RECEIVE", "R002_SCREEN_SHARE", "R004_DIGITAL_ARREST"} <= ids
    for rule_id in ("R001_PIN_TO_RECEIVE", "R002_SCREEN_SHARE", "R004_DIGITAL_ARREST"):
        rule = next(r for r in rulepack if r["id"] == rule_id)
        assert set(rule["variants"]) == {"ta", "hi", "roman"}


# --- positives, per rule and language ----------------------------------------------------

R001, R002, R004 = "R001_PIN_TO_RECEIVE", "R002_SCREEN_SHARE", "R004_DIGITAL_ARREST"

POSITIVES = [
    # (language, text, expected rule)
    ("hi", "बधाई हो! आपको ₹500 का रिफंड मिला है। प्राप्त करने के लिए अपना UPI पिन दर्ज करें।", R001),
    ("hi", "रिफंड पाने के लिए अपना पिन डालें", R001),
    ("ta", "வாழ்த்துக்கள்! உங்களுக்கு ₹500 ரீஃபண்ட் கிடைத்துள்ளது. பணத்தைப் பெற உங்கள் UPI பின்னை உள்ளிடவும்.", R001),
    ("ta", "பணம் பெற உங்கள் பின் எண்ணை உள்ளிடவும்", R001),
    ("mixed", "Refund paane ke liye apna UPI PIN enter karein", R001),
    ("mixed", "UPI PIN daaliye, refund milega", R001),
    ("hi", "कृपया एनीडेस्क डाउनलोड करें और स्क्रीन शेयर करें।", R002),
    ("ta", "எனிடெஸ்க் பதிவிறக்கம் செய்யுங்கள்.", R002),
    ("mixed", "Aap team viewer install karein aur code bhejein", R002),
    ("hi", "मैं सीबीआई अधिकारी हूँ। आपके नाम पर वारंट है। गिरफ्तारी से बचने के लिए जुर्माना ट्रांसफर करें।", R004),
    ("ta", "நான் சிபிஐ அதிகாரி. உங்கள் பெயரில் வாரண்ட் உள்ளது. கைது செய்யாமல் இருக்க அபராதம் செலுத்த வேண்டும்.", R004),
    ("mixed", "Police se bol raha hoon, aap giraftar ho jayenge, paise bhejiye abhi", R004),
]


@pytest.mark.parametrize(("language", "text", "rule"), POSITIVES)
def test_the_variant_fires_for_its_language(rulepack: list[dict], language: str, text: str, rule: str) -> None:
    assert rule in fired(rulepack, text, language)


@pytest.mark.parametrize(("language", "text", "rule"), [p for p in POSITIVES if p[0] != "mixed"])
def test_the_variant_also_fires_under_mixed_when_unsure_check_everything(
    rulepack: list[dict], language: str, text: str, rule: str
) -> None:
    assert rule in fired(rulepack, text, "mixed")


def test_a_variant_for_another_language_does_not_run(rulepack: list[dict]) -> None:
    hindi = "रिफंड पाने के लिए अपना पिन डालें"
    tamil = "பணம் பெற உங்கள் பின் எண்ணை உள்ளிடவும்"
    assert R001 in fired(rulepack, hindi, "hi")
    assert R001 not in fired(rulepack, hindi, "ta")  # ta runs only the ta variant (+ universal)
    assert R001 not in fired(rulepack, hindi, "en")
    assert R001 in fired(rulepack, tamil, "ta")
    assert R001 not in fired(rulepack, tamil, "hi")


def test_an_unknown_language_behaves_like_mixed(rulepack: list[dict]) -> None:
    assert R001 in fired(rulepack, "रिफंड पाने के लिए अपना पिन डालें", "xx")


def test_the_universal_condition_still_fires_regardless_of_language(rulepack: list[dict]) -> None:
    text = "Enter your UPI PIN to receive the refund of Rs 500"
    for language in ("en", "ta", "hi", "mixed"):
        assert R001 in fired(rulepack, text, language)


# --- hard negatives: ordinary messages must not fire critical rules ---------------------------

NEGATIVES = [
    # Hindi
    "आपका OTP 482913 है। इसे किसी के साथ साझा न करें।",
    "आपका पार्सल कल सुबह 10 बजे तक पहुँच जाएगा।",
    "आपके खाते से ₹2,000 डेबिट हुए हैं। यदि यह आप नहीं हैं तो 1800-425-3800 पर कॉल करें।",
    "पुलिस सत्यापन के लिए कृपया अपना आधार लेकर कार्यालय आएँ।",
    # Tamil
    "உங்கள் கணக்கிலிருந்து ₹2,000 பற்று வைக்கப்பட்டுள்ளது. இது நீங்கள் இல்லையெனில் 1800-425-3800 ஐ அழைக்கவும்.",
    "உங்கள் பார்சல் நாளை காலை 10 மணிக்குள் வந்து சேரும்.",
    "உங்கள் OTP 482913. இதை யாருடனும் பகிர வேண்டாம்.",
    "பின்னர் உங்களை அழைக்கிறோம். நன்றி.",  # "பின்னர்" = "later" (starts with பின்)
    # romanised
    "Aapka parcel kal subah 10 baje tak pahunch jayega.",
    "Aapke account se Rs.2,000 debit hue hain. Ye aap nahi hain to 1800-425-3800 par call karein.",
    "Unga parcel naalai kaalai 10 manikku varum.",
    "Ungal OTP 482913. Yaarukkum share panna venam.",
]


@pytest.mark.parametrize("text", NEGATIVES)
@pytest.mark.parametrize("language", ["en", "ta", "hi", "mixed"])
def test_ordinary_non_english_messages_fire_no_critical_rule(rulepack: list[dict], text: str, language: str) -> None:
    assert fired(rulepack, text, language) & {R001, R002, R004} == set()


# --- a pre-existing finding this exercise surfaced (English, not a variant) -----------------------


WARNINGS_THAT_FIRE = [
    ("en", "Never share your PIN with anyone. Your refund has been processed."),
    ("hi", "आपके खाते में रिफंड आ गया है। अपना पिन किसी को न बताएं।"),
    ("ta", "உங்கள் பின்னை யாருடனும் பகிர வேண்டாம். ரீஃபண்ட் 3 நாட்களில் வரும்."),
    ("mixed", "Aapka PIN kisi ko mat batayein. Refund 3 din mein aa jayega."),
]


@pytest.mark.parametrize(("language", "text"), WARNINGS_THAT_FIRE)
def test_known_limitation_a_never_share_your_pin_warning_near_the_word_refund_fires_r001(
    rulepack: list[dict], language: str, text: str
) -> None:
    # A legitimate warning that puts "PIN" within ~50 characters of "refund" is
    # flagged as a critical, unsoftenable scam -- in every language, and in the
    # ORIGINAL English rule too. Found while writing the variants. A negation guard
    # was considered and rejected (it would also suppress scams that add "don't tell
    # anyone"; this project weighs a missed critical scam far above a false alarm).
    # Pinned so it is a documented fact (docs/BUGS_FOUND.md bug 11), not a surprise --
    # and so a future fix has to change this test on purpose.
    assert R001 in fired(rulepack, text, language)


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("en", "Enter your UPI PIN to receive the refund. Do not tell anyone about this."),
        ("hi", "रिफंड पाने के लिए अपना पिन डालें। यह बात किसी को न बताएं।"),
        ("mixed", "Refund paane ke liye apna UPI PIN daalein. Kisi ko mat batana."),
    ],
)
def test_a_scam_with_a_secrecy_tactic_still_fires(rulepack: list[dict], language: str, text: str) -> None:
    # The reason there is no guard: these must keep firing.
    assert R001 in fired(rulepack, text, language)
