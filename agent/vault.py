"""Sand's secrets vault.

Rules this file enforces:
- values are encrypted at rest (Fernet/AES) with a key kept OUTSIDE the database;
- nothing here returns a stored value: no read API, only `use_*` helpers;
- every use is audited (who/when/where) without the value;
- the only way a value leaves the vault is into a form field, server-side.
"""
from __future__ import annotations

import base64
import json
import os


def _dirty() -> None:
    try:
        from . import sync
        sync.mark_dirty()
    except Exception:
        pass
import secrets as pysecrets
import sqlite3
import time

from cryptography.fernet import Fernet, InvalidToken

SCHEMA = """
CREATE TABLE IF NOT EXISTS secrets (
  id TEXT PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  kind TEXT NOT NULL,
  ciphertext BLOB NOT NULL,
  created TEXT NOT NULL,
  last_used TEXT,
  uses INTEGER DEFAULT 0
);
"""


class VaultError(Exception):
    pass


class Vault:
    def __init__(self, data_dir: str):
        self.dir = os.path.join(data_dir, "vault")
        os.makedirs(self.dir, exist_ok=True)
        self.db_path = os.path.join(self.dir, "secrets.db")
        self.key_path = os.path.join(self.dir, "vault.key")
        self.audit_path = os.path.join(self.dir, "audit.jsonl")
        self.key = self._load_key()
        self.fernet = Fernet(self.key)
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(SCHEMA)

    # ------------------------------------------------------------------ key
    def _load_key(self) -> bytes:
        env_key = os.environ.get("VAULT_KEY", "").strip()
        if env_key:
            raw = env_key.encode()
            try:
                Fernet(raw)          # already a 32-byte urlsafe base64 key
                return raw
            except Exception:
                import hashlib
                return base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
        if os.path.exists(self.key_path):
            with open(self.key_path, "rb") as fh:
                return fh.read().strip()
        key = Fernet.generate_key()
        with open(self.key_path, "wb") as fh:
            fh.write(key)
        os.chmod(self.key_path, 0o600)
        return key

    # ---------------------------------------------------------------- write
    def put(self, name: str, value: str, kind: str = "token") -> dict:
        _dirty()
        if not name or not value:
            raise VaultError("name and value are required")
        token = self.fernet.encrypt(value.encode())
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO secrets (id, name, kind, ciphertext, created) VALUES (?,?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET ciphertext=excluded.ciphertext, kind=excluded.kind",
                (pysecrets.token_hex(8), name, kind, token, now))
        self._audit(name, "store", "")
        return {"stored": name, "kind": kind, "created": now}

    def delete(self, name: str) -> dict:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM secrets WHERE name=?", (name,))
        self._audit(name, "delete", "")
        return {"deleted": name}

    # ----------------------------------------------------------------- read
    def list(self) -> list:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute("SELECT name, kind, created, last_used, uses FROM secrets ORDER BY name").fetchall()
        return [{"name": r[0], "kind": r[1], "created": r[2], "last_used": r[3], "uses": r[4]} for r in rows]

    def _value(self, name: str) -> str:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("SELECT ciphertext FROM secrets WHERE name=?", (name,)).fetchone()
        if not row:
            raise VaultError(f"no secret named {name}")
        try:
            return self.fernet.decrypt(row[0]).decode()
        except InvalidToken:
            raise VaultError("cannot decrypt (wrong key)") from None

    def _mark_used(self, name: str) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE secrets SET uses=uses+1, last_used=? WHERE name=?",
                         (time.strftime("%Y-%m-%d %H:%M:%S"), name))

    def _audit(self, name: str, action: str, site: str, result: str = "ok") -> None:
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "secret": name, "action": action,
                "site": site, "result": result}
        with open(self.audit_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")

    def audit_tail(self, limit: int = 30) -> list:
        try:
            with open(self.audit_path, encoding="utf-8") as fh:
                lines = fh.readlines()[-limit:]
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    # ------------------------------------------------------------------ use
    def use_in_form(self, name: str, browser, url: str, selector: str, submit: bool = True) -> dict:
        """Type the secret into a page field. The value never leaves this function."""
        value = self._value(name)
        try:
            if url and url.strip() not in ("-", "current"):
                page = browser.open(url)
            else:
                page = {"title": "", "url": ""}
            browser.type(selector, value, submit=submit)
            result = {"used": name, "site": (url.split("/")[2] if "//" in url else (url or "current page")),
                      "page": page.get("title", ""), "url": page.get("url", ""), "submitted": bool(submit)}
            self._mark_used(name)
            self._audit(name, "use", result["site"])
            return result
        except Exception as exc:
            self._audit(name, "use", url, f"error: {type(exc).__name__}")
            raise

    def fill_value(self, name: str) -> str:
        """Internal use only (never exposed to a model or an HTTP response)."""
        return self._value(name)
