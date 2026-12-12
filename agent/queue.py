"""A durable task queue: work keeps going when the phone is offline."""
from __future__ import annotations

import json
import os


def _dirty() -> None:
    try:
        from . import sync
        sync.mark_dirty()
    except Exception:
        pass
import threading
import time
import uuid


class TaskQueue:
    def __init__(self, data_dir: str, runner, on_done=None):
        self.path = os.path.join(data_dir, "queue.json")
        os.makedirs(data_dir, exist_ok=True)
        self.runner = runner                      # runner(task_dict) -> result dict
        self.on_done = on_done                    # on_done(task_dict) after it settles
        self.lock = threading.Lock()
        self._load()
        self._recover()

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.tasks = json.load(fh).get("tasks", [])
        except (OSError, json.JSONDecodeError):
            self.tasks = []

    def _recover(self) -> None:
        """Tasks left 'running' by a restart are not running any more."""
        changed = False
        for task in self.tasks:
            if task.get("status") in ("running", "queued"):
                task["status"] = "interrupted"
                task["result"] = task.get("result") or "اتقطعت بسبب إعادة تشغيل السيرفر"
                changed = True
        if changed:
            self._save()

    def _save(self) -> None:
        _dirty()
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"tasks": self.tasks[-200:]}, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def add(self, chat_id: str, text: str) -> dict:
        task = {"id": f"t{int(time.time())}{uuid.uuid4().hex[:4]}", "chat": chat_id, "text": text,
                "status": "queued", "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                "result": "", "steps": 0}
        with self.lock:
            self.tasks.append(task)
            self._save()
        threading.Thread(target=self._work, args=(task["id"],), daemon=True).start()
        return task

    def _work(self, task_id: str) -> None:
        task = self.get(task_id)
        if not task:
            return
        task["status"] = "running"
        self._save()
        try:
            result = self.runner(task)
            task["result"] = result.get("final", "")
            task["steps"] = len(result.get("steps", []))
            task["status"] = "done"
            task["artifacts"] = result.get("artifacts", [])
        except Exception as exc:
            task["status"] = "failed"
            task["result"] = f"{type(exc).__name__}: {exc}"
        task["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self._save()
        if callable(self.on_done):
            try:
                self.on_done(task)
            except Exception as exc:
                print(f"[queue] on_done failed: {type(exc).__name__}: {exc}")

    def get(self, task_id: str) -> dict | None:
        for task in self.tasks:
            if task["id"] == task_id:
                return task
        return None

    def list(self, chat_id: str = "", limit: int = 20) -> list:
        items = [t for t in self.tasks if not chat_id or t["chat"] == chat_id]
        return items[-limit:]

    def pending(self) -> int:
        return sum(1 for t in self.tasks if t["status"] in ("queued", "running"))
