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
