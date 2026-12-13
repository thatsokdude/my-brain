"""Multilingual lexical normalization, tokenization, stemming, and search helpers.

Zero external dependencies (Python 3.11+ stdlib only). Supports Latin scripts,
Turkish agglutinative morphology, Persian/Arabic script normalization and
light stemming, Cyrillic, and CJK unigram/bigram tokenization.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Iterable

# Turkish & common extended Latin folding before NFKD stripping
_CHAR_FOLD = str.maketrans({
    # Turkish
    "ç": "c", "Ç": "c",
    "ğ": "g", "Ğ": "g",
    "ı": "i", "I": "i", "İ": "i",
    "ö": "o", "Ö": "o",
    "ş": "s", "Ş": "s",
    "ü": "u", "Ü": "u",
    "â": "a", "Â": "a",
    "î": "i", "Î": "i",
    "û": "u", "Û": "u",
    # German
    "ß": "ss",
    # Persian & Arabic normalization
    "ي": "ی", "ى": "ی", "ئ": "ی",
    "ك": "ک",
    "ة": "ه", "ۀ": "ه",
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ؤ": "و",
    "ـ": "",  # tatweel / kashida
    "\u200c": " ",  # ZWNJ -> space so compounds like کتاب‌ها split cleanly
    "\u200d": "",   # ZWJ
    # Persian / Arabic digits -> ASCII digits
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
    "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
})

# Arabic/Persian diacritics (tashkeel)
_ARABIC_DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")

# CJK Unified Ideographs, Hiragana, Katakana, Hangul
_CJK_RUN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+")

# General word token (Unicode letters/digits plus internal hyphens)
_WORD_RE = re.compile(r"[0-9A-Za-z\u00c0-\u024f\u0400-\u04ff\u0600-\u06ff]+(?:-[0-9A-Za-z\u00c0-\u024f\u0400-\u04ff\u0600-\u06ff]+)*")

# Multilingual conservative stopwords
STOPWORDS: frozenset[str] = frozenset({
    # English
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
    "he", "her", "here", "him", "his", "how", "i", "if", "in", "into", "is",
    "it", "its", "just", "me", "more", "my", "no", "not", "of", "on", "or",
    "our", "out", "she", "should", "so", "some", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "to", "too", "us",
    "very", "was", "we", "were", "what", "when", "where", "which", "who",
    "why", "will", "with", "would", "you", "your",
    # Turkish (folded)
    "acaba", "ama", "ancak", "artik", "asla", "az", "bana", "bazı", "bazi",
    "belki", "ben", "beni", "benim", "bir", "biri", "birkaç", "birkac", "biz",
    "bize", "bizi", "bu", "bunu", "bunun", "cok", "cunku", "da", "daha", "de",
    "degil", "diğer", "diger", "diye", "en", "fakat", "gibi", "hangi", "hani",
    "hem", "hemen", "hep", "hepsi", "her", "hic", "icin", "ile", "ise", "iste",
    "kadar", "kendi", "ki", "kim", "kime", "kimi", "mi", "mu", "nasil", "ne",
    "neden", "nerede", "niye", "o", "olan", "olarak", "oldu", "olur", "ona",
    "onu", "onun", "oysa", "pek", "sadece", "sana", "sen", "seni", "senin",
    "siz", "size", "su", "sunu", "tam", "tum", "var", "ve", "veya", "ya",
    "yani", "yine", "yok", "zaten",
    # Persian (normalized)
    "از", "است", "این", "آن", "ان", "با", "برای", "بر", "به", "بود", "تا",
    "تو", "توسط", "جز", "چه", "چون", "در", "را", "شد", "شما", "که", "ما",
    "من", "می", "نیز", "هر", "هم", "همه", "هست", "و", "ولی", "یا", "یک",
    "های", "ها", "هایش", "تر", "ترین", "اگر", "اما", "باید", "بسیار", "بدون",
    # Arabic (normalized)
    "في", "من", "الي", "على", "علي", "عن", "مع", "هذا", "هذه", "ذلك", "تلك",
    "التي", "الذي", "الذين", "كان", "كانت", "يكون", "هو", "هي", "هم", "نحن",
    "انا", "انت", "انتم", "ما", "ماذا", "كيف", "لماذا", "اين", "متى", "متی",
    "او", "ثم", "بل", "لكن", "قد", "لقد", "لم", "لن", "لا", "نعم", "كل",
    # Spanish
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "al",
    "y", "o", "pero", "por", "para", "con", "sin", "sobre", "entre", "en",
    "es", "son", "fue", "ser", "esta", "este", "estos", "estas", "que", "como",
    "donde", "cuando", "quien", "cual", "mas", "muy", "mi", "tu", "su", "nos",
    # French
    "le", "la", "les", "des", "du", "un", "une", "et", "ou", "mais", "donc",
    "dans", "sur", "sous", "avec", "sans", "pour", "par", "vers", "chez",
    "est", "sont", "etre", "avoir", "qui", "que", "quoi", "dont", "ou",
    "ce", "cet", "cette", "ces", "mon", "ton", "son", "nos", "vos", "leur",
    # German
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem",
    "und", "oder", "aber", "denn", "weil", "dass", "mit", "ohne", "von", "zu",
    "zum", "zur", "auf", "aus", "bei", "nach", "uber", "unter", "vor", "fur",
    "ist", "sind", "war", "waren", "sein", "haben", "hat", "wir", "ihr", "sie",
    # Russian
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то",
    "все", "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за",
    "бы", "по", "только", "ее", "мне", "было", "вот", "от", "меня", "еще",
    "нет", "о", "из", "ему", "теперь", "когда", "даже", "ну", "вдруг", "ли",
    "если", "уже", "или", "ни", "быть", "был", "него", "до", "вас", "нибудь",
    # Chinese & Japanese function characters
    "的", "了", "在", "是", "我", "有", "和", "就", "不", "都", "一", "一个",
    "の", "に", "は", "を", "た", "が", "で", "て", "と", "し", "れ", "さ",
})

# Retired status tokens across all supported languages (folded)
RETIRED_STATUSES: frozenset[str] = frozenset({
    # English
    "superseded", "retired", "archived", "deprecated", "obsolete", "replaced",
    # Turkish
    "arsiv", "arsivlendi", "eski", "emekli", "gecersiz",
    # Persian / Arabic
    "بایگانی", "منسوخ", "قدیمی", "بازنشسته", "مؤرشف", "مورشف", "ملغي", "ملغی",
    # Spanish / French / German / Russian / CJK
    "archivado", "obsoleto", "retirado", "archive", "obsolete", "deprecie",
    "archiviert", "veraltet", "архив", "устарел", "已归档", "已废弃", "アーカイブ",
})

# Turkish nominal suffixes ordered longest-first
_TURKISH_SUFFIXES: tuple[str, ...] = (
    "larindan", "lerinden", "larimiz", "lerimiz", "lariniz", "leriniz",
    "larinda", "lerinde", "larina", "lerine", "larini", "lerini",
    "lardan", "lerden", "larin", "lerin", "larda", "lerde", "larim", "lerim",
    "imiz", "imiz", "umuz", "umuz", "iniz", "unuz",
    "ndan", "nden", "ndan", "inda", "inde", "unda", "unde",
    "inin", "unun", "nin", "nun",
    "dan", "den", "tan", "ten", "lar", "ler", "lik", "luk", "lik",
    "yla", "yle", "la", "le", "da", "de", "ta", "te",
    "in", "un", "im", "um", "si", "su", "yi", "yu", "ya", "ye",
    "i", "u", "a", "e",
)

# Persian suffixes
_PERSIAN_SUFFIXES: tuple[str, ...] = (
    "هایشان", "هایمان", "هایتان", "هایم", "هایت", "هایش",
    "هایی", "های", "ها", "شان", "مان", "تان", "ترین", "تر",
)

# English conservative suffixes
_ENGLISH_SUFFIXES: tuple[str, ...] = (
    "ations", "ation", "ments", "ment", "ities", "ness", "ings", "ing",
    "ied", "ies", "ers", "ed", "es", "s",
)

# Spanish/French/German light suffixes
_EURO_SUFFIXES: tuple[str, ...] = (
    "aciones", "imientos", "ungen", "heiten", "keiten", "ments",
    "acion", "cion", "tion", "ment", "ung", "heit", "keit",
)

# Multilingual correction & preference cues (folded text)
CORRECTION_CUES: tuple[str, ...] = (
    # English
    "no,", "that's wrong", "thats wrong", "you misunderstood", "not like that",
    "from now on", "i prefer", "i told you", "always use", "never use",
    "don't do that", "dont do that", "remember that",
    # Turkish
    "hayir,", "hayir ", "yanlis anladin", "yanlis yaptin", "yanlis oldu",
    "oyle degil", "bundan sonra", "her zaman", "tercih ediyorum",
    "istemiyorum", "demistim", "asla yapma",
    # Persian (normalized)
    "نه،", "نه ", "اشتباه فهمیدی", "اشتباه کردی", "اینطور نیست",
    "از این به بعد", "ترجیح میدم", "ترجیح می دهم", "نمیخوام", "نمی خواهم",
    "همیشه", "قبلا گفتم", "یادت باشه",
    # Arabic (normalized)
    "لا،", "خطا", "فهمت خطا", "ليس هكذا", "من الان فصاعدا",
    "افضل", "لا اريد", "دائما", "اخبرتك",
    # Spanish
    "no, eso", "esta mal", "entendiste mal", "a partir de ahora",
    "prefiero", "no quiero", "te dije", "siempre usa",
    # French
    "non,", "c'est faux", "tu as mal compris", "desormais", "a partir de maintenant",
    "je prefere", "je ne veux pas", "je t'ai dit",
    # German
    "nein,", "das ist falsch", "falsch verstanden", "ab jetzt",
    "ich bevorzuge", "ich mochte nicht", "ich habe gesagt",
    # Russian
    "нет,", "неправильно", "ты неправильно понял", "отныне", "впредь",
    "я предпочитаю", "не хочу", "я говорил",
    # Chinese
    "不对", "错了", "你理解错了", "以后", "我更喜欢", "不要这样", "我说过",
    # Japanese
    "違う", "間違い", "これからは", " предпочита", "の方がいい", "しないで", "言った",
)

OPT_OUT_MARKERS: tuple[str, ...] = (
    "[nosave]", "[no-save]", "[kaydetme]", "[ذخیره نکن]", "[لا تحفظ]",
    "[no guardar]", "[ne pas enregistrer]", "[nicht speichern]", "[不保存]", "[保存しない]",
)


def fold_text(text: str) -> str:
    """Case-fold and normalize Unicode scripts/diacritics for deterministic matching."""
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text)
    text = _ARABIC_DIACRITICS_RE.sub("", text)
    text = text.translate(_CHAR_FOLD)
    # Strip remaining combining accents on Latin characters while preserving Cyrillic/Arabic/CJK
    out: list[str] = []
    for ch in text.lower():
        if ord(ch) < 0x0300:
            decomposed = unicodedata.normalize("NFKD", ch)
            for d in decomposed:
                if not unicodedata.combining(d):
                    out.append(d)
        else:
            out.append(ch)
    return "".join(out)


def _is_latin(token: str) -> bool:
    return all("a" <= ch <= "z" or "0" <= ch <= "9" or ch == "-" for ch in token)


def _is_persian_arabic(token: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in token)


def stem_token(token: str) -> str:
    """Apply conservative, deterministic multi-language light stemming."""
    if not token or len(token) < 4:
        return token

    # Persian / Arabic light stemming
    if _is_persian_arabic(token):
        stem = token
        # Strip Arabic definite article الـ if stem remains >= 3 chars
        if stem.startswith("ال") and len(stem) >= 5:
            stem = stem[2:]
        for suf in _PERSIAN_SUFFIXES:
            if stem.endswith(suf) and len(stem) - len(suf) >= 3:
                stem = stem[: -len(suf)]
                break
        return stem

    if not _is_latin(token):
        return token

    # Keep hyphenated identifiers intact on stem level; callers also index parts
    if "-" in token:
        return token

    # Turkish nominal suffix stripping (requires len >= 5, floor >= 3/4)
    # Apply only when token looks Turkish or ends with a strong Turkish nominal suffix
    stem = token
    if len(stem) >= 5:
        for suf in _TURKISH_SUFFIXES:
            min_root = 3 if suf in ("lar", "ler") else 4
            if stem.endswith(suf) and len(stem) - len(suf) >= min_root:
                candidate = stem[: -len(suf)]
                # Avoid mangling common English words on single-vowel endings
                if len(suf) == 1 and suf in ("a", "e", "i", "u"):
                    # Only strip single-vowel Turkish possessive/accusative when preceding char is consonant
                    # and token isn't a common English vowel-ending word pattern
                    if candidate[-1] in "aeiou":
                        continue
                    if suf == "e" and len(candidate) >= 4:
                        # English silent-e is far more common than Turkish dative; skip single 'e'
                        continue
                # Consonant softening restoration: b -> p, g -> k after vowel (kitabı -> kitap, örneği -> örnek)
                if len(candidate) >= 3 and candidate[-2] in "aeiou":
                    if candidate.endswith("b"):
                        candidate = candidate[:-1] + "p"
                    elif candidate.endswith("g"):
                        candidate = candidate[:-1] + "k"
                # Prefer Turkish stripping on unambiguous multi-char Turkish suffixes
                if len(suf) >= 2 and suf not in ("in", "ed", "es", "er", "en"):
                    return candidate
                if suf in ("i", "u") and len(candidate) >= 4 and candidate[-1] not in "aeiou":
                    # e.g. farki -> fark, kitabi -> kitap, ornegi -> ornek
                    return candidate

    # English conservative light stemming
    for suf in _ENGLISH_SUFFIXES:
        min_root = 4 if len(suf) <= 2 else 3
        if stem.endswith(suf) and len(stem) - len(suf) >= min_root:
            if suf == "s" and (stem.endswith("ss") or stem.endswith("us") or stem.endswith("is")):
                continue
            if suf == "ies":
                return stem[:-3] + "y"
            if suf == "ied":
                return stem[:-3] + "y"
            return stem[: -len(suf)]

    # Spanish / French / German light stemming
    for suf in _EURO_SUFFIXES:
        if stem.endswith(suf) and len(stem) - len(suf) >= 4:
            return stem[: -len(suf)]

    return stem


def tokenize(text: str, *, remove_stopwords: bool = True, stem: bool = True) -> list[str]:
    """Tokenize multilingual text into folded (and optionally stemmed) lexical terms.

    Handles:
    - Space-separated scripts (Latin, Turkish, Persian, Arabic, Cyrillic)
    - Hyphenated compounds (emits both the full compound and its parts)
    - CJK scripts (emits unigrams and overlapping bigrams for BM25 recall)
    """
    folded = fold_text(text)
    if not folded:
        return []

    tokens: list[str] = []

    # 1. Word-based scripts
    for match in _WORD_RE.finditer(folded):
        raw = match.group(0)
        if len(raw) > 64:
            # Skip pasted hashes, hex calldata, or base64 blobs
            continue
        if "-" in raw:
            parts = [p for p in raw.split("-") if p]
            candidates = [raw] + (parts if len(parts) > 1 else [])
        else:
            candidates = [raw]
        for tok in candidates:
            if len(tok) == 1 and not tok.isdigit():
                continue
            if remove_stopwords and tok in STOPWORDS:
                continue
            term = stem_token(tok) if stem else tok
            if remove_stopwords and term in STOPWORDS:
                continue
            if term:
                tokens.append(term)

    # 2. CJK runs (Chinese, Japanese, Korean)
    for match in _CJK_RUN_RE.finditer(folded):
        run = match.group(0)
        if len(run) == 1:
            if not (remove_stopwords and run in STOPWORDS):
                tokens.append(run)
        else:
            for i in range(len(run)):
                ch = run[i]
                if not (remove_stopwords and ch in STOPWORDS):
                    tokens.append(ch)
                if i + 1 < len(run):
                    bg = run[i : i + 2]
                    if not (remove_stopwords and bg in STOPWORDS):
                        tokens.append(bg)

    return tokens


def is_retired_status(status: str | None) -> bool:
    """Return True if a note's status begins with a retired/archived word in any language."""
    if not status or not isinstance(status, str):
        return False
    first = fold_text(status).split()
    return bool(first and first[0] in RETIRED_STATUSES)


