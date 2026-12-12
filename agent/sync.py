"""Durable state on the free tier: the whole data dir, mirrored into a private GitHub repo.

Render's free plan has no disk, so /data is wiped on every restart. This module keeps a
tar.gz snapshot of the small state (memory, goals, queue, tool library, vault ciphertext)
in a private repo and restores it at boot.

The vault key never travels in the snapshot: it lives in the VAULT_KEY env var.
"""
from __future__ import annotations

import base64
import io
import json
import os
import tarfile
import threading
import time
import urllib.error
import urllib.request

STATE_NAME = "state.tar.gz"
SKIP_DIRS = {"sandbox", "tts", "voice", "__pycache__"}
SKIP_FILES = {"vault.key"}
DIRTY = threading.Event()
FLUSH = threading.Event()      # a save wants the snapshot pushed now, not on the next tick
_LAST = {"sha": ""}


def mark_dirty() -> None:
    DIRTY.set()
    FLUSH.set()


def _api(method: str, url: str, token: str, body=None, raw=None, ctype="application/json"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    full = url if url.startswith("http") else "https://api.github.com" + url
    req = urllib.request.Request(full, method=method, data=data, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "User-Agent": "sand-store", "Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=120) as resp:
        text = resp.read().decode()
        return json.loads(text) if text.strip() else {}


def _tar(data_dir: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for root, dirs, files in os.walk(data_dir):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in files:
                if name in SKIP_FILES or name.endswith((".wav", ".mp3", ".ogg", ".mp4")):
                    continue
                path = os.path.join(root, name)
                rel = os.path.relpath(path, data_dir)
                try:
                    if os.path.getsize(path) > 4_000_000:
                        continue
                    tar.add(path, arcname=rel)
                except OSError:
                    continue
    return buf.getvalue()


def pull_state(data_dir: str, repo: str, token: str) -> dict:
    """Restore the snapshot from the repo into data_dir (best effort)."""
    if not (repo and token):
        return {"pulled": False, "reason": "not configured"}
    try:
        meta = _api("GET", f"/repos/{repo}/contents/{STATE_NAME}", token)
        sha = meta.get("sha", "")
        raw = _api("GET", f"/repos/{repo}/contents/{STATE_NAME}", token)
        blob = base64.b64decode(raw.get("content", "").replace("\n", ""))
        _LAST["sha"] = sha
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            members = [m for m in tar.getmembers() if not m.name.startswith("/") and ".." not in m.name]
            os.makedirs(data_dir, exist_ok=True)
            tar.extractall(data_dir, members=members)
        return {"pulled": True, "bytes": len(blob), "sha": sha[:10]}
    except urllib.error.HTTPError as exc:
        return {"pulled": False, "reason": f"http {exc.code}"}
    except Exception as exc:
        return {"pulled": False, "reason": f"{type(exc).__name__}: {exc}"}


def push_state(data_dir: str, repo: str, token: str, message: str = "state snapshot") -> dict:
    """Write the snapshot to the repo. Creates the file the first time."""
    if not (repo and token):
        return {"pushed": False, "reason": "not configured"}
    blob = _tar(data_dir)
    body = {"message": message, "content": base64.b64encode(blob).decode()}
    if _LAST.get("sha"):
        body["sha"] = _LAST["sha"]
    try:
        res = _api("PUT", f"/repos/{repo}/contents/{STATE_NAME}", token, body=body)
    except urllib.error.HTTPError as exc:
        if exc.code in (409, 422):  # stale sha: fetch the current one and retry once
            try:
                cur = _api("GET", f"/repos/{repo}/contents/{STATE_NAME}", token)
                body["sha"] = cur.get("sha", "")
                res = _api("PUT", f"/repos/{repo}/contents/{STATE_NAME}", token, body=body)
            except Exception as exc2:
                return {"pushed": False, "reason": f"{type(exc2).__name__}: {exc2}"}
        else:
            return {"pushed": False, "reason": f"http {exc.code}"}
    except Exception as exc:
        return {"pushed": False, "reason": f"{type(exc).__name__}: {exc}"}
    _LAST["sha"] = (res.get("content") or {}).get("sha", "")
    DIRTY.clear()
    return {"pushed": True, "bytes": len(blob)}


def start_autosave(data_dir: str, repo: str, token: str, interval: int = 20) -> None:
    """Background saver: pushes whenever something marked the state dirty."""
    if not (repo and token):
        print("[sync] durable store not configured (STORE_REPO / GITHUB_TOKEN)")
        return

    def _loop():
        while True:
            FLUSH.wait(interval)          # wakes as soon as something is saved
            FLUSH.clear()
            if not DIRTY.is_set():
                continue
            try:
                res = push_state(data_dir, repo, token)
                print(f"[sync] autosave {res}")
            except Exception as exc:
                print(f"[sync] autosave failed: {type(exc).__name__}: {exc}")

    threading.Thread(target=_loop, name="autosave", daemon=True).start()
    print(f"[sync] autosave on -> {repo}/{STATE_NAME}")
