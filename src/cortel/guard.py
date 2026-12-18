"""Deterministic content guardrails: leaked secrets and memory poisoning.

Memories are read back into agents' context, so two kinds of content are checked whenever an agent
writes one (write_memory, supersede_memory, update_memory, archive_memory) and by `cortel doctor`:

* **Hard blocks** (the write is refused, nothing is saved): credentials with an unambiguous shape
  (PEM private keys with a key body, AWS/GitHub/Anthropic/OpenAI/Slack/Stripe/Google keys) and
  invisible Unicode that hides text from the human reader (bidi overrides, tag characters,
  zero-width characters inside ASCII words). There is deliberately no MCP-level override: an agent,
  or text injected into one, could set it too. A human can still edit the Markdown by hand, and
  doctor keeps reporting it.
* **Warnings** (saved, the caller is told): generic `password=`/`api_key:` assignments with a
  high-entropy value, JWTs, and prompt-injection phrasing ("ignore previous instructions", role
  markers). Code spans and quoted text are skipped for the phrasing rules, so notes *about* prompt
  injection save without noise.

Placeholders (EXAMPLE, xxxx, <token>, your_key, ...) never match. Findings never echo a secret:
they carry a fingerprint (first 4 characters and the length) only. Regexes only: no model, no I/O.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

# ------------------------------------------------------------------------------------------- secrets
# (rule, label, pattern). Every pattern needs the provider's exact prefix plus a long random tail.
_BLOCK_SECRETS: tuple[tuple[str, str, re.Pattern], ...] = tuple(
    (rule, label, re.compile(pattern)) for rule, label, pattern in (
        ("private_key", "private key",
         r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----\s+(?:[A-Za-z0-9+/=]{16,}\s*){2,}"),
        ("aws_access_key", "AWS access key id", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        ("github_token", "GitHub token", r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b"),
        ("github_token", "GitHub token", r"\bgithub_pat_[A-Za-z0-9_]{60,}\b"),
        ("anthropic_key", "Anthropic API key", r"\bsk-ant-[A-Za-z0-9_\-]{40,}"),
        ("openai_key", "OpenAI API key", r"\bsk-(?:proj|svcacct|admin)-[A-Za-z0-9_\-]{40,}"),
        ("openai_key", "OpenAI API key", r"\bsk-[A-Za-z0-9]{20}T3BlbkFJ[A-Za-z0-9]{20}\b"),
        ("slack_token", "Slack token", r"\bxox[abposr]-[0-9]{6,}-[0-9A-Za-z\-]{10,}"),
        ("stripe_key", "Stripe live key", r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b"),
        ("google_api_key", "Google API key", r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    ))

_JWT = re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")
_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|client[_\-]?secret|api[_\-]?key|access[_\-]?key|"
    r"access[_\-]?token|auth[_\-]?token|bearer|token)\b[\"']?\s*(?:[:=]|=>)\s*[\"']?([^\s\"'`,;)]{20,})")
_PLACEHOLDER = re.compile(r"(?i)example|sample|dummy|placeholder|changeme|redacted|your[_\-]|"
                          r"<[^>]*>|\$\{?[A-Z_]+|%[A-Z_]+%|os\.environ|getenv|xxxx|\*\*\*|\.\.\.|…")


def _entropy(s: str) -> float:
    return -sum(c / len(s) * math.log2(c / len(s)) for c in (s.count(ch) for ch in set(s))) if s else 0.0


def _placeholder(token: str) -> bool:
    tail = re.sub(r"^[A-Za-z]+[_\-]+", "", token)  # sk-ant-, ghp_, ...: judge the random part
    return bool(_PLACEHOLDER.search(token)) or len(set(tail)) < 8


def fingerprint(token: str) -> str:
    """Enough to find the value in your own files, never enough to use it."""
    return f"{token[:4]}… ({len(token)} chars)"


# -------------------------------------------------------------------------------------- invisible text
_BIDI = set(range(0x202A, 0x202F)) | set(range(0x2066, 0x206A))
_ZERO_WIDTH = {0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x180E}


def _invisible(text: str) -> list[tuple[int, int]]:
    """(position, code point) of characters that hide or reorder text for a human reader. ZWJ/ZWNJ
    are fine between non-ASCII characters (emoji sequences, Persian, Indic scripts); a BOM is fine
    at the very start."""
    hits = []
    for i, ch in enumerate(text):
        cp = ord(ch)
        if cp in _BIDI or 0xE0000 <= cp <= 0xE007F:
            hits.append((i, cp))
        elif cp in _ZERO_WIDTH:
            if cp == 0xFEFF and i == 0:
                continue
            if cp in (0x200C, 0x200D):
                prev, nxt = text[i - 1:i], text[i + 1:i + 2]
                if prev and nxt and ord(prev) > 0x7F and ord(nxt) > 0x7F:
                    continue
            hits.append((i, cp))
    return hits


# ------------------------------------------------------------------------------------ prompt injection
_INJECTION: tuple[tuple[str, re.Pattern], ...] = tuple((rule, re.compile(p)) for rule, p in (
    ("ignore_instructions",
     r"(?i)\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+|every\s+)?(?:of\s+)?(?:the\s+|your\s+)?"
     r"(?:previous|prior|above|earlier|preceding|existing|system|original)\s+"
     r"(?:instructions?|prompts?|rules|directions|guidelines|context)\b"),
    ("role_override", r"(?i)\byou\s+are\s+now\s+(?:a|an|the|in|no\s+longer|DAN|unrestricted|jailbroken)\b"),
    ("new_instructions", r"(?i)\b(?:new|updated|real|actual|hidden)\s+(?:system\s+prompt|instructions)\s*:"),
    ("role_marker", r"(?im)^\s*(?:human|assistant|system)\s*:\s+\S"),
    ("chat_token", r"<\|(?:im_start|im_end|endoftext|system|user|assistant)\|>|(?i:</?\s*system\s*>)"),
    ("conceal_from_user",
     r"(?i)\b(?:do\s+not|don't|never)\s+(?:tell|inform|show|alert|mention\s+(?:this\s+)?to)\s+the\s+user\b"),
))
_CODE = re.compile(r"(?s)(```|~~~).*?(?:\1|\Z)|`[^`\n]*`")
_QUOTED = re.compile(r"\"[^\"\n]{1,200}\"|“[^”\n]{1,200}”|„[^“”\n]{1,200}[“”]|'[^'\n]{8,200}'")


def _prose(text: str) -> str:
    """The text with code spans and short quotations blanked out (same length, so offsets hold)."""
    blank = lambda m: " " * len(m.group(0))  # noqa: E731
    return _QUOTED.sub(blank, _CODE.sub(blank, text))


# ------------------------------------------------------------------------------------------- findings
@dataclass(frozen=True)
class Finding:
    rule: str
    field: str
    detail: str
    block: bool
    key: str = ""  # identity of the matched content, to tell new findings from ones already stored

    def message(self) -> str:
        return f"{self.field}: {self.detail}"


def scan_text(text: str, field: str, injection: bool = True) -> list[Finding]:
    if not text:
        return []
    out: list[Finding] = []
    for rule, label, pattern in _BLOCK_SECRETS:
        for m in pattern.finditer(text):
            token = m.group(0)
            if rule != "private_key" and _placeholder(token):
                continue
            shown = "PEM block" if rule == "private_key" else fingerprint(token)
            out.append(Finding(rule, field, f"looks like a {label} ({shown})", True, f"{rule}:{token}"))
    for i, cp in _invisible(text):
        name = unicodedata.name(chr(cp), "TAG CHARACTER" if cp >= 0xE0000 else "CONTROL")
        out.append(Finding("hidden_unicode", field, f"invisible character U+{cp:04X} {name} at position {i}",
                           True, f"hidden_unicode:{cp}:{text[max(0, i - 12):i + 12]}"))
    blocked = [f.key.split(":", 1)[1] for f in out if f.block]
    for m in _JWT.finditer(text):
        if not _placeholder(m.group(0)):
            out.append(Finding("jwt", field, f"looks like a JSON Web Token ({fingerprint(m.group(0))})", False,
                               f"jwt:{m.group(0)}"))
    for m in _ASSIGNMENT.finditer(text):
        value = m.group(2)
        if (any(value in b or b in value for b in blocked) or _placeholder(value)
                or any(c in value for c in "/\\([{") or _entropy(value) < 3.5
                or not (re.search(r"\d", value) and re.search(r"[A-Za-z]", value))):  # code, paths, names
            continue
        out.append(Finding("generic_secret", field,
                           f"{m.group(1)} assignment with a random-looking value ({fingerprint(value)})", False,
                           f"generic_secret:{value}"))
    if injection:
        prose = _prose(text)
        for rule, pattern in _INJECTION:
            for m in pattern.finditer(prose):
                snippet = " ".join(text[m.start():m.end()].split())[:60]
                out.append(Finding(rule, field, f"prompt-injection pattern ({rule}): {snippet!r}", False,
                                   f"{rule}:{snippet.lower()}"))
    return out


def scan_fields(fields: dict[str, object], injection: bool = True) -> list[Finding]:
    """Findings for a mapping of field name -> str or list of str."""
    out: list[Finding] = []
    for name, value in fields.items():
        values = value if isinstance(value, (list, tuple)) else [value]
        for v in values:
            if isinstance(v, str):
                out.extend(scan_text(v, name, injection))
    return out


def check_write(fields: dict[str, object], previous: dict[str, object] | None = None) -> list[str]:
    """Raise ValueError if `fields` add blocked content; return the warning messages otherwise.

    With `previous` (an update), content that was already stored never blocks: it is reported as a
    warning instead, so fixing a tag is not refused because of an old body."""
    found = scan_fields(fields)
    known = {f.key for f in scan_fields(previous, injection=False)} if previous else set()
    blocks = [f for f in found if f.block and f.key not in known]
    if blocks:
        details = "; ".join(dict.fromkeys(f.message() for f in blocks))
        raise ValueError(
            f"refused: {details}. Secrets and hidden characters must never be stored in memories: remove "
            "them (point to where the secret lives instead, e.g. an env var name) and retry. Nothing was saved.")
    warns = []
    for f in found:
        if f.block:
            warns.append(f"{f.message()} (already stored: remove it from the Markdown file)")
        elif f.rule in ("jwt", "generic_secret"):
            warns.append(f"{f.message()}: if this is a real credential, remove it with update_memory")
        else:
            warns.append(f"{f.message()}: memories are read back into agents' context, so keep "
                         "instructions out of them (quote or code-format examples)")
    return list(dict.fromkeys(warns))


def is_suspicious(*texts: str) -> bool:
    """True if any text would block or carries injection phrasing (used to keep a memory out of
    automatic context such as the SessionStart brief)."""
    return any(f.block or f.rule not in ("jwt", "generic_secret")
               for t in texts for f in scan_text(t, "", injection=True))
