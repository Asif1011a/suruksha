"""M7 output: translation completeness, safe copy that never becomes a guarantee,
English fallback, the user's language override, and the invariant that channel
names / numbers / URLs are never translated.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.main import app
from core.orchestrator.graph import _resolve, build_graph
from domains.suraksha import register as register_module
from domains.suraksha.agents.rules_agent import RulesAgent
from domains.suraksha.constants import OFFICIAL_CHANNELS
from domains.suraksha.register import build_domain_config

I18N_DIR = Path(register_module.__file__).resolve().parent / "i18n"
LANGS = ("en", "ta", "hi")
SCAM_EN = "Enter your UPI PIN to receive the refund of Rs 500"
SCAM_HI = "रिफंड पाने के लिए अपना पिन डालें"
SCAM_TA = "பணம் பெற உங்கள் பின் எண்ணை உள்ளிடவும்"


def _load(lang: str) -> dict[str, str]:
    return json.loads((I18N_DIR / f"{lang}.json").read_text(encoding="utf-8"))[lang]


def _run(text: str, hint: str | None = None, money_lost: bool = False) -> dict:
    graph = build_graph([RulesAgent()], build_domain_config())
    state = {
        "raw_input": {"kind": "text", "text": text, "image_ref": None},
        "money_already_lost": money_lost,
        "language_hint": hint,
    }
    return asyncio.run(graph.ainvoke(state))["response"]


# --- completeness -----------------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["ta", "hi"])
def test_every_english_key_is_translated_and_nothing_extra(lang: str) -> None:
    en, other = _load("en"), _load(lang)
    assert set(other) == set(en)


@pytest.mark.parametrize("lang", ["ta", "hi"])
def test_translations_are_actually_translated_not_copied(lang: str) -> None:
    en, other = _load("en"), _load(lang)
    untranslated = [k for k in en if other[k] == en[k]]
    assert untranslated == []


@pytest.mark.parametrize("lang", ["ta", "hi"])
def test_translations_use_the_target_script(lang: str) -> None:
    block = {"ta": r"[஀-௿]", "hi": r"[ऀ-ॿ]"}[lang]
    for key, value in _load(lang).items():
        assert re.search(block, value), f"{lang} {key} contains none of its own script: {value!r}"


@pytest.mark.parametrize("lang", LANGS)
def test_no_stray_format_placeholders(lang: str) -> None:
    for key, value in _load(lang).items():
        assert "{" not in value and "}" not in value, f"{lang} {key}"


def test_the_loader_merges_every_language_file() -> None:
    translations = register_module._load_translations()
    assert set(translations) == set(LANGS)


# --- the safe copy must never become a guarantee ---------------------------------------------------


def test_safe_copy_says_it_is_not_a_guarantee_in_every_language() -> None:
    assert "not a guarantee" in _load("en")["verdict.safe"]
    hi, ta = _load("hi")["verdict.safe"], _load("ta")["verdict.safe"]
    assert "गारंटी" in hi and "नहीं" in hi  # "does not mean ... a guarantee"
    assert "உத்தரவாதம்" in ta and "அல்ல" in ta  # "is not a guarantee"


@pytest.mark.parametrize("lang", LANGS)
def test_no_translation_claims_100_percent_safety(lang: str) -> None:
    for key, value in _load(lang).items():
        assert "100%" not in value and "100 %" not in value, f"{lang} {key}"


# --- fallback ---------------------------------------------------------------------------------------------


def test_resolve_falls_back_language_then_english_then_the_raw_key() -> None:
    translations = {"en": {"a": "English A", "b": "English B"}, "ta": {"a": "Tamil A"}}
    assert _resolve("a", {}, translations, "ta") == "Tamil A"
    assert _resolve("b", {}, translations, "ta") == "English B"  # key missing in ta -> English
    assert _resolve("a", {}, translations, "fr") == "English A"  # unknown language -> English
    assert _resolve("zzz", {}, translations, "ta") == "zzz"  # missing everywhere -> raw key (old behaviour)


# --- end to end through the real graph ------------------------------------------------------------------------


def test_a_tamil_message_is_answered_in_tamil_via_detection() -> None:
    response = _run(SCAM_TA)
    assert response["language"] == "ta"
    assert response["verdict_message"] == _load("ta")["verdict.scam"]
    assert response["reasons"][0]["message"] == _load("ta")["rule.pin_to_receive"]


def test_a_hindi_message_is_answered_in_hindi_via_detection() -> None:
    response = _run(SCAM_HI)
    assert response["language"] == "hi"
    assert response["verdict_message"] == _load("hi")["verdict.scam"]


def test_code_mixed_text_is_answered_in_english_with_language_mixed() -> None:
    response = _run("Refund paane ke liye apna UPI PIN enter karein")
    assert response["language"] == "mixed"
    assert response["verdict_message"] == _load("en")["verdict.scam"]  # no mixed.json: English fallback


@pytest.mark.parametrize("hint", ["en", "ta", "hi"])
def test_the_users_choice_overrides_detection_of_the_output_language(hint: str) -> None:
    # English text (detected "en"), but the user asked for another output language.
    response = _run(SCAM_EN, hint=hint)
    assert response["language"] == hint
    assert response["verdict_message"] == _load(hint)["verdict.scam"]
    assert response["reasons"][0]["message"] == _load(hint)["rule.pin_to_receive"]


def test_an_invalid_hint_is_ignored_in_favour_of_detection() -> None:
    assert _run(SCAM_HI, hint="klingon")["language"] == "hi"


@pytest.mark.parametrize("hint", ["en", "ta", "hi"])
def test_the_override_never_removes_detection_only_the_output_language(hint: str) -> None:
    # A Hindi scam with the WRONG language chosen must still be caught -- found
    # by driving the UI (Hindi text, "Tamil" selected, came back SAFE). The
    # override picks the output language and may ADD rule variants, never subtract.
    response = _run(SCAM_HI, hint=hint)
    assert response["verdict"]["level"] == "SCAM"
    assert response["reasons"][0]["code"] == "R001_PIN_TO_RECEIVE"
    assert response["language"] == hint  # ...rendered in the language the user asked for


# --- channel data is never translated ---------------------------------------------------------------------------


def test_channel_names_numbers_and_urls_are_identical_in_every_language() -> None:
    plans = {lang: _run(SCAM_EN, hint=lang, money_lost=True)["action_plan"] for lang in LANGS}
    for lang in ("ta", "hi"):
        for slot in ("primary", "secondary"):
            assert plans[lang][slot] == plans["en"][slot], f"{lang} {slot} channel differs from English"
    primary = plans["ta"]["primary"]
    official = OFFICIAL_CHANNELS["financial_loss"]
    assert (primary["name"], primary["phone"], primary["url"]) == (official["name"], official["phone"], official["url"])
    assert primary["name"].isascii()  # still the English official name, not a Tamil rendering


def test_no_translation_value_contains_a_channel_number_or_url() -> None:
    # Numbers and URLs live only in OFFICIAL_CHANNELS; translations must not
    # smuggle a second copy that could drift or be wrong.
    numbers = {c["phone"] for c in OFFICIAL_CHANNELS.values() if c.get("phone")}
    urls = {c["url"] for c in OFFICIAL_CHANNELS.values() if c.get("url")}
    for lang in LANGS:
        for key, value in _load(lang).items():
            for token in numbers | urls:
                assert token not in value, f"{lang} {key} embeds {token}"
            assert "http" not in value, f"{lang} {key}"


# --- API: override field, validation, language in the response -----------------------------------------------------


def _offline(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.delenv("SURAKSHA_OFFLINE", raising=False)


def test_api_detects_language_and_reports_it(monkeypatch) -> None:
    _offline(monkeypatch)
    with TestClient(app) as client:
        body = client.post("/v1/check", data={"text": SCAM_HI}).json()
    assert body["language"] == "hi"
    assert body["verdict_message"] == _load("hi")["verdict.scam"]


def test_api_lang_field_overrides_the_output_language_but_not_detection(monkeypatch) -> None:
    _offline(monkeypatch)
    with TestClient(app) as client:
        body = client.post("/v1/check", data={"text": SCAM_TA, "lang": "en"}).json()
    assert body["language"] == "en"  # answered in English, as asked...
    assert body["verdict"]["level"] == "SCAM"  # ...but the Tamil scam is still caught
    assert body["reasons"][0]["message"] == _load("en")["rule.pin_to_receive"]


def test_api_lang_auto_means_detect(monkeypatch) -> None:
    _offline(monkeypatch)
    with TestClient(app) as client:
        assert client.post("/v1/check", data={"text": SCAM_TA, "lang": "auto"}).json()["language"] == "ta"


def test_api_rejects_an_unsupported_language_plainly(monkeypatch) -> None:
    _offline(monkeypatch)
    with TestClient(app) as client:
        for path in ("/v1/check", "/v1/check/stream"):
            response = client.post(path, data={"text": SCAM_EN, "lang": "fr"})
            assert response.status_code == 400
            assert "Unsupported language" in response.json()["detail"]


def test_api_persists_the_language_on_the_case(monkeypatch) -> None:
    import uuid

    from core.memory.models import Case

    _offline(monkeypatch)
    with TestClient(app) as client:
        case_id = client.post("/v1/check", data={"text": SCAM_HI}).json()["case_id"]

        async def _get() -> Case | None:
            async with app.state.sessionmaker() as session:
                return await session.get(Case, uuid.UUID(case_id))

        case = asyncio.run(_get())
    assert case is not None and case.language == "hi"


def test_stream_final_event_carries_the_language(monkeypatch) -> None:
    _offline(monkeypatch)
    with TestClient(app) as client:
        response = client.post("/v1/check/stream", data={"text": SCAM_TA})
    events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert events[-1]["event"] == "final" and events[-1]["result"]["language"] == "ta"
