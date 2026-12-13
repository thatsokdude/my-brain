# Contributing to My Brain

Thank you for helping build an open, local-first, multilingual second brain for every AI agent!

## Core Principles

1. **Zero mandatory runtime dependencies** — Keep `my_brain/` 100% Python 3.11+ standard library.
2. **Markdown is the source of truth** — Never hide user knowledge inside proprietary binary formats.
3. **Never silently overwrite user notes** — Respect cooperative locks, SHA-256 preconditions, and managed-file manifests.
4. **First-class multilinguality** — Avoid hardcoding English-only or single-language assumptions in tokenization, cues, or UI.

## Adding a New Language (5 Minutes!)

1. Copy `my_brain/i18n/locales/en.json` to `my_brain/i18n/locales/<code>.json` and translate the strings.
2. Register the language code in `SUPPORTED_LANGUAGES` inside `my_brain/i18n/__init__.py` (set `"dir": "rtl"` for right-to-left scripts).
3. Optionally add stopwords, correction cues, and retired status words in `my_brain/i18n/nlp.py`.
4. Add unit tests in `tests/test_i18n_nlp.py` and run `pytest -v`.

## Local Development

```bash
git clone https://github.com/thatsokdude/my-brain.git
cd my-brain
pip install -e ".[dev]"
pytest -v
```
