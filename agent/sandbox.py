"""A directory jail for everything the agent reads, writes and runs."""
from __future__ import annotations

import os
import re
import shutil


class SandboxError(Exception):
    pass


_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def safe_key(raw: str) -> str:
    key = _SAFE.sub("_", str(raw)).strip("._") or "default"
    return key[:64]


class Sandbox:
    """Confines all file paths to one directory per chat."""

    def __init__(self, root: str, key: str = "default"):
        self.base = os.path.realpath(os.path.join(root, safe_key(key)))
        os.makedirs(self.base, exist_ok=True)
        self.logs = os.path.join(self.base, "logs")
        os.makedirs(self.logs, exist_ok=True)

    def resolve(self, path: str, must_exist: bool = False) -> str:
        if path is None:
            path = "."
        path = str(path).strip().replace("\\", "/")
        if path.startswith("sandbox/"):
            path = path[len("sandbox/"):]
        candidate = path if os.path.isabs(path) else os.path.join(self.base, path)
        real = os.path.realpath(candidate)
        if real != self.base and not real.startswith(self.base + os.sep):
            raise SandboxError(f"path outside the sandbox: {path}")
        if must_exist and not os.path.exists(real):
            raise SandboxError(f"no such file: {path}")
        return real

    def rel(self, real_path: str) -> str:
        return os.path.relpath(real_path, self.base).replace(os.sep, "/")

    def write_text(self, path: str, content: str) -> dict:
        real = self.resolve(path)
        parent = os.path.dirname(real)
        os.makedirs(parent, exist_ok=True)
        with open(real, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content if content is not None else "")
        return {"path": self.rel(real), "bytes": os.path.getsize(real)}

    def read_text(self, path: str, max_chars: int = 20000) -> dict:
        real = self.resolve(path, must_exist=True)
        if os.path.isdir(real):
            raise SandboxError(f"{path} is a directory; use fs_list")
        with open(real, "rb") as fh:
            raw = fh.read(4_000_000)
        text = raw.decode("utf-8", errors="replace")
        return {"path": self.rel(real), "bytes": len(raw), "text": text[:max_chars],
                "truncated": len(text) > max_chars}

    def list_dir(self, path: str = ".") -> dict:
        real = self.resolve(path, must_exist=True)
        if not os.path.isdir(real):
            st = os.stat(real)
            return {"path": self.rel(real), "entries": [{"name": os.path.basename(real), "bytes": st.st_size}]}
        entries = []
        for name in sorted(os.listdir(real)):
            if name == "logs":
                continue
            full = os.path.join(real, name)
            entries.append({"name": name + ("/" if os.path.isdir(full) else ""),
                            "bytes": 0 if os.path.isdir(full) else os.path.getsize(full)})
        return {"path": self.rel(real), "entries": entries[:200]}

    def delete(self, path: str) -> dict:
        real = self.resolve(path, must_exist=True)
        if real == self.base:
            raise SandboxError("refusing to delete the sandbox root")
        if os.path.isdir(real):
            shutil.rmtree(real)
        else:
            os.remove(real)
        return {"deleted": self.rel(real)}
