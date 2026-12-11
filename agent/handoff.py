"""One-time credential handoff links.

Sand creates an account, then hands the login to Ali through a single-use link:
the password is read from the vault at open time and never logged, never sent in a
message, and the link stops working after the first open (or after it expires).
"""
from __future__ import annotations

import json
import os
import secrets
import time

STORE = "handoffs.json"
DEFAULT_TTL_MIN = 30


def _path(data_dir: str) -> str:
    return os.path.join(data_dir, STORE)


def _load(data_dir: str) -> dict:
    try:
        with open(_path(data_dir), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save(data_dir: str, rows: dict) -> None:
    os.makedirs(data_dir or ".", exist_ok=True)
    with open(_path(data_dir), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=1)
    try:
        from . import sync
        sync.mark_dirty()
    except Exception:
        pass


def create(data_dir: str, vault_name: str, email: str = "", platform: str = "",
           ttl_minutes: int = DEFAULT_TTL_MIN) -> dict:
    token = secrets.token_urlsafe(24)
    rows = _load(data_dir)
    now = time.time()
    rows[token] = {"vault_name": vault_name, "email": email, "platform": platform,
                   "created": now, "expires": now + ttl_minutes * 60, "used": False}
    _save(data_dir, rows)
    return {"token": token, "expires_in_minutes": ttl_minutes, "platform": platform, "email": email}


def peek(data_dir: str, token: str) -> dict:
    row = _load(data_dir).get(token)
    if not row:
        return {"ok": False, "reason": "unknown"}
    if row.get("used"):
        return {"ok": False, "reason": "used"}
    if time.time() > row.get("expires", 0):
        return {"ok": False, "reason": "expired"}
    return {"ok": True, "row": row}


def redeem(data_dir: str, token: str, vault) -> dict:
    """Return the credentials once. The second call fails."""
    state = peek(data_dir, token)
    if not state.get("ok"):
        return state
    row = state["row"]
    rows = _load(data_dir)
    rows[token]["used"] = True
    rows[token]["used_at"] = time.time()
    _save(data_dir, rows)
    try:
        password = vault.fill_value(row["vault_name"])
    except Exception as exc:
        return {"ok": False, "reason": f"vault: {type(exc).__name__}"}
    return {"ok": True, "email": row.get("email", ""), "password": password,
            "platform": row.get("platform", ""), "vault_name": row["vault_name"]}
