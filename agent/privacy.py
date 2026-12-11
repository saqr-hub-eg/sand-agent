"""Hard limits: what Sand must never receive, store, or send to a model."""
from __future__ import annotations

import re

REFUSAL = (
    "مش هستقبل باسورد أو بيانات كارت في الشات. حطّها في صفحة /secret وأنا أستخدمها من غير ما أشوفها — "
    "ولو عايز حساب جديد، قولي المنصة وأنا أعمله وأبعتلك رابط تسليم يفتح مرة واحدة."
)

PATTERNS = [
    ("بطاقة بنكية", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    ("كلمة سر", re.compile(r"(?i)\b(password|passwd|pwd|كلمة\s*السر|الباسورد)\b\s*[:=]\s*\S{4,}")),
    ("كلمة سر", re.compile(r"(?i)\b(كلمة\s*السر|الباسورد)\s+(هو|هي|بتاعتي|بتاعي)\s+\S{4,}")),
    ("CVV", re.compile(r"(?i)\b(cvv|cvc|الرقم\s*السري\s*للكارت)\b\s*[:=]?\s*\d{3,4}")),
    ("رقم هوية", re.compile(r"(?i)\b(national\s*id|ssn|رقم\s*القومي|الرقم\s*القومي|بطاقة\s*الرقم\s*القومي)\b\s*[:=]?\s*\d{8,}")),
    ("IBAN", re.compile(r"(?i)\b(iban|آيبان)\b\s*[:=]?\s*[A-Z]{2}\d{2}[A-Z0-9]{10,30}")),
    ("رمز تحقق", re.compile(r"(?i)\b(otp|one[-\s]?time\s*code|رمز\s*التحقق|كود\s*التحقق)\b\s*[:=]?\s*\d{4,8}")),
]

# things that are fine to talk about in the abstract
ALLOWED_CONTEXT = re.compile(
    r"(?i)(ازاي\s*أحمي|كيف\s*أحمي|how\s+to\s+protect|شرح\s*عن|مقال|فيديو|سكربت|كود"
    r"|رابط\s*(آمن|امن|تسليم)|تسليم|handoff|تسجيل\s*حساب|حساب\s*جديد|اعمل\s*حساب|سجل\s*حساب"
    r"|account|منصة|منصات|بيانات\s*الدخول)")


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
    return ("حدود سند: ممنوع يستقبل أو يحفظ أو يبعت للموديل قيم الأسرار نفسها (باسورد، كارت، رقم هوية، رمز تحقق). "
            "القيم بتتخزن في الڤولت وبتتحقن server-side، وسند يقدر يعمل حسابات ويسلّم بيانات الدخول برابط يفتح مرة واحدة. "
            "لو المستخدم كتب سر في الشات، يرفض بسطر واحد ويوجّهه لصفحة /secret. "
            "كل حاجة على الخطة المجانية، ومفيش اقتراح ترقيات مدفوعة.")
