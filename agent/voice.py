"""Voice in and voice out, on free paths.

TTS: Microsoft Edge voices through `edge-tts` (free, no key, ~30 Arabic voices).
STT: the chat model itself (Gemini accepts audio) or Groq Whisper as a fallback.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import subprocess
import urllib.error
import urllib.request


# ---------------------------------------------------------------- Gemini TTS
GEMINI_TTS_MODEL = "gemini-2.5-flash-preview-tts"
GEMINI_TTS_VOICE = "Achird"
GEMINI_TTS_STYLE = (
    "اقرأ الكلام اللي بعد كده بصوت مصري ودود وهادي، زي صاحب بيكلم صاحبه في رسالة صوتية: "
    "نبرة دافية، إيقاع مرتاح مش مستعجل، نطق واضح، وفيه ابتسامة في الصوت. "
    "من غير أي مقدمات ولا كلام زيادة — اقرأ النص بس."
)

_ONES = ["صفر", "واحد", "اتنين", "تلاتة", "أربعة", "خمسة", "ستة", "سبعة", "تمانية", "تسعة",
         "عشرة", "حداشر", "اتناشر", "تلتاشر", "أربعتاشر", "خمستاشر", "ستاشر", "سبعتاشر",
         "تمنتاشر", "تسعتاشر"]
_TENS = {2: "عشرين", 3: "تلاتين", 4: "أربعين", 5: "خمسين", 6: "ستين", 7: "سبعين", 8: "تمانين", 9: "تسعين"}

_EN_WORDS = {
    "pdf": "بي دي إف", "ok": "أوكي", "okay": "أوكي", "whatsapp": "واتساب", "telegram": "تليجرام",
    "email": "إيميل", "online": "أونلاين", "offline": "أوفلاين", "link": "لينك", "app": "تطبيق",
    "google": "جوجل", "youtube": "يوتيوب", "facebook": "فيس بوك", "instagram": "إنستجرام",
    "video": "فيديو", "photo": "صورة", "file": "ملف", "wifi": "واي فاي", "sim": "سيم",
    "gps": "جي بي إس", "api": "إيه بي آي", "ai": "إيه آي", "gpt": "جي بي تي",
    "usb": "يو إس بي", "sms": "إس إم إس", "otp": "أو تي بي", "pin": "بين", "id": "آي دي",
    "iphone": "آيفون", "android": "أندرويد", "excel": "إكسل", "word": "وورد",
}


def _num_words(n: int) -> str:
    if n < 0:
        return "سالب " + _num_words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        t, o = divmod(n, 10)
        return _TENS[t] + (" و" + _ONES[o] if o else "")
    if n < 1000:
        h, r = divmod(n, 100)
        head = {1: "مية", 2: "ميتين", 3: "تلتمية", 4: "ربعمية", 5: "خمسمية",
                6: "ستمية", 7: "سبعمية", 8: "تمنممية", 9: "تسعممية"}[h]
        return head + (" و" + _num_words(r) if r else "")
    if n < 1_000_000:
        th, r = divmod(n, 1000)
        head = "ألف" if th == 1 else ("ألفين" if th == 2 else _num_words(th) + " آلاف")
        return head + (" و" + _num_words(r) if r else "")
    m, r = divmod(n, 1_000_000)
    head = "مليون" if m == 1 else ("مليونين" if m == 2 else _num_words(m) + " مليون")
    return head + (" و" + _num_words(r) if r else "")


def _clock(h: int, m: int) -> str:
    if m == 0:
        return _num_words(h) + " بالظبط"
    if m == 15:
        return _num_words(h) + " وربع"
    if m == 30:
        return _num_words(h) + " ونص"
    if m == 45:
        return _num_words((h % 12) + 1) + " إلا ربع"
    return _num_words(h) + " و" + _num_words(m)


def normalize_arabic_text(text: str, data_dir: str = "") -> str:
    """Prep for TTS: pronunciation dictionary, numbers as words, symbols opened up."""
    t = (text or "").strip()
    if not t:
        return t
    if data_dir:
        try:
            from .pronounce import apply_dictionary
            t = apply_dictionary(t, data_dir)
        except Exception:
            pass

    def _time(m):
        return "الساعة " + _clock(int(m.group(1)) % 24, int(m.group(2)))

    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", _time, t)
    t = re.sub(r"(\d+(?:[.,]\d+)?)\s*[%٪]",
               lambda m: _num_words(int(float(m.group(1).replace(',', '.')))) + " في المية", t)
    t = t.replace("+", " زائد ").replace("/", " على ").replace("&", " و ")
    t = t.replace("=", " يساوي ").replace("#", " هاشتاج ")

    def _en(m):
        w = m.group(0)
        key = w.lower()
        if key in _EN_WORDS:
            return _EN_WORDS[key]
        if len(w) <= 4 and w.isupper():
            letters = {"a": "إيه", "b": "بي", "c": "سي", "d": "دي", "e": "إي", "f": "إف",
                       "g": "جي", "h": "إتش", "i": "آي", "j": "جيه", "k": "كيه", "l": "إل",
                       "m": "إم", "n": "إن", "o": "أو", "p": "بي", "q": "كيو", "r": "آر",
                       "s": "إس", "t": "تي", "u": "يو", "v": "في", "w": "دبليو", "x": "إكس",
                       "y": "واي", "z": "زد"}
            return " ".join(letters.get(ch, ch) for ch in key)
        return w

    t = re.sub(r"[A-Za-z][A-Za-z0-9\-]*", _en, t)

    def _ar_digits(m):
        val = int("".join(str("٠١٢٣٤٥٦٧٨٩".index(c)) for c in m.group(0)))
        return _num_words(val)

    t = re.sub(r"[٠-٩]+", _ar_digits, t)
    t = re.sub(r"\d+", lambda m: _num_words(int(m.group(0))), t)
    t = t.replace("الساعة الساعة", "الساعة")
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t


def gemini_tts(text: str, out_path: str, api_key: str, model: str = GEMINI_TTS_MODEL,
               voice: str = GEMINI_TTS_VOICE, style: str = GEMINI_TTS_STYLE) -> str:
    """Gemini TTS -> WAV. Same key as the chat model, free tier."""
    text = (text or "").strip()
    if not text:
        raise ValueError("empty text")
    if not api_key:
        raise ValueError("no api key")
    body = {
        "contents": [{"role": "user", "parts": [{"text": style + "\n\n" + text[:1800]}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           + model + ":generateContent?key=" + api_key)
    try:
        from .llm import _audit_outbound
        _audit_outbound(url, body, kind="tts")
    except Exception:
        pass
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = json.loads(resp.read().decode())
    parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
    pcm = b""
    mime = ""
    for part in parts:
        inline = part.get("inlineData") or part.get("inline_data")
        if inline and inline.get("data"):
            pcm = base64.b64decode(inline["data"])
            mime = inline.get("mimeType") or inline.get("mime_type") or ""
            break
    if not pcm:
        raise RuntimeError("TTS returned no audio")
    rate = 24000
    mm = re.search(r"rate=(\d+)", mime)
    if mm:
        rate = int(mm.group(1))
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    import wave
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return out_path


def wav_to_ogg_opus(src: str, dst: str) -> str:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-c:a", "libopus",
                    "-b:a", "48k", "-ar", "48000", "-ac", "1", dst], check=True, timeout=180)
    return dst


AR_VOICES = {
    "ar-EG": ["ar-EG-ShakirNeural", "ar-EG-SalmaNeural"],
    "ar-SA": ["ar-SA-HamedNeural", "ar-SA-ZariyahNeural"],
    "ar-AE": ["ar-AE-HamdanNeural", "ar-AE-FatimaNeural"],
    "en": ["en-US-AndrewNeural", "en-US-AvaNeural", "en-GB-RyanNeural"],
}


ROLE_VOICES = {
    "sand": "ar-EG-ShakirNeural",        # القائد — مصري راجل
    "researcher": "ar-EG-SalmaNeural",   # الباحثة — مصرية ست
    "writer": "ar-SA-ZariyahNeural",     # الكاتبة — خليجي ست
    "accounts": "ar-AE-HamdanNeural",    # مدير الحسابات — إماراتي راجل
}


def pick_role_voice(role: str) -> str:
    return ROLE_VOICES.get((role or "sand").strip().lower(), ROLE_VOICES["sand"])


def pick_voice(lang: str = "ar-EG", gender: str = "") -> str:
    lang = (lang or "ar-EG").strip()
    if lang not in AR_VOICES:
        for key in AR_VOICES:
            if lang.startswith(key.split("-")[0]):
                lang = key
                break
        else:
            lang = "en"
    voices = AR_VOICES[lang]
    if gender == "male":
        return voices[0]
    if gender == "female":
        return voices[-1]
    return voices[0]


def list_voices(lang_prefix: str = "ar") -> list:
    """Live list from Microsoft's endpoint (no key needed)."""
    import edge_tts

    async def _run():
        voices = await edge_tts.list_voices()
        return [v["ShortName"] for v in voices if v["Locale"].startswith(lang_prefix)]

    return asyncio.run(_run())


