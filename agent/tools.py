"""The agent's tool belt: web search, web fetch, headless browser, files, code, finish."""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .sandbox import Sandbox, SandboxError

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/126.0.0.0 Safari/537.36")
SECRET_ENV = re.compile(r"(TOKEN|KEY|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.I)

TOOL_SPECS = [
    {"name": "web_search",
     "description": "Search the public web. Returns titles, URLs and snippets.",
     "args": {"query": "string, the search query", "max_results": "int, default 5"}},
    {"name": "web_fetch",
     "description": "Download a web page and return its readable text (no JavaScript).",
     "args": {"url": "string", "max_chars": "int, default 6000"}},
    {"name": "browser_open",
     "description": "Open a URL in the agent's own headless Chrome (runs JavaScript, keeps cookies for this task).",
     "args": {"url": "string"}},
    {"name": "browser_extract",
     "description": "Read the visible text of the current browser page, optionally only inside a CSS selector.",
     "args": {"selector": "string, optional CSS selector", "max_chars": "int, default 6000"}},
    {"name": "browser_click",
     "description": "Click an element on the current page.",
     "args": {"selector": "string, CSS selector"}},
    {"name": "browser_type",
     "description": "Type text into an input on the current page; submit=true presses Enter.",
     "args": {"selector": "string", "text": "string", "submit": "bool, default false"}},
    {"name": "browser_screenshot",
     "description": "Save a PNG screenshot of the current page inside the sandbox.",
     "args": {"path": "string, e.g. shots/page.png", "full_page": "bool, default false"}},
    {"name": "fs_write",
     "description": "Create or overwrite a text file inside the agent's sandbox.",
     "args": {"path": "string", "content": "string"}},
    {"name": "fs_read",
     "description": "Read a text file from the sandbox.",
     "args": {"path": "string", "max_chars": "int, default 20000"}},
    {"name": "fs_list",
     "description": "List files and folders in the sandbox.",
     "args": {"path": "string, default '.'"}},
    {"name": "shell_run",
     "description": ("Run a shell command inside the sandbox directory (python3, node, git, ffmpeg, curl...). "
                     "Returns exit code, stdout and stderr."),
     "args": {"command": "string", "timeout": "int seconds, default 60"}},
    {"name": "download_file",
     "description": "Download a file from a URL into the sandbox (binary safe, size capped).",
     "args": {"url": "string", "path": "string, where to save it (default: filename from URL)", "max_mb": "int, default 20"}},
    {"name": "web_serve",
     "description": ("Start a local static web server for a folder in the sandbox and return its URL, "
                     "so the agent can open a page/app it built in its own browser."),
     "args": {"path": "string, folder to serve (default '.')", "port": "int, 0 = pick a free port"}},
    {"name": "browser_eval",
     "description": "Run JavaScript in the current page and return the result (use it to verify an app really works).",
     "args": {"expression": "string, JS expression or function body"}},
    {"name": "remember",
     "description": "Save a durable fact about Ali (preference, refusal, what worked) to permanent memory.",
     "args": {"text": "string", "kind": "string, default note"}},
    {"name": "goal_add",
     "description": "Register a long-running goal with its metric and steps.",
     "args": {"title": "string", "metric": "string", "target": "string", "steps": "list of strings"}},
    {"name": "goal_update",
     "description": "Update a goal: current reading, a finished step, or status.",
     "args": {"goal_id": "string", "current": "string", "step_done": "string", "status": "string"}},
    {"name": "goals_list",
     "description": "List Ali's goals with progress.", "args": {}},
    {"name": "make_tool",
     "description": ("Build a new reusable tool for yourself. Write a Python body that reads `args` (a dict) "
                     "and prints JSON. It is saved in the tool library and can be run later with use_tool."),
     "args": {"name": "string, snake_case", "description": "string", "body": "string, python code using args"}},
    {"name": "use_tool",
     "description": "Run a tool you built earlier from the tool library.",
     "args": {"name": "string", "args": "object, optional"}},
    {"name": "account_new",
     "description": ("Start a new account on any website. A strong password is generated and stored in the vault "
                     "server-side (the value is never returned to you), and the account is recorded in the registry. "
                     "Then use browser_open/browser_type/browser_click to fill the signup form and secret_use to type "
                     "the password. Never invent or read the password yourself."),
     "args": {"platform": "string", "email": "string", "url": "string, optional signup page",
              "note": "string, optional"}},
    {"name": "account_update",
     "description": "Update an account in the registry after you created it, verified it, or hit a wall.",
     "args": {"platform": "string", "status": "string: pending|created|verified|failed|blocked",
              "note": "string, optional", "email": "string, optional"}},
    {"name": "account_handoff",
     "description": ("Create a single-use link that shows an account's login details to Ali once "
                     "(the password is read from the vault when he opens it, never stored in the link). "
                     "Send him the link. After it is opened once it stops working."),
     "args": {"platform": "string", "email": "string", "vault_name": "string, optional"}},
    {"name": "account_list", "description": "List every account Sand created (platform, email, status, date).", "args": {}},
    {"name": "ask_owner",
     "description": ("Stop and ask Ali for something only he can give (a phone number, a verification code, a yes/no). "
                     "Sends the question to his Telegram. After calling it, finish the task and wait for his answer."),
     "args": {"platform": "string", "need": "string, exactly what is required", "why": "string, why the site needs it"}},
    {"name": "secret_delete",
     "description": "Delete a secret from the vault (use it for one-time codes after they are used).",
     "args": {"name": "string"}},
    {"name": "phone_list", "description": "List a folder on Ali's phone through the bridge (read-only).",
     "args": {"path": "string, folder path on the phone"}},
    {"name": "phone_read", "description": "Read a text file on Ali's phone through the bridge (read-only).",
     "args": {"path": "string", "max_chars": "int, default 4000"}},
    {"name": "phone_write", "description": "Write a text file on Ali's phone. Needs Ali's explicit approval.",
     "args": {"path": "string", "content": "string", "approve": "bool, only after Ali said yes"}},
    {"name": "phone_delete", "description": "Delete one file on Ali's phone. Needs Ali's explicit approval.",
     "args": {"path": "string", "approve": "bool, only after Ali said yes"}},
    {"name": "pronounce_fix",
     "description": ("Record how a word must be pronounced in voice replies (Arabic letters, diacritics allowed). "
                     "Use it whenever Ali says a word was pronounced wrong."),
     "args": {"word": "string, the word as written", "spoken": "string, how it should sound"}},
    {"name": "secret_list",
     "description": "List the names of secrets in the vault (names only, never values).", "args": {}},
    {"name": "secret_use",
     "description": ("Use a stored secret server-side: open a URL in your browser and type the secret into a field. "
                     "The value is never returned to you - only whether it worked."),
     "args": {"name": "string, secret name", "url": "string, optional - omit to type into the page already open",
              "selector": "string, CSS selector of the field", "submit": "bool, default true"}},
    {"name": "competitor_watch",
     "description": ("Watch peer YouTube channels (no paid API): latest videos, views, upload dates and title patterns. "
                     "Use it for 'what is working for channels like ours'."),
     "args": {"channels": "list of @handles or channel ids", "top": "int, default 5", "save_report": "bool, default true"}},
    {"name": "dub",
     "description": ("Translate a script (or a sandbox text file) into another language and generate a voice track; "
                     "if you pass a video file in the sandbox it also muxes the new voice over the video."),
     "args": {"script": "string OR a sandbox path to a .txt", "target_lang": "ar | ar-EG | en | fr | es | de | tr ...",
              "video_path": "string, optional sandbox path to an mp4", "voice_name": "string, optional edge voice"}},
    {"name": "finish",
     "description": "Finish the task and answer the user. Call this when the goal is reached or is impossible.",
     "args": {"summary": "string, the final answer for the user"}},
]

DENY = [r"rm\s+-rf\s+/(\s|$)", r"mkfs", r":\(\)\s*\{", r"shutdown", r"reboot", r"dd\s+if=/dev/zero\s+of=/dev/"]


class ToolError(Exception):
    pass


@dataclass
class ToolContext:
    sandbox: Sandbox
    allow_shell: bool = True
    allow_browser: bool = True
    tool_timeout: int = 120
    artifacts: list = field(default_factory=list)
    finished: bool = False
    final: str = ""
    _browser: object = None
    servers: list = field(default_factory=list)
    memory: object = None
    lib: object = None
    vault: object = None
    vault_tainted: bool = False
    llm: object = None
    data_dir: str = ""
    notify: object = None
    bridge: object = None

    def note_artifact(self, rel_path: str, kind: str) -> None:
        if rel_path and rel_path not in [a["path"] for a in self.artifacts]:
            self.artifacts.append({"path": rel_path, "kind": kind})

    def close(self) -> None:
        for proc in self.servers:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self.servers = []
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None


# ---------------------------------------------------------------- HTTP helpers
def http_get(url: str, timeout: int = 25, max_bytes: int = 2_000_000) -> tuple[str, str]:
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Accept-Language": "en-US,en;q=0.8,ar;q=0.7",
        "Accept-Encoding": "identity",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes)
        ctype = resp.headers.get("Content-Type", "")
    charset = "utf-8"
    m = re.search(r"charset=([\w-]+)", ctype or "")
    if m:
        charset = m.group(1)
    return raw.decode(charset, errors="replace"), ctype


