"""Bridge client for the phone (Termux). Polls Sand, runs one file action, answers.

Run once:
    pkg install python
    python bridge_client.py --url https://sand-agent.onrender.com --code 123456 --root /sdcard

Only these actions run: list, read, write, delete, stat — and only inside --root.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request


def _inside(root: str, path: str) -> str:
    root = os.path.abspath(os.path.expanduser(root))
    full = os.path.abspath(os.path.join(root, (path or "").lstrip("/")))
    if full != root and not full.startswith(root + os.sep):
        raise ValueError("مسار خارج مجلد الجسر")
    return full


def do_action(action: str, args: dict, root: str) -> str:
    path = args.get("path") or ""
    full = _inside(root, path)
    if action == "list":
        rows = []
        for name in sorted(os.listdir(full))[:200]:
            child = os.path.join(full, name)
            try:
                size = os.path.getsize(child) if os.path.isfile(child) else 0
            except OSError:
                size = 0
            rows.append(f"{'d' if os.path.isdir(child) else 'f'} {size} {name}")
        return "\n".join(rows) or "(فاضي)"
    if action == "read":
        with open(full, "rb") as fh:
            data = fh.read(int(args.get("max_bytes") or 200_000))
        return data.decode("utf-8", errors="replace")
    if action == "write":
        os.makedirs(os.path.dirname(full) or root, exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(args.get("content") or "")
        return f"اتكتب {len((args.get('content') or '').encode())} بايت في {path}"
    if action == "delete":
        if os.path.isdir(full):
            raise ValueError("الحذف للملفات بس مش المجلدات")
        os.remove(full)
        return f"اتحذف {path}"
    if action == "stat":
        st = os.stat(full)
        return json.dumps({"path": path, "size": st.st_size,
                           "is_dir": os.path.isdir(full),
                           "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))},
                          ensure_ascii=False)
    raise ValueError(f"أمر غير معروف: {action}")


def call(base: str, path: str, payload: dict | None = None, token: str = "", timeout: int = 30) -> dict:
    url = base.rstrip("/") + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"Content-Type": "application/json", "X-Bridge": token})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    return json.loads(body or "{}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="https://sand-agent.onrender.com")
    ap.add_argument("--code", required=True, help="كود الربط اللي سند بعته")
    ap.add_argument("--root", default="/sdcard", help="المجلد المسموح (افتراضي /sdcard)")
    ap.add_argument("--name", default="", help="اسم الموبايل")
    args = ap.parse_args()

    info = call(args.url, "/api/bridge/register", {"code": args.code, "name": args.name or "phone"})
    token = info.get("token") or ""
    if not token:
        print("الربط فشل:", info)
        return 1
    print(f"اتوصل: {info.get('device')} · الجذر {args.root} · سايب الشغل شغال. سيب التطبيق مفتوح.")

    while True:
        try:
            job = call(args.url, "/api/bridge/poll", None, token, timeout=40)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(3)
            continue
        if not job.get("id"):
            time.sleep(2)
            continue
        try:
            output = do_action(job["action"], job.get("args") or {}, args.root)
            ok = True
        except Exception as exc:
            output, ok = f"{type(exc).__name__}: {exc}", False
        try:
            call(args.url, "/api/bridge/result",
                 {"id": job["id"], "ok": ok, "output": output}, token)
        except Exception as exc:
            print("مقدرتش أبلّغ بالنتيجة:", exc)


if __name__ == "__main__":
    raise SystemExit(main())
