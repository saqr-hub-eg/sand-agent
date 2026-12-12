"""Sand's permanent memory: profile, goals, notes, and the tools it built itself.

Everything lives in plain files under <data>/memory so it survives restarts and the
user can read it. Memory is read at the start of every task, not re-learned.
"""
from __future__ import annotations

import json
import os
import re


def _dirty() -> None:
    try:
        from . import sync
        sync.mark_dirty()
    except Exception:
        pass
import time

DEFAULT_PROFILE = """# ملف علي (يتحدّث تلقائيًا)

## مين هو
- علي محمود، مصري، بيكلم سند بالمصري.
- عنده قناة يوتيوب وتيك توك، وبيهتم بالمحتوى التكنولوجي والأدوات.

## أسلوبه
- بيحب التنفيذ مش الكلام. بيسأل "تقترح إيه تاني؟" وبيوافق على اقتراحات كتير.
- بيسيب الفكرة لو اتحطلت قدامه عقبة كبيرة (تحقق هوية، كارت، حظر).

## اللي رفضه
- (يتسجل تلقائيًا: فيسبوك/إنستجرام بمراجعة ميتا، واتساب غير رسمي، تقليد صوت شخص حقيقي.)

## اللي نفع
- (يتسجل تلقائيًا: مهام قصيرة واضحة، نتايج ملموسة زي ملف/لعبة/APK.)
"""


class Memory:
    def __init__(self, data_dir: str, user: str = "ali"):
        safe = re.sub(r"[^0-9a-zA-Z_-]", "", str(user or "ali"))[:40] or "ali"
        base = os.path.join(data_dir, "memory")
        # The owner keeps the original folder; every other chat gets its own sealed one.
        self.dir = base if safe == "ali" else os.path.join(base, "users", safe)
        os.makedirs(os.path.join(self.dir, "notes"), exist_ok=True)
        self.user = user
        self.profile_path = os.path.join(self.dir, "profile.md")
        self.goals_path = os.path.join(self.dir, "goals.json")
        self.tools_path = os.path.join(self.dir, "tools.json")
        self.notes_path = os.path.join(self.dir, "notes", "log.md")
        self.rules_path = os.path.join(self.dir, "rules.md")
        if not os.path.exists(self.profile_path):
            self._write(self.profile_path,
                        DEFAULT_PROFILE if safe == "ali" else "# ملف مستخدم\n\n## مين هو\n- (يتسجل من كلامه)\n")
        for path, default in ((self.goals_path, {"goals": []}), (self.tools_path, {"tools": []})):
            if not os.path.exists(path):
                self._write(path, json.dumps(default, ensure_ascii=False, indent=2))

    # ---------------------------------------------------------------- basics
    @staticmethod
    def _write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)

    @staticmethod
    def _read(path: str, default: str = "") -> str:
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return default

    def _load_json(self, path: str, default: dict) -> dict:
        try:
            return json.loads(self._read(path, json.dumps(default)))
        except json.JSONDecodeError:
            return default

    # --------------------------------------------------------------- profile
    def profile(self) -> str:
        return self._read(self.profile_path, DEFAULT_PROFILE)

    def remember(self, text: str, kind: str = "note") -> dict:
        _dirty()
        stamp = time.strftime("%Y-%m-%d %H:%M")
        with open(self.notes_path, "a", encoding="utf-8") as fh:
            fh.write(f"- [{stamp}] ({kind}) {text.strip()}\n")
        return {"saved": True, "path": "memory/notes/log.md"}

    def add_rule(self, text: str) -> dict:
        """A standing rule from this user's own correction. Never leaves this memory folder."""
        _dirty()
        line = "- " + re.sub(r"\s+", " ", (text or "").strip())[:300]
        if not line.strip("- "):
            return {"saved": False, "reason": "empty"}
        existing = self._read(self.rules_path)
        if line.lower() in existing.lower():
            return {"saved": False, "reason": "already"}
        with open(self.rules_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return {"saved": True, "path": "memory/rules.md"}

    def rules_text(self, limit_chars: int = 1500) -> str:
        text = self._read(self.rules_path).strip()
        if not text:
            return ""
        return text[-limit_chars:]

    def recent_notes(self, limit: int = 12) -> str:
        lines = [l for l in self._read(self.notes_path).splitlines() if l.strip()]
        return "\n".join(lines[-limit:])

    # -------------------------------------------------------------- lessons
    def record_failure(self, task: str, reason: str, fix: str = "") -> dict:
        """Every failed task leaves a lesson the next similar task reads first."""
        path = os.path.join(self.dir, "lessons.md")
        stamp = time.strftime("%Y-%m-%d %H:%M")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"\n## {stamp}\n- المهمة: {task.strip()[:300]}\n- اللي فشل: {reason.strip()[:300]}\n"
                     f"- الإصلاح/البديل: {(fix or 'لسه مش معروف').strip()[:300]}\n")
        return {"saved": True, "path": "memory/lessons.md"}

    def lessons(self, limit_chars: int = 1500) -> str:
        path = os.path.join(self.dir, "lessons.md")
        text = self._read(path)
        return text[-limit_chars:] if text else ""

    # ----------------------------------------------------------------- goals
    def goals(self) -> list:
        return self._load_json(self.goals_path, {"goals": []}).get("goals", [])

    def add_goal(self, title: str, metric: str = "", target: str = "", steps: list | None = None) -> dict:
        data = self._load_json(self.goals_path, {"goals": []})
        goal = {"id": f"g{int(time.time())}", "title": title, "metric": metric, "target": target,
                "current": "", "steps": steps or [], "done_steps": [], "status": "active",
                "created": time.strftime("%Y-%m-%d"), "last_update": time.strftime("%Y-%m-%d %H:%M")}
        data["goals"].append(goal)
        self._write(self.goals_path, json.dumps(data, ensure_ascii=False, indent=2))
        return goal

    def update_goal(self, goal_id: str, current: str = "", step_done: str = "", status: str = "") -> dict:
        data = self._load_json(self.goals_path, {"goals": []})
        for goal in data["goals"]:
            if goal["id"] == goal_id:
                if current:
                    goal["current"] = current
                if step_done and step_done not in goal["done_steps"]:
                    goal["done_steps"].append(step_done)
                if status:
                    goal["status"] = status
                goal["last_update"] = time.strftime("%Y-%m-%d %H:%M")
                self._write(self.goals_path, json.dumps(data, ensure_ascii=False, indent=2))
                return goal
        return {"error": "goal not found"}

    def goals_text(self) -> str:
        goals = self.goals()
        if not goals:
            return "(مفيش أهداف مسجلة)"
        out = []
        for g in goals:
            out.append(f"- {g['title']} | القياس: {g['metric'] or '—'} | وصلنا: {g['current'] or '—'}"
                       f" | الهدف: {g['target'] or '—'} | خطوات خلصت: {len(g['done_steps'])}/{len(g['steps'])}"
                       f" | آخر تحديث: {g['last_update']}")
        return "\n".join(out)

    # ------------------------------------------------------------ tool library
    def tools(self) -> list:
        return self._load_json(self.tools_path, {"tools": []}).get("tools", [])

    def register_tool(self, name: str, description: str, path: str) -> dict:
        data = self._load_json(self.tools_path, {"tools": []})
        for tool in data["tools"]:
            if tool["name"] == name:
                tool.update({"description": description, "path": path,
                             "updated": time.strftime("%Y-%m-%d %H:%M")})
                self._write(self.tools_path, json.dumps(data, ensure_ascii=False, indent=2))
                return tool
        tool = {"name": name, "description": description, "path": path, "uses": 0,
                "created": time.strftime("%Y-%m-%d %H:%M")}
        data["tools"].append(tool)
        self._write(self.tools_path, json.dumps(data, ensure_ascii=False, indent=2))
        return tool

    def note_tool_use(self, name: str) -> None:
        data = self._load_json(self.tools_path, {"tools": []})
        for tool in data["tools"]:
            if tool["name"] == name:
                tool["uses"] = int(tool.get("uses", 0)) + 1
                tool["last_used"] = time.strftime("%Y-%m-%d %H:%M")
        self._write(self.tools_path, json.dumps(data, ensure_ascii=False, indent=2))

    def tools_text(self) -> str:
        tools = self.tools()
        if not tools:
            return "(لسه مبناش أدوات خاصة)"
        return "\n".join(f"- {t['name']}: {t['description']} (استُخدمت {t.get('uses', 0)} مرة)"
                         for t in tools)

    # ---------------------------------------------------------------- context
    def context_for_task(self) -> str:
        return ("\n\n# ذاكرة سند الدائمة (اقرأها واستخدمها، مش جزء من المهمة)\n"
                "## ملف المستخدم\n" + self.profile().strip() +
                "\n\n## قواعد المستخدم (إلزامية — دي تصحيحاته السابقة، التزم بها)\n" +
                (self.rules_text() or "(لسه مفيش قواعد)") +
                "\n\n## الأهداف الحالية\n" + self.goals_text() +
                "\n\n## أدوات بنيتها قبل كده\n" + self.tools_text() +
                "\n\n## آخر الملاحظات\n" + (self.recent_notes() or "(فاضي)") +
                "\n\n## دروس من مهام فشلت (اقراها قبل أي مهمة مشابهة)\n" +
                (self.lessons() or "(لسه مفيش فشل مسجل)"))


