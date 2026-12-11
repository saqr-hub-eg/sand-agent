"""Voice in and voice out, on free paths.

TTS: Microsoft Edge voices through `edge-tts` (free, no key, ~30 Arabic voices).
STT: the chat model itself (Gemini accepts audio) or Groq Whisper as a fallback.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import urllib.error
import urllib.request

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
