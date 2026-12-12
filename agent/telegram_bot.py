"""Telegram front end: text, voice notes in, voice notes out, photos in."""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import voice
from .config import Config
from .llm import friendly_error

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
        self.last_poll = 0.0              # heartbeat: when getUpdates last came back
        self._handled: list = []          # last update ids already answered (kills repeats)
        self._poll_guard = threading.Lock()
        self._epoch = 0          # bumps on every incoming message
        self._epoch_lock = threading.Lock()
        self.state_path = os.path.join(cfg.data_dir, "telegram_state.json")
        self.owner_path = os.path.join(cfg.data_dir, "owner.json")
        self._owner_lock = threading.Lock()
        self._pending: dict = {}
        self.msg_log: list = []
        self._log_path = os.path.join(cfg.data_dir, "tg_log.json")
        try:
            with open(self._log_path, encoding="utf-8") as fh:
                self.msg_log = json.load(fh)[-40:]
        except Exception:
            self.msg_log = []
        self._load_state()
        self._load_owner()

    def _record(self, kind: str, chat_id, text: str) -> None:
        """A short trail of what arrived and what we sent, for diagnostics only."""
        words = (text or "").split()
        self.msg_log.append({"at": time.strftime("%H:%M:%S"), "kind": kind, "chat": int(chat_id),
                             "words": len(words), "head": " ".join(words[:3])[:60]})
        self.msg_log = self.msg_log[-40:]
        try:
            with open(self._log_path, "w", encoding="utf-8") as fh:
                json.dump(self.msg_log, fh, ensure_ascii=False)
            from . import sync
            sync.mark_dirty()
        except Exception:
            pass

    def _load_owner(self) -> None:
        """The owner's chat id, learned from his first message and kept on disk."""
        try:
            with open(self.owner_path, encoding="utf-8") as fh:
                owner_id = int(json.load(fh).get("chat_id") or 0)
        except Exception:
            owner_id = 0
        if owner_id and not self.cfg.allowed_chat_ids:
            self.cfg.allowed_chat_ids = {owner_id}

    def set_owner(self, chat_id: int) -> dict:
        """Only called with an explicit instruction (the authenticated web endpoint)."""
        with self._owner_lock:
            self.cfg.allowed_chat_ids = {int(chat_id)}
            self._pending = {}
            try:
                os.makedirs(os.path.dirname(self.owner_path) or ".", exist_ok=True)
                with open(self.owner_path, "w", encoding="utf-8") as fh:
                    json.dump({"chat_id": int(chat_id), "at": time.strftime("%Y-%m-%d %H:%M")}, fh)
                from . import sync
                sync.mark_dirty()
            except Exception as exc:
                print(f"[telegram] owner save failed: {exc}")
            return {"owner": int(chat_id)}

    def owner_id(self) -> int:
        ids = sorted(getattr(self.cfg, "allowed_chat_ids", set()) or [])
        return ids[0] if ids else 0

    def _challenge(self, chat_id: int) -> str:
        """No owner yet: hand this chat a one-time code instead of trusting it outright."""
        with self._owner_lock:
            code = f"{secrets.randbelow(900000) + 100000}"
            self._pending = {"chat_id": int(chat_id), "code": code,
                             "expires": time.time() + 900}
            return code

    def _check_challenge(self, chat_id: int, text: str) -> bool:
        with self._owner_lock:
            pending = dict(getattr(self, "_pending", {}) or {})
        if not pending or pending.get("chat_id") != int(chat_id) or pending.get("expires", 0) < time.time():
            return False
        if (text or "").strip() != pending.get("code"):
            return False
        self.set_owner(chat_id)
        return True

    # ------------------------------------------------------------------ io
    def _load_state(self) -> None:
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                state = json.load(fh)
            self.offset = int(state.get("offset", 0))
            self._handled = [int(u) for u in (state.get("handled") or [])][-50:]
        except Exception:
            self.offset = 0
            self._handled = []

    def _save_state(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
            with open(self.state_path, "w", encoding="utf-8") as fh:
                json.dump({"offset": self.offset, "handled": self._handled[-50:]}, fh)
            from . import sync
            sync.mark_dirty()          # لولا كده، أي restart يعيد تشغيل رسايل قديمة
        except Exception as exc:
            print(f"[telegram] state save failed: {exc}")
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
            self._load_owner()
            ids = sorted(getattr(self.cfg, "allowed_chat_ids", set()) or [])
        if not ids:
            print("[telegram] notify_owner: no owner chat id yet")
            return False
        for chat_id in ids:
            self.send_text(chat_id, text)
        return True

    def send_text(self, chat_id: int, text: str) -> None:
        self._record("out", chat_id, text)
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
        with self._epoch_lock:
            self._epoch += 1
            epoch = self._epoch
        chat_id = msg["chat"]["id"]
        self._record("in", chat_id, (msg.get("text") or msg.get("caption") or ""))
        users = getattr(self.app, "users", None)
        self.app.owner_chat_id()                     # يحدّث قائمة المشرف
        if users is not None:
            state = users.check(chat_id, ((msg.get("from") or {}).get("first_name") or ""))
            if not state.get("allowed"):
                if state.get("reason") == "daily_limit":
                    self.send_text(chat_id, f"وصلت لحد الرسايل النهاردة ({state.get('limit')}). كلمني بكرة.")
                else:
                    self.send_text(chat_id, "التجربة المجانية (٣ أيام) خلصت. شكرًا إنك جربت سند.")
                return
            users.spend(chat_id)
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
        users = getattr(self.app, "users", None)
        if users is not None and users.is_admin(chat_id) and text.startswith(("/users", "/activate", "/trial")):
            parts = text.split()
            if text.startswith("/users"):
                rows = users.list_users(20)
                lines = [f"{r['chat_id']} · {r['plan']} · باقي {r['days_left']} يوم · {r['used_today']}/{users.daily_messages} النهاردة"
                         for r in rows] or ["مفيش مستخدمين لسه"]
                return self.send_text(chat_id, "\n".join(lines))
            if len(parts) >= 2 and parts[1].lstrip("-").isdigit():
                target = int(parts[1])
                days = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else (30 if text.startswith("/activate") else 3)
                info = (users.activate(target, days) if text.startswith("/activate")
                        else users.extend_trial(target, days))
                return self.send_text(chat_id, f"تمام: {info['chat_id']} · {info['plan']} · {info['days']} يوم")
            return self.send_text(chat_id, "الاستخدام: /activate <chat_id> <أيام> أو /trial <chat_id> <أيام>")
        if text.startswith("/pair"):
            devices = getattr(self.app, "devices", None)
            if devices is None:
                return self.send_text(chat_id, "الربط مش متاح دلوقتي")
            res = devices.issue_code(chat_id)
            if not res.get("code"):
                return self.send_text(chat_id, res.get("error") or "مش قادر أولّد كود دلوقتي")
            mins = int(res.get("expires_in", 600) // 60)
            return self.send_text(chat_id, f"كود الربط: {res['code']}\nصالح {mins} دقايق ومبيستخدمش غير مرة واحدة. اكتبه في التطبيق.")
        if text.startswith("/bg"):
            task_text = text[3:].strip()
            if not task_text:
                return self.send_text(chat_id, "اكتب المهمة بعد الأمر: /bg لخص لي الملف الفلاني")
            self.app.queue.add(str(chat_id), task_text)
            return self.send_text(chat_id, "ماشي، هشتغل عليها وأبعتلك أول ما تخلص.")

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

    # ------------------------------------------------------------- voice
    def _render_voice(self, text: str, role: str = "sand", lang: str = "ar-EG") -> bytes:
        out_dir = os.path.join(self.cfg.data_dir, "voice")
        os.makedirs(out_dir, exist_ok=True)
        ogg = os.path.join(out_dir, f"v-{int(time.time() * 1000)}.ogg")
        try:
            voice.speak(text, ogg, api_key=self.cfg.llm_api_key, lang=lang, role=role or "sand",
                        data_dir=self.cfg.data_dir)
        except Exception as exc:
            print(f"[telegram] speak failed: {type(exc).__name__}: {exc}")
            mp3 = ogg.replace(".ogg", ".mp3")
            voice.tts_to_mp3(text, mp3, voice.pick_role_voice(role) if role else voice.pick_voice(lang))
            voice.mp3_to_ogg_opus(mp3, ogg)
        with open(ogg, "rb") as fh:
            data = fh.read()
        try:
            os.remove(ogg)
        except OSError:
            pass
        return data

    def send_voice(self, chat_id: int, text: str, lang: str = "ar-EG", role: str = "sand") -> None:
        data = self._render_voice(text, role, lang)
        self.api("sendVoice", {"chat_id": chat_id}, files={"voice": ("voice.ogg", data, "audio/ogg")})

    # -------------------------------------------------------------- replies
    def _placeholder(self, chat_id: int) -> int | None:
        """A message the user sees immediately, then edited with the real answer."""
        self._record("out", chat_id, "بكتب…")
        try:
            res = self.api("sendMessage", {"chat_id": chat_id, "text": "بكتب…",
                                           "disable_notification": False})
            return ((res or {}).get("result") or {}).get("message_id")
        except Exception:
            return None

    def _edit(self, chat_id: int, message_id, text: str) -> None:
        self._record("out", chat_id, text)
        if not message_id:
            return self.send_text(chat_id, text)
        try:
            self.api("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text})
        except Exception:
            self.send_text(chat_id, text)

    @staticmethod
    def asks_for_voice(text: str) -> bool:
        t = (text or "").lower()
        return any(w in t for w in ("بصوت", "فويس", "voice", "رد صوت", "صوتك", "قولها صوت"))

    def run_and_reply(self, chat_id: int, task: str, want_voice: bool) -> None:
        want_voice = bool(want_voice or self.asks_for_voice(task))
        epoch = self._epoch
        started = time.time()
        self.api("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        # Something visible right away, before any model call.
        message_id = self._placeholder(chat_id)
        print(f"[telegram] first paint {int((time.time() - started) * 1000)}ms")
        last = [0.0]

        def on_step(rec: dict) -> None:
            now = time.time()
            if rec.get("tool") and rec.get("tool") != "finish" and now - last[0] > 6:
                last[0] = now
                self.api("sendChatAction", {"chat_id": chat_id, "action": "typing"})
            n = rec.get("n") or 0
            if rec.get("tool") == "finish" or n < 2:
                return
            try:
                self._edit(chat_id, message_id, f"بشتغل… ({n})")
            except Exception:
                pass

        try:
            fast = self.app.fast_reply(str(chat_id), task)
            if fast:
                return self._finish(chat_id, message_id, fast, want_voice, epoch, started)
            result = self.app.run_task(str(chat_id), task, on_step=on_step)
        except Exception as exc:
            return self._edit(chat_id, message_id, friendly_error(exc))
        final_text = result["final"] or ""
        self._finish(chat_id, message_id, final_text, want_voice, epoch, started)
        for art in result["artifacts"][:4]:
            path = os.path.join(self.cfg.sandbox_root, str(chat_id), art["path"])
            try:
                if art["kind"] == "image":
                    self.send_photo(chat_id, path)
                else:
                    self.send_document(chat_id, path)
            except Exception:
                pass

    def _finish(self, chat_id: int, message_id, text: str, want_voice: bool, epoch: int,
                started: float) -> None:
        """Edit in the answer, then send the voice only if it is ready fast and still current."""
        holder: dict = {}
        thread = None
        if want_voice:
            def _gen():
                try:
                    holder["audio"] = self._render_voice(text, "sand")
                except Exception as exc:
                    print(f"[telegram] voice failed: {type(exc).__name__}: {exc}")
            thread = threading.Thread(target=_gen, daemon=True)
            thread.start()
        self._edit(chat_id, message_id, text)
        print(f"[telegram] reply visible {int((time.time() - started) * 1000)}ms")
        if thread is not None:
            thread.join(2.0)                      # أقصى تأخير للصوت ثانيتين
        audio = holder.get("audio")
        if audio and self._epoch == epoch:        # رسالة أحدث؟ الفويس القديم يتلغي
            try:
                self.api("sendVoice", {"chat_id": chat_id}, files={"voice": ("voice.ogg", audio, "audio/ogg")})
                print(f"[telegram] voice sent {int((time.time() - started) * 1000)}ms")
            except Exception as exc:
                print(f"[telegram] sendVoice failed: {exc}")
        elif audio:
            print("[telegram] voice dropped: a newer message arrived")

    # ----------------------------------------------------------------- loop
    def _drain_backlog(self) -> int:
        """Anything that arrived while the process was down is history, not a new request."""
        try:
            res = self.api("getUpdates", {"offset": -1, "timeout": 0,
                                          "allowed_updates": ["message"]}, timeout=25)
            updates = (res or {}).get("result") or []
            if not updates:
                return 0
            last = max(int(u.get("update_id") or 0) for u in updates)
            # a message that just arrived is a real request, not history: answer it
            newest = max((int((u.get("message") or {}).get("date") or 0) for u in updates), default=0)
            if newest and (time.time() - newest) < 300:
                return 0
            if last >= self.offset:
                skipped = last - self.offset + 1
                self.offset = last + 1
                self._save_state()
                print(f"[telegram] drained {skipped} old updates on boot")
                return skipped
        except Exception as exc:
            print(f"[telegram] drain failed: {_scrub(exc, self.token)}")
        return 0

    def run_forever(self) -> None:
        if not self._poll_guard.acquire(blocking=False):
            print("[telegram] a poller is already running, not starting a second one")
            return
        print("[telegram] polling started")
        self._drain_backlog()
        while True:
            try:
                res = self.api("getUpdates", {"offset": self.offset, "timeout": 25,
                                              "allowed_updates": ["message"]}, timeout=40)
                self.last_poll = time.time()
                if not res.get("ok"):
                    time.sleep(5)
                    continue
                self._consume(res.get("result", []))
            except Exception as exc:
                print(f"[telegram] loop error: {_scrub(exc, self.token)}")
                time.sleep(5)

    def _consume(self, updates) -> int:
        """Answer each update once. A repeat of an id we already answered is dropped."""
        started = 0
        for update in updates:
            uid = int(update.get("update_id") or 0)
            if uid and uid in self._handled:
                print(f"[telegram] repeated update {uid} skipped")
                self.offset = max(self.offset, uid + 1)
                continue
            if uid:
                self._handled = (self._handled + [uid])[-50:]
            self.offset = max(self.offset, int(update.get("update_id") or 0) + 1)
            self._save_state()
            msg = update.get("message")
            if not msg:
                continue
            threading.Thread(target=self._safe_handle, args=(msg,), daemon=True).start()
            started += 1
        return started

    def _safe_handle(self, msg: dict) -> None:
        try:
            self.handle(msg)
        except Exception as exc:
            print(f"[telegram] handler error: {_scrub(exc, self.token)}")