def html_to_text(markup: str) -> str:
    markup = re.sub(r"(?is)<(script|style|noscript|svg|head|template)[^>]*>.*?</\1>", " ", markup)
    markup = re.sub(r"(?is)<br\s*/?>", "\n", markup)
    markup = re.sub(r"(?is)</(p|div|li|tr|h[1-6]|section|article|table)>", "\n", markup)
    markup = re.sub(r"(?s)<[^>]+>", " ", markup)
    text = html.unescape(markup)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def _clean(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"(?s)<[^>]+>", "", fragment))).strip()


# ------------------------------------------------------------------- web tools
def _decode_bing_url(raw: str) -> str:
    """Bing wraps result links in bing.com/ck/a?...&u=a1<base64url>."""
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(html.unescape(raw)).query)
    except Exception:
        return ""
    value = (qs.get("u") or [""])[0]
    if not value:
        return ""
    if value.startswith("a1"):
        value = value[2:]
    value += "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value).decode("utf-8", "replace")
    except Exception:
        return ""


def _bing_search(query: str, max_results: int) -> list:
    url = ("https://www.bing.com/search?q=" + urllib.parse.quote(query)
           + "&setlang=en&count=" + str(max(10, max_results)))
    markup, _ = http_get(url, timeout=25)
    blocks = re.split(r'<li class="b_algo"', markup)[1:]
    results = []
    for block in blocks:
        block = block[:20000]
        title_m = re.search(r"(?is)<h2[^>]*>(.*?)</h2>", block)
        title = _clean(title_m.group(1)) if title_m else ""
        target = ""
        for href in re.findall(r'href="([^"]+)"', block):
            if "bing.com/ck/a" in href:
                target = _decode_bing_url(href)
                if target:
                    break
        if not target:
            cite = re.search(r"(?is)<cite[^>]*>(.*?)</cite>", block)
            if cite:
                target = _clean(cite.group(1))
        if not target.startswith("http"):
            continue
        snippet_m = re.search(r"(?is)<p[^>]*>(.*?)</p>", block)
        snippet = _clean(snippet_m.group(1)) if snippet_m else ""
        if title and target:
            results.append({"title": title, "url": target, "snippet": snippet[:300]})
        if len(results) >= max_results:
            break
    return results


