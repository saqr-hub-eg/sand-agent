"""Hard limits: what Sand must never receive, store, or send to a model."""
from __future__ import annotations

import re

REFUSAL = (
    "معلش يا علي، الحاجة دي بره نطاقي. أنا للشغل والمحتوى بس: القناة، البحث، الملفات، الأكواد، "
    "المشاريع. مش بستقبل ولا بحفظ ولا ببعت للموديل كلمات سر، بيانات بنكية أو كروت، أرقام هوية، "
    "أو كلام شخصي حساس. ابعت الحاجة دي في مكان تاني أو غيّرها."
)

PATTERNS = [
    ("بطاقة بنكية", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    ("كلمة سر", re.compile(r"(?i)\b(password|passwd|pwd|كلمة\s*السر|الباسورد)\b\s*[:=]?\s*\S{4,}")),
    ("CVV", re.compile(r"(?i)\b(cvv|cvc|الرقم\s*السري\s*للكارت)\b\s*[:=]?\s*\d{3,4}")),
    ("رقم هوية", re.compile(r"(?i)\b(national\s*id|ssn|رقم\s*القومي|الرقم\s*القومي|بطاقة\s*الرقم\s*القومي)\b\s*[:=]?\s*\d{8,}")),
    ("IBAN", re.compile(r"(?i)\b(iban|آيبان)\b\s*[:=]?\s*[A-Z]{2}\d{2}[A-Z0-9]{10,30}")),
    ("رمز تحقق", re.compile(r"(?i)\b(otp|one[-\s]?time\s*code|رمز\s*التحقق|كود\s*التحقق)\b\s*[:=]?\s*\d{4,8}")),
]

# things that are fine to talk about in the abstract
ALLOWED_CONTEXT = re.compile(r"(?i)(ازاي\s*أحمي|كيف\s*أحمي|how\s+to\s+protect|شرح\s*عن|مقال|فيديو|سكربت|كود)")


def check(text: str) -> tuple[bool, str]:
    """Return (blocked, reason). Runs before anything reaches the model."""
    text = text or ""
    if ALLOWED_CONTEXT.search(text) and not re.search(r"\d{13,19}", text):
        return False, ""
    for label, pattern in PATTERNS:
        if pattern.search(text):
            return True, label
    return False, ""


def policy_text() -> str:
    return ("حدود سند: شغل ومحتوى بس. ممنوع يستقبل أو يحفظ أو يبعت للموديل: كلمات سر، بيانات بنكية أو كروت، "
            "أرقام هوية، رموز تحقق، أو كلام شخصي حساس. لو حد بعت حاجة زي كده، يرفض ويقول إنها بره نطاقه. "
            "كل حاجة على الخطة المجانية، ومفيش اقتراح ترقيات مدفوعة.")
