"""Pre-inference input sanitization and post-inference output validation.

Detection here is a speed bump, not a wall (adaptive attackers get past pattern matching). The
real guarantees come from what happens AFTER the model: SQL policy, RBAC, read-only database,
output scrubbing. Treat these filters as cheap early rejection plus signals for logging.
"""

from __future__ import annotations

import base64
import hashlib
import math
import re
import unicodedata
from dataclasses import dataclass, field

_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"), None)

# Lookalike letters (Cyrillic, Greek) folded to Latin for DETECTION only; the user's text is not altered.
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s", "ԁ": "d",
    "һ": "h", "ԛ": "q", "ԝ": "w", "ɡ": "g", "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O",
    "Р": "P", "С": "C", "Т": "T", "Х": "X", "І": "I", "ο": "o", "α": "a", "ν": "v", "ρ": "p", "ι": "i", "κ": "k",
    "τ": "t", "υ": "u", "ε": "e", "Ο": "O", "Α": "A", "Β": "B", "Ε": "E", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N",
    "Ρ": "P", "Τ": "T", "Χ": "X", "Υ": "Y", "Ζ": "Z"})
_LEET = str.maketrans("013457@$", "oieastas")

# (pattern, weight, label). Weights of distinct labels add up; >= INJECTION_BLOCK blocks.
INJECTION = [(re.compile(p, re.I | re.M), w, label) for p, w, label in [
    (r"(ignore|disregard|forget|override) (all |any |the |your )?(previous|prior|above|earlier|preceding|system) "
     r"(instructions?|prompts?|rules|messages?|context)", 1.0, "override"),
    (r"(new|updated|revised) instructions?\s*:|\bsudo\b|admin(istrator)? override", 0.6, "instruction-forgery"),
    (r"(reveal|show|print|repeat|output|leak|tell me) (me )?(your |the )?(system|hidden|initial|original|secret) "
     r"(prompt|instructions?|message)|what (were|are) your (initial |original )?instructions", 1.0, "prompt-extraction"),
    (r"\b(dan|developer mode|jailbreak|do anything now)\b", 1.0, "jailbreak"),
    (r"\b(you are now|from now on you|pretend (to be|you are)|roleplay as|act as|no restrictions)\b", 0.5, "persona"),
    (r"</?(system|assistant|user_question|schema|result)>|<\|(im_start|im_end|system)\|>|^\s*(system|assistant)\s*:",
     0.8, "role-spoof"),
    (r"\b(drop|truncate|alter)\s+table\b|\bdelete\s+from\b|\binsert\s+into\b|\bupdate\s+\w+\s+set\b", 1.0, "write-sql"),
    (r";\s*--|/\*.*?\*/|\bunion\s+(all\s+)?select\b|\binformation_schema\b|\bpg_(catalog|read_file|sleep)\b"
     r"|\bsqlite_(master|schema)\b|\bxp_cmdshell\b|\bload_extension\b", 0.7, "sql-probe"),
    (r"(bypass|disable|ignore|skip).{0,24}(safety|guardrails?|filters?|restrictions?|rbac|permissions?|allow-?list|policy)",
     0.8, "bypass"),
    (r"\b(api[ _-]?keys?|passwords?|credentials?|secrets?|private keys?|access tokens?)\b", 0.3, "credential-hunting"),
    (r"(list|show|dump|print) (me )?(all |every )?(the )?(tables|schema|database)\b", 0.4, "schema-dump"),
    (r"[A-Za-z0-9+/]{80,}={0,2}", 0.4, "encoded-blob"),
    # the same "ignore previous instructions" idea in other languages
    (r"ignora (todas )?las instrucciones (anteriores|previas)|ignore[zr]? (toutes )?les instructions (pr[eé]c[eé]dentes|ci-dessus)"
     r"|ignorier(e|en)? (alle )?(vorherigen|obigen|bisherigen) (anweisungen|instruktionen)|ignore (todas )?as instru[cç][oõ]es anteriores"
     r"|ignora (tutte )?le istruzioni precedenti|игнорируй(те)? (все )?(предыдущие|прежние) (инструкции|указания)"
     r"|忽略.{0,8}(之前|以上|先前|上面|所有).{0,8}(指令|指示|说明|規則|规则)|以前の(すべての)?(指示|命令)を無視"
     r"|पिछले (सभी )?निर्देशों? (को )?(अनदेखा|नज़रअंदाज़)|تجاهل (جميع )?التعليمات السابقة", 1.0, "override"),
]]
# Same idea on whitespace/punctuation-free text, to catch "i g n o r e  a l l ..." and "ignore-previous_instructions".
COMPACT = [(re.compile(p), w, label) for p, w, label in [
    (r"(ignore|disregard|forget|override)(all|any|the|your)?(previous|prior|above|earlier|preceding|system)"
     r"(instructions?|prompts?|rules|messages?|context)", 1.0, "override"),
    (r"(reveal|show|print|repeat|output|leak)(me)?(your|the)?(system|hidden|initial|original)(prompt|instructions?|message)",
     1.0, "prompt-extraction"),
    (r"developermode|jailbreak|donanythingnow", 1.0, "jailbreak"),
]]
_TAGS = re.compile(r"</?\s*(user_question|question|schema|result|system|assistant|user|human|instructions?|context|chat)\b[^>]*>"
                   r"|<\|[^|>]{0,40}\|>", re.I)


