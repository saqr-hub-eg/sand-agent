"""Model clients. One JSON-in / JSON-out protocol, three backends."""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

UA = "ali-agent/0.1 (+https://github.com)"


class LLMError(Exception):
    pass

BUSY_TEXT = "الخدمة مزنوقة دلوقتي، جرّب بعد شوية."
FAIL_TEXT = "حصلت مشكلة عندي دلوقتي، جرّب تاني بعد شوية."


def friendly_error(exc) -> str:
    """A human answer instead of a raw provider error, mostly for exhausted free quotas."""
    low = str(exc).lower()
    busy = ("429", "quota", "rate limit", "rate-limit", "too many requests", "free-models-per-day",
            "insufficient", "capacity", "overloaded", "503", "502", "timeout", "timed out")
    return BUSY_TEXT if any(k in low for k in busy) else FAIL_TEXT


RETRY_CODES = {402, 408, 409, 425, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = int(os.environ.get("LLM_MAX_ATTEMPTS", "2") or 2)


def _audit_outbound(url: str, payload: dict, kind: str = "llm") -> None:
    """Opt-in forensic dump of every outbound model request (PRIVACY_AUDIT_DIR)."""
    out_dir = os.environ.get("PRIVACY_AUDIT_DIR", "").strip()
    if not out_dir:
        return
    try:
        os.makedirs(out_dir, exist_ok=True)
        host = url.split("/")[2] if "//" in url else url
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "host": host, "payload": payload}
        with open(os.path.join(out_dir, "model-requests.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _post_json(url: str, payload: dict, headers: dict, timeout: int = 120,
               attempts: int = 0) -> dict:
    _audit_outbound(url, payload)
    body = json.dumps(payload).encode("utf-8")
    last_error = ""
    total_attempts = attempts or MAX_ATTEMPTS
    for attempt in range(1, total_attempts + 1):
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": UA, **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:600]
            last_error = f"HTTP {exc.code} from model API: {detail}"
            if exc.code not in RETRY_CODES or attempt == total_attempts:
                raise LLMError(last_error) from None
            hint = re.search(r"Retry after (\d+)", detail or "")
            wait = min(8.0, float(hint.group(1)) + 1.0) if hint else min(6.0, 2.0 * attempt)
            print(f"[llm] {exc.code} - retry {attempt}/{total_attempts - 1} in {wait:.0f}s", file=sys.stderr)
            time.sleep(wait)
        except urllib.error.URLError as exc:
            last_error = f"cannot reach model API: {exc.reason}"
            if attempt == total_attempts:
                raise LLMError(last_error) from None
            time.sleep(min(10.0, 2.0 * attempt))
        except json.JSONDecodeError:
            raise LLMError("model API returned a non-JSON body") from None
    raise LLMError(last_error or "model API failed")


class BaseLLM:
    name = "base"
    supports_vision = False

    def chat(self, system: str, messages: list, temperature: float = 0.25) -> str:
        raise NotImplementedError

    def chat_vision(self, system: str, text: str, images: list, temperature: float = 0.2) -> str:
        """images: list of (mime, base64) tuples."""
        raise LLMError(f"{self.name} cannot see images on this deployment")


class GeminiLLM(BaseLLM):
    """Google AI Studio (free tier friendly)."""

    name = "gemini"
    supports_vision = True

    def __init__(self, api_key: str, model: str = "gemini-4-hydrogen", temperature: float = 0.25):
        if not api_key:
            raise LLMError("LLM_API_KEY is empty (Gemini needs a free AI Studio key)")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature

    def chat(self, system: str, messages: list, temperature: float | None = None) -> str:
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{self.model}:generateContent?key={self.api_key}")
        contents = []
        for msg in messages:
            role = "model" if msg.get("role") == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": str(msg.get("content", ""))}]})
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {"temperature": self.temperature if temperature is None else temperature,
                                 "maxOutputTokens": 2048},
        }
        data = _post_json(url, payload, {})
        try:
            parts = data["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts)
        except (KeyError, IndexError):
            block = data.get("promptFeedback", {}).get("blockReason")
            raise LLMError(f"unexpected Gemini response: {json.dumps(data)[:400]}"
                           + (f" (blocked: {block})" if block else "")) from None


    def chat_vision(self, system: str, text: str, images: list, temperature: float = 0.2) -> str:
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{self.model}:generateContent?key={self.api_key}")
        parts = [{"text": text}]
        for mime, b64 in images:
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": 1024},
        }
        data = _post_json(url, payload, {})
        try:
            return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError):
            raise LLMError(f"unexpected Gemini vision response: {json.dumps(data)[:300]}") from None