def _ddg_search(query: str, max_results: int) -> list:
    url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(query)
    markup, _ = http_get(url, timeout=25)
    links = []
    for m in re.finditer(r"<a([^>]*class='result-link'[^>]*)>(.*?)</a>", markup, re.S):
        attrs, title = m.group(1), _clean(m.group(2))
        href = re.search(r'href="([^"]+)"', attrs)
        if not href:
            continue
        target = html.unescape(href.group(1))
        if target.startswith("//"):
            target = "https:" + target
        if "uddg=" in target:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(target).query)
            if qs.get("uddg"):
                target = qs["uddg"][0]
        links.append({"title": title, "url": target})
    snippets = [_clean(x) for x in re.findall(r"<td class='result-snippet'>(.*?)</td>", markup, re.S)]
    out = []
    for i, item in enumerate(links[:max_results]):
        out.append({"title": item["title"], "url": item["url"],
                    "snippet": snippets[i] if i < len(snippets) else ""})
    return out


def web_search(ctx: ToolContext, query: str, max_results: int = 5) -> dict:
    max_results = max(1, min(int(max_results or 5), 10))
    errors = []
    for engine, fn in (("bing", _bing_search), ("duckduckgo-lite", _ddg_search)):
        try:
            results = fn(query, max_results)
        except Exception as exc:
            errors.append(f"{engine}: {type(exc).__name__}: {exc}")
            continue
        if results:
            return {"query": query, "engine": engine, "count": len(results), "results": results,
                    "next": "افتح أحسن نتيجة دلوقتي بـ browser_open على " + results[0]["url"]}
        errors.append(f"{engine}: no results")
    return {"query": query, "engine": "none", "count": 0, "results": [],
            "note": "search engines returned nothing (they block datacenter IPs sometimes). "
                    "Try browser_open on a search page, or web_fetch a known URL.",
            "errors": errors}