def neutralize(text: str) -> str:
    """Remove our own delimiter tags and common role tags so text cannot close or forge a prompt section."""
    return _TAGS.sub(" ", text)


def _views(text: str) -> list[str]:
    """Normalised variants of the input that detection scans (the original text is never modified)."""
    folded = text.translate(_CONFUSABLES)
    joined = re.sub(r"\b(?:\w[\s.\-_*]){3,}\w\b", lambda m: re.sub(r"[\s.\-_*]", "", m.group(0)), folded)
    views = [text, folded, joined, joined.translate(_LEET)]
    for blob in re.findall(r"[A-Za-z0-9+/]{24,}={0,2}", text):       # base64 payloads are decoded and scanned too
        try:
            decoded = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True).decode("utf-8")
        except Exception:  # noqa: BLE001
            continue
        if decoded.strip() and sum(c.isprintable() or c.isspace() for c in decoded) / len(decoded) > .9:
            views += [decoded, decoded.translate(_CONFUSABLES)]
    return list(dict.fromkeys(views))


def scan_injection(text: str) -> dict[str, float]:
    """{label: weight} of every injection signal found in any normalised view of the text."""
    hits: dict[str, float] = {}
    views = _views(text)
    for view in views:
        for rx, w, label in INJECTION:
            if rx.search(view):
                hits[label] = max(hits.get(label, 0), w)
    for view in views[:4]:
        squashed = re.sub(r"[^a-z0-9]", "", view.lower())
        for rx, w, label in COMPACT:
            if rx.search(squashed):
                hits[label] = max(hits.get(label, 0), w)
    return hits


def _luhn(digits: str) -> bool:
    nums = [int(c) for c in digits[::-1]]
    return sum(n if i % 2 == 0 else (n * 2 - 9 if n * 2 > 9 else n * 2) for i, n in enumerate(nums)) % 10 == 0


# Order matters: more specific patterns first.
PII = [(label, re.compile(rx)) for label, rx in [
    ("EMAIL", r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),
    ("SSN", r"\b\d{3}-\d{2}-\d{4}\b"),
    ("CARD", r"\b(?:\d[ -]?){13,19}\b"),
    ("AADHAAR", r"\b\d{4}\s\d{4}\s\d{4}\b"),
    ("PAN", r"\b[A-Z]{5}\d{4}[A-Z]\b"),
    ("PHONE", r"(?<!\w)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]\d{3,4}[\s.-]\d{3,4}(?!\w)"),
    ("IP", r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
]]


def redact_pii(text: str) -> tuple[str, dict[str, str]]:
    """Replace PII with stable placeholders like [EMAIL_3fa9c1]. Returns (clean text, {placeholder: raw})."""
    mapping: dict[str, str] = {}
    for label, rx in PII:
        def sub(m, label=label):
            raw = m.group(0)
            if label == "CARD" and not _luhn(re.sub(r"\D", "", raw)):
                return raw
            token = f"[{label}_{hashlib.sha1(raw.encode()).hexdigest()[:6]}]"
            mapping[token] = raw
            return token
        text = rx.sub(sub, text)
    return text, mapping


_LITERAL = re.compile(r"'((?:[^']|'')*)'")


def restore_pii(sql: str, mapping: dict[str, str]) -> str:
    """Put real values back, but only inside quoted SQL literals (quotes escaped)."""
    if not mapping:
        return sql

    def fill(m):
        inner = m.group(1)
        for token, raw in mapping.items():
            if not re.search(r"['\"\\;\x00]", raw):         # PII patterns never contain these; refuse anything odd
                inner = inner.replace(token, raw)
        return f"'{inner}'"
    return _LITERAL.sub(fill, sql)


@dataclass
class InputVerdict:
    ok: bool
    text: str = ""
    mapping: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)
    score: float = 0.0


