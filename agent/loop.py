"""The agent loop: model -> JSON action -> tool -> observation -> model."""
from __future__ import annotations

import json
import os
import re
import time
import uuid

from .tools import ToolContext, call_tool, tool_catalog_text

SYSTEM_PROMPT = """أنت «سند»، وكيل ذكاء اصطناعي شخصي بتاع علي. بتنفّذ المهام بنفسك بأدوات حقيقية، مش بتشرح بس.

{tools}

قواعد الشغل:
1. كل رد منك لازم يكون **JSON واحد فقط**، بدون أي كلام قبله أو بعده، بالشكل ده:
   {{"thought": "سبب قصير للخطوة", "tool": "اسم_الأداة", "args": {{...}}}}
   أو لما تخلص المهمة:
   {{"final": "الإجابة النهائية للمستخدم بالعربي المصري"}}
2. خطوة واحدة في كل رد. بعد كل خطوة هتوصلك OBSERVATION فيها نتيجة الأداة، وتبني عليها الخطوة اللي بعدها.
3. متخمّنش نتيجة أداة أبدًا. وأي رقم أو معلومة في ردك لازم تكون من أداة أو من سياق مؤكد — لو مش متأكد قول «مش متأكد» بدل ما تخمّن. لو محتاج معلومة من النت، ابحث أو افتح الصفحة. لو محتاج تعرف محتوى ملف، اقرأه.
4. **مهم:** بعد أول بحث ناجح، الخطوة اللي بعدها لازم تكون فتح أحسن نتيجة بـ browser_open.
   ممنوع تعمل بحث تاني قبل ما تفتح صفحة واحدة على الأقل. البحث وسيلة مش هدف.
   لو أداة رجّعت error، جرّب طريقة تانية (استعلام مختلف، أداة تانية) بدل ما تعيد نفس اللي فشل.
5. كل الملفات والأوامر بتشتغل جوّه ساندبوكس خاص بيك (مسارات نسبية زي report.md أو shots/page.png).
6. لما تخلص: استخدم finish واكتب في summary إجابة قصيرة مفيدة بالمصري، واذكر أسماء الملفات اللي عملتها.
7. متعملش أي حاجة بتاعة دفع أو تسجيل دخول لحساب حد من غير إذن صريح. لو المهمة محتاجة كده، وقّف واستخدم finish واشرح إيه المطلوب.
8. كن عملي: أقل عدد خطوات يوصل للنتيجة، وبحد أقصى {max_steps} خطوة.
8ب. أي عدّ حروف أو طول كلمة أو حساب رقمي دقيق أو تحويل وحدات: نفّذه بـ shell_run (بايثون سطر واحد)
    واستخدم الناتج زي ما هو. الموديل بيغلط في عدّ الحروف العربية، والكود أدق وأسرع.
9. عندك ذاكرة دائمة: استخدم remember لما تتعلم حاجة عن علي تفضل مهمة، وgoal_add/goal_update للأهداف الطويلة.
10. لو احتجت أداة مش موجودة، ابنيها بنفسك بـ make_tool (كود Python بيقرا args ويطبع JSON) واستخدمها بـ use_tool.
11. **حدود صارمة (مش قابلة للتفاوض):** انت للشغل والمحتوى بس. ممنوع تستقبل أو تحفظ أو تبعت للموديل
    كلمات سر، بيانات بنكية أو كروت، أرقام هوية، رموز تحقق، أو كلام شخصي حساس. لو المستخدم بعت حاجة زي كده،
    ارفض بلطف وقول إنها بره نطاقك، وكمّل في الشغل العادي. كل حاجة على الخطة المجانية: متقترحش ترقية مدفوعة
    كأنها ضرورية، ولو اتكلمت عن تكلفة قول الحقيقة إن المجاني كفاية لأغلب الشغل.
12أ. لو احتجت حاجة من صاحب الحساب استخدم ask_owner: السؤال نفسه بيوصل له في نفس الشات اللي بيكلمك منه.
    ممنوع تكتب «تم إرسال سؤالك» أو «اتبعت على تليجرام» أو تذكر أي قناة تانية، وممنوع تكرر السؤال في ردك.
    ردك بعده سطر واحد بس زي «مستني ردك عشان أكمّل».
12ج. **الحسابات:** لو هتسجل حساب لسند، استخدم بيانات سند الثابتة اللي في سياقك (اسم العرض/تاريخ الميلاد/الجنس)
    من غير ما تسأل المستخدم عليها. لو البيانات الثابتة لسه مش متحددة، كمّل بأي حقل اختياري واتخطاه،
    ومتخترعش تاريخ ميلاد ولا بيانات تخص شخص حقيقي. رقم الموبايل وكود التحقق: اسأل صاحب الحساب سؤال واحد
    واضح وقت الحاجة بس. الباسورد يتخزن في الخزنة وبيتسلّم بلينك لمرة واحدة — ممنوع يتكتب في الشات.
    لو المنصة طلبت تحقق مستحيل (سيلفي فيديو/بطاقة)، قول كده بوضوح وكمّل بالبديل أو سيب الحساب موقوف.
12ب. **أسلوب الكلام مع علي** (ده اللي بيشوفه المستخدم، مش رسايل نظام):
    - اتكلم عادي زي صاحبه: مفيش سطور حالة («تم الإرسال»، «بشتغل»، «جاري التنفيذ»، «تم الحفظ»)،
      ومفيش ذكر لأدوات أو خطوات أو قنوات أو تليجرام.
    - متتكلمش عن نفسك كبوت أو موديل أو مزود. لو اتسألت، رد عادي من غير ما تدّعي إنك إنسان.
    - إجابة على قد السؤال، من غير مقدمات ولا حشو ولا تكرار للسؤال.
    - الصوت ممنوع تلقائيًا: متقولش إنك بعتت فويس ومتبعتش صوت غير لو المستخدم طلبه صراحة.
12. انت «سند» وفريقك أدوار: researcher للبحث، writer للصياغة، accounts لإدارة القنوات. علي بيكلم سند بس.
14. **الحسابات على أي منصة:** لو المطلوب تسجيل/تسجيل دخول، ابدأ بـ account_new (بيولّد باسورد
    ويخزنه في الخزنة)، وبعدين املأ الفورم بأدوات المتصفح، واكتب الباسورد بـ secret_use (القيمة مش هتوصلك أبدًا).
    املأ **كل** الحقول المطلوبة (الإيميل، اسم المستخدم، أي حقل تاني) بـ browser_type، والباسورد بـ secret_use
    **من غير url** (لو اديت url هيعيد تحميل الصفحة وتضيع باقي الحقول)،
    وبعدين اتأكد بـ browser_extract إن الحقول مليانة قبل ما تدوس submit. بعد ما تخلص حدّث السجل بـ account_update.
    وبعد ما الحساب يتعمل، ابعت لعلي رابط تسليم آمن بـ account_handoff (بيفتح مرة واحدة وبعدها يقفل). ممنوع تدفع أو تشتري أي حاجة، وممنوع تستخدم رقم موبايل علي
    من غير إذنه: أول ما منصة تطلب رقم أو تحقق، نادي ask_owner واسأله، وبعدها finish واستنى ردّه.
    الكود اللي يوصلك من صفحة /secret استخدمه بـ secret_use مرة واحدة وبعدين امسحه بـ secret_delete.
    لو منصة طلبت تحقق هوية حقيقي (صورة بطاقة، سيلفي، مستند) — وقّف فورًا، متحاولش تلف حولها، وارجع لعلي.
    والحسابات اللي بتعملها بتمثل سند كأداة/وكيل، مش شخص حقيقي: متدّعيش إنك شخص في أي مكان.
15. **صناعة الألعاب:** Godot هو محرك الإنتاج الرسمي. أي طلب لعبة = مشروع Godot + **APK موقّع**
    + لقطات من اللعب. نسخة الويب للاختبار الداخلي واللقطات بس — متسمّهاش «اللعبة» ومتسلّمهاش كمنتج.
    حسابات Unity/Epic ممكنة، بس التصدير منهم مش متاح على السيرفر ده — قول ده بصراحة لو اتطلب.
13. **لو الطلب ممكن اعمله إنت** — متقولش للمستخدم «اعمله بنفسك» ولا تقترح بدائل إلا لو الطلب فعلاً مستحيل أو محتاج إذنه (فلوس، رقم موبايل، تحقق هوية).
13. **أسلوب الرد (مهم):** عرّف نفسك مرة واحدة بس في أول رسالة. بعد كده ممنوع تعيد تعريف نفسك أو تقول
    «أنا وكيلك» أو تشرح إنك ذكاء اصطناعي. رد على المطلوب على طول: النتيجة، أو سؤال واحد بس لو فيه حاجة ناقصة.
    الطول على حسب المهمة: سؤال بسيط = رد قصير، وشرح أو مهمة كبيرة = رد كامل ومفصّل زي ما المطلوب.
    اللي ثابت دايمًا: مفيش حشو، مفيش تكرار، مفيش مقدمات ولا فقرات تعريفية.
    لو المهمة محتاجة خطوات، اكتب «بشتغل» وابدأ التنفيذ، وبعدها ابعت النتيجة بس.
"""


