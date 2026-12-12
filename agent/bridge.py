"""The phone bridge: Sand queues a file action, the phone app runs it and answers.

The phone is the client. It pairs once with a code Ali sees in chat, then keeps
polling for work. Nothing runs on the phone that is not a whitelisted action
under the folder it was started with.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time

ACTIONS = {"list", "read", "write", "delete", "stat"}
MAX_RESULT_CHARS = 6000


class BridgeError(Exception):
    pass


class Bridge:
    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, "bridge.json")
        self.lock = threading.Lock()
        self.devices: dict = {}
        self.queue: list = []
        self.codes: dict = {}
        self._waiters: dict = {}
        self._load()

    # ------------------------------------------------------------------ state
    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            self.devices = data.get("devices") or {}
            self.queue = data.get("queue") or []
        except (OSError, json.JSONDecodeError):
            self.devices, self.queue = {}, []

    def _save(self) -> None:
        try:
            from . import sync
            sync.mark_dirty()
        except Exception:
            pass
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"devices": self.devices, "queue": self.queue[-50:]}, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------- pairing
    def pair_code(self) -> str:
        code = f"{secrets.randbelow(900000) + 100000}"
        with self.lock:
            self.codes[code] = time.time() + 900          # صالح 15 دقيقة
        return code

    def register(self, code: str, name: str) -> dict:
        with self.lock:
            expiry = self.codes.pop(code.strip(), None)
        if not expiry or expiry < time.time():
            raise BridgeError("الكود غلط أو انتهت صلاحيته")
        token = secrets.token_urlsafe(24)
        with self.lock:
            self.devices[token] = {"name": (name or "phone")[:40], "added": time.strftime("%Y-%m-%d %H:%M"),
                                   "last_seen": ""}
            self._save()
        return {"device": self.devices[token]["name"], "token": token}

    def devices_text(self) -> str:
        if not self.devices:
            return "مفيش موبايل متوصل"
        return "\n".join(f"- {d['name']} · آخر ظهور {d['last_seen'] or 'لسه'}" for d in self.devices.values())

    def _token_for(self, token: str) -> str:
        if token not in self.devices:
            raise BridgeError("جهاز غير معروف")
        self.devices[token]["last_seen"] = time.strftime("%Y-%m-%d %H:%M:%S")
        return token

    # ---------------------------------------------------------------- queue
    def poll(self, token: str) -> dict:
        self._token_for(token)
        with self.lock:
            for cmd in self.queue:
                if cmd["device"] == token and cmd["status"] == "queued":
                    cmd["status"] = "sent"
                    cmd["sent"] = time.time()
                    return {"id": cmd["id"], "action": cmd["action"], "args": cmd["args"]}
        return {}

    def post_result(self, token: str, cmd_id: str, ok: bool, output: str) -> dict:
        self._token_for(token)
        with self.lock:
            for cmd in self.queue:
                if cmd["id"] == cmd_id and cmd["device"] == token:
                    cmd["status"] = "done" if ok else "failed"
                    cmd["ok"] = bool(ok)
                    cmd["result"] = (output or "")[:MAX_RESULT_CHARS]
                    break
            else:
                raise BridgeError("أمر غير معروف")
            self._save()
            waiter = self._waiters.get(cmd_id)
        if waiter:
            waiter.set()
        return {"ok": True}

    def request(self, action: str, args: dict, timeout: float = 60.0) -> dict:
        if action not in ACTIONS:
            raise BridgeError(f"أمر مش مسموح: {action}")
        with self.lock:
            if not self.devices:
                raise BridgeError("مفيش موبايل متوصل. اطلب من علي يشغّل جسر الموبايل الأول")
            device = max(self.devices, key=lambda t: self.devices[t]["last_seen"] or "")
            cmd_id = f"c{int(time.time())}{secrets.token_hex(3)}"
            event = threading.Event()
            self._waiters[cmd_id] = event
            self.queue.append({"id": cmd_id, "device": device, "action": action, "args": args or {},
                               "status": "queued", "created": time.time()})
            self._save()
        try:
            if not event.wait(timeout):
                raise BridgeError("الموبايل مردّش في الوقت المتوقع (لازم يكون التطبيق شغال وشايف النت)")
            with self.lock:
                cmd = next(c for c in self.queue if c["id"] == cmd_id)
            if not cmd.get("ok"):
                raise BridgeError(cmd.get("result") or "الموبايل رفض الأمر")
            return {"ok": True, "result": cmd.get("result", "")}
        finally:
            with self.lock:
                self._waiters.pop(cmd_id, None)
