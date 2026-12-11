"""Translate and dub: script or video -> another language, with a generated voice."""
from __future__ import annotations

import os
import subprocess

from . import voice

LANG_NAMES = {
    "ar": "العربية", "ar-EG": "العربية المصرية", "en": "الإنجليزية", "fr": "الفرنسية",
    "es": "الإسبانية", "de": "الألمانية", "tr": "التركية", "it": "الإيطالية", "hi": "الهندية",
}

TRANSLATE_SYSTEM = ("أنت مترجم محترف. ترجم النص للغة الهدف مع الحفاظ على المعنى والأسلوب، "
                    "من غير شرح ولا تعليق. اكتب الترجمة بس.")


def translate(llm, text: str, target: str) -> str:
    lang = LANG_NAMES.get(target, target)
    prompt = f"ترجم النص ده إلى {lang}:\n\n{text[:6000]}"
    return llm.chat(TRANSLATE_SYSTEM, [{"role": "user", "content": prompt}], 0.2).strip()


def dub(script: str, target_lang: str, out_dir: str, llm=None, video_path: str = "",
        voice_name: str = "", speed_note: str = "") -> dict:
    """Returns paths for the translated text, the voice track, and (if a video was given) the dubbed video."""
    os.makedirs(out_dir, exist_ok=True)
    translated = translate(llm, script, target_lang) if llm is not None else script
    text_path = os.path.join(out_dir, f"dub-{target_lang}.txt")
    with open(text_path, "w", encoding="utf-8") as fh:
        fh.write(translated)
    voice_name = voice_name or voice.pick_voice(target_lang if "-" in target_lang else
                                                {"ar": "ar-EG", "en": "en-US"}.get(target_lang, target_lang))
    audio_path = os.path.join(out_dir, f"dub-{target_lang}.mp3")
    voice.tts_to_mp3(translated, audio_path, voice_name)
    result = {"target": target_lang, "voice": voice_name, "text_path": text_path,
              "audio_path": audio_path, "translated": translated[:1500]}
    if video_path and os.path.exists(video_path):
        out_video = os.path.join(out_dir, f"dubbed-{target_lang}.mp4")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", video_path, "-i", audio_path,
                        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
                        "-shortest", out_video], check=True, timeout=600)
        result["video_path"] = out_video
        result["video_bytes"] = os.path.getsize(out_video)
    return result
