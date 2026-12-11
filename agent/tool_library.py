"""Tools Sand builds for itself and reuses."""
from __future__ import annotations

import json
import os


def _dirty() -> None:
    try:
        from . import sync
        sync.mark_dirty()
    except Exception:
        pass
import re
import subprocess
import sys

from .memory import Memory

TEMPLATE = '''#!/usr/bin/env python3
"""{description}

Usage: echo '{{"arg": "value"}}' | python3 {filename}
Prints JSON to stdout.
"""
import json
import sys


def main() -> None:
    args = json.loads(sys.stdin.read() or "{{}}")
{body}


if __name__ == "__main__":
    main()
'''


class ToolLibrary:
    def __init__(self, memory: Memory, base_dir: str):
        self.memory = memory
        self.dir = os.path.join(base_dir, "tools_lib")
        os.makedirs(self.dir, exist_ok=True)

    def list_tools(self) -> list:
        return self.memory.tools()

    def create(self, name: str, description: str, body: str) -> dict:
        _dirty()
        if not re.match(r"^[a-z][a-z0-9_]{2,40}$", name or ""):
            return {"error": "اسم الأداة لازم حروف إنجليزي صغيرة وأرقام و _" }
        filename = f"{name}.py"
        path = os.path.join(self.dir, filename)
        code = TEMPLATE.format(description=description.replace('"""', "'''"), filename=filename,
                               body=body.rstrip() or "    print(json.dumps({'ok': True}))")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(code)
        os.chmod(path, 0o755)
        check = subprocess.run([sys.executable, "-c", f"import ast;ast.parse(open({path!r}).read())"],
                               capture_output=True, text=True)
        if check.returncode != 0:
            os.remove(path)
            return {"error": "الكود فيه خطأ", "detail": check.stderr[-500:]}
        meta = self.memory.register_tool(name, description, path)
        return {"created": name, "path": path, "description": description, "meta": meta}

    def run(self, name: str, args: dict | None = None, timeout: int = 120) -> dict:
        path = os.path.join(self.dir, f"{name}.py")
        if not os.path.exists(path):
            return {"error": f"مفيش أداة اسمها {name}"}
        proc = subprocess.run([sys.executable, path], input=json.dumps(args or {}),
                              capture_output=True, text=True, timeout=timeout)
        self.memory.note_tool_use(name)
        try:
            out = json.loads(proc.stdout)
        except json.JSONDecodeError:
            out = {"stdout": proc.stdout[-3000:]}
        out["exit_code"] = proc.returncode
        if proc.stderr.strip():
            out["stderr"] = proc.stderr[-1500:]
        return out
