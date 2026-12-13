"""Internationalization (i18n) engine for My Brain.

Supports 10 built-in languages (en, tr, fa, ar, es, fr, de, zh, ja, ru) with
automatic RTL metadata, graceful fallback to English, and custom user locale
packs placed in `<vault>/.my-brain/locales/<lang>.json`.
"""

from __future__ import annotations

import json
import locale
import os
from pathlib import Path
from typing import Any

LOCALES_DIR = Path(__file__).resolve().parent / "locales"
DEFAULT_LANG = "en"
RTL_LANGUAGES = frozenset({"fa", "ar", "he", "ur"})

SUPPORTED_LANGUAGES: dict[str, dict[str, str]] = {
    "en": {"name": "English", "native": "English", "dir": "ltr"},
    "tr": {"name": "Turkish", "native": "Türkçe", "dir": "ltr"},
    "fa": {"name": "Persian", "native": "فارسی", "dir": "rtl"},
    "ar": {"name": "Arabic", "native": "العربية", "dir": "rtl"},
    "es": {"name": "Spanish", "native": "Español", "dir": "ltr"},
    "fr": {"name": "French", "native": "Français", "dir": "ltr"},
    "de": {"name": "German", "native": "Deutsch", "dir": "ltr"},
    "zh": {"name": "Chinese", "native": "中文", "dir": "ltr"},
    "ja": {"name": "Japanese", "native": "日本語", "dir": "ltr"},
    "ru": {"name": "Russian", "native": "Русский", "dir": "ltr"},
}

_CACHE: dict[str, dict[str, Any]] = {}


def normalize_lang(lang: str | None) -> str:
    """Normalize a language tag like 'fa_IR.UTF-8' or 'tr-TR' into 'fa' or 'tr'."""
    if not lang:
        return DEFAULT_LANG
    code = lang.strip().lower().replace("_", "-").split(".")[0].split("-")[0]
    if code in SUPPORTED_LANGUAGES:
        return code
    if (LOCALES_DIR / f"{code}.json").is_file():
        return code
    return DEFAULT_LANG


def detect_language(
    explicit: str | None = None,
    vault_root: Path | None = None,
    state_dir: Path | None = None,
) -> str:
    """Resolve active language in priority order:
    1. Explicit CLI flag (--lang)
    2. MY_BRAIN_LANG environment variable
    3. Vault preference in state_dir/preferences.json or vault/.my-brain.json
    4. System OS locale
    5. English ('en')
    """
    if explicit:
        return normalize_lang(explicit)

    env_lang = os.environ.get("MY_BRAIN_LANG")
    if env_lang:
        return normalize_lang(env_lang)

    for candidate in _preference_files(vault_root, state_dir):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("language"), str):
                    return normalize_lang(data["language"])
            except (OSError, ValueError):
                pass

    try:
        sys_loc = locale.getlocale()[0]
        if sys_loc:
            code = sys_loc.lower().replace("_", "-").split("-")[0]
            if code in SUPPORTED_LANGUAGES:
                return code
    except Exception:
        pass

    return DEFAULT_LANG


def _preference_files(vault_root: Path | None, state_dir: Path | None) -> list[Path]:
    paths: list[Path] = []
    if state_dir is not None:
        paths.append(Path(state_dir) / "preferences.json")
    if vault_root is not None:
        paths.append(Path(vault_root) / ".my-brain.json")
        paths.append(Path(vault_root) / ".my-brain" / "config.json")
    return paths


def is_rtl(lang: str) -> bool:
    return normalize_lang(lang) in RTL_LANGUAGES


def text_direction(lang: str) -> str:
    return "rtl" if is_rtl(lang) else "ltr"


def load_locale(lang: str, extra_dir: Path | None = None) -> dict[str, Any]:
    """Load a locale dictionary merged on top of English defaults."""
    code = normalize_lang(lang)
    cache_key = f"{code}:{extra_dir}" if extra_dir else code
    if cache_key in _CACHE:
        return _CACHE[cache_key]

    base = _read_json_file(LOCALES_DIR / f"{DEFAULT_LANG}.json")
    merged = dict(base)
    if code != DEFAULT_LANG:
        merged.update(_read_json_file(LOCALES_DIR / f"{code}.json"))
    if extra_dir is not None:
        custom = Path(extra_dir) / f"{code}.json"
        if custom.is_file():
            merged.update(_read_json_file(custom))

    _CACHE[cache_key] = merged
    return merged


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def t(key: str, lang: str = DEFAULT_LANG, extra_dir: Path | None = None, **kwargs: Any) -> str:
    """Translate a dotted message key with optional Python format placeholders."""
    catalog = load_locale(lang, extra_dir=extra_dir)
    template = catalog.get(key)
    if not isinstance(template, str):
        template = load_locale(DEFAULT_LANG).get(key, key)
    if kwargs:
        try:
            return template.format(**kwargs)
        except Exception:
            return template
    return template


def list_languages() -> list[dict[str, str]]:
    """Return metadata for all supported built-in languages."""
    return [
        {"code": code, **meta}
        for code, meta in SUPPORTED_LANGUAGES.items()
    ]


__all__ = [
    "DEFAULT_LANG",
    "LOCALES_DIR",
    "RTL_LANGUAGES",
    "SUPPORTED_LANGUAGES",
    "detect_language",
    "is_rtl",
    "list_languages",
    "load_locale",
    "normalize_lang",
    "t",
    "text_direction",
]