def tts_to_mp3(text: str, out_path: str, voice: str = "ar-EG-ShakirNeural") -> str:
    import edge_tts

    text = (text or "").strip()
    if not text:
        raise ValueError("empty text")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)

    async def _run():
        await edge_tts.Communicate(text[:1200], voice).save(out_path)

    try:
        asyncio.run(_run())
    except Exception:
        if os.path.exists(out_path) and os.path.getsize(out_path) == 0:
            os.remove(out_path)
        raise
    if os.path.exists(out_path) and os.path.getsize(out_path) == 0:
        os.remove(out_path)
        raise RuntimeError("TTS returned no audio for this text/voice")
    return out_path


def mp3_to_ogg_opus(src: str, dst: str) -> str:
    """Telegram voice notes need ogg/opus."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-c:a", "libopus",
                    "-b:a", "48k", "-ar", "48000", "-ac", "1", dst], check=True, timeout=120)
    return dst


def transcribe_with_gemini(audio_bytes: bytes, mime: str, api_key: str,
                           model: str = "gemini-4-hydrogen", language: str = "ar") -> str:
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:generateContent?key={api_key}")
    payload = {
        "contents": [{
            "role": "user",
            "parts": [
                {"text": f"فرّغ الكلام ده حرفيًا من غير شرح ولا تعليق. اللغة الأساسية {language}. "
                         "لو فيه كلام غير مفهوم اكتب [غير واضح] مكانه."},
                {"inline_data": {"mime_type": mime or "audio/ogg",
                                 "data": base64.b64encode(audio_bytes).decode()}},
            ],
        }],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 1024},
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode())
    parts = data["candidates"][0]["content"]["parts"]
    return "".join(p.get("text", "") for p in parts).strip()


def transcribe_with_groq(audio_bytes: bytes, filename: str, api_key: str,
                         model: str = "whisper-large-v3", language: str = "ar") -> str:
    boundary = "----aliboundary7f3a"
    body = bytearray()
    for name, value in (("model", model), ("language", language), ("response_format", "text")):
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
             f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
    body += audio_bytes
    body += f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request("https://api.groq.com/openai/v1/audio/transcriptions",
                                 data=bytes(body), method="POST",
                                 headers={"Authorization": f"Bearer {api_key}",
                                          "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.read().decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Groq STT failed: HTTP {exc.code} {exc.read()[:200]!r}") from None


def speak(text: str, out_ogg: str, api_key: str = "", lang: str = "ar-EG",
          role: str = "sand", rate: str = "-8%", data_dir: str = "") -> dict:
    """One entry point: Gemini TTS (Achird) first, edge-tts as the fallback."""
    import tempfile

    spoken = normalize_arabic_text(text, data_dir or os.environ.get("DATA_DIR", ""))
    os.makedirs(os.path.dirname(out_ogg) or ".", exist_ok=True)
    if api_key:
        try:
            wav = tempfile.mktemp(suffix=".wav")
            gemini_tts(spoken, wav, api_key)
            wav_to_ogg_opus(wav, out_ogg)
            try:
                os.remove(wav)
            except OSError:
                pass
            return {"path": out_ogg, "engine": "gemini", "text": spoken}
        except Exception as exc:
            print(f"[voice] gemini tts failed: {type(exc).__name__}: {exc}")
    mp3 = tempfile.mktemp(suffix=".mp3")
    edge_tts_save(spoken, mp3, pick_role_voice(role) if role else pick_voice(lang), rate)
    mp3_to_ogg_opus(mp3, out_ogg)
    try:
        os.remove(mp3)
    except OSError:
        pass
    return {"path": out_ogg, "engine": "edge", "text": spoken}


def edge_tts_save(text: str, out_path: str, voice: str = "ar-EG-ShakirNeural",
                  rate: str = "-8%") -> str:
    import edge_tts

    async def _run():
        await edge_tts.Communicate((text or "")[:1200], voice, rate=rate).save(out_path)

    asyncio.run(_run())
    return out_path
