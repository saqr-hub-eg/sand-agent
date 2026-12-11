"""Pronunciation dictionary for TTS.

Egyptian Arabic TTS mangles proper nouns, brand names, acronyms and English words.
This module rewrites them into the Arabic form that is pronounced correctly, before
the text reaches the speech model. The dictionary is data, not code: it lives in
<data_dir>/pronunciation.json, so it survives restarts through the durable store and
grows every time Ali says a word came out wrong.
"""
from __future__ import annotations

import json
import os
import re

DICT_NAME = "pronunciation.json"

# word -> how it should be pronounced (Arabic letters, diacritics where they matter)
DEFAULTS = {
    # the agent's own name and the family
    "سند": "سَنَد",
    "علي": "عَلِي",
    "محمود": "مَحْمُود",
    "محمد": "مُحَمَّد",
    "أحمد": "أَحْمَد",
    "مصطفى": "مُصْطَفَى",
    "إبراهيم": "إِبْرَاهِيم",
    "يوسف": "يُوسُف",
    "عمر": "عُمَر",
    "خالد": "خَالِد",
    "كريم": "كَرِيم",
    "حسن": "حَسَن",
    "حسين": "حُسَيْن",
    "مريم": "مَرْيَم",
    "فاطمة": "فَاطِمَة",
    "سارة": "سَارَة",
    "نور": "نُور",
    "سلمى": "سَلْمَى",
    "هبة": "هِبَة",
    "دينا": "دِينَا",
    "رنا": "رَنَا",
    "ياسمين": "يَاسْمِين",
    "شيماء": "شَيْمَاء",
    "منى": "مُنَى",
    "طهطا": "طَهْطَا",
    "سوهاج": "سُوهَاج",
    "أسيوط": "أَسْيُوط",
    "الإسكندرية": "الإِسْكَنْدَرِيَّة",
    "الجيزة": "الجِيزَة",
    "القاهرة": "القَاهِرَة",
    # brands and platforms (how Egyptians actually say them)
    "google": "جوجل",
    "youtube": "يوتيوب",
    "whatsapp": "واتساب",
    "telegram": "تليجرام",
    "instagram": "إنستجرام",
    "facebook": "فيس بوك",
    "tiktok": "تيك توك",
    "twitter": "تويتر",
    "linkedin": "لينكد إن",
    "netflix": "نتفليكس",
    "spotify": "سبوتيفاي",
    "amazon": "أمازون",
    "microsoft": "مايكروسوفت",
    "apple": "آبل",
    "android": "أندرويد",
    "iphone": "آيفون",
    "windows": "ويندوز",
    "linux": "لينكس",
    "github": "جيت هاب",
    "openai": "أوبن إيه آي",
    "chatgpt": "تشات جي بي تي",
    "gemini": "جيميناي",
    "claude": "كلاود",
    "deepseek": "ديب سيك",
    "grok": "جروك",
    "copilot": "كوبايلوت",
    "midjourney": "ميدجورني",
    "notion": "نوشن",
    "canva": "كانفا",
    "figma": "فيجما",
    "excel": "إكسل",
    "word": "وورد",
    "powerpoint": "باور بوينت",
    "chrome": "كروم",
    "firefox": "فايرفوكس",
    "safari": "سفاري",
    "edge": "إيدج",
    "render": "رِندر",
    "vercel": "فيرسل",
    "cloudflare": "كلاودفلير",
    "supabase": "سوبابيز",
    "neon": "نيون",
    "docker": "دوكر",
    "python": "بايثون",
    "javascript": "جافاسكريبت",
    "node": "نود",
    "react": "رياكت",
    "flutter": "فلاتر",
    "godot": "جودو",
    "unity": "يونتي",
    # acronyms and tech terms
    "pdf": "بي دي إف",
    "api": "إيه بي آي",
    "ai": "إيه آي",
    "gpu": "جي بي يو",
    "cpu": "سي بي يو",
    "ram": "رام",
    "rom": "روم",
    "ssd": "إس إس دي",
    "hdd": "إتش دي دي",
    "usb": "يو إس بي",
    "sms": "إس إم إس",
    "otp": "أو تي بي",
    "id": "آي دي",
    "url": "يو آر إل",
    "html": "إتش تي إم إل",
    "css": "سي إس إس",
    "js": "جافاسكريبت",
    "sql": "إس كيو إل",
    "json": "جيسون",
    "xml": "إكس إم إل",
    "sdk": "إس دي كي",
    "cli": "سي إل آي",
    "vpn": "في بي إن",
    "wifi": "واي فاي",
    "wi-fi": "واي فاي",
    "bluetooth": "بلوتوث",
    "nfc": "إن إف سي",
    "gps": "جي بي إس",
    "hd": "إتش دي",
    "uhd": "يو إتش دي",
    "4k": "فور كيه",
    "8k": "إيت كيه",
    "mp3": "إم بي ثري",
    "mp4": "إم بي فور",
    "mkv": "إم كي في",
    "jpeg": "جيه بي إي جي",
    "png": "بي إن جي",
    "gif": "جيف",
    "exe": "إكس إي",
    "zip": "زيب",
    "os": "أو إس",
    "ui": "يو آي",
    "ux": "يو إكس",
    "seo": "إس إي أو",
    "saas": "ساس",
    "cdn": "سي دي إن",
    "dns": "دي إن إس",
    "http": "إتش تي تي بي",
    "https": "إتش تي تي بي إس",
    "smtp": "إس إم تي بي",
    "faq": "إف إيه كيو",
    "ok": "أوكي",
    "okay": "أوكي",
    "bye": "باي",
    "hi": "هاي",
    "hello": "هالو",
    "email": "إيميل",
    "online": "أونلاين",
    "offline": "أوفلاين",
    "link": "لينك",
    "app": "تطبيق",
    "update": "أب ديت",
    "upload": "أب لود",
    "download": "داون لود",
    "login": "لوج إن",
    "logout": "لوج آوت",
    "password": "باسورد",
    "username": "يوزر نيم",
    "server": "سيرفر",
    "cloud": "كلاود",
    "backup": "باك أب",
    "cache": "كاش",
    "bug": "باج",
    "debug": "دي باج",
    "deploy": "ديبلوي",
    "build": "بيلد",
    "token": "توكن",
    "prompt": "برومبت",
    "chat": "شات",
    "bot": "بوت",
    "voice": "فويس",
    "file": "فايل",
    "folder": "فولدر",
    "photo": "فوتو",
    "video": "فيديو",
    "audio": "أوديو",
    "live": "لايف",
    "stream": "ستريم",
    "share": "شير",
    "post": "بوست",
    "story": "ستوري",
    "reels": "ريلز",
    "short": "شورت",
    "subscribe": "سبسكرايب",
    "like": "لايك",
    "comment": "كومنت",
    "follow": "فولو",
    "trend": "ترند",
    "algorithm": "ألجوريزم",
    "engagement": "إنجيدجمنت",
}