def web_fetch(ctx: ToolContext, url: str, max_chars: int = 6000) -> dict:
    if not re.match(r"^https?://", url or ""):
        raise ToolError("url must start with http:// or https://")
    markup, ctype = http_get(url, timeout=30)
    if "html" in (ctype or "").lower() or markup.lstrip().lower().startswith(("<!doctype", "<html")):
        title_m = re.search(r"(?is)<title[^>]*>(.*?)</title>", markup)
        title = _clean(title_m.group(1)) if title_m else ""
        text = html_to_text(markup)
    else:
        title, text = "", markup
    return {"url": url, "title": title, "chars": len(text),
            "text": text[: int(max_chars or 6000)], "truncated": len(text) > int(max_chars or 6000)}


# --------------------------------------------------------------------- browser
class HeadlessBrowser:
    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._page = None

    def _ensure(self):
        if self._page is not None:
            return self._page
        from playwright.sync_api import sync_playwright  # imported lazily: optional dependency
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(args=[
            "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
            "--disable-extensions", "--single-process",
        ])
        ctx = self._browser.new_context(viewport={"width": 1280, "height": 900},
                                        locale="ar-EG",
                                        user_agent=UA)
        self._page = ctx.new_page()
        self._page.set_default_timeout(30000)
        return self._page

    def open(self, url: str) -> dict:
        page = self._ensure()
        if not re.match(r"^https?://", url or ""):
            raise ToolError("url must start with http:// or https://")
        page.goto(url, wait_until="domcontentloaded")
        return {"url": page.url, "title": page.title()}

    def extract(self, selector: str | None = None, max_chars: int = 6000) -> dict:
        page = self._ensure()
        target = page.locator(selector).first if selector else page.locator("body")
        text = target.inner_text(timeout=15000)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return {"url": page.url, "title": page.title(), "chars": len(text),
                "text": text[: int(max_chars or 6000)], "truncated": len(text) > int(max_chars or 6000)}

    def click(self, selector: str) -> dict:
        page = self._ensure()
        page.locator(selector).first.click()
        page.wait_for_load_state("domcontentloaded")
        return {"url": page.url, "title": page.title()}

    def type(self, selector: str, text: str, submit: bool = False) -> dict:
        page = self._ensure()
        loc = page.locator(selector).first
        loc.fill(text)
        if submit:
            loc.press("Enter")
            page.wait_for_load_state("domcontentloaded")
        return {"url": page.url, "title": page.title()}

    def screenshot(self, path: str, full_page: bool = False) -> dict:
        page = self._ensure()
        real = ctx_sandbox().resolve(path)
        os.makedirs(os.path.dirname(real) or ".", exist_ok=True)
        # a smaller viewport + no animations keeps capture fast on heavy pages
        try:
            page.set_viewport_size({"width": 900, "height": 700})
        except Exception:
            pass
        try:
            page.screenshot(path=real, full_page=bool(full_page), animations="disabled", timeout=30000)
        except TypeError:
            page.screenshot(path=real, full_page=bool(full_page))
        return {"path": path, "bytes": os.path.getsize(real)}

    def evaluate(self, expression: str):
        page = self._ensure()
        return page.evaluate(expression)

    def close(self) -> None:
        for obj in (self._browser, self._pw):
            try:
                obj.close() if obj is self._browser else obj.stop()
            except Exception:
                pass
        self._browser = self._page = self._pw = None