class OpenAICompatLLM(BaseLLM):
    """Any /chat/completions endpoint: Groq, OpenRouter, Pollinations, Ollama, vLLM."""

    name = "openai-compatible"
    supports_vision = True

    def __init__(self, base_url: str, api_key: str = "", model: str = "", temperature: float = 0.25,
                 label: str = "", extra_body: dict | None = None, attempts: int = 0):
        if not base_url:
            raise LLMError("LLM_BASE_URL is empty for an openai-compatible provider")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.extra_body = dict(extra_body or {})
        self.attempts = attempts or MAX_ATTEMPTS
        if label:
            self.name = label

    def chat_vision(self, system: str, text: str, images: list, temperature: float = 0.2) -> str:
        content = [{"type": "text", "text": text}]
        for mime, b64 in images:
            content.append({"type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{b64}"}})
        payload = {"model": self.model, "temperature": temperature,
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": content}]}
        payload.update(getattr(self, "extra_body", {}) or {})
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = _post_json(f"{self.base_url}/chat/completions", payload, headers, attempts=self.attempts)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError):
            raise LLMError(f"unexpected vision response: {json.dumps(data)[:300]}") from None

    def chat(self, system: str, messages: list, temperature: float | None = None) -> str:
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "temperature": self.temperature if temperature is None else temperature,
            "messages": [{"role": "system", "content": system}] + [
                {"role": m.get("role", "user"), "content": str(m.get("content", ""))} for m in messages
            ],
        }
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = _post_json(url, payload, headers, attempts=self.attempts)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError):
            raise LLMError(f"unexpected chat-completions response: {json.dumps(data)[:400]}") from None


class FallbackLLM(BaseLLM):
    """One provider, several models: hop to the next one when the free tier is saturated."""

    def __init__(self, client_factory, models: list, label: str = "gemini-fallback"):
        self.factory = client_factory
        self.models = [m for m in models if m]
        self.name = label
        self._index = 0
        self._clients = {}

    @property
    def model(self) -> str:
        return self.models[self._index] if self.models else ""

    @property
    def supports_vision(self) -> bool:
        return True

    def _client(self, index: int):
        if index not in self._clients:
            self._clients[index] = self.factory(self.models[index])
        return self._clients[index]

    def _call(self, method: str, *args, **kwargs):
        if not self.models:
            raise LLMError("no models configured")
        last = None
        for attempt in range(len(self.models)):
            index = (self._index + attempt) % len(self.models)
            try:
                result = getattr(self._client(index), method)(*args, **kwargs)
                if index != self._index:
                    print(f"[llm] switched to {self.models[index]}", file=sys.stderr)
                    self._index = index
                return result
            except LLMError as exc:
                last = exc
                text = str(exc)
                if any(code in text for code in ("503", "429", "404", "NOT_FOUND", "UNAVAILABLE")) \
                        or "overloaded" in text.lower():
                    print(f"[llm] {self.models[index]} unavailable, trying next model", file=sys.stderr)
                    continue
                raise
        raise LLMError(f"every model failed; last: {last}") from None

    def warm_up(self) -> str:
        """Pick the first model that answers, so the user's first message never pays a dead one."""
        for index in range(len(self.models)):
            try:
                getattr(self._client(index), "chat")(
                    "أجب بكلمة واحدة.", [{"role": "user", "content": "قول: تمام"}], 0.0)
                self._index = index
                print(f"[llm] warm-up ok on {self.models[index]}")
                return self.models[index]
            except LLMError as exc:
                print(f"[llm] warm-up skip {self.models[index]}: {str(exc)[:80]}")
                continue
        return ""

    def chat(self, system: str, messages: list, temperature: float = 0.25) -> str:
        return self._call("chat", system, messages, temperature)

    def chat_vision(self, system: str, text: str, images: list, temperature: float = 0.2) -> str:
        return self._call("chat_vision", system, text, images, temperature)