_LATIN_FALLBACK = [
    ("sh", "ش"), ("ch", "تش"), ("th", "ث"), ("ph", "ف"), ("kh", "خ"), ("gh", "غ"),
    ("oo", "و"), ("ee", "ي"), ("ea", "ي"), ("ou", "او"), ("ai", "اي"), ("ck", "ك"),
    ("qu", "كو"), ("x", "كس"), ("j", "ج"), ("c", "ك"), ("q", "ك"), ("w", "و"), ("y", "ي"),
    ("a", "ا"), ("b", "ب"), ("d", "د"), ("e", "ي"), ("f", "ف"), ("g", "ج"), ("h", "ه"),
    ("i", "ي"), ("k", "ك"), ("l", "ل"), ("m", "م"), ("n", "ن"), ("o", "و"), ("p", "ب"),
    ("r", "ر"), ("s", "س"), ("t", "ت"), ("u", "و"), ("v", "ف"), ("z", "ز"),
]

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9\-]*|[ء-ي٠-٩]+")


def _transliterate(word: str) -> str:
    w = word.lower()
    out = []
    i = 0
    while i < len(w):
        for src, dst in _LATIN_FALLBACK:
            if w.startswith(src, i):
                out.append(dst)
                i += len(src)
                break
        else:
            out.append(w[i])
            i += 1
    return "".join(out)


class Pronouncer:
    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, DICT_NAME)
        self.entries = dict(DEFAULTS)
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                self.entries.update({str(k): str(v) for k, v in data.items() if k and v})
        except (OSError, json.JSONDecodeError):
            pass

    def save(self) -> dict:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(self.entries, fh, ensure_ascii=False, indent=1, sort_keys=True)
        try:
            from . import sync
            sync.mark_dirty()
        except Exception:
            pass
        return {"saved": True, "entries": len(self.entries)}

    def add(self, word: str, spoken: str) -> dict:
        word = (word or "").strip()
        spoken = (spoken or "").strip()
        if not word or not spoken:
            raise ValueError("word and spoken are both required")
        self.entries[word] = spoken
        if word.lower() != word:
            self.entries.setdefault(word.lower(), spoken)
        self.save()
        return {"word": word, "spoken": spoken, "entries": len(self.entries)}

    def apply(self, text: str) -> str:
        if not text:
            return text

        def _sub(m):
            token = m.group(0)
            hit = self.entries.get(token) or self.entries.get(token.lower())
            if hit:
                return hit
            if re.match(r"^[A-Za-z]", token):
                return _transliterate(token)
            return token

        return _TOKEN.sub(_sub, text)


_CACHE: dict = {}


def pronouncer(data_dir: str) -> Pronouncer:
    if data_dir not in _CACHE:
        _CACHE[data_dir] = Pronouncer(data_dir)
    return _CACHE[data_dir]


def apply_dictionary(text: str, data_dir: str) -> str:
    try:
        return pronouncer(data_dir).apply(text)
    except Exception:
        return text


def add_word(word: str, spoken: str, data_dir: str) -> dict:
    return pronouncer(data_dir).add(word, spoken)
