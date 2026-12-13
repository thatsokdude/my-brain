"""Multilingual secret, credential, and wallet-seed scanner.

Prevents API keys, private keys, JWTs, database URLs with credentials,
crypto recovery seed phrases, and labeled secrets in multiple languages
from entering vault notes, receipts, observations, or automatic context.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SecretFinding:
    kind: str
    line: int
    snippet_preview: str  # Never contains the actual secret value!


_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_pem", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("openai_api_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("anthropic_api_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("stripe_live_key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("url_with_credentials", re.compile(r"\b(?:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://[^/\s:@]{2,}:[^/\s@]{4,}@[^\s]+")),
    ("telegram_bot_token", re.compile(r"\b[0-9]{8,11}:[A-Za-z0-9_-]{35}\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{24,}\b")),
    # Multilingual labeled secret assignments (EN, TR, FA, AR, ES, FR, DE, RU, ZH, JA)
    (
        "labeled_secret",
        re.compile(
            r"(?i)(?:^|[\s,;(\[])(?:"
            r"api[_ -]?key|api[_ -]?secret|access[_ -]?token|auth[_ -]?token|"
            r"secret[_ -]?key|client[_ -]?secret|private[_ -]?key|bearer[_ -]?token|"
            r"password|passwd|passphrase|seed[_ -]?phrase|recovery[_ -]?phrase|mnemonic|"
            # Turkish
            r"sifre|şifre|parola|gizli[_ -]?anahtar|kurtarma[_ -]?kelime(?:si|leri)?|cuzdan[_ -]?kelime(?:si|leri)?|"
            # Persian / Arabic
            r"رمز\s*عبور|کلید\s*خصوصی|عبارت\s*بازیابی|کلمه\s*مرور|مفتاح\s*سري|"
            # Spanish / French / German / Russian / CJK
            r"contrasena|contraseña|clave[_ -]?secreta|mot[_ -]?de[_ -]?passe|cle[_ -]?secrete|"
            r"passwort|geheimschlussel|пароль|секретный\s*ключ|密码|密钥|パスワード|秘密鍵"
            r")\s*[:=]\s*['\"]?([A-Za-z0-9+/=._-]{12,})['\"]?"
        ),
    ),
)

# Common BIP-39 English seed words subset (high-signal words to detect 12/24 word mnemonics)
_BIP39_SAMPLE = frozenset({
    "abandon", "ability", "able", "about", "above", "absent", "absorb", "abstract",
    "absurd", "abuse", "access", "accident", "account", "accuse", "achieve", "acid",
    "acoustic", "acquire", "across", "act", "action", "actor", "actress", "actual",
    "adapt", "add", "addict", "address", "adjust", "admit", "adult", "advance",
    "advice", "aerobic", "affair", "afford", "afraid", "again", "age", "agent",
    "agree", "ahead", "aim", "air", "airport", "aisle", "alarm", "album",
    "alcohol", "alert", "alien", "all", "alley", "allow", "almost", "alone",
    "alpha", "already", "also", "alter", "always", "amateur", "amazing", "among",
    "amount", "amused", "analyst", "anchor", "ancient", "anger", "angle", "angry",
    "animal", "ankle", "announce", "annual", "another", "answer", "antenna", "antique",
    "anxiety", "any", "apart", "apology", "appear", "apple", "approve", "april",
    "arch", "arctic", "area", "arena", "argue", "arm", "armed", "armor",
    "army", "around", "arrange", "arrest", "arrive", "arrow", "art", "artefact",
    "artist", "artwork", "ask", "aspect", "assault", "asset", "assist", "assume",
    "asthma", "athlete", "atom", "attack", "attend", "attitude", "attract", "auction",
    "audit", "august", "aunt", "author", "auto", "autumn", "average", "avocado",
    "avoid", "awake", "aware", "away", "awesome", "awful", "awkward", "axis",
    "baby", "bachelor", "bacon", "badge", "bag", "balance", "balcony", "ball",
    "bamboo", "banana", "banner", "bar", "barely", "bargain", "barrel", "base",
    "basic", "basket", "battle", "beach", "bean", "beauty", "because", "become",
    "beef", "before", "begin", "behave", "behind", "believe", "below", "belt",
    "bench", "benefit", "best", "betray", "better", "between", "beyond", "bicycle",
    "bid", "bike", "bind", "biology", "bird", "birth", "bitter", "black",
    "blade", "blame", "blanket", "blast", "bleak", "bless", "blind", "blood",
    "blossom", "blouse", "blue", "blur", "blush", "board", "boat", "body",
    "boil", "bomb", "bone", "bonus", "book", "boost", "border", "boring",
    "borrow", "boss", "bottom", "bounce", "box", "boy", "bracket", "brain",
    "brand", "brass", "brave", "bread", "breeze", "brick", "bridge", "brief",
    "bright", "bring", "brisk", "broccoli", "broken", "bronze", "broom", "brother",
    "brown", "brush", "bubble", "buddy", "budget", "buffalo", "build", "bulb",
    "bulk", "bullet", "bundle", "bunker", "burden", "burger", "burst", "bus",
    "business", "busy", "butter", "buyer", "buzz", "cabbage", "cabin", "cable",
    "cactus", "cage", "cake", "call", "calm", "camera", "camp", "can",
    "canal", "cancel", "candy", "cannon", "canoe", "canvas", "canyon", "capable",
    "capital", "captain", "car", "carbon", "card", "cargo", "carpet", "carry",
    "cart", "case", "cash", "casino", "castle", "casual", "cat", "catalog",
    "catch", "category", "cattle", "caught", "cause", "caution", "cave", "ceiling",
    "celery", "cement", "census", "century", "cereal", "certain", "chair", "chalk",
    "champion", "change", "chaos", "chapter", "charge", "chase", "chat", "cheap",
    "check", "cheese", "chef", "cherry", "chest", "chicken", "chief", "child",
    "chimney", "choice", "choose", "chronic", "chuckle", "chunk", "churn", "cigar",
    "cinnamon", "circle", "citizen", "city", "civil", "claim", "clap", "clarify",
    "claw", "clay", "clean", "clerk", "clever", "click", "client", "cliff",
    "climb", "clinic", "clip", "clock", "clog", "close", "cloth", "cloud",
    "clown", "club", "clump", "cluster", "clutch", "coach", "coast", "coconut",
    "code", "coffee", "coil", "coin", "collect", "color", "column", "combine",
    "come", "comfort", "comic", "common", "company", "concert", "conduct", "confirm",
    "congress", "connect", "consider", "control", "convince", "cook", "cool", "copper",
    "copy", "coral", "core", "corn", "correct", "cost", "cotton", "couch",
    "country", "couple", "course", "cousin", "cover", "coyote", "crack", "cradle",
    "craft", "cram", "crane", "crash", "crater", "crawl", "crazy", "cream",
    "credit", "creek", "crew", "cricket", "crime", "crisp", "critic", "crop",
    "cross", "crouch", "crowd", "crucial", "cruel", "cruise", "crumble", "crunch",
    "crush", "cry", "crystal", "cube", "culture", "cup", "cupboard", "curious",
    "current", "curtain", "curve", "cushion", "custom", "cute", "cycle", "zoo",
})

_PLACEHOLDER_VALUES = frozenset({
    "example", "placeholder", "changeme", "your_api_key", "your-api-key",
    "xxxxxxxxxxxx", "000000000000", "test_token_placeholder", "redacted",
    "<api-key>", "<secret>", "<token>", "<password>",
})

_SENSITIVE_PATH_PARTS = frozenset({
    "secrets", "secret", "credentials", "private-keys", "wallets", "gizli", "sifreler",
})


def _looks_placeholder(val: str) -> bool:
    low = val.strip().lower()
    if low in _PLACEHOLDER_VALUES:
        return True
    if low.startswith(("your_", "your-", "example_", "dummy_", "fake_", "sample_")):
        return True
    if len(set(low)) <= 2:
        return True
    return False


def scan_text_for_secrets(text: str) -> list[SecretFinding]:
    """Scan text and return any detected secret findings without exposing raw values."""
    if not text:
        return []
    findings: list[SecretFinding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for kind, pattern in _SECRET_PATTERNS:
            m = pattern.search(line)
            if not m:
                continue
            val = m.group(1) if m.lastindex else m.group(0)
            if _looks_placeholder(val):
                continue
            findings.append(SecretFinding(kind=kind, line=lineno, snippet_preview=f"[{kind} at line {lineno}]"))
            break

        # Detect 12+ consecutive lowercase words heavily overlapping BIP-39 wordlist
        words = re.findall(r"\b[a-z]{3,8}\b", line.lower())
        if len(words) in (12, 15, 18, 21, 24):
            hits = sum(1 for w in words if w in _BIP39_SAMPLE)
            if hits >= 8:
                findings.append(
                    SecretFinding(
                        kind="wallet_seed_phrase",
                        line=lineno,
                        snippet_preview=f"[wallet_seed_phrase at line {lineno}]",
                    )
                )
    return findings


def has_secret(text: str) -> SecretFinding | None:
    """Return the first detected secret finding, or None if clean."""
    findings = scan_text_for_secrets(text)
    return findings[0] if findings else None


def is_sensitive_path(rel_path: str) -> bool:
    """Return True if a vault-relative path points into a sensitive/private folder or file."""
    parts = [p.lower() for p in rel_path.replace("\\", "/").split("/") if p]
    for p in parts:
        if p in _SENSITIVE_PATH_PARTS or p.startswith(("private-", ".env")):
            return True
    return False


def redact_url_secrets(url: str) -> bool:
    """Return True if a URL contains embedded credentials or known secret query params."""
    if has_secret(url):
        return True
    if re.search(r"(?i)[?&](?:api_key|token|access_token|secret|password|key)=[^&\s]{8,}", url):
        return True
    return False