_CURRENT: ToolContext | None = None


def ctx_sandbox() -> Sandbox:
    if _CURRENT is None:
        raise ToolError("no active tool context")
    return _CURRENT.sandbox


def _browser_for(ctx: ToolContext) -> HeadlessBrowser:
    if ctx._browser is None:
        ctx._browser = HeadlessBrowser()
    return ctx._browser


def browser_open(ctx: ToolContext, url: str) -> dict:
    ctx.vault_tainted = False
    return _browser_for(ctx).open(url)


def browser_extract(ctx: ToolContext, selector: str = "", max_chars: int = 6000) -> dict:
    if ctx.vault_tainted:
        raise ToolError("الصفحة دي اتكتب فيها سر من الخزنة، مش هقرأ منها. افتح صفحة تانية الأول.")
    return _browser_for(ctx).extract(selector or None, max_chars)


def browser_click(ctx: ToolContext, selector: str) -> dict:
    return _browser_for(ctx).click(selector)


def browser_type(ctx: ToolContext, selector: str, text: str, submit: bool = False) -> dict:
    return _browser_for(ctx).type(selector, text, submit)


def browser_screenshot(ctx: ToolContext, path: str, full_page: bool = False) -> dict:
    global _CURRENT
    _CURRENT = ctx
    res = _browser_for(ctx).screenshot(path, full_page)
    ctx.note_artifact(res["path"], "image")
    return res


# ----------------------------------------------------------------------- files
def fs_write(ctx: ToolContext, path: str, content: str) -> dict:
    res = ctx.sandbox.write_text(path, content)
    ctx.note_artifact(res["path"], "file")
    return res


def fs_read(ctx: ToolContext, path: str, max_chars: int = 20000) -> dict:
    return ctx.sandbox.read_text(path, max_chars)


def fs_list(ctx: ToolContext, path: str = ".") -> dict:
    return ctx.sandbox.list_dir(path)


