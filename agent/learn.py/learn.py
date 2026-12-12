"""Corrections: when someone says "غلط" or fixes a fact or a style, it becomes a standing rule
in that person's own memory and is applied to their later messages. Nothing here is shared
between chats — rules live in the per-user memory folder.
"""
from __future__ import annotations

import re

# Phrases that mean "this is a correction", Egyptian Arabic first.
_MARKERS = (
    "غلط", "مش صح", "مش مظبوط", "مش كده", "مش كدا", "لا مش", "بالعكس", "تصحيح", "صحح",
    "قصدي", "انا مش", "أنا مش", "مش من", "مش اسمي", "اسمي مش", "الاسم الصح", "الصح هو",
    "بلاش", "متكتبش", "متحفظش", "مش عايز", "مش عاوز", "خليها", "خلي بالك",
    "wrong", "not correct", "actually", "correction",
)

_STYLE_HINTS = ("بالعامية", "بالمصري", "بالفصحى", "اقصر", "أقصر", "اطول", "أطول",
                "متكتبش", "بلاش", "بصيغة", "بأسلوب", "مش عايز كلام كتير")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def detect(text: str) -> str:
    """The rule to keep, or "" when the message is not a correction."""
    t = _norm(text)
    if not t or len(t) > 600:
        return ""
    low = t.lower()
    if not any(m in low for m in _MARKERS):
        return ""
    # A question that merely mentions the word is not a correction.
    if t.startswith(("إيه", "ايه", "ليه", "هل", "ازاي", "إزاي")) and "؟" in t:
        return ""
    rule = t[:300]
    kind = "أسلوب" if any(h in t for h in _STYLE_HINTS) else "معلومة"
    return f"[{kind}] {rule}"


def confirmation(rule: str) -> str:
    body = rule.split("]", 1)[-1].strip() if rule.startswith("[") else rule
    return f"سجّلت: {body}"


def already_there(rules_text: str, rule: str) -> bool:
    body = rule.split("]", 1)[-1].strip().lower()
    return bool(body) and body in (rules_text or "").lower()