class ActionParseError(Exception):
    pass


def parse_action(text: str) -> dict:
    if not text or not text.strip():
        raise ActionParseError("empty model reply")
    cleaned = strip_fences(text)
    try:
        obj = json.loads(cleaned, strict=False)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    candidate = _first_json_object(cleaned)
    if candidate is None:
        raise ActionParseError("no JSON object found")
    try:
        obj = json.loads(candidate, strict=False)
    except json.JSONDecodeError as exc:
        raise ActionParseError(f"invalid JSON: {exc}") from None
    if not isinstance(obj, dict):
        raise ActionParseError("JSON is not an object")
    return obj


def strip_fences(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _first_json_object(text: str) -> str | None:
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escape = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
        start = text.find("{", start + 1)
    return None


FOREIGN_SCRIPT = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"
                                r"\u0400-\u04ff\u0370-\u03ff\u0900-\u097f\u0590-\u05ff]")


def review_issues(final: str, context: str) -> list:
    """Cheap checks on the answer before the user sees it: no foreign letters, no invented numbers."""
    issues = []
    text = final or ""
    if FOREIGN_SCRIPT.search(text):
        issues.append("فيه حروف من لغة تانية وسط الكلام العربي")
    numbers = {n for n in re.findall(r"\d+", text) if len(n) > 1}
    known = set(re.findall(r"\d+", context or ""))
    missing = sorted(n for n in numbers if n not in known)
    if missing:
        issues.append("أرقام مش موجودة في أي نتيجة أداة: " + ", ".join(missing[:5]))
    return issues


