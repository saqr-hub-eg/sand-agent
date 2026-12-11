"""Registry of accounts Sand creates, plus the owner-approval handoff.

Every account Sand opens is recorded here (platform, email, when, status) and its
password lives in the vault, never in this file. The registry sits in the data dir,
so it travels with the durable snapshot.
"""
from __future__ import annotations

import json
import os
import secrets
import string
import time

REGISTRY = "accounts.json"


def _path(data_dir: str) -> str:
    return os.path.join(data_dir, REGISTRY)


def _load(data_dir: str) -> list:
    try:
        with open(_path(data_dir), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _save(data_dir: str, rows: list) -> None:
    os.makedirs(data_dir or ".", exist_ok=True)
    with open(_path(data_dir), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=1)
    try:
        from . import sync
        sync.mark_dirty()
    except Exception:
        pass


def generate_password(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*-_"
    while True:
        pwd = "".join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in pwd) and any(c.isupper() for c in pwd)
                and any(c.isdigit() for c in pwd) and any(not c.isalnum() for c in pwd)):
            return pwd


def add(data_dir: str, platform: str, email: str = "", url: str = "",
        vault_name: str = "", status: str = "pending", note: str = "") -> dict:
    rows = _load(data_dir)
    row = {"platform": platform.strip(), "email": email.strip(), "url": url.strip(),
           "vault_name": vault_name, "status": status, "note": note,
           "created": time.strftime("%Y-%m-%d %H:%M")}
    rows = [r for r in rows if not (r.get("platform") == row["platform"] and r.get("email") == row["email"])]
    rows.append(row)
    _save(data_dir, rows)
    return row


def update(data_dir: str, platform: str, status: str = "", note: str = "", email: str = "") -> dict:
    rows = _load(data_dir)
    hit = None
    for r in rows:
        if r.get("platform") == platform and (not email or r.get("email") == email):
            if status:
                r["status"] = status
            if note:
                r["note"] = note
            r["updated"] = time.strftime("%Y-%m-%d %H:%M")
            hit = r
    _save(data_dir, rows)
    return hit or {"error": f"no account for {platform}"}


def list_accounts(data_dir: str) -> list:
    return _load(data_dir)


def summary(data_dir: str) -> str:
    rows = _load(data_dir)
    if not rows:
        return "مفيش حسابات متسجلة."
    return "\n".join(f"- {r['platform']} | {r.get('email','')} | {r.get('status','')} | {r.get('created','')}"
                     for r in rows)