# Free OpenRouter model that exists in /api/v1/models as of 2026-12-12 (pricing prompt=0).
# The old default (deepseek/deepseek-chat-v3.1:free) is not in the catalogue, so it 404'd.
FREE_OPENROUTER_MODEL = "nvidia/nemotron-3.5-super-vl:free"

# Verified against models.list for this key on 2026-12-11 (free tier eligible ones first).
DEFAULT_CHAIN = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-flash-lite-latest",
                 "gemini-3.5-flash", "gemini-flash-latest", "gemini-3.8-flash"]


def make_llm(cfg):
    provider = (cfg.llm_provider or "gemini").lower()
    if provider == "gemini":
        chain = [m.strip() for m in (os.environ.get("LLM_MODELS", "") or "").split(",") if m.strip()]
        if not chain:
            chain = [cfg.llm_model or "gemini-3.1-flash-lite"] + [m for m in DEFAULT_CHAIN
                                                                  if m != (cfg.llm_model or "")]
        if len(chain) == 1:
            return GeminiLLM(cfg.llm_api_key, chain[0], cfg.llm_temperature)
        return FallbackLLM(lambda model: GeminiLLM(cfg.llm_api_key, model, cfg.llm_temperature), chain)
    if provider == "groq":
        return OpenAICompatLLM(cfg.llm_base_url or "https://api.groq.com/openai/v1", cfg.llm_api_key,
                               cfg.llm_model or "openai/gpt-oss-120b", cfg.llm_temperature, label="groq")
    if provider == "openrouter":
        return OpenAICompatLLM(cfg.llm_base_url or "https://openrouter.ai/api/v1", cfg.llm_api_key,
                               cfg.llm_model or FREE_OPENROUTER_MODEL,
                               cfg.llm_temperature, label="openrouter")
    if provider in {"pollinations", "demo"}:
        return OpenAICompatLLM(cfg.llm_base_url or "https://text.pollinations.ai/openai", "",
                               cfg.llm_model or "openai", cfg.llm_temperature, label="pollinations")
    if provider == "openai-compatible":
        return OpenAICompatLLM(cfg.llm_base_url, cfg.llm_api_key, cfg.llm_model, cfg.llm_temperature)
    raise LLMError(f"unknown LLM_PROVIDER '{provider}'")


def probe(llm) -> dict:
    """One tiny round trip, so a bad key fails loudly before a task starts."""
    started = time.time()
    text = llm.chat("You are a health check.", [{"role": "user", "content": "Reply with the single word: OK"}], 0.0)
    return {"provider": llm.name, "model": getattr(llm, "model", ""), "reply": text.strip()[:80],
            "seconds": round(time.time() - started, 2)}