# ------------------------------------------------------------ التعلّم من التصحيح
_CORRECTION_MARKERS = (
    "غلط", "مش صح", "مش مظبوط", "مش كده", "مش كدا", "لا مش", "بالعكس", "تصحيح", "صحح",
    "قصدي", "انا مش", "أنا مش", "مش من", "مش اسمي", "اسمي مش", "الاسم الصح", "الصح هو",
    "بلاش", "متكتبش", "متحفظش", "مش عايز", "مش عاوز", "خليها", "خلي بالك",
    "wrong", "not correct", "correction",
)
_STYLE_HINTS = ("بالعامية", "بالمصري", "بالفصحى", "اقصر", "أقصر", "اطول", "أطول",
                "متكتبش", "بلاش", "بصيغة", "بأسلوب", "مش عايز كلام كتير")


def detect_correction(text: str) -> str:
    """The rule to keep from a correction, or "" when the message is not one."""
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t or len(t) > 600:
        return ""
    low = t.lower()
    if not any(m in low for m in _CORRECTION_MARKERS):
        return ""
    if t.startswith(("إيه", "ايه", "ليه", "هل", "ازاي", "إزاي")) and "؟" in t:
        return ""
    kind = "أسلوب" if any(h in t for h in _STYLE_HINTS) else "معلومة"
    return f"[{kind}] {t[:300]}"


def correction_line(rule: str) -> str:
    body = rule.split("]", 1)[-1].strip() if rule.startswith("[") else rule
    return f"سجّلت: {body}"


def rule_present(rules_text: str, rule: str) -> bool:
    body = rule.split("]", 1)[-1].strip().lower()
    return bool(body) and body in (rules_text or "").lower()