def shell_run(ctx: ToolContext, command: str, timeout: int = 60) -> dict:
    if not ctx.allow_shell:
        raise ToolError("shell is disabled on this deployment")
    if not command or not command.strip():
        raise ToolError("empty command")
    for pattern in DENY:
        if re.search(pattern, command):
            raise ToolError("refused: that command looks destructive")
    timeout = max(1, min(int(timeout or 60), ctx.tool_timeout))
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
    env.update({"HOME": ctx.sandbox.base, "PWD": ctx.sandbox.base, "PYTHONUNBUFFERED": "1"})
    started = time.time()
    proc = subprocess.Popen(command, shell=True, cwd=ctx.sandbox.base, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True, text=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            proc.kill()
        out, err = proc.communicate()
        return {"command": command, "exit_code": 124, "timed_out": True,
                "stdout": (out or "")[:3000], "stderr": (err or "")[:1000],
                "seconds": round(time.time() - started, 2)}
    return {"command": command, "exit_code": proc.returncode,
            "stdout": (out or "")[-4000:], "stderr": (err or "")[-2000:],
            "seconds": round(time.time() - started, 2)}


def browser_eval(ctx: ToolContext, expression: str):
    if ctx.vault_tainted:
        raise ToolError("الصفحة دي اتكتب فيها سر من الخزنة، مش هشغّل JavaScript عليها. افتح صفحة تانية الأول.")
    if not expression or not str(expression).strip():
        raise ToolError("empty expression")
    return {"result": _browser_for(ctx).evaluate(str(expression))}


def download_file(ctx: ToolContext, url: str, path: str = "", max_mb: int = 20) -> dict:
    if not re.match(r"^https?://", url or ""):
        raise ToolError("url must start with http:// or https://")
    limit = max(1, min(int(max_mb or 20), 100)) * 1024 * 1024
    name = path or os.path.basename(urllib.parse.urlparse(url).path) or "download.bin"
    real = ctx.sandbox.resolve(name)
    os.makedirs(os.path.dirname(real) or ".", exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
    digest = hashlib.sha256()
    total = 0
    with urllib.request.urlopen(req, timeout=60) as resp, open(real, "wb") as fh:
        ctype = resp.headers.get("Content-Type", "")
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                fh.close()
                os.remove(real)
                raise ToolError(f"file larger than {limit // (1024 * 1024)} MB cap")
            fh.write(chunk)
            digest.update(chunk)
    rel = ctx.sandbox.rel(real)
    ctx.note_artifact(rel, "download")
    return {"url": url, "path": rel, "bytes": total, "content_type": ctype,
            "sha256": digest.hexdigest()[:16]}


def web_serve(ctx: ToolContext, path: str = ".", port: int = 0) -> dict:
    real = ctx.sandbox.resolve(path or ".", must_exist=True)
    if not os.path.isdir(real):
        real = os.path.dirname(real)
    port = int(port or 0)
    if not port:
        import socket
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
    proc = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
                             "--directory", real],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ctx.servers.append(proc)
    url = f"http://127.0.0.1:{port}/"
    for _ in range(20):
        try:
            http_get(url, timeout=2, max_bytes=2048)
            break
        except Exception:
            time.sleep(0.15)
    else:
        raise ToolError("local server did not start")
    return {"url": url, "dir": ctx.sandbox.rel(real), "port": port, "pid": proc.pid}


def remember(ctx: ToolContext, text: str, kind: str = "note") -> dict:
    if ctx.memory is None:
        raise ToolError("memory is not configured")
    return ctx.memory.remember(text, kind)


def goal_add(ctx: ToolContext, title: str, metric: str = "", target: str = "", steps=None) -> dict:
    if ctx.memory is None:
        raise ToolError("memory is not configured")
    if isinstance(steps, str):
        steps = [x.strip() for x in steps.split("|") if x.strip()]
    return ctx.memory.add_goal(title, metric, target, steps or [])


def goal_update(ctx: ToolContext, goal_id: str, current: str = "", step_done: str = "", status: str = "") -> dict:
    if ctx.memory is None:
        raise ToolError("memory is not configured")
    return ctx.memory.update_goal(goal_id, current, step_done, status)


def goals_list(ctx: ToolContext) -> dict:
    if ctx.memory is None:
        raise ToolError("memory is not configured")
    return {"goals": ctx.memory.goals(), "summary": ctx.memory.goals_text()}


def make_tool(ctx: ToolContext, name: str, description: str, body: str) -> dict:
    if ctx.lib is None:
        raise ToolError("tool library is not configured")
    return ctx.lib.create(name, description, body)


def use_tool(ctx: ToolContext, name: str, args=None) -> dict:
    if ctx.lib is None:
        raise ToolError("tool library is not configured")
    return ctx.lib.run(name, args if isinstance(args, dict) else {})


def account_new(ctx: ToolContext, platform: str, email: str = "", url: str = "", note: str = "") -> dict:
    from . import accounts
    data_dir = getattr(ctx, "data_dir", "") or os.environ.get("DATA_DIR", "data")
    if ctx.vault is None:
        raise ToolError("vault is not configured")
    platform = (platform or "").strip()
    if not platform:
        raise ToolError("platform is required")
    pwd = accounts.generate_password()
    label = f"{platform} — {email}".strip(" —") if email else platform
    ctx.vault.put(label, pwd, "password")
    row = accounts.add(data_dir, platform, email=email, url=url, vault_name=label,
                       status="pending", note=note)
    return {"account": row, "vault_name": label,
            "next": "fill the signup form with browser_* and use secret_use with this vault_name for the password field"}


def account_update(ctx: ToolContext, platform: str, status: str = "", note: str = "", email: str = "") -> dict:
    from . import accounts
    data_dir = getattr(ctx, "data_dir", "") or os.environ.get("DATA_DIR", "data")
    return {"account": accounts.update(data_dir, platform, status=status, note=note, email=email)}


def account_handoff(ctx: ToolContext, platform: str, email: str = "", vault_name: str = "") -> dict:
    from . import handoff
    data_dir = getattr(ctx, "data_dir", "") or os.environ.get("DATA_DIR", "data")
    name = vault_name or (f"{platform} — {email}".strip(" —") if email else platform)
    res = handoff.create(data_dir, name, email=email, platform=platform)
    base = os.environ.get("PUBLIC_URL", "").strip() or "https://sand-agent.onrender.com"
    return {"link": f"{base.rstrip('/')}/handoff?t={res['token']}",
            "expires_in_minutes": res["expires_in_minutes"],
            "note": "ابعت الرابط ده لعلي. بيفتح مرة واحدة بس."}


def account_list(ctx: ToolContext) -> dict:
    from . import accounts
    data_dir = getattr(ctx, "data_dir", "") or os.environ.get("DATA_DIR", "data")
    rows = accounts.list_accounts(data_dir)
    return {"count": len(rows), "accounts": rows}


def ask_owner(ctx: ToolContext, platform: str, need: str, why: str = "") -> dict:
    msg = (f"سند بيقول: محتاج إذنك.\nالمنصة: {platform}\nالمطلوب: {need}\n"
           f"السبب: {why or 'المنصة بتطلبه للتحقق'}\n"
           "لو موافق، حط القيمة (رقم أو كود) في صفحة /secret بتاعتك وردّ عليّا هنا، وأنا هكمّل.")
    notify = getattr(ctx, "notify", None)
    sent = False
    if callable(notify):
        try:
            sent = bool(notify(msg))
        except Exception:
            sent = False
    return {"sent": sent, "question": msg,
            "note": "بعد السؤال: اكتب finish وقول لعلي إن المهمة مستنية موافقته."}


def secret_delete(ctx: ToolContext, name: str) -> dict:
    if ctx.vault is None:
        raise ToolError("vault is not configured")
    return ctx.vault.delete(name)


def pronounce_fix(ctx: ToolContext, word: str, spoken: str) -> dict:
    from .pronounce import add_word
    return add_word(word, spoken, getattr(ctx, "data_dir", "") or os.environ.get("DATA_DIR", "data"))


def secret_list(ctx: ToolContext) -> dict:
    if ctx.vault is None:
        raise ToolError("vault is not configured")
    return {"secrets": ctx.vault.list()}


def secret_use(ctx: ToolContext, name: str, url: str = "", selector: str = "", submit: bool = True) -> dict:
    if ctx.vault is None:
        raise ToolError("vault is not configured")
    result = ctx.vault.use_in_form(name, _browser_for(ctx), url, selector, submit)
    ctx.vault_tainted = True
    return result


def competitor_watch(ctx: ToolContext, channels=None, top: int = 5, save_report: bool = True) -> dict:
    from . import competitors as comp
    if isinstance(channels, str):
        channels = [c.strip() for c in channels.replace(",", " ").split() if c.strip()]
    if not channels:
        raise ToolError("pass at least one channel handle")
    data = comp.watch(channels[:5], top=int(top or 5))
    text = comp.digest_text(data)
    if save_report:
        ctx.sandbox.write_text("competitors.md", text)
        ctx.note_artifact("competitors.md", "file")
    return {"report": text[:3500], "data": data, "saved": "competitors.md" if save_report else ""}


def dub(ctx: ToolContext, script: str, target_lang: str = "en", video_path: str = "",
        voice_name: str = "") -> dict:
    from . import dubbing
    text = script or ""
    if text and not text.strip().startswith(("http", "#")) and len(text) < 260 and text.endswith(".txt"):
        try:
            text = ctx.sandbox.read_text(text, 20000)["text"]
        except Exception:
            pass
    if not text.strip():
        raise ToolError("script is empty")
    video_real = ""
    if video_path:
        video_real = ctx.sandbox.resolve(video_path, must_exist=True)
    out_dir = os.path.join(ctx.sandbox.base, "dubs")
    res = dubbing.dub(text, target_lang, out_dir, llm=ctx.llm, video_path=video_real,
                      voice_name=voice_name)
    for key in ("text_path", "audio_path", "video_path"):
        if res.get(key):
            rel = ctx.sandbox.rel(res[key])
            res[key] = rel
            ctx.note_artifact(rel, "file")
    return res


def _bridge(ctx: ToolContext):
    if getattr(ctx, "bridge", None) is None:
        raise ToolError("جسر الموبايل مش متفعّل على النسخة دي")
    return ctx.bridge


def phone_list(ctx: ToolContext, path: str = "") -> dict:
    """List a folder on Ali's phone (read-only)."""
    return _bridge(ctx).request("list", {"path": path})


def phone_read(ctx: ToolContext, path: str, max_chars: int = 4000) -> dict:
    """Read a text file from Ali's phone (read-only)."""
    out = _bridge(ctx).request("read", {"path": path})
    text = out.get("result", "")
    if max_chars and len(text) > int(max_chars):
        text = text[: int(max_chars)] + "\n…(اتقطع)"
    return {"ok": True, "path": path, "text": text}


def phone_write(ctx: ToolContext, path: str, content: str, approve: bool = False) -> dict:
    """Write a text file on Ali's phone. Needs Ali's explicit yes in this conversation."""
    if not approve:
        raise ToolError("الكتابة على ملفات الموبايل محتاجة موافقة علي الصريحة — استخدم ask_owner الأول")
    return _bridge(ctx).request("write", {"path": path, "content": content})


def phone_delete(ctx: ToolContext, path: str, approve: bool = False) -> dict:
    """Delete one file on Ali's phone. Needs Ali's explicit yes in this conversation."""
    if not approve:
        raise ToolError("حذف ملف على الموبايل محتاج موافقة علي الصريحة — استخدم ask_owner الأول")
    return _bridge(ctx).request("delete", {"path": path})


def finish(ctx: ToolContext, summary: str) -> dict:
    ctx.finished = True
    ctx.final = summary or ""
    return {"finished": True, "summary": ctx.final}


REGISTRY = {
    "web_search": web_search, "web_fetch": web_fetch,
    "browser_open": browser_open, "browser_extract": browser_extract,
    "browser_click": browser_click, "browser_type": browser_type,
    "browser_screenshot": browser_screenshot, "browser_eval": browser_eval,
    "download_file": download_file, "web_serve": web_serve,
    "remember": remember, "goal_add": goal_add, "goal_update": goal_update,
    "goals_list": goals_list, "make_tool": make_tool, "use_tool": use_tool,
    "secret_list": secret_list, "secret_use": secret_use, "secret_delete": secret_delete,
    "account_new": account_new, "account_update": account_update, "account_list": account_list,
    "ask_owner": ask_owner, "pronounce_fix": pronounce_fix, "account_handoff": account_handoff,
    "competitor_watch": competitor_watch, "dub": dub,
    "fs_write": fs_write, "fs_read": fs_read, "fs_list": fs_list,
    "phone_list": phone_list, "phone_read": phone_read,
    "phone_write": phone_write, "phone_delete": phone_delete,
    "shell_run": shell_run, "finish": finish,
}

READ_ONLY = {"web_search", "web_fetch", "browser_open", "browser_extract", "browser_eval",
             "fs_read", "fs_list"}


def call_tool(ctx: ToolContext, name: str, args: dict) -> dict:
    global _CURRENT
    _CURRENT = ctx
    fn = REGISTRY.get(name)
    if fn is None:
        return {"error": f"unknown tool '{name}'", "available": sorted(REGISTRY)}
    if name.startswith("browser") and not ctx.allow_browser:
        return {"error": "browser is disabled on this deployment"}
    args = args or {}
    try:
        result = fn(ctx, **{k: v for k, v in args.items() if v is not None})
    except SandboxError as exc:
        return {"error": f"sandbox: {exc}"}
    except ToolError as exc:
        return {"error": str(exc)}
    except TypeError as exc:
        return {"error": f"bad arguments for {name}: {exc}"}
    except Exception as exc:  # network, playwright, timeouts...
        return {"error": f"{type(exc).__name__}: {exc}"}
    if isinstance(result, dict):
        result.setdefault("tool", name)
    return result


def tool_catalog_text() -> str:
    lines = []
    for spec in TOOL_SPECS:
        args = ", ".join(f"{k} ({v})" for k, v in spec["args"].items())
        lines.append(f"- {spec['name']}: {spec['description']} Args: {args}")
    return "\n".join(lines)
