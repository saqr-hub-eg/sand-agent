"""One process, three faces: web chat, camera call page, Telegram bot."""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import privacy, voice
from .config import Config
from .memory import Memory
from .queue import TaskQueue
from .tool_library import ToolLibrary
from .users import Devices, Users
from .vault import Vault
from .config import TELEGRAM_TOKEN_NAME
from .vault import VaultError
from .llm import FREE_OPENROUTER_MODEL, LLMError, friendly_error, make_llm
from .loop import AgentLoop
from .sandbox import Sandbox
from .tools import ToolContext

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
MAX_BODY = 25 * 1024 * 1024


class Session:
    def __init__(self, chat_id: str):
        self.chat_id = chat_id
        self.lock = threading.Lock()
        self.history: list = []          # [{"role": "user"/"assistant", "text": ...}]
        self.ctx: ToolContext | None = None


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        # The vault has to exist before anything reads provider keys from it
        # (the free router does), otherwise the router silently never builds.
        os.makedirs(cfg.data_dir, exist_ok=True)
        self.vault = Vault(cfg.data_dir)
        self.llm = make_llm(cfg)
        if hasattr(self.llm, "warm_up"):
            threading.Thread(target=self.llm.warm_up, daemon=True).start()
        self.agent_llm = self._strong_llm() or self.llm
        self.token = os.environ.get("WEB_TOKEN", "").strip() or secrets.token_urlsafe(12)
        self.notifier = None
        self._bot = None
        self.sync_info = {}
        try:
            from . import sync as _sync
            if cfg.store_repo and cfg.github_token:
                self.sync_info = _sync.pull_state(cfg.data_dir, cfg.store_repo, cfg.github_token)
                print(f"[sync] restore {self.sync_info}")
        except Exception as exc:
            print(f"[sync] restore failed: {type(exc).__name__}: {exc}")
        # The vault lives in the data dir, which a fresh container restores from the
        # store repo above. Building the router before that restore finds no keys,
        # so retry once the state is back.
        if not getattr(self.agent_llm, "entries", None):
            _router = self._strong_llm()
            if _router is not None:
                self.agent_llm = _router
        self.sessions: dict = {}
        self.sessions_lock = threading.Lock()
        # Independent tasks run together; the cap keeps a free instance from melting.
        try:
            _slots = max(1, int(os.environ.get("MAX_PARALLEL_TASKS", "3") or 3))
        except ValueError:
            _slots = 3
        self.task_slots = threading.Semaphore(_slots)
        self.eval_running = False
        self.eval_result = None
        self.tts_cache: dict = {}
        self.memory = Memory(cfg.data_dir)
        self._memories: dict = {}
        # "ali" is the owner's web session: free forever, no cap, same as the owner chat
        self.devices = Devices(cfg.data_dir)
        self.users = Users(cfg.data_dir, admin_ids=set(cfg.allowed_chat_ids or set()) | {"ali"},
                           owner_getter=self.owner_chat_id)
        self.lib = ToolLibrary(self.memory, cfg.data_dir)
        self.queue = TaskQueue(cfg.data_dir,
                               lambda task: self.run_task(task["chat"], task["text"]),
                               on_done=self.task_finished)
        try:
            from . import sync as _sync
            _sync.start_autosave(cfg.data_dir, cfg.store_repo, cfg.github_token)
        except Exception as exc:
            print(f"[sync] autosave failed to start: {type(exc).__name__}: {exc}")
        self._bot_lock = threading.Lock()
        self._bot_started = False

    def keepalive(self, interval: int = 600) -> None:
        """Ping our own public URL so the free instance never spins down.

        Render's free plan sleeps a web service after ~15 minutes without inbound
        traffic. Telegram long-polling is outbound, so a sleeping instance stops
        answering Ali entirely until something hits the URL. This keeps it awake.
        """

        url = (self.cfg.public_url or "").rstrip("/") + "/health"
        if not url.startswith("http"):
            print("[keepalive] no public url, skipped")
            return

        def _loop():
            while True:
                try:
                    with urllib.request.urlopen(url, timeout=25) as resp:
                        resp.read(200)
                except Exception as exc:
                    print(f"[keepalive] {type(exc).__name__}: {exc}")
                time.sleep(interval)

        threading.Thread(target=_loop, name="keepalive", daemon=True).start()
        print(f"[keepalive] every {interval}s -> {url}")

    def telegram_watchdog(self, interval: int = 60) -> None:
        """telegram_watchdog: start polling whenever a token becomes available."""

        def _loop():
            while True:
                try:
                    if not self._bot_started:
                        state = self.start_telegram()
                        if state == "started":
                            print("[server] telegram watchdog started polling")
                except Exception as exc:
                    print(f"[server] telegram watchdog error: {type(exc).__name__}: {exc}")
                time.sleep(interval)

        threading.Thread(target=_loop, name="telegram-watchdog", daemon=True).start()

    def telegram_info(self) -> dict:
        """Who is the bot? Uses the token the owner stored; the token itself is never returned."""
        tok = (self.cfg.bot_token or "").strip()
        if not tok:
            try:
                tok = (self.vault.fill_value(TELEGRAM_TOKEN_NAME) or "").strip()
                self.cfg.bot_token = tok
            except Exception:
                tok = ""
        if not tok:
            return {"ok": False, "error": "no-token", "polling": self._bot_started}
        try:
            req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/getMe")
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode())
            res = data.get("result") or {}
            return {"ok": bool(data.get("ok")), "id": res.get("id"),
                    "username": res.get("username"), "name": res.get("first_name"),
                    "polling": self._bot_started,
                    "token_source": ("env" if os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
                                     else "vault" if self.cfg.bot_token else "none")}
        except Exception as exc:
            return {"ok": False, "error": type(exc).__name__, "polling": self._bot_started}

    def start_telegram(self, token: str = "") -> str:
        """Start telegram polling once. Token comes from env, the vault, or the /secret page."""
        with self._bot_lock:
            if self._bot_started:
                return "already"
            tok = (token or self.cfg.bot_token or "").strip()
            if not tok:
                try:
                    tok = (self.vault.fill_value(TELEGRAM_TOKEN_NAME) or "").strip()
                except Exception:
                    tok = ""
                if tok:
                    self.cfg.bot_token = tok
            self.cfg.bot_token = tok
            from .telegram_bot import TelegramBot
            bot = TelegramBot(self.cfg, self)
            self._bot = bot
            threading.Thread(target=bot.run_forever, name="telegram", daemon=True).start()
            self._bot_started = True
            print("[server] telegram polling started")
            return "started"

    def _strong_llm(self):
        """Free-only router for tool tasks: keys come from the vault, never from the model."""
        try:
            from .llm import build_router
            keys = {}
            for name in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "CEREBRAS_API_KEY"):
                try:
                    keys[name] = (self.vault.fill_value(name) or "").strip()
                except Exception:
                    keys[name] = ""
            router = build_router({
                "groq": {"key": keys.get("GROQ_API_KEY", ""),
                         "model": os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")},
                "openrouter": {"key": keys.get("OPENROUTER_API_KEY", ""),
                               "model": os.environ.get("OPENROUTER_MODEL", FREE_OPENROUTER_MODEL)},
                "cerebras": {"key": keys.get("CEREBRAS_API_KEY", ""),
                             "model": os.environ.get("CEREBRAS_MODEL", "llama-3.3-70b")},
            }, last_resort=self.llm)
            print(f"[llm] router ready: {[e['name'] for e in router.entries]}")
            return router
        except Exception as exc:
            print(f"[llm] router unavailable, staying on {self.llm.name}: {type(exc).__name__}: {exc}")
            return None

    def verify_router(self) -> dict:
        """Prove on the live server which free providers are configured, and that none can bill."""
        import json as _json
        import urllib.request as _u
        out = {"task_router": (self.agent_llm.describe() if hasattr(self.agent_llm, "describe") else {}),
               "chat_model": {"provider": self.llm.name, "model": getattr(self.llm, "model", "")},
               "checks": {}}
        try:
            key = (self.vault.fill_value("OPENROUTER_API_KEY") or "").strip()
        except Exception:
            key = ""
        if key:
            def _get(url):
                req = _u.Request(url, headers={"Authorization": "Bearer " + key})
                with _u.urlopen(req, timeout=20) as r:
                    return _json.loads(r.read().decode())
            try:
                credits = _get("https://openrouter.ai/api/v1/credits")
                d = credits.get("data") or {}
                total = d.get("total_credits", 0)
                used = d.get("total_usage", 0)
                model = os.environ.get("OPENROUTER_MODEL", FREE_OPENROUTER_MODEL)
                pricing = None
                try:
                    models = _get("https://openrouter.ai/api/v1/models").get("data") or []
                    for m in models:
                        if m.get("id") == model:
                            pr = m.get("pricing") or {}
                            pricing = {k: pr.get(k) for k in ("prompt", "completion")}
                            break
                except Exception as exc:
                    pricing = "unavailable: " + type(exc).__name__
                out["checks"]["openrouter"] = {"model": model, "model_is_free": str(model).endswith(":free"),
                                               "pricing": pricing, "credits_total": total,
                                               "credits_used": used,
                                               "paid_balance": bool(total and float(total) > 0),
                                               "policy": "allow_fallbacks=false, data_collection=deny"}
            except Exception as exc:
                out["checks"]["openrouter"] = {"error": type(exc).__name__ + ": " + str(exc)[:120]}
        probes = []
        for entry in getattr(self.agent_llm, "entries", []) or []:
            started = time.time()
            try:
                reply = entry["llm"].chat("أجب بكلمة واحدة فقط.",
                                          [{"role": "user", "content": "قول: تمام"}], 0.0)
                probes.append({"provider": entry["name"], "model": entry["model"], "ok": True,
                               "reply": (reply or "")[:40], "seconds": round(time.time() - started, 2)})
            except Exception as exc:
                row = {"provider": entry["name"], "model": entry["model"], "ok": False,
                       "error": type(exc).__name__ + ": " + str(exc)[:160]}
                base = entry.get("base")
                key = getattr(entry["llm"], "api_key", "")
                if base and key:
                    try:
                        req = urllib.request.Request(base + "/models",
                                                     headers={"Authorization": "Bearer " + key})
                        with urllib.request.urlopen(req, timeout=15) as resp:
                            catalog = json.loads(resp.read().decode()).get("data") or []
                        row["available_models"] = [m.get("id") for m in catalog][:12]
                    except Exception as list_exc:
                        row["available_models"] = "unavailable: " + type(list_exc).__name__
                probes.append(row)
        out["checks"]["providers"] = probes
        try:
            reply = self.agent_llm.chat("أجب بكلمة واحدة فقط.", [{"role": "user", "content": "قول: تمام"}], 0.0)
            out["checks"]["live_call"] = {"reply": (reply or "")[:40],
                                          "answered_by": getattr(self.agent_llm, "last_used", "")}
        except Exception as exc:
            out["checks"]["live_call"] = {"error": type(exc).__name__ + ": " + str(exc)[:200]}
        return out

    def eval_providers(self) -> dict:
        """Run the 10 fixed tasks through every free provider and count passes."""
        from .evaltasks import TASKS, score
        entries = getattr(self.agent_llm, "entries", []) or []
        if not entries:
            out = {"error": "no free providers configured on this deployment"}
            self.eval_result = out
            return out
        out = {"tasks": len(TASKS), "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "providers": []}
        for entry in entries:
            row = {"provider": entry["name"], "model": entry["model"], "passed": 0, "seconds": [], "details": []}
            for task in TASKS:
                started = time.time()
                try:
                    answer = entry["llm"].chat("أجب باختصار وبدقة. متشرحش.",
                                               [{"role": "user", "content": task["prompt"]}], 0.0)
                    ok = score(answer, task)
                except Exception as exc:
                    answer, ok = "ERROR " + type(exc).__name__, False
                row["seconds"].append(round(time.time() - started, 2))
                row["passed"] += 1 if ok else 0
                row["details"].append({"id": task["id"], "ok": ok, "s": row["seconds"][-1],
                                       "answer": (answer or "")[:80]})
            row["avg_seconds"] = round(sum(row["seconds"]) / max(1, len(row["seconds"])), 2)
            out["providers"].append(row)
        out["suggested_order"] = [p["provider"] for p in
                                  sorted(out["providers"], key=lambda r: (-r["passed"], r["avg_seconds"]))]
        out["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.eval_result = out
        return out

    def fast_reply(self, chat_id: str, text: str) -> str:
        """One short LLM call for plain conversation (no tool loop)."""
        from .loop import SHORT_SYSTEM, needs_tools
        from .memory import detect_correction
        if needs_tools(text) or detect_correction(text):
            return ""                      # corrections go through the full loop so they get saved
        sess = self.session(chat_id)
        rules = self.memory_for(chat_id).rules_text()
        system = SHORT_SYSTEM
        if not self.is_owner(chat_id):
            system = system.replace("علي", "المستخدم")
        if rules:
            system += "\n\n# قواعد المستخدم (إلزامية)\n" + rules
        history = [{"role": "user" if m["role"] == "user" else "assistant", "content": m["text"]}
                   for m in sess.history[-6:]]
        history.append({"role": "user", "content": text})
        try:
            reply = self.llm.chat(system, history, 0.4).strip()
        except Exception as exc:
            print(f"[fast] failed: {type(exc).__name__}: {exc}")
            return ""
        if not reply or len(reply) > 700:
            return ""
        sess.history.append({"role": "user", "text": text})
        sess.history.append({"role": "assistant", "text": reply})
        try:                                        # the short path counts against the daily cap too
            self.users.spend(chat_id)
        except Exception:
            pass
        return reply

    def task_finished(self, task: dict) -> None:
        """A background task settled: tell the chat it came from."""
        bot = getattr(self, "_bot", None)
        result = (task.get("result") or "").strip()
        if not result:
            return
        head = "خلصت المهمة:" if task.get("status") == "done" else "المهمة وقفت:"
        text = f"{head}\n{result[:1500]}"
        chat = str(task.get("chat") or "")
        if bot is not None and chat.lstrip("-").isdigit() and int(chat) == bot.owner_id():
            try:
                bot.send_text(int(chat), text)
                print(f"[queue] task {task.get('id')} delivered to telegram")
                return
            except Exception as exc:
                print(f"[queue] telegram delivery failed: {exc}")
        print(f"[queue] task {task.get('id')} finished ({task.get('status')}) for chat {chat}")

    def _profile_context(self) -> str:
        prof = self.agent_profile()
        if not prof.get("filled"):
            return ""
        return ("\n\nبيانات سند الثابتة للتسجيل في المواقع (استخدمها زي ما هي من غير ما تسأل):\n"
                f"الاسم: {prof['display_name'] or 'سند'}\nتاريخ الميلاد: {prof['birth_date']}\n"
                f"الجنس: {prof['gender']}\n")

    def agent_profile(self) -> dict:
        """The identity Sand uses when it signs itself up somewhere. Empty until Ali sets it."""
        path = os.path.join(self.cfg.data_dir, "agent_profile.json")
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            data = {}
        return {"display_name": data.get("display_name", ""),
                "birth_date": data.get("birth_date", ""),
                "gender": data.get("gender", ""),
                "email": data.get("email", ""),
                "filled": bool(data.get("birth_date") and data.get("gender"))}

    def set_agent_profile(self, **fields) -> dict:
        path = os.path.join(self.cfg.data_dir, "agent_profile.json")
        current = self.agent_profile()
        for key in ("display_name", "birth_date", "gender", "email"):
            if fields.get(key):
                current[key] = str(fields[key])[:60]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(current, fh, ensure_ascii=False, indent=1)
        try:
            from . import sync
            sync.mark_dirty()
        except Exception:
            pass
        return self.agent_profile()

    def notify(self, text: str) -> bool:
        """Send Ali a message on his channel (Telegram when the bot is up)."""
        fn = self.notifier
        if not callable(fn):
            print("[notify] no channel configured")
            return False
        try:
            return bool(fn(text))
        except Exception as exc:
            print(f"[notify] failed: {type(exc).__name__}: {exc}")
            return False

    # ------------------------------------------------------------- sessions
    def session(self, chat_id: str) -> Session:
        with self.sessions_lock:
            if chat_id not in self.sessions:
                self.sessions[chat_id] = Session(chat_id)
            return self.sessions[chat_id]

    def owner_chat_id(self) -> int:
        bot = getattr(self, "_bot", None)
        if bot is not None:
            try:
                oid = bot.owner_id()
                if oid:
                    self.users.admin_ids = {oid, "ali"}
                    return oid
            except Exception:
                pass
        return 0

    def memory_for(self, chat_id: str) -> Memory:
        """Each chat gets its own memory folder; only the owner's chat uses Ali's."""
        owner = self.owner_chat_id()
        # the web session id "ali" is the owner too
        scope = "ali" if (str(chat_id) == "ali" or (owner and str(chat_id) == str(owner))) else f"u{chat_id}"
        with self.sessions_lock:
            if scope not in self._memories:
                self._memories[scope] = Memory(self.cfg.data_dir, scope)
            return self._memories[scope]

    def is_owner(self, chat_id: str) -> bool:
        if str(chat_id) == "ali":
            return True
        owner = self.owner_chat_id()
        return bool(owner and str(chat_id) == str(owner))

    def ctx(self, sess: Session) -> ToolContext:
        """A fresh tool context per task: two tasks running together must not share one browser."""
        return ToolContext(sandbox=Sandbox(self.cfg.sandbox_root, sess.chat_id),
                           allow_shell=self.cfg.allow_shell,
                           allow_browser=self.cfg.allow_browser,
                           tool_timeout=self.cfg.tool_timeout,
                           memory=self.memory_for(sess.chat_id), lib=self.lib, vault=self.vault,
                           llm=self.llm, data_dir=self.cfg.data_dir, notify=self.notify,
                           is_owner=self.is_owner(sess.chat_id))

    def _context_prefix(self, sess: Session) -> str:
        if not sess.history:
            return ""
        tail = sess.history[-8:]
        lines = []
        for item in tail:
            who = ("علي" if self.is_owner(sess.chat_id) else "المستخدم") if item["role"] == "user" else "أنت"
            lines.append(f"{who}: {item['text'][:600]}")
        return "سياق المحادثة السابقة (مش جزء من المهمة الجديدة):\n" + "\n".join(lines) + "\n\nالمهمة الجديدة:\n"

    # ----------------------------------------------------------------- run
    def run_task(self, chat_id: str, task: str, on_step=None) -> dict:
        blocked, reason = privacy.check(task)
        if blocked:
            return {"ok": True, "final": privacy.REFUSAL, "steps": [], "artifacts": [],
                    "trace_path": "", "task_id": "blocked", "seconds": 0.0,
                    "provider": self.llm.name, "blocked": reason}
        gate = self.users.check(chat_id)
        if not gate.get("allowed"):
            if gate.get("reason") == "daily_limit":
                return {"ok": True, "final": f"وصلت لحد الرسايل النهاردة ({gate['limit']}). كلمني بكرة.",
                        "steps": [], "artifacts": [], "trace_path": "", "task_id": "quota",
                        "seconds": 0.0, "provider": "gate", "blocked": "daily_limit"}
            return {"ok": True, "final": "تجربتك المجانية خلصت. لو عايز تكمّل، قولّي وأنا أوصّل الطلب.",
                    "steps": [], "artifacts": [], "trace_path": "", "task_id": "trial",
                    "seconds": 0.0, "provider": "gate", "blocked": "trial_over"}
        sess = self.session(chat_id)
        learned = ""
        try:
            from .memory import detect_correction, rule_present
            rule = detect_correction(task)
            if rule:
                mem = self.memory_for(chat_id)
                if not rule_present(mem.rules_text(), rule):
                    if mem.add_rule(rule).get("saved"):
                        learned = rule
        except Exception as exc:
            print(f"[learn] failed: {type(exc).__name__}: {exc}")
        with self.task_slots:
            ctx = self.ctx(sess)
            with sess.lock:
                prefix = self._context_prefix(sess)
            loop = AgentLoop(self.agent_llm, ctx, max_steps=self.cfg.max_steps,
                             max_observation_chars=self.cfg.max_observation_chars,
                             on_step=on_step, task_label="web",
                             extra_context=(self.memory_for(chat_id).context_for_task()
                                            + self._profile_context()),
                             owner=self.is_owner(chat_id))
            try:
                result = loop.run(prefix + task)
            finally:
                ctx.close()
            if learned:
                from .memory import correction_line
                line = correction_line(learned)
                body = (result.get("final") or "").strip()
                result["final"] = (line + "\n" + body).strip() if body else line
                result["learned"] = learned
            self.users.spend(chat_id)
            with sess.lock:
                sess.history.append({"role": "user", "text": task})
                sess.history.append({"role": "assistant", "text": result["final"]})
                sess.history = sess.history[-20:]
            return result

    def run_vision(self, text: str, images: list, system: str = "") -> str:
        system = system or ("أنت «سند»، مساعد علي. شوف الصورة/الفيديو ورد بالمصري، "
                            "باختصار ووضوح، وقول اللي شايفه واللي محتاج تعرفه.")
        return self.llm.chat_vision(system, text, images)

    def transcribe(self, audio: bytes, mime: str) -> str:
        provider = (self.cfg.llm_provider or "").lower()
        if provider == "gemini" and self.cfg.llm_api_key:
            return voice.transcribe_with_gemini(audio, mime, self.cfg.llm_api_key, self.cfg.llm_model)
        if provider == "groq" and self.cfg.llm_api_key:
            return voice.transcribe_with_groq(audio, "voice.ogg", self.cfg.llm_api_key)
        raise RuntimeError("الصوت محتاج مفتاح Gemini أو Groq مجاني عشان يتفرّغ")

    def tts(self, text: str, lang: str = "ar-EG", role: str = "") -> tuple:
        """Returns (audio_bytes, mime_type) so the caller never guesses the format."""
        key = (text[:300], lang, role)
        if key in self.tts_cache:
            return self.tts_cache[key]
        out = os.path.join(self.cfg.data_dir, "tts", f"t-{abs(hash(key))}.ogg")
        try:
            voice.speak(text, out, api_key=self.cfg.llm_api_key, lang=lang, role=role or "sand", data_dir=self.cfg.data_dir)
        except Exception as exc:
            print(f"[tts] speak failed: {type(exc).__name__}: {exc}")
            fallback = out.replace(".ogg", ".mp3")
            voice.tts_to_mp3(text, fallback,
                             voice.pick_role_voice(role) if role else voice.pick_voice(lang))
            out = fallback
        with open(out, "rb") as fh:
            data = fh.read()
        result = (data, "audio/ogg" if out.endswith(".ogg") else "audio/mpeg")
        if len(self.tts_cache) > 24:
            self.tts_cache.clear()
        self.tts_cache[key] = result
        return result


# --------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    app: App = None
    server_version = "ali-agent/0.1"

    def log_message(self, fmt, *args):  # keep the log short
        print(f"[web] {self.address_string()} {fmt % args}")

    # ---------------------------------------------------------------- utils
    def _query(self) -> dict:
        return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}

    def _authorized(self) -> bool:
        q = self._query()
        if q.get("k") == self.app.token:
            return True
        if self.headers.get("X-Token") == self.app.token:
            return True
        cookie = self.headers.get("Cookie", "")
        return f"k={self.app.token}" in cookie

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValueError("body too large")
        return self.rfile.read(length) if length else b""

    def _multipart(self) -> dict:
        ctype = self.headers.get("Content-Type", "")
        m = re.search(r"boundary=([^;]+)", ctype)
        if not m:
            raise ValueError("not multipart")
        boundary = m.group(1).strip('"').encode()
        raw = self._body()
        parts = {}
        for chunk in raw.split(b"--" + boundary):
            if b"\r\n\r\n" not in chunk:
                continue
            head, data = chunk.split(b"\r\n\r\n", 1)
            if data.endswith(b"\r\n"):
                data = data[:-2]
            name_m = re.search(rb'name="([^"]+)"', head)
            if not name_m:
                continue
            name = name_m.group(1).decode()
            file_m = re.search(rb'filename="([^"]*)"', head)
            if file_m:
                parts[name] = {"filename": file_m.group(1).decode(), "data": data,
                               "mime": re.search(rb"Content-Type:\s*([^\r\n]+)", head).group(1).decode()
                               if re.search(rb"Content-Type:\s*([^\r\n]+)", head) else "application/octet-stream"}
            else:
                parts[name] = data.decode("utf-8", errors="replace")
        return parts

    def _chat_id(self) -> str:
        q = self._query()
        return (q.get("chat") or "ali")[:40]

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/health":
            return self._json({"ok": True, "provider": self.app.llm.name,
                               "model": getattr(self.app.llm, "model", ""),
                               "time": time.strftime("%Y-%m-%dT%H:%M:%S")})
        if path == "/handoff":
            return self._handoff_page()
        if not self._authorized():
            return self._send(401, "محتاج رابط فيه المفتاح (k=)".encode(), "text/plain; charset=utf-8")
        if path in ("/", "/index.html"):
            return self._serve_file(os.path.join(WEB_DIR, "index.html"))
        if path in ("/secret", "/secret.html"):
            return self._serve_file(os.path.join(WEB_DIR, "secret.html"))
        if path == "/api/vault":
            return self._json({"secrets": self.app.vault.list(),
                               "audit": self.app.vault.audit_tail(20)})
        if path == "/api/pronounce":
            from .pronounce import pronouncer
            pr = pronouncer(self.app.cfg.data_dir)
            return self._json({"entries": len(pr.entries), "dictionary": pr.entries})
        if path == "/api/sync":
            from . import sync as _sync
            return self._json({"store_repo": self.app.cfg.store_repo,
                               "restore": self.app.sync_info,
                               "dirty": _sync.DIRTY.is_set()})
        if path == "/api/eval":
            return self._json({"running": getattr(self.app, "eval_running", False),
                               "result": getattr(self.app, "eval_result", None)})
        if path == "/api/router/verify":
            return self._json(self.app.verify_router())
        if path == "/api/router":
            llm = self.app.agent_llm
            desc = llm.describe() if hasattr(llm, "describe") else {"chain": [
                {"provider": llm.name, "model": getattr(llm, "model", ""), "policy": "single provider"}]}
            return self._json({"chat_model": {"provider": self.app.llm.name,
                                              "model": getattr(self.app.llm, "model", "")},
                               "task_router": desc})
        if path == "/api/agent/profile":
            return self._json(self.app.agent_profile())
        if path == "/api/tg/log":
            bot = getattr(self.app, "_bot", None)
            return self._json({"log": (bot.msg_log if bot else [])[-40:]})
        if path == "/api/devices":
            chat = self._query().get("chat")
            return self._json({"devices": self.app.devices.list_devices(chat)})
        if path == "/api/users":
            return self._json({"users": self.app.users.list_users(50)})
        if path == "/api/tg/status":
            app = getattr(self, "app", self)
            bot = getattr(app, "_bot", None)
            last = float(getattr(bot, "last_poll", 0) or 0)
            return self._json({"polling": bool(getattr(app, "_bot_started", False)),
                               "last_poll_age": round(time.time() - last, 1) if last else None,
                               "offset": getattr(bot, "offset", 0),
                               "handled_recent": len(getattr(bot, "_handled", []) or []),
                               "log_rows": len(getattr(bot, "msg_log", []) or [])})
        if path == "/api/tg/owner":
            bot = getattr(self.app, "_bot", None)
            return self._json({"owner_chat_id": bot.owner_id() if bot else 0,
                               "has_owner": bool(bot and bot.owner_id())})
        if path == "/api/telegram":
            return self._json(self.app.telegram_info())
        if path in ("/camera", "/camera.html"):
            return self._serve_file(os.path.join(WEB_DIR, "camera.html"))
        if path == "/api/status":
            return self._json({"provider": self.app.llm.name,
                               "model": getattr(self.app.llm, "model", ""),
                               "vision": bool(getattr(self.app.llm, "supports_vision", False)),
                               "steps": self.app.cfg.max_steps,
                               "chat": self._chat_id()})
        if path == "/api/tasks":
            return self._json({"tasks": self.app.queue.list(self._chat_id()),
                               "pending": self.app.queue.pending()})
        if path == "/api/memory":
            return self._json({"profile": self.app.memory.profile(),
                               "goals": self.app.memory.goals_text(),
                               "tools": self.app.memory.tools_text(),
                               "notes": self.app.memory.recent_notes(20)})
        if path == "/api/file":
            return self._serve_artifact()
        return self._send(404, b"not found", "text/plain")

    def _serve_file(self, real: str) -> None:
        if not os.path.exists(real):
            return self._send(404, b"missing page", "text/plain")
        with open(real, "rb") as fh:
            body = fh.read()
        ctype = mimetypes.guess_type(real)[0] or "text/html; charset=utf-8"
        if real.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        body = body.replace(b"__TOKEN__", self.app.token.encode())
        return self._send(200, body, ctype)

    def _serve_artifact(self) -> None:
        q = self._query()
        rel = q.get("path", "")
        chat = q.get("chat", "ali")
        try:
            box = Sandbox(self.app.cfg.sandbox_root, chat)
            real = box.resolve(rel, must_exist=True)
        except Exception as exc:
            return self._send(404, str(exc).encode(), "text/plain")
        with open(real, "rb") as fh:
            data = fh.read(20_000_000)
        return self._send(200, data, mimetypes.guess_type(real)[0] or "application/octet-stream")

    # ----------------------------------------------------------------- POST
    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/chat":
            return self._chat()
        if path == "/api/pair/redeem":
            try:
                payload = json.loads(self._body() or b"{}")
            except Exception:
                return self._json({"error": "bad json"}, 400)
            res = self.app.devices.redeem(payload.get("code", ""), payload.get("label", ""))
            return self._json(res, 200 if res.get("token") else 400)
        if path == "/api/pair":
            if not self._authorized():
                return self._json({"error": "unauthorized"}, 401)
            try:
                payload = json.loads(self._body() or b"{}")
            except Exception:
                payload = {}
            res = self.app.devices.issue_code(payload.get("chat") or "ali")
            return self._json(res, 200 if res.get("code") else 429)
        if path == "/api/devices/revoke":
            if not self._authorized():
                return self._json({"error": "unauthorized"}, 401)
            try:
                payload = json.loads(self._body() or b"{}")
            except Exception:
                payload = {}
            res = self.app.devices.revoke(payload.get("device_id", ""), payload.get("chat"))
            return self._json(res, 200 if res.get("revoked") else 404)
        if not self._authorized():
            return self._json({"error": "unauthorized"}, 401)
        if path == "/api/pronounce":
            try:
                payload = json.loads(self._body() or b"{}")
            except Exception:
                return self._json({"error": "bad json"}, 400)
            try:
                from .pronounce import add_word
                res = add_word(payload.get("word", ""), payload.get("spoken", ""), self.app.cfg.data_dir)
            except Exception as exc:
                return self._json({"error": str(exc)}, 400)
            return self._json(res)
        if path == "/api/secret":
            try:
                payload = json.loads(self._body() or b"{}")
            except Exception:
                return self._json({"error": "bad json"}, 400)
            name = (payload.get("name") or "").strip()
            value = payload.get("value") or ""
            if not name or not value:
                return self._json({"error": "الاسم والقيمة مطلوبين"}, 400)
            try:
                res = self.app.vault.put(name, value, payload.get("kind") or "token")
            except VaultError as exc:
                return self._json({"error": str(exc)}, 400)
            extra = ""
            if name.strip() == TELEGRAM_TOKEN_NAME:
                extra = self.app.start_telegram(value.strip())
            return self._json({"ok": True, "stored": res["stored"], "bot": extra,
                               "note": "اتخزن مشفر. القيمة مش هتظهر تاني."})
        if path == "/api/doc/extract":
            try:
                payload = json.loads(self._body() or b"{}")
                import base64 as _b64
                from . import docs as _docs
                info = _docs.extract(payload.get("name", "file"),
                                     _b64.b64decode(payload.get("b64", "") or ""))
            except Exception as exc:
                return self._json({"error": str(exc)}, 400)
            info["text"] = info["text"][:400]
            return self._json(info)
        if path == "/api/agent/profile":
            try:
                payload = json.loads(self._body() or b"{}")
            except Exception:
                return self._json({"error": "bad json"}, 400)
            return self._json(self.app.set_agent_profile(**payload))
        if path == "/api/users/activate":
            try:
                payload = json.loads(self._body() or b"{}")
                chat_id = int(payload.get("chat_id") or 0)
                days = int(payload.get("days") or 30)
            except Exception:
                return self._json({"error": "bad json"}, 400)
            if not chat_id:
                return self._json({"error": "chat_id is required"}, 400)
            return self._json(self.app.users.activate(chat_id, days))
        if path == "/api/tg/owner":
            try:
                payload = json.loads(self._body() or b"{}")
                chat_id = int(payload.get("chat_id") or 0)
            except Exception:
                return self._json({"error": "bad json"}, 400)
            bot = getattr(self.app, "_bot", None)
            if not chat_id or bot is None:
                return self._json({"error": "need chat_id and a running bot"}, 400)
            return self._json(bot.set_owner(chat_id))
        if path == "/api/tg/selftest":
            # Runs one synthetic message through the real bot path (same chat, same code).
            try:
                payload = json.loads(self._body() or b"{}")
                text = payload.get("text") or "اختبار سرعة"
                ids = sorted(self.app.cfg.allowed_chat_ids)
                if not ids:
                    return self._json({"error": "no allowed chat id configured"}, 400)
                bot = getattr(self.app, "_bot", None)
                if bot is None:
                    return self._json({"error": "telegram bot is not running"}, 503)
                started = time.time()
                bot.handle({"chat": {"id": ids[0]}, "text": text})
                return self._json({"ok": True, "seconds": round(time.time() - started, 2)})
            except Exception as exc:
                return self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)
        if path == "/api/eval":
            if getattr(self.app, "eval_running", False):
                return self._json({"running": True})
            self.app.eval_running = True

            def _eval():
                try:
                    self.app.eval_providers()
                finally:
                    self.app.eval_running = False

            threading.Thread(target=_eval, daemon=True).start()
            return self._json({"started": True})
        if path == "/api/voice":
            return self._voice()
        if path == "/api/vision":
            return self._vision()
        if path == "/api/camera/frame":
            return self._camera_frame()
        if path == "/api/tts":
            return self._tts()
        if path == "/api/tasks":
            try:
                payload = json.loads(self._body() or b"{}")
            except Exception:
                payload = {}
            if payload.get("text"):
                task = self.app.queue.add((payload.get("chat") or "ali")[:40], payload["text"])
                return self._json({"queued": task})
            return self._json({"tasks": self.app.queue.list(self._chat_id()),
                               "pending": self.app.queue.pending()})
        if path == "/api/memory":
            return self._json({"profile": self.app.memory.profile(),
                               "goals": self.app.memory.goals_text(),
                               "tools": self.app.memory.tools_text(),
                               "notes": self.app.memory.recent_notes(20)})
        if path == "/api/reset":
            sess = self.app.session(self._chat_id())
            sess.history.clear()
            return self._json({"ok": True})
        return self._json({"error": "not found"}, 404)

    def _device(self) -> dict:
        """The device token on this request, if any (header or ?dt=)."""
        q = self._query()
        token = (self.headers.get("X-Device-Token") or q.get("dt") or "").strip()
        return self.app.devices.resolve(token) if token else {}

    def _chat(self) -> None:
        device = self._device()
        if not device and not self._authorized():
            return self._json({"error": "unauthorized"}, 401)
        try:
            payload = json.loads(self._body() or b"{}")
        except Exception:
            return self._json({"error": "bad json"}, 400)
        task = (payload.get("text") or "").strip()
        if not task:
            return self._json({"error": "empty"}, 400)
        chat_id = (device.get("chat") or payload.get("chat") or self._chat_id())[:40]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def emit(event: str, data: dict) -> None:
            try:
                self.wfile.write(f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
            except Exception:
                pass

        def on_step(rec: dict) -> None:
            emit("step", {"n": rec.get("n"), "tool": rec.get("tool"), "ok": rec.get("ok", True),
                          "thought": (rec.get("thought") or "")[:200],
                          "error": rec.get("error", ""), "ms": rec.get("ms")})

        emit("start", {"chat": chat_id})
        fast = self.app.fast_reply(chat_id, task)
        if fast:
            return emit("final", {"reply": fast, "blocked": "", "steps": 0, "fast": True})
        try:
            result = self.app.run_task(chat_id, task, on_step=on_step)
        except LLMError as exc:
            print("[llm] " + str(exc)[:300])
            return emit("final", {"reply": friendly_error(exc), "blocked": "busy", "steps": 0,
                                  "seconds": 0.0, "artifacts": []})
        except Exception as exc:
            print("[err] " + type(exc).__name__ + ": " + str(exc)[:300])
            return emit("final", {"reply": friendly_error(exc), "blocked": "error", "steps": 0,
                                  "seconds": 0.0, "artifacts": []})
        emit("final", {"reply": result["final"], "blocked": result.get("blocked", ""), "steps": len(result["steps"]),
                       "seconds": result["seconds"],
                       "artifacts": [{"path": a["path"], "kind": a["kind"]} for a in result["artifacts"]]})
        emit("done", {})

    def _voice(self) -> None:
        try:
            parts = self._multipart()
        except Exception as exc:
            return self._json({"error": f"bad upload: {exc}"}, 400)
        audio = parts.get("audio")
        if not isinstance(audio, dict):
            return self._json({"error": "no audio"}, 400)
        chat_id = (parts.get("chat") or "ali")[:40]
        try:
            text = self.app.transcribe(audio["data"], audio.get("mime", "audio/ogg"))
        except Exception as exc:
            return self._json({"error": str(exc)}, 503)
        if not text.strip():
            return self._json({"error": "مسمعتش كلام واضح"}, 400)
        result = self.app.run_task(chat_id, text)
        return self._json({"transcript": text, "reply": result["final"],
                           "steps": len(result["steps"]), "seconds": result["seconds"]})

    def _vision(self) -> None:
        try:
            parts = self._multipart()
        except Exception as exc:
            return self._json({"error": f"bad upload: {exc}"}, 400)
        image = parts.get("image")
        if not isinstance(image, dict):
            return self._json({"error": "no image"}, 400)
        text = (parts.get("text") or "إيه اللي في الصورة دي؟").strip()
        b64 = base64.b64encode(image["data"]).decode()
        try:
            reply = self.app.run_vision(text, [(image.get("mime", "image/jpeg"), b64)])
        except Exception as exc:
            return self._json({"error": str(exc)}, 503)
        return self._json({"reply": reply})

    def _camera_frame(self) -> None:
        try:
            payload = json.loads(self._body() or b"{}")
        except Exception:
            return self._json({"error": "bad json"}, 400)
        data_url = payload.get("image") or ""
        m = re.match(r"data:(image/[a-z]+);base64,(.+)", data_url, re.S)
        if not m:
            return self._json({"error": "no image"}, 400)
        mime, b64 = m.group(1), m.group(2)
        question = (payload.get("question") or "").strip()
        system = ("أنت «سند» في مكالمة فيديو مع علي. شوف الكادر الحالي ورد بجملة أو جملتين قصيرتين "
                  "بالمصري، كأنك بتتكلم معاه. متوصفش كل حاجة، ركّز على اللي يهم.")
        prompt = question or "إيه اللي قدامك دلوقتي؟ لو فيه حاجة مهمة قولهالي."
        try:
            reply = self.app.run_vision(prompt, [(mime, b64)], system=system)
        except Exception as exc:
            return self._json({"error": str(exc)}, 503)
        return self._json({"reply": reply})

    def _handoff_page(self) -> None:
        """One-time credentials page. The random token in the URL is the only auth."""
        from . import handoff
        import html as _html
        token = (self._query().get("t") or "").strip()
        state = handoff.peek(self.app.cfg.data_dir, token) if token else {"ok": False, "reason": "missing"}
        if not state.get("ok"):
            reason = {"used": "الرابط ده اتفتح قبل كده ومبقاش صالح.",
                      "expired": "الرابط ده انتهت صلاحيته.",
                      "missing": "الرابط ناقص.",
                      "unknown": "الرابط غير معروف."}.get(state.get("reason"), "الرابط غير صالح.")
            html = ("<html dir=rtl><meta charset=utf-8><body style='font-family:system-ui;background:#0e1b2c;"
                    "color:#e8eef7;display:grid;place-items:center;height:100vh;margin:0'>"
                    f"<div style='text-align:center;max-width:520px'><h2>{reason}</h2>"
                    "<p>لو محتاج بيانات الدخول، اطلب من سند يبعتلك رابط جديد.</p></div></body></html>")
            return self._send(410, html.encode(), "text/html; charset=utf-8")
        res = handoff.redeem(self.app.cfg.data_dir, token, self.app.vault)
        if not res.get("ok"):
            html = "<html dir=rtl><meta charset=utf-8><body><h2>حصلت مشكلة، اطلب رابط جديد من سند.</h2></body></html>"
            return self._send(410, html.encode(), "text/html; charset=utf-8")
        esc = lambda v: _html.escape(str(v or ""))
        page = ("<html dir=rtl><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                "<body style='font-family:system-ui;background:#0e1b2c;color:#e8eef7;display:grid;place-items:center;"
                "min-height:100vh;margin:0'><div style='max-width:560px;padding:24px;background:#132238;border-radius:16px'>"
                f"<h2 style='margin:0 0 12px'>بيانات الدخول — {esc(res.get('platform'))}</h2>"
                "<p style='opacity:.8;margin:0 0 16px'>الرابط ده اتقفل بعد ما تقرأ الصفحة دي. متعملهوش شير.</p>"
                f"<p style='margin:6px 0'>الإيميل: <b>{esc(res.get('email'))}</b></p>"
                f"<p style='margin:6px 0'>الباسورد: <b style='font-family:monospace;font-size:18px'>{esc(res.get('password'))}</b></p>"
                "<p style='opacity:.7;margin-top:16px'>غيّره من إعدادات المنصة لو حبيت.</p></div></body></html>")
        return self._send(200, page.encode(), "text/html; charset=utf-8")

    def _tts(self) -> None:
        try:
            payload = json.loads(self._body() or b"{}")
        except Exception:
            return self._json({"error": "bad json"}, 400)
        text = (payload.get("text") or "").strip()
        if not text:
            return self._json({"error": "empty"}, 400)
        if payload.get("fast"):
            # In a live camera call the Gemini voice takes ~30s per sentence; edge-tts
            # answers in 1-7s, so the call asks for it explicitly. Chat keeps Achird.
            import tempfile
            mp3 = tempfile.mktemp(suffix=".mp3")
            try:
                voice.tts_to_mp3(text[:400], mp3, voice.pick_role_voice(payload.get("role") or "sand"))
                with open(mp3, "rb") as fh:
                    fast_data = fh.read()
            except Exception as exc:
                return self._json({"error": "fast tts: " + str(exc)[:120]}, 503)
            finally:
                try:
                    os.remove(mp3)
                except OSError:
                    pass
            return self._send(200, fast_data, "audio/mpeg")
        try:
            data, mime = self.app.tts(text, payload.get("lang") or "ar-EG", payload.get("role") or "")
        except Exception as exc:
            return self._json({"error": str(exc)}, 503)
        return self._send(200, data, mime)


def serve(cfg: Config) -> int:
    app = App(cfg)
    Handler.app = app
    port = int(os.environ.get("PORT", cfg.port) or 8080)
    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    httpd.daemon_threads = True
    print(f"[server] listening on 0.0.0.0:{port}  provider={app.llm.name} model={getattr(app.llm, 'model', '')}")
    print(f"[server] web link ready (token hidden): /?k={app.token[:3]}...{app.token[-2:]}")
    app.start_telegram()
    app.telegram_watchdog()
    app.keepalive()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("[server] bye")
    return 0
