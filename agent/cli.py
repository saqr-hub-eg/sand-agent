"""Command line entry points.

  python3 -m agent.cli run "المهمة" [--provider pollinations] [--chat demo]
  python3 -m agent.cli llm-test [--provider gemini]
  python3 -m agent.cli selftest
  python3 -m agent.cli serve            # Telegram bot + health server
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from .config import Config
from .llm import LLMError, make_llm, probe
from .loop import AgentLoop
from .memory import Memory
from .sandbox import Sandbox
from .tools import ToolContext


def _ctx(cfg: Config, chat: str, llm=None) -> ToolContext:
    return ToolContext(sandbox=Sandbox(cfg.sandbox_root, chat), allow_shell=cfg.allow_shell,
                       allow_browser=cfg.allow_browser, tool_timeout=cfg.tool_timeout,
                       memory=Memory(cfg.data_dir), llm=llm)


def cmd_run(args) -> int:
    cfg = Config.from_env(args.env_file)
    if args.provider:
        cfg.llm_provider = args.provider
    if args.model:
        cfg.llm_model = args.model
    if args.max_steps:
        cfg.max_steps = args.max_steps
    if args.base_url:
        cfg.llm_base_url = args.base_url
    llm = make_llm(cfg)
    ctx = _ctx(cfg, args.chat, llm)
    loop = AgentLoop(llm, ctx, max_steps=cfg.max_steps,
                     max_observation_chars=cfg.max_observation_chars,
                     on_step=(lambda rec: print(f"[{rec.get('n')}] {rec.get('tool') or 'final'} "
                                                f"{'ok' if rec.get('ok', True) else 'ERR'} {rec.get('ms')}ms",
                                                file=sys.stderr)),
                     task_label=args.label)
    try:
        result = loop.run(args.task)
    finally:
        ctx.close()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["final"])
        print(f"\n-- steps: {len(result['steps'])}, {result['seconds']}s, trace: {result['trace_path']}")
        for art in result["artifacts"]:
            print(f"-- artifact: {art['path']} ({art['kind']})")
    return 0 if result["ok"] else 2


def cmd_llm_test(args) -> int:
    cfg = Config.from_env(args.env_file)
    if args.provider:
        cfg.llm_provider = args.provider
    if args.model:
        cfg.llm_model = args.model
    if args.base_url:
        cfg.llm_base_url = args.base_url
    try:
        info = probe(make_llm(cfg))
    except LLMError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **info}, ensure_ascii=False))
    return 0


def _last_port(checks: list) -> int:
    for check in reversed(checks):
        if check["tool"] == "web_serve" and check["ok"]:
            import json as _json
            import re as _re
            m = _re.search(r'"port":\s*(\d+)', check["preview"])
            if m:
                return int(m.group(1))
    return 0


def cmd_selftest(args) -> int:
    """Exercise every tool with no model in the loop."""
    cfg = Config.from_env(args.env_file)
    ctx = _ctx(cfg, "selftest")
    from .tools import call_tool
    checks = []
    def run(name, **kw):
        started = time.time()
        res = call_tool(ctx, name, kw)
        ok = "error" not in res
        checks.append({"tool": name, "ok": ok, "ms": int((time.time() - started) * 1000),
                       "preview": json.dumps(res, ensure_ascii=False)[:180]})
        return res
    run("fs_write", path="selftest/hello.txt", content="مرحبا من الوكيل\n")
    run("fs_read", path="selftest/hello.txt")
    run("fs_list", path="selftest")
    run("shell_run", command="python3 -c \"print(6*7)\"")
    run("web_search", query="free llm api free tier", max_results=3)
    run("web_fetch", url="https://example.com", max_chars=500)
    run("browser_open", url="https://example.com")
    run("browser_extract", max_chars=300)
    run("browser_screenshot", path="selftest/shot.png")
    run("download_file", url="https://example.com/index.html", path="selftest/downloaded.html")
    run("web_serve", path="selftest")
    served = run("browser_open", url="http://127.0.0.1:" + str(_last_port(checks)) + "/")
    run("browser_eval", expression="document.title")
    run("browser_screenshot", path="selftest/local_shot.png")
    ctx.close()
    print(json.dumps({"checks": checks}, ensure_ascii=False, indent=2))
    return 0 if all(c["ok"] for c in checks) else 1


def cmd_serve(args) -> int:
    cfg = Config.from_env(args.env_file)
    from .server import serve
    return serve(cfg)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agent")
    parser.add_argument("--env-file", default="")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run")
    p_run.add_argument("task")
    p_run.add_argument("--chat", default="demo")
    p_run.add_argument("--provider", default="")
    p_run.add_argument("--model", default="")
    p_run.add_argument("--base-url", default="")
    p_run.add_argument("--max-steps", type=int, default=0)
    p_run.add_argument("--label", default="task")
    p_run.add_argument("--json", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_llm = sub.add_parser("llm-test")
    p_llm.add_argument("--provider", default="")
    p_llm.add_argument("--model", default="")
    p_llm.add_argument("--base-url", default="")
    p_llm.set_defaults(func=cmd_llm_test)

    p_self = sub.add_parser("selftest")
    p_self.set_defaults(func=cmd_selftest)

    p_serve = sub.add_parser("serve")
    p_serve.set_defaults(func=cmd_serve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
