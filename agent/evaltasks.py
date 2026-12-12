"""Ten fixed tasks with objective checks: score the free providers on real work.

Every check is mechanical (exact number, exact token, shape of the JSON), so the
result is a number, not an opinion. Arabic-Indic digits are normalised first.
"""
from __future__ import annotations

import re

TASKS = [
    {"id": "math", "prompt": "احسب 37×24. اكتب الرقم النهائي بس.", "regex": r"\b888\b"},
    {"id": "percent", "prompt": "عندي 1500 جنيه وصرفت 18% منهم. فاضل كام؟ اكتب الرقم بس.",
     "regex": r"\b1230\b"},
    {"id": "extract", "prompt": "استخرج التاريخ من الجملة دي واكتبه بس: «الاجتماع يوم 2027-03-09 الساعة 14:00».",
     "regex": r"2027-03-09"},
    {"id": "units", "prompt": "١٢ كيلومتر = كام متر؟ اكتب الرقم بس.", "regex": r"\b12000\b"},
    {"id": "count", "prompt": "كام حرف في كلمة «استقلال»؟ اكتب الرقم بس.", "regex": r"\b7\b"},
    {"id": "reverse", "prompt": "اعكس ترتيب حروف كلمة «سند» واكتب الناتج بس.", "regex": r"دنس"},
    {"id": "logic", "prompt": "لو كل A هو B، وكل B هو C. هل A هو C؟ اكتب «نعم» أو «لا» بس.",
     "regex": r"نعم"},
    {"id": "json", "prompt": 'رجّع JSON فيه مفتاحين بس: name قيمته "سند" و version قيمته 1. '
                             'من غير أي كلام قبله أو بعده.',
     "regex": r'"name"\s*:\s*"سند"[\s\S]*"version"\s*:\s*1'},
    {"id": "tooljson", "prompt": 'رجّع JSON بالشكل ده بالظبط: {"tool": "web_search", "args": {"query": "القاهرة"}}. '
                                 'مفيش أي كلام تاني.',
     "regex": r'"tool"\s*:\s*"web_search"[\s\S]*القاهرة'},
    {"id": "style", "prompt": "اكتب جملة واحدة بالمصري فيها كلمة «قهوة»، من غير أي كلام زيادة.",
     "regex": r"قهوة", "max_words": 12},
]

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def normalize(text: str) -> str:
    return (text or "").translate(_AR_DIGITS)


def score(answer: str, task: dict) -> bool:
    text = normalize(answer)
    if not text.strip():
        return False
    if "max_words" in task:
        words = [w for w in re.split(r"\s+", text.strip()) if w]
        if len(words) > task["max_words"]:
            return False
    return re.search(task["regex"], text, re.S) is not None