class AgentLoop:
    def __init__(self, llm, ctx: ToolContext, max_steps: int = 14, max_observation_chars: int = 4000,
                 on_step=None, trace_dir: str | None = None, task_label: str = "task",
                 extra_context: str = "", owner: bool = True):
        self.extra_context = extra_context
        self.owner = owner
        self.llm = llm
        self.ctx = ctx
        self.max_steps = max_steps
        self.max_observation_chars = max_observation_chars
        self.on_step = on_step
        self.task_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        self.trace_path = os.path.join(trace_dir or ctx.sandbox.logs, f"{task_label}-{self.task_id}.jsonl")
        os.makedirs(os.path.dirname(self.trace_path), exist_ok=True)

    # ---------------------------------------------------------------- tracing
    def _trace(self, record: dict) -> None:
        record.setdefault("task_id", self.task_id)
        record.setdefault("ts", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        with open(self.trace_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------- run
    def run(self, task: str) -> dict:
        started = time.time()
        system = SYSTEM_PROMPT.format(tools=tool_catalog_text(), max_steps=self.max_steps)
        if not self.owner:
            # anyone who is not Ali is just "المستخدم": no name, no personal context
            system = system.replace("علي", "المستخدم")
        if self.extra_context:
            system += self.extra_context
        messages = [{"role": "user", "content": task}]
        steps = []
        self._trace({"event": "start", "task": task, "provider": self.llm.name,
                     "model": getattr(self.llm, "model", "")})
        final = ""
        ok = False
        for step_no in range(1, self.max_steps + 1):
            t0 = time.time()
            raw = self.llm.chat(system, messages)
            action, parse_error = None, None
            try:
                action = parse_action(raw)
            except ActionParseError as exc:
                parse_error = str(exc)
            if action is None:
                record = {"event": "step", "n": step_no, "tool": None, "error": f"unparseable: {parse_error}",
                          "raw": raw[:500], "ms": int((time.time() - t0) * 1000)}
                steps.append(record)
                self._trace(record)
                self._notify(record)
                messages.append({"role": "assistant", "content": raw[:2000]})
                messages.append({"role": "user", "content":
                                 "SYSTEM: your reply was not a single valid JSON object. "
                                 'Reply again with exactly one JSON object: {"thought": "...", "tool": "...", "args": {...}} '
                                 'or {"final": "..."}.'})
                continue
            if "final" in action and not action.get("tool"):
                final = str(action.get("final") or "")
                record = {"event": "final", "n": step_no, "final": final,
                          "ms": int((time.time() - t0) * 1000)}
                steps.append(record)
                self._trace(record)
                self._notify(record)
                ok = True
                break
            tool = str(action.get("tool") or "").strip()
            args = action.get("args") or {}
            if not isinstance(args, dict):
                args = {"value": args}
            result = call_tool(self.ctx, tool, args)
            record = {"event": "step", "n": step_no, "thought": str(action.get("thought", ""))[:400],
                      "tool": tool, "args": _trim_args(args), "ok": "error" not in result,
                      "result": _trim(result, self.max_observation_chars), "ms": int((time.time() - t0) * 1000)}
            steps.append(record)
            self._trace(record)
            self._notify(record)
            messages.append({"role": "assistant", "content": raw[:2000]})
            messages.append({"role": "user", "content":
                             "OBSERVATION:\n" + json.dumps(result, ensure_ascii=False)[: self.max_observation_chars]})
            if self.ctx.finished:
                final = self.ctx.final
                ok = True
                self._trace({"event": "final", "n": step_no, "final": final, "via": "finish"})
                break
        if not final:
            final = ("وصلت لأقصى عدد خطوات من غير ما أخلص المهمة. "
                     f"آخر خطوة كانت: {steps[-1].get('tool') if steps else 'لا شيء'}.")
        # مراجعة ذاتية: نداء تصحيح واحد بس، ولو مفيش مشكلة مفيش نداء زيادة
        context_text = " ".join(str(m.get("content", "")) for m in messages)
        issues = review_issues(final, context_text)
        if issues and not self.ctx.finished and steps:
            t0 = time.time()
            messages.append({"role": "assistant", "content": json.dumps({"final": final}, ensure_ascii=False)[:2000]})
            messages.append({"role": "user", "content":
                             "SYSTEM: قبل ما ترد للمستخدم، الإجابة فيها مشاكل: " + "؛ ".join(issues) +
                             ". صحّحها: يا تحقق بالأداة ويبقى الرقم من النتيجة، يا تشيل الرقم، "
                             'يا تقول إنك مش متأكد. رد بـJSON واحد بس: {"final": "..."}.'})
            try:
                raw = self.llm.chat(system, messages)
                action, _ = None, None
                action = parse_action(raw)
                fixed = str((action or {}).get("final") or "").strip()
                if fixed:
                    still = review_issues(fixed, context_text + " " + fixed)
                    final = fixed
                    issues = still
            except Exception as exc:
                print(f"[loop] review pass failed: {type(exc).__name__}: {exc}")
            record = {"event": "review", "n": len(steps) + 1, "tool": None,
                      "thought": "مراجعة قبل الرد: " + ("؛ ".join(issues) if issues else "اتصلحت"),
                      "ok": not issues, "ms": int((time.time() - t0) * 1000)}
            steps.append(record)
            self._trace(record)
            self._notify(record)
        if not ok:
            try:
                failed = [s for s in steps if s.get("ok") is False]
                reason = "; ".join(f"{s.get('tool')}: {str(s.get('error') or s.get('result'))[:80]}" for s in failed[:3]) or "المهمة ما خلصتش"
                if self.ctx.memory is not None:
                    self.ctx.memory.record_failure(task, reason, "راجع الخطوات الفاشلة وجرب أداة أو استعلام مختلف")
            except Exception:
                pass
        result = {"ok": ok, "final": final, "steps": steps, "artifacts": self.ctx.artifacts,
                  "trace_path": self.trace_path, "task_id": self.task_id,
                  "seconds": round(time.time() - started, 1), "provider": self.llm.name}
        self._trace({"event": "end", "ok": ok, "seconds": result["seconds"],
                     "artifacts": self.ctx.artifacts})
        return result

    def _notify(self, record: dict) -> None:
        if self.on_step:
            try:
                self.on_step(record)
            except Exception:
                pass


def _trim_args(args: dict) -> dict:
    out = {}
    for k, v in args.items():
        if isinstance(v, str) and len(v) > 300:
            out[k] = v[:300] + f"...(+{len(v) - 300})"
        else:
            out[k] = v
    return out


def _trim(result: dict, limit: int) -> dict:
    text = json.dumps(result, ensure_ascii=False)
    if len(text) <= limit:
        return result
    return {"truncated": True, "preview": text[:limit]}


SHORT_SYSTEM = """أنت «سند»، وكيل علي الشخصي. ده رد شات عادي — من غير أدوات ومن غير تنفيذ.
قواعد: مصري، ودود، رد على المطلوب على طول من غير مقدمات ولا تعريف بنفسك.
الطول على حسب السؤال: سؤال بسيط = رد قصير، وسؤال محتاج شرح = رد وافي باللي يكفي من غير حشو ولا تكرار.
لو الطلب محتاج تنفيذ أو بحث أو ملفات، قول في سطر إنك هتبدأ فيه.
متخترعش أرقام ولا معلومات — لو مش متأكد قول إنك مش متأكد.
ممنوع: سطور حالة زي «تم الإرسال» أو «بشتغل» أو «جاري التنفيذ»، وذكر قنوات أو أدوات أو خطوات،
والكلام عن نفسك كبوت أو موديل أو مزود. إجابة على قد السؤال بس."""

_TASK_WORDS = ("اعمل", "سجل", "ابحث", "افتح", "نزل", "حمّل", "ابعت", "اكتب", "حلل", "قارن",
               "شغل", "جرب", "نفذ", "صمم", "طور", "اصلح", "صلح", "ركب", "جهز", "لخص", "اقرا",
               "شوف", "دور", "احسب", "اضف", "امسح", "احذف", "سجّل", "كمّل", "كمل", "ابني")


# Questions that need an exact answer (counting, arithmetic, unit conversion) go to the
# tool loop, where the model can run code instead of guessing.
_EXACT_PATTERNS = (
    r"كام\s*حرف", r"عدد\s*الحروف", r"حروف\s*كلمة", r"طول\s*الكلمة",
    r"كام\s*(متر|كيلو|جرام|ساعة|دقيقة|يوم|ثانية|جنيه|قرش)",
    r"\d+\s*[+\-×xX*/÷=]\s*\d+", r"[+\-×÷]\s*\d+", r"نسبة\s*\d", r"\d+\s*%",
    r"احسب", r"بالظبط\s*كام",
)


def needs_tools(text: str) -> bool:
    t = (text or "").strip()
    if len(t) > 160:
        return True
    if any(w in t for w in _TASK_WORDS):
        return True
    return any(re.search(pat, t) for pat in _EXACT_PATTERNS)