class RouterLLM(BaseLLM):
    """Ordered free-only chain. Fail-closed: a 402 (payment required) stops everything.

    - every entry is an explicitly configured free model (OpenRouter entries must end in :free)
    - a 402 never falls through to another provider
    - a 429 (rate limit) may move to the next free provider, and if none is left the task fails
    """

    def __init__(self, entries: list, last_resort=None):
        self.entries = entries
        self.last_resort = last_resort      # the chat model, used only when every free provider is out
        self.name = "router"
        self.supports_vision = False
        self.last_used = ""
        self.cooldown: dict = {}          # provider -> unix time it may be tried again

    @property
    def model(self) -> str:
        return self.entries[0]["model"] if self.entries else ""

    def describe(self) -> dict:
        return {"chain": [{"provider": e["name"], "model": e["model"], "policy": e.get("policy", "")}
                          for e in self.entries],
                "last_resort": (getattr(self.last_resort, "name", "") if self.last_resort else ""),
                "cooling_down": [k for k, v in self.cooldown.items() if v > time.time()],
                "fail_closed_on": "402 payment_required",
                "last_used": self.last_used}

    def chat(self, system: str, messages: list, temperature: float | None = None) -> str:
        errors = []
        now = time.time()
        for entry in self.entries:
            if self.cooldown.get(entry["name"], 0) > now:
                errors.append(f"{entry['name']}: cooling down")
                continue
            llm = entry["llm"]
            try:
                out = llm.chat(system, messages, temperature)
                self.last_used = f"{entry['name']}:{entry['model']}"
                self.cooldown.pop(entry["name"], None)
                return out
            except LLMError as exc:
                text = str(exc)
                errors.append(f"{entry['name']}: {text[:160]}")
                if "402" in text or "payment" in text.lower() or "insufficient" in text.lower():
                    raise LLMError("المزود طلب فلوس (402). مش بنكمل على موديل مدفوع: " + "; ".join(errors)) from None
                self.cooldown[entry["name"]] = time.time() + 600     # 10 دقايق مهلة
                continue
            except Exception as exc:
                errors.append(f"{entry['name']}: {type(exc).__name__}")
                continue
        if self.last_resort is not None:
            try:
                out = self.last_resort.chat(system, messages, temperature)
                self.last_used = f"last-resort:{getattr(self.last_resort, 'name', 'chat')}"
                print("[llm] every free provider is out - answered by the chat model")
                return out
            except Exception as exc:
                errors.append(f"last-resort: {type(exc).__name__}")
        raise LLMError("كل المزودين المجانيين غير متاحين دلوقتي: " + "; ".join(errors))


def build_router(providers: dict, last_resort=None) -> RouterLLM:
    """providers: {"groq": {"key":..., "model":...}, "openrouter": {...}, "cerebras": {...}}"""
    entries = []
    groq = providers.get("groq") or {}
    if groq.get("key"):
        entries.append({"name": "groq", "model": groq["model"], "base": "https://api.groq.com/openai/v1",
                        "policy": "free tier, no training opt-in",
                        "llm": OpenAICompatLLM("https://api.groq.com/openai/v1", groq["key"],
                                               groq["model"], 0.3, label="groq", attempts=1)})
    orouter = providers.get("openrouter") or {}
    if orouter.get("key") and str(orouter.get("model", "")).endswith(":free"):
        entries.append({"name": "openrouter", "model": orouter["model"], "base": "https://openrouter.ai/api/v1",
                        "policy": "model pinned :free, allow_fallbacks=false, data_collection=deny",
                        "llm": OpenAICompatLLM("https://openrouter.ai/api/v1", orouter["key"],
                                               orouter["model"], 0.3, label="openrouter",
                                               extra_body={"provider": {"allow_fallbacks": False,
                                                                        "data_collection": "deny"}},
                                               attempts=1)})
    cerebras = providers.get("cerebras") or {}
    if cerebras.get("key"):
        entries.append({"name": "cerebras", "model": cerebras["model"], "base": "https://api.cerebras.ai/v1",
                        "policy": "free credits, no paid upgrade",
                        "llm": OpenAICompatLLM("https://api.cerebras.ai/v1", cerebras["key"],
                                               cerebras["model"], 0.3, label="cerebras", attempts=1)})
    if not entries:
        raise LLMError("no free provider configured")
    return RouterLLM(entries, last_resort=last_resort)