def has_opt_out_marker(text: str) -> bool:
    """Return True if text contains a [nosave] / [kaydetme] / multilingual opt-out marker."""
    folded = fold_text(text)
    return any(fold_text(marker) in folded for marker in OPT_OUT_MARKERS)


def detect_correction_cue(prompt: str) -> str | None:
    """Detect whether a short human prompt contains a correction/preference cue in any language."""
    if not prompt or len(prompt) > 600:
        return None
    if has_opt_out_marker(prompt):
        return None
    folded = fold_text(prompt).strip()
    for cue in CORRECTION_CUES:
        fc = fold_text(cue)
        if fc.endswith(",") or fc.endswith("،") or fc.endswith(" "):
            if folded.startswith(fc.strip()):
                return cue
        elif fc in folded:
            return cue
    return None


def levenshtein(a: str, b: str, max_dist: int = 2) -> int:
    """Bounded Levenshtein edit distance for fast typo / near-name lookup."""
    if a == b:
        return 0
    if abs(len(a) - len(b)) > max_dist:
        return max_dist + 1
    if len(a) > len(b):
        a, b = b, a
    prev = list(range(len(a) + 1))
    for i, cb in enumerate(b, start=1):
        curr = [i]
        row_min = i
        for j, ca in enumerate(a, start=1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr.append(val)
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev = curr
    return prev[-1]


def find_near_name(word: str, vocabulary: Iterable[str], max_dist: int = 2) -> str | None:
    """Find a unique close spelling match for an unknown word (>= 5 chars)."""
    folded = fold_text(word)
    if len(folded) < 5:
        return None
    best_dist = max_dist + 1
    matches: list[str] = []
    seen: set[str] = set()
    for cand in vocabulary:
        fc = fold_text(cand)
        if not fc or fc in seen or fc == folded:
            continue
        seen.add(fc)
        dist = levenshtein(folded, fc, max_dist=max_dist)
        if dist < best_dist:
            best_dist = dist
            matches = [fc]
        elif dist == best_dist:
            matches.append(fc)
    return matches[0] if len(matches) == 1 and best_dist <= max_dist else None


def load_query_aliases(vault_root: Path) -> dict[str, str]:
    """Load optional vault query aliases (knowledge/query-aliases.json or knowledge/v3/query-aliases.json)."""
    for rel in ("knowledge/query-aliases.json", "knowledge/v3/query-aliases.json"):
        path = vault_root / rel
        if path.is_file() and not path.is_symlink():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return {
                        fold_text(str(k)): fold_text(str(v))
                        for k, v in raw.items()
                        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
                    }
            except (OSError, ValueError):
                pass
    return {}


def load_glossary(vault_root: Path, max_bytes: int = 65536, max_lines: int = 512) -> list[list[str]]:
    """Load cross-lingual synonym groups from knowledge/Glossary.md (or knowledge/Sozluk.md).

    Format (one synonym group per line):
        - auth = authentication = kimlik doğrulama = احراز هویت = autenticación
    """
    groups: list[list[str]] = []
    for rel in ("knowledge/Glossary.md", "knowledge/Sozluk.md"):
        path = vault_root / rel
        if not path.is_file() or path.is_symlink():
            continue
        try:
            raw_bytes = path.read_bytes()[:max_bytes]
            text = raw_bytes.decode("utf-8-sig", errors="ignore")
        except OSError:
            continue
        lines = text.splitlines()[:max_lines]
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            stripped = stripped.lstrip("-*• ").strip()
            parts = [p.strip() for p in stripped.split("=") if p.strip()]
            if len(parts) >= 2:
                groups.append(parts)
    return groups


def expand_with_glossary(
    query: str,
    groups: list[list[str]],
    *,
    max_per_term: int = 8,
    max_total: int = 16,
) -> list[str]:
    """Return additional synonym terms from the glossary matching the query."""
    if not groups or not query:
        return []
    q_folded = fold_text(query)
    q_tokens = set(tokenize(query, remove_stopwords=True, stem=True))
    added: list[str] = []
    seen = set(q_tokens)

    for group in groups:
        matched_idx: int | None = None
        for idx, phrase in enumerate(group):
            p_tokens = set(tokenize(phrase, remove_stopwords=True, stem=True))
            if (p_tokens and p_tokens.issubset(q_tokens)) or (fold_text(phrase) in q_folded and len(fold_text(phrase)) >= 3):
                matched_idx = idx
                break
        if matched_idx is None:
            continue
        per_group = 0
        for idx, phrase in enumerate(group):
            if idx == matched_idx:
                continue
            for tok in tokenize(phrase, remove_stopwords=True, stem=True):
                if tok not in seen:
                    seen.add(tok)
                    added.append(tok)
                    per_group += 1
                    if per_group >= max_per_term or len(added) >= max_total:
                        break
            if per_group >= max_per_term or len(added) >= max_total:
                break
        if len(added) >= max_total:
            break
    return added
