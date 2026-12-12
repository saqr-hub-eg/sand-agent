"""Telegram front end: text, voice notes in, voice notes out, photos in."""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import voice
from .config import Config

API = "https://api.telegram.org/bot{token}/{method}"
MAX_TEXT = 3900


def _scrub(text: str, token: str = "") -> str:
    """Never let a bot token reach a log line."""
    import re as _re
    out = str(text)
    if token:
        out = out.replace(token, "***")
    return _re.sub(r"bot\d{6,}:[A-Za-z0-9_-]{20,}", "bot***", out)


class TelegramBot:
    def __init__(self, cfg: Config, app):
        self.cfg = cfg
        self.app = app
        self.token = cfg.bot_token
        try:
            app.notifier = self.notify_owner
        except Exception:
            pass
        self.offset = 0
        self.state_path = os.path.join(cfg.data_dir, "telegram_state.json")
        self._load_state()

    # ------------------------------------------------------------------ io
    def _load_state(self) -> None:
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                self.offset = int(json.load(fh).get("offset", 0))
        except Exception:
            self.offset = 0

    def _save_state(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
            with open(self.state_path, "w", encoding="utf-8") as fh:
                json.dump({"offset": self.offset}, fh)
        except Exception:
            pass

    def api(self, method: str, payload: dict | None = None, files: dict | None = None,
            timeout: int = 70) -> dict:
        url = API.format(token=self.token, method=method)
        if files:
            boundary = "----ali" + str(int(time.time() * 1000))
            body = bytearray()
            for key, value in (payload or {}).items():
                body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n"
                         f"{value}\r\n").encode()
            for key, (filename, data, mime) in files.items():
                body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"; "
                         f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n").encode()
                body += data + b"\r\n"
            body += f"--{boundary}--\r\n".encode()
            req = urllib.request.Request(url, data=bytes(body), method="POST",
                                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        else:
            req = urllib.request.Request(url, data=json.dumps(payload or {}).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            return {"ok": False, "error": exc.read().decode("utf-8", "replace")[:300]}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def notify_owner(self, text: str) -> bool:
        """Message Ali on his own chat (the allowlisted one)."""
        ids = sorted(getattr(self.cfg, "allowed_chat_ids", set()) or [])
        if not ids:
            return False
        for chat_id in ids:
            self.send_text(chat_id, text)
        return True

    def send_text(self, chat_id: int, text: str) -> None:
        for i in range(0, len(text), MAX_TEXT):
            self.api("sendMessage", {"chat_id": chat_id, "text": text[i:i + MAX_TEXT],
                                     "disable_web_page_preview": True})

    def send_voice(self, chat_id: int, text: str, lang: str = "ar-EG", role: str = "sand") -> None:
        out_dir = os.path.join(self.cfg.data_dir, "voice")
        os.makedirs(out_dir, exist_ok=True)
        ogg = os.path.join(out_dir, f"v-{int(time.time()*1000)}.ogg")
        try:
            voice.speak(text, ogg, api_key=self.cfg.llm_api_key, lang=lang, role=role or "sand", data_dir=self.cfg.data_dir)
        except Exception as exc:
            print(f"[telegram] speak failed: {type(exc).__name__}: {exc}")
            mp3 = ogg.replace(".ogg", ".mp3")
            voice.tts_to_mp3(text, mp3, voice.pick_role_voice(role) if role else voice.pick_voice(lang))
            voice.mp3_to_ogg_opus(mp3, ogg)
        with open(ogg, "rb") as fh:
            data = fh.read()
        self.api("sendVoice", {"chat_id": chat_id}, files={"voice": ("voice.ogg", data, "audio/ogg")})
        for path in (ogg,):
            try:
                os.remove(path)
            except OSError:
                pass

    def send_photo(self, chat_id: int, path: str, caption: str = "") -> None:
        with open(path, "rb") as fh:
            data = fh.read()
        self.api("sendPhoto", {"chat_id": chat_id, "caption": caption[:900]},
                 files={"photo": (os.path.basename(path), data, "image/png")})

    def send_document(self, chat_id: int, path: str, caption: str = "") -> None:
        with open(path, "rb") as fh:
            data = fh.read()
        self.api("sendDocument", {"chat_id": chat_id, "caption": caption[:900]},
                 files={"document": (os.path.basename(path), data, "application/octet-stream")})

    def download_file(self, file_id: str) -> bytes:
        info = self.api("getFile", {"file_id": file_id})
        if not info.get("ok"):
            raise RuntimeError(f"getFile failed: {info}")
        path = info["result"]["file_path"]
        url = f"https://api.telegram.org/file/bot{self.token}/{path}"
        with urllib.request.urlopen(url, timeout=120) as resp:
            return resp.read()

    # -------------------------------------------------------------- routing
    def allowed(self, chat_id: int) -> bool:
        if not self.cfg.allowed_chat_ids:
            return True
        return chat_id in self.cfg.allowed_chat_ids

    def handle(self, msg: dict) -> None:
        chat_id = msg["chat"]["id"]
        if not self.allowed(chat_id):
            self.send_text(chat_id, f"الوكيل ده خاص. لو انت علي، ضيف الـchat id ده في ALLOWED_CHAT_IDS: {chat_id}")
            return
        text = (msg.get("text") or "").strip()
        if text.startswith("/"):
            return self.command(chat_id, text)
        if msg.get("voice") or msg.get("audio"):
            return self.handle_voice(chat_id, msg.get("voice") or msg.get("audio"))
        if msg.get("photo"):
            return self.handle_photo(chat_id, msg)
        if msg.get("document"):
            return self.handle_document(chat_id, msg)
        if not text:
            return
        self.run_and_reply(chat_id, text, want_voice=False)

    def command(self, chat_id: int, text: str) -> None:
        cmd = text.split()[0].split("@")[0]
        if cmd in ("/start", "/help"):
            self.send_text(chat_id, "أنا سند، وكيلك. ابعت مهمة نصية أو رسالة صوتية، وأنا أنفذها بأدوات حقيقية.\n"
                                    "/new لصفحة جديدة · /status لحالة الوكيل · /voice لتشغيل الرد الصوتي")
        elif cmd in ("/fix", "/نطق"):
            rest = text.split(None, 1)[1] if len(text.split(None, 1)) > 1 else ""
            if "=" not in rest:
                self.send_text(chat_id, "اكتبها كده: /fix الكلمة = النطق الصحيح")
                return
            word, spoken = [p.strip() for p in rest.split("=", 1)]
            try:
                from .pronounce import add_word
                res = add_word(word, spoken, self.cfg.data_dir)
                self.send_text(chat_id, f"تمام، «{res['word']}» هتتنطق «{res['spoken']}» من دلوقتي (القاموس فيه {res['entries']} كلمة).")
            except Exception as exc:
                self.send_text(chat_id, f"مقدرتش أضيفها: {exc}")
        elif cmd == "/new":
            self.app.session(str(chat_id)).history.clear()
            self.send_text(chat_id, "تمام، صفحة جديدة.")
        elif cmd == "/roles":
            demo = {"sand": "أنا سند، القائد. بقسّم الشغل وأراجع النتيجة.",
                    "researcher": "أنا الباحثة. بجيب المعلومة من مصدرها.",
                    "writer": "أنا الكاتبة. بصيغ النص النهائي.",
                    "accounts": "أنا مدير الحسابات. بنشر وبرد على الناس."}
            self.send_text(chat_id, "كل دور بصوت مختلف:")
            for role, line in demo.items():
                try:
                    self.send_voice(chat_id, line, role=role)
                except Exception as exc:
                    self.send_text(chat_id, f"{role}: تعذر الصوت ({exc})")
        elif cmd == "/status":
            s = self.app.session(str(chat_id))
            self.send_text(chat_id, f"الموديل: {getattr(self.app.llm, 'model', '?')} ({self.app.llm.name})\n"
                                    f"رسايل في السياق: {len(s.history)}\nخطوات قصوى: {self.cfg.max_steps}")
        else:
            self.send_text(chat_id, "أمر غير معروف.")

    def handle_voice(self, chat_id: int, voice_obj: dict) -> None:
        self.api("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        try:
            audio = self.download_file(voice_obj["file_id"])
            text = self.app.transcribe(audio, voice_obj.get("mime_type", "audio/ogg"))
        except Exception as exc:
            self.send_text(chat_id, f"مش قادر أفرّغ الصوت: {exc}")
            return
        if not text.strip():
            self.send_text(chat_id, "مسمعتش كلام واضح، جرّب تاني.")
            return
        self.send_text(chat_id, "🗣 " + text)
        self.run_and_reply(chat_id, text, want_voice=True)

    def handle_photo(self, chat_id: int, msg: dict) -> None:
        photos = sorted(msg["photo"], key=lambda p: p.get("file_size", 0))
        try:
            data = self.download_file(photos[-1]["file_id"])
            import base64
            reply = self.app.run_vision(msg.get("caption") or "إيه اللي في الصورة دي؟",
                                        [("image/jpeg", base64.b64encode(data).decode())])
        except Exception as exc:
            self.send_text(chat_id, f"مش قادر أشوف الصورة: {exc}")
            return
        self.send_text(chat_id, reply)

    def handle_document(self, chat_id: int, msg: dict) -> None:
        """A file Ali sent: read it here, then answer using its content."""
        from . import docs
        doc = msg.get("document") or {}
        name = doc.get("file_name") or "file"
        caption = (msg.get("caption") or "").strip()
        try:
            data = self.download_file(doc["file_id"])
        except Exception as exc:
            self.send_text(chat_id, f"مش قادر أنزّل الملف: {exc}")
            return
        info = docs.extract(name, data)
        if info["kind"] == "image":
            import base64
            try:
                reply = self.app.run_vision(caption or "إيه اللي في الصورة دي؟",
                                            [("image/jpeg", base64.b64encode(data).decode())])
            except Exception as exc:
                reply = f"مش قادر أشوف الصورة: {exc}"
            return self.send_text(chat_id, reply)
        if info["error"]:
            return self.send_text(chat_id, f"قريت الملف {name} بس حصلت مشكلة: {info['error']}")
        if not info["text"]:
            return self.send_text(chat_id, f"الملف {name} مفيش فيه نص أقدر أقراه (يمكن صور ممسوحة).")
        task = (f"علي بعتلك ملف اسمه {name} ({info['kind']}, {info['chars']} حرف). "
                f"ده محتواه:\n\n{info['text'][:6000]}\n\n"
                f"طلب علي: {caption or 'لخّص الملف وقول أهم النقط.'}")
        self.run_and_reply(chat_id, task, want_voice=False)

    def run_and_reply(self, chat_id: int, task: str, want_voice: bool) -> None:
        self.api("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        last = [0.0]

        progress = {"id": None, "n": 0}

        def on_step(rec: dict) -> None:
            now = time.time()
            if rec.get("tool") and rec.get("tool") != "finish" and now - last[0] > 6:
                last[0] = now
                self.api("sendChatAction", {"chat_id": chat_id, "action": "typing"})
            n = rec.get("n") or 0
            if rec.get("tool") == "finish":
                return
            line = f"بشتغل… ({n})"
            try:
                if progress["id"] is None:
                    res = self.api("sendMessage", {"chat_id": chat_id, "text": line,
                                                   "disable_notification": True})
                    progress["id"] = ((res or {}).get("result") or {}).get("message_id")
                    progress["n"] = n
                elif n - progress["n"] >= 2:
                    self.api("editMessageText", {"chat_id": chat_id, "message_id": progress["id"], "text": line})
                    progress["n"] = n
            except Exception:
                pass

        try:
            fast = self.app.fast_reply(str(chat_id), task)
            if fast:
                self.send_text(chat_id, fast)
                return
            result = self.app.run_task(str(chat_id), task, on_step=on_step)
        except Exception as exc:
            self.send_text(chat_id, f"حصلت مشكلة: {exc}")
            return
        self.send_text(chat_id, result["final"])
        final_text = result["final"] or ""
        if want_voice or len(final_text) <= 700:
            try:
                self.send_voice(chat_id, final_text, role="sand")
            except Exception as exc:
                print(f"[telegram] voice failed: {exc}")
        for art in result["artifacts"][:4]:
            path = os.path.join(self.cfg.sandbox_root, str(chat_id), art["path"])
            try:
                if art["kind"] == "image":
                    self.send_photo(chat_id, path)
                else:
                    self.send_document(chat_id, path)
            except Exception:
                pass

    # ----------------------------------------------------------------- loop
    def run_forever(self) -> None:
        print("[telegram] polling started")
        while True:
            try:
                res = self.api("getUpdates", {"offset": self.offset, "timeout": 25,
                                              "allowed_updates": ["message"]}, timeout=40)
                if not res.get("ok"):
                    time.sleep(5)
                    continue
                for update in res.get("result", []):
                    self.offset = update["update_id"] + 1
                    self._save_state()
                    msg = update.get("message")
                    if not msg:
                        continue
                    threading.Thread(target=self._safe_handle, args=(msg,), daemon=True).start()
            except Exception as exc:
                print(f"[telegram] loop error: {_scrub(exc, self.token)}")
                time.sleep(5)

    def _safe_handle(self, msg: dict) -> None:
        try:
            self.handle(msg)
        except Exception as exc:
            print(f"[telegram] handler error: {_scrub(exc, self.token)}")
