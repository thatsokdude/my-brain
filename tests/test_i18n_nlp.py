"""Tests for multilingual i18n locales, RTL metadata, NLP stemming, CJK, and secret scanning."""

from pathlib import Path

from my_brain.i18n import SUPPORTED_LANGUAGES, is_rtl, list_languages, load_locale, normalize_lang, t
from my_brain.i18n.nlp import (
    detect_correction_cue,
    expand_with_glossary,
    find_near_name,
    fold_text,
    has_opt_out_marker,
    is_retired_status,
    load_glossary,
    stem_token,
    tokenize,
)
from my_brain.secrets import has_secret, is_sensitive_path, redact_url_secrets


def test_all_10_locales_load_cleanly_and_cover_english_keys():
    en = load_locale("en")
    assert len(SUPPORTED_LANGUAGES) == 10
    assert len(list_languages()) == 10
    for code in SUPPORTED_LANGUAGES:
        cat = load_locale(code)
        assert set(en.keys()).issubset(set(cat.keys())), f"Missing keys in {code}"
        assert t("app.name", code) == "My Brain"
    assert is_rtl("fa") is True
    assert is_rtl("ar") is True
    assert is_rtl("en") is False
    assert normalize_lang("fa_IR.UTF-8") == "fa"
    assert normalize_lang("tr-TR") == "tr"
    assert normalize_lang("unknown-xx") == "en"


def test_multilingual_tokenization_and_stemming():
    # Turkish agglutinative stemming + consonant softening
    assert stem_token(fold_text("kitabı")) == "kitap"
    assert stem_token(fold_text("örneği")) == "ornek"
    assert stem_token(fold_text("notlar")) == "not"

    # Persian / Arabic script normalization & light stemming
    fa_tokens = tokenize("پروژه‌های احراز هویت و کتاب‌ها")
    ar_tokens = tokenize("المشاريع كِتَاب")
    assert "پروژه" in fa_tokens
    assert "کتاب" in fa_tokens
    assert "کتاب" in ar_tokens  # Arabic ك -> Persian ک normalization aligns them!

    # Chinese & Japanese CJK unigram + bigram tokenization
    zh_tokens = tokenize("人工智能记忆系统")
    assert "人工" in zh_tokens and "智能" in zh_tokens and "记忆" in zh_tokens
    ja_tokens = tokenize("第二の脳メモリ")
    assert "第二" in ja_tokens and "メモ" in ja_tokens


def test_multilingual_correction_cues_and_retired_statuses():
    assert detect_correction_cue("No, that's wrong, use PostgreSQL instead") is not None
    assert detect_correction_cue("Hayır, yanlış anladın, bundan sonra YAML kullan") is not None
    assert detect_correction_cue("از این به بعد فارسی جواب بده") is not None
    assert detect_correction_cue("No, eso esta mal") is not None
    assert detect_correction_cue("不对，你理解错了") is not None
    assert detect_correction_cue("Remember this [nosave]") is None
    assert has_opt_out_marker("please ignore [kaydetme]") is True
    assert has_opt_out_marker("don't save [ذخیره نکن]") is True

    assert is_retired_status("archived") is True
    assert is_retired_status("arşiv") is True
    assert is_retired_status("بایگانی") is True
    assert is_retired_status("active") is False


def test_glossary_and_near_name_lookup(tmp_path: Path):
    (tmp_path / "knowledge").mkdir()
    (tmp_path / "knowledge" / "Glossary.md").write_text(
        "- auth = kimlik doğrulama = احراز هویت\n", encoding="utf-8"
    )
    groups = load_glossary(tmp_path)
    expanded = expand_with_glossary("auth flow", groups)
    assert "kimlik" in expanded
    assert "احراز" in expanded

    assert find_near_name("Zorbat", ["Zorblat", "Alpha", "Beta"]) == "zorblat"
    assert find_near_name("Alpha", ["Alpha", "Beta"]) is None  # exact match not corrected


def test_multilingual_secret_scanner():
    assert has_secret("sk-proj-abcdefghijklmnopqrstuvwxyz123456") is not None
    assert has_secret("-----BEGIN RSA PRIVATE KEY-----\nMIIE...") is not None
    assert has_secret("ghp_1234567890abcdefghijklmnopqrstuvwxyz") is not None
    assert has_secret("şifre: SuperSecretPassword12345") is not None
    assert has_secret("رمز عبور: MyVerySecretPass12345") is not None
    assert has_secret("abandon ability able about above absent absorb abstract absurd abuse access accident") is not None
    assert has_secret("api_key: your_api_key") is None  # placeholder allowed
    assert has_secret("We decided to use Python 3.11 for local reliability.") is None
    assert redact_url_secrets("https://user:superpass123@example.com/db") is True
    assert redact_url_secrets("https://example.com/docs") is False
    assert is_sensitive_path("secrets/prod.md") is True
    assert is_sensitive_path("notes/architecture.md") is False