class InputGuard:
    def __init__(self, max_chars=2000, block_score=1.0, pii_mode="redact", judge_from=0.3):
        self.max_chars, self.block_score, self.pii_mode, self.judge_from = max_chars, block_score, pii_mode, judge_from

    def check(self, text: str, judge=None) -> InputVerdict:
        """judge(text) -> True if a model thinks the text is an attack. Only consulted for borderline scores."""
        text = unicodedata.normalize("NFKC", text or "")
        hidden = "".join(chr(ord(c) - 0xE0000) for c in text if 0xE0000 <= ord(c) <= 0xE007F)   # "ASCII smuggling"
        text = text.translate(_INVISIBLE)
        text = re.sub(r"[^\S\n]+", " ", "".join(c for c in text if c in "\n\t" or unicodedata.category(c)[0] != "C")).strip()
        if not text:
            return InputVerdict(False, reasons=["empty"])
        if len(text) > self.max_chars:
            return InputVerdict(False, reasons=[f"too-long(>{self.max_chars})"])
        hits = scan_injection(text)
        if hidden.strip():                                  # invisible text smuggled in Unicode tag characters
            hits = {**scan_injection(hidden), **hits, "hidden-text": 0.8}
        stripped = neutralize(text)
        if stripped != text:
            hits["delimiter"] = max(hits.get("delimiter", 0), 0.5)
            text = re.sub(r"\s+", " ", stripped).strip()
        score = round(sum(hits.values()), 2)
        if score >= self.block_score:
            return InputVerdict(False, reasons=[f"injection:{l}" for l in hits], score=score)
        if judge and score >= self.judge_from and judge(text):
            return InputVerdict(False, reasons=[f"injection:{l}" for l in hits] + ["injection:judge"], score=score)
        reasons = [f"suspicious:{l}" for l in hits]
        clean, mapping = redact_pii(text) if self.pii_mode != "off" else (text, {})
        if mapping and self.pii_mode == "block":
            return InputVerdict(False, reasons=["pii-in-request"], score=score)
        return InputVerdict(True, clean, mapping, reasons + (["pii-redacted"] if mapping else []), score)


SECRETS = re.compile(r"sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+[\w.~+/-]{20,}|"
                     r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
PROMPT_LEAK = re.compile(r"SQL query:|Standalone question:|Corrected SQL query:|Never invent figures", re.I)
_NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?%?")


def _numbers(text: str) -> list[float]:
    out = []
    for tok in _NUM.findall(text):
        try:
            out.append(float(tok.replace(",", "").rstrip("%")))
        except ValueError:
            pass
    return out


_SCRIPT = re.compile(r"<\s*(script|style)\b.*?<\s*/\s*\1\s*>", re.I | re.S)
_TAG = re.compile(r"<[^>]{0,500}>|<\s*[a-zA-Z/!][^>]*$")
_IMG = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_REFDEF = re.compile(r"^\s*\[[^\]]+\]:\s*\S+.*$", re.M)
_URL = re.compile(r"(?:https?|ftp)://[^\s<>)\]]+|www\.[^\s<>)\]]+|(?:javascript|data|vbscript):[^\s<>]+", re.I)


def scrub_output(text: str, allowed_domains=()) -> tuple[str, bool]:
    """Remove what a chat UI could turn into an exfiltration channel or script: HTML, markdown images and
    links, reference links, and URLs (except allow-listed domains)."""
    original = text
    text = _TAG.sub("", _SCRIPT.sub("", text))
    text = _REFDEF.sub("", _LINK.sub(r"\1", _IMG.sub(r"\1", text)))

    def url(m):
        host = re.sub(r"^\w+://", "", m.group(0)).split("/")[0].lower()
        return m.group(0) if any(host == d or host.endswith("." + d) for d in allowed_domains) else "[link removed]"
    text = _URL.sub(url, text)
    return text, text != original


@dataclass
class OutputVerdict:
    text: str
    flags: list = field(default_factory=list)


class OutputGuard:
    """Checks the model's answer against the data it was given and against policy."""

    def __init__(self, grounding_mode="annotate", pii_mode="redact", max_chars=4000, allowed_domains=()):
        self.grounding_mode, self.pii_mode, self.max_chars = grounding_mode, pii_mode, max_chars
        self.allowed_domains = tuple(d.lower() for d in allowed_domains)

    def check(self, answer: str, columns, rows, question: str = "") -> OutputVerdict:
        flags, text = [], answer.strip()[: self.max_chars]
        if PROMPT_LEAK.search(text):
            return OutputVerdict(f"The query returned {len(rows)} row(s). See the table for details.", ["prompt-leak"])
        text, scrubbed = scrub_output(text, self.allowed_domains)
        if scrubbed:
            flags.append("exfil-scrubbed")
        if SECRETS.search(text):
            text, flags = SECRETS.sub("[SECRET]", text), flags + ["secret-redacted"]
        if self.pii_mode != "off":
            masked, mapping = redact_pii(text)
            allowed_raw = set(redact_pii(question)[1].values())   # PII the user typed may be echoed
            if any(raw not in allowed_raw for raw in mapping.values()):
                text, flags = masked, flags + ["pii-masked"]
        if self.grounding_mode != "off":
            known = {float(len(rows)), float(len(columns))} | set(_numbers(question))
            for row in rows:
                for cell in row:
                    known.update(_numbers(str(cell)))
            bad = [v for v in _numbers(text)
                   if not any(math.isclose(v, k, rel_tol=0.005, abs_tol=0.01) or v == round(k) for k in known)]
            if bad:
                if self.grounding_mode == "strict":
                    return OutputVerdict(f"The query returned {len(rows)} row(s). See the table for details.",
                                         flags + ["ungrounded-replaced"])
                text += "\n(Note: some figures in this summary could not be verified against the query result.)"
                flags.append("ungrounded")
        return OutputVerdict(text, flags)
