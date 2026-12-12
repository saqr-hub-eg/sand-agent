"""Who may talk to Sand: a 3-day free trial per chat, a daily cap, and admin activation.

Everything is one small JSON file in the durable data dir, so trials survive restarts.
No payment gate yet — `plan` is the field a paid tier would fill later.
"""
from __future__ import annotations

import json
import os
import time

TRIAL_HOURS = 72
DAILY_MESSAGES = 40


class Users:
    def __init__(self, data_dir: str, admin_ids=None, trial_hours: int = TRIAL_HOURS,
                 daily_messages: int = DAILY_MESSAGES, owner_getter=None):
        os.makedirs(data_dir, exist_ok=True)
        self.owner_getter = owner_getter
        self.path = os.path.join(data_dir, "users.json")
        self.admin_ids = set(admin_ids or [])
        self.trial_seconds = int(trial_hours * 3600)
        self.daily_messages = daily_messages
        self.users: dict = {}
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.users = json.load(fh).get("users") or {}
        except (OSError, json.JSONDecodeError):
            self.users = {}

    def _save(self) -> None:
        try:
            from . import sync
            sync.mark_dirty()
        except Exception:
            pass
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"users": self.users}, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------------ core
    @staticmethod
    def _key(chat_id) -> str:
        """Chat ids arrive as ints from Telegram and as words ("ali") from the web page."""
        raw = str(chat_id).strip()
        return str(int(raw)) if raw.lstrip("-").isdigit() else raw

    def is_admin(self, chat_id) -> bool:
        key = self._key(chat_id)
        if key in {self._key(a) for a in self.admin_ids}:
            return True
        # the Telegram owner chat is always free, even before the bot reports its owner
        getter = getattr(self, "owner_getter", None)
        if getter:
            try:
                oid = getter()
            except Exception:
                oid = 0
            if oid and key == self._key(oid):
                return True
        return False

    def touch(self, chat_id, name: str = "") -> dict:
        key = self._key(chat_id)
        rec = self.users.get(key)
        if rec is None:
            rec = {"first_seen": int(time.time()), "plan": "trial", "until": int(time.time()) + self.trial_seconds,
                   "name": name or "", "day": "", "used_today": 0, "total": 0}
            self.users[key] = rec
            self._save()
        return rec

    def _roll_day(self, rec: dict) -> None:
        today = time.strftime("%Y-%m-%d")
        if rec.get("day") != today:
            rec["day"] = today
            rec["used_today"] = 0

    def check(self, chat_id, name: str = "") -> dict:
        """{"allowed": bool, "reason": "...", "days_left": n, "used_today": n, "limit": n}"""
        rec = self.touch(chat_id, name)
        self._roll_day(rec)
        now = int(time.time())
        if self.is_admin(chat_id):
            return {"allowed": True, "reason": "admin", "days_left": None,
                    "used_today": rec.get("used_today", 0), "limit": self.daily_messages}
        until = int(rec.get("until") or 0)
        if rec.get("plan") != "trial" and until > now:
            pass                                    # مدفوع/مفعّل من الإدارة
        elif until <= now:
            return {"allowed": False, "reason": "trial_over", "days_left": 0,
                    "used_today": rec.get("used_today", 0), "limit": self.daily_messages}
        if rec.get("used_today", 0) >= self.daily_messages:
            return {"allowed": False, "reason": "daily_limit", "days_left": max(0, (until - now) // 86400),
                    "used_today": rec.get("used_today", 0), "limit": self.daily_messages}
        return {"allowed": True, "reason": "ok", "days_left": max(0, (until - now + 86399) // 86400),
                "used_today": rec.get("used_today", 0), "limit": self.daily_messages}

    def spend(self, chat_id) -> None:
        rec = self.touch(chat_id)
        self._roll_day(rec)
        rec["used_today"] = int(rec.get("used_today", 0)) + 1
        rec["total"] = int(rec.get("total", 0)) + 1
        self._save()

    # ----------------------------------------------------------------- admin
    def activate(self, chat_id, days: int = 30, plan: str = "active") -> dict:
        rec = self.touch(chat_id)
        now = int(time.time())
        base = max(now, int(rec.get("until") or 0)) if rec.get("plan") == plan else now
        rec["until"] = base + int(days) * 86400
        rec["plan"] = plan
        self._save()
        return {"chat_id": chat_id, "plan": plan, "until": rec["until"], "days": days}

    def extend_trial(self, chat_id, days: int = 3) -> dict:
        rec = self.touch(chat_id)
        now = int(time.time())
        base = max(now, int(rec.get("until") or 0))
        rec["until"] = base + int(days) * 86400
        rec["plan"] = "trial"
        self._save()
        return {"chat_id": chat_id, "plan": "trial", "until": rec["until"], "days": days}

    def list_users(self, limit: int = 30) -> list:
        rows = sorted(self.users.items(), key=lambda kv: kv[1].get("first_seen", 0), reverse=True)
        out = []
        for key, rec in rows[:limit]:
            until = int(rec.get("until") or 0)
            admin = self.is_admin(key)
            out.append({"chat_id": key, "plan": "free" if admin else rec.get("plan"),
                        "admin": admin, "name": rec.get("name", ""),
                        "days_left": max(0, (until - int(time.time()) + 86399) // 86400),
                        "used_today": rec.get("used_today", 0), "total": rec.get("total", 0)})
        return out


class Devices:
    """Pairing codes and device tokens: one token per app install, bound to one chat.

    The token itself is never stored: only its sha256 hash and a short prefix, so a
    leaked file cannot be used to talk to the bot.
    """

    CODE_TTL = 600          # 10 minutes
    MAX_TRIES = 5           # wrong codes allowed inside the failure window
    FAIL_WINDOW = 600

    def __init__(self, data_dir: str):
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "devices.json")
        self.codes_path = os.path.join(data_dir, "pair_codes.json")
        self.devices = self._load(self.path, {"devices": {}}).get("devices", {})
        self.codes = self._load(self.codes_path, {"codes": {}}).get("codes", {})
        self.fails = {"count": 0, "until": 0}

    @staticmethod
    def _load(path: str, default: dict) -> dict:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else default
        except Exception:
            return default

    def _save(self) -> None:
        for path, body in ((self.path, {"devices": self.devices}),
                           (self.codes_path, {"codes": self.codes})):
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(body, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        try:
            from . import sync
            sync.mark_dirty()
        except Exception:
            pass

    @staticmethod
    def _hash(token: str) -> str:
        import hashlib
        return hashlib.sha256(("dev:" + (token or "")).encode()).hexdigest()

    def _prune(self) -> None:
        now = int(time.time())
        for code in [c for c, rec in self.codes.items() if int(rec.get("exp") or 0) <= now]:
            self.codes.pop(code, None)

    # ------------------------------------------------------------------ codes
    def issue_code(self, chat_id, ttl: int = 0) -> dict:
        import secrets as _s
        self._prune()
        ttl = ttl or self.CODE_TTL
        code = ""
        for _ in range(12):
            cand = f"{_s.randbelow(1000000):06d}"
            if cand not in self.codes:
                code = cand
                break
        if not code:
            return {"error": "مش قادر أولّد كود دلوقتي، جرّب تاني"}
        self.codes[code] = {"chat": str(chat_id), "exp": int(time.time()) + ttl}
        self._save()
        return {"code": code, "expires_in": ttl, "chat": str(chat_id)}

    def redeem(self, code: str, label: str = "") -> dict:
        import secrets as _s
        now = int(time.time())
        code = (code or "").strip()
        self._prune()
        if now < self.fails["until"] and self.fails["count"] >= self.MAX_TRIES * 4:
            return {"error": "محاولات كتير غلط. استنى شوية وجرّب تاني"}
        rec = self.codes.get(code)
        if not rec:
            self.fails["count"] = self.fails["count"] + 1 if now < self.fails["until"] else 1
            self.fails["until"] = now + self.FAIL_WINDOW
            return {"error": "الكود غلط أو مستخدم قبل كده"}
        self.codes.pop(code, None)                     # single use: burned on success
        token = "dev_" + _s.token_urlsafe(32)
        digest = self._hash(token)
        self.devices[digest] = {"chat": str(rec.get("chat") or ""),
                                "label": (label or "تطبيق")[:40],
                                "created": now, "last_used": 0,
                                "prefix": token[:12]}
        self._save()
        return {"token": token, "chat": str(rec.get("chat") or ""),
                "device_id": digest[:12], "prefix": token[:12]}

    # ---------------------------------------------------------------- devices
    def resolve(self, token: str) -> dict:
        digest = self._hash((token or "").strip())
        rec = self.devices.get(digest)
        if not rec:
            return {}
        rec["last_used"] = int(time.time())
        self._save()
        return {"chat": rec.get("chat", ""), "device_id": digest[:12], "label": rec.get("label", "")}

    def list_devices(self, chat_id=None) -> list:
        out = []
        for digest, rec in self.devices.items():
            if chat_id is not None and str(rec.get("chat")) != str(chat_id):
                continue
            out.append({"device_id": digest[:12], "chat": rec.get("chat", ""),
                        "label": rec.get("label", ""), "prefix": rec.get("prefix", ""),
                        "created": rec.get("created", 0), "last_used": rec.get("last_used", 0)})
        return sorted(out, key=lambda r: r.get("created", 0), reverse=True)

    def revoke(self, device_id: str, chat_id=None) -> dict:
        device_id = (device_id or "").strip()
        for digest in list(self.devices):
            if digest.startswith(device_id) and len(device_id) >= 6:
                if chat_id is not None and str(self.devices[digest].get("chat")) != str(chat_id):
                    continue
                self.devices.pop(digest, None)
                self._save()
                return {"revoked": True, "device_id": digest[:12]}
        return {"revoked": False, "error": "الجهاز مش موجود"}
