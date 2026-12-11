"""dictator: the setup tool for users and their AI agents (port of DictatorTool/DictatorSetup; docs/study/07 §4).

  dictator guide                       the playbook an AI agent follows to set Dictator up
  dictator status [--json]             is the app running, what phase
  dictator doctor [--json]             every setup step: done, or what's missing and who must do it
  dictator launch                      start the app and wait until it answers (60 s)
  dictator setup provision             prepare/start the agent
  dictator setup provider --provider P [--model M] --api-key-stdin
  dictator setup chatgpt               start the ChatGPT sign-in (the user signs in)
  dictator setup open microphone|notifications|startup|sound|power|speech
  dictator setup preferences [--launch-at-login on|off] [--keep-awake on|off] [--auto-update-agent on|off]
  dictator mcp                         the same steps as MCP tools over stdio

It uses the setup scope only: it can't read or send messages, act in Telegram, loosen any rule or change a
provider once one is set up. Exit codes: 0 ok, 1 error, 2 bad usage, 3 refused, 4 app not running.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from .client import ApiClient, NotRunning

GUIDE = """Dictator for Windows setup playbook (for AI agents)

1. `dictator doctor --json` - read every step. Do the steps whose `who` is "agent"; tell the user exactly what
   to do for steps whose `who` is "user" (Telegram sign-in, bot pairing, microphone permission, Docker Desktop).
2. If the app isn't running: `dictator launch`.
3. Model: ask the user which provider and key to use. Pass the key on stdin:
   `echo <key> | dictator setup provider --provider openrouter --api-key-stdin`. Never print, log or store it.
   For a ChatGPT plan: `dictator setup chatgpt`. It prints a code and opens auth.openai.com/codex/device;
   the user enters the code and approves there, and Dictator switches to ChatGPT by itself.
4. `dictator setup provision` - installs Hermes (native) or builds the images (docker); takes 5-10 minutes the
   first time. Poll `dictator doctor --json` every 30 s until `agent` is done.
5. Telegram: the user signs in on the Telegram page of the app (phone, code, 2FA password typed by them).
6. Never: turn security settings looser, approve confirmations, type passwords or codes, change a provider
   that is already set up, or install anything that isn't a built-in plugin.
"""


def _out(obj, as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, indent=2, ensure_ascii=False))
    elif isinstance(obj, dict) and "steps" in obj:
        for s in obj["steps"]:
            mark = "✓" if s["done"] else "·"
            who = "" if s["done"] else f"  [{s['who']}]"
            print(f" {mark} {s['title']}{who}" + (f" - {s['detail']}" if s.get("detail") else ""))
        print(f"phase: {obj.get('phase')} - {obj.get('detail', '')}")
    else:
        print(json.dumps(obj, ensure_ascii=False))


def _api() -> ApiClient:
    return ApiClient(scope="setup")


def cmd(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="dictator")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("guide")
    for name in ("status", "doctor"):
        sp = sub.add_parser(name)
        sp.add_argument("--json", action="store_true")
    sub.add_parser("launch")
    sub.add_parser("mcp")
    setup = sub.add_parser("setup")
    ssub = setup.add_subparsers(dest="step", required=True)
    ssub.add_parser("provision")
    ssub.add_parser("chatgpt")
    pv = ssub.add_parser("provider")
    pv.add_argument("--provider", required=True)
    pv.add_argument("--model")
    pv.add_argument("--api-key-stdin", action="store_true")
    op = ssub.add_parser("open")
    op.add_argument("page")
    pr = ssub.add_parser("preferences")
    for flag in ("--launch-at-login", "--keep-awake", "--auto-update-agent"):
        pr.add_argument(flag, choices=["on", "off"])
    a = p.parse_args(argv)

    if a.cmd == "guide":
        print(GUIDE)
        return 0
    if a.cmd == "mcp":
        from .dictator_mcp import serve

        return serve()
    if a.cmd == "launch":
        from ..app.setup import launch_app

        try:
            _api().get("/v1/status")
            print("Dictator is already running")
            return 0
        except NotRunning:
            launch_app()
        for _ in range(60):
            time.sleep(1)
            try:
                _api().get("/v1/status")
                print("Dictator is running")
                return 0
            except NotRunning:
                continue
        print("Dictator did not start within 60 s", file=sys.stderr)
        return 1
    api = _api()
    if a.cmd == "status":
        _out(api.get("/v1/status"), a.json)
        return 0
    if a.cmd == "doctor":
        _out(api.get("/v1/setup"), a.json)
        return 0
    body: dict = {}
    if a.step == "provider":
        body = {"provider": a.provider, "model": a.model}
        if a.api_key_stdin:
            body["apiKey"] = sys.stdin.readline().strip()
    elif a.step == "open":
        body = {"page": a.page}
    elif a.step == "preferences":
        names = {"launch_at_login": "launchAtLogin", "keep_awake": "keepAwake", "auto_update_agent": "autoUpdateAgent"}
        body = {names[k]: v == "on" for k, v in vars(a).items() if k in names and v}
    res = api.post(f"/v1/setup/{a.step}", body)
    _out(res, True)
    if "error" in res:
        return 3 if "already" in res["error"] or "refused" in res["error"] else 1
    return 0


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32" and not sys.stdout.isatty() and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    from ..core.tls import use_system_certs

    use_system_certs()
    try:
        return cmd(sys.argv[1:] if argv is None else argv)
    except NotRunning:
        print("Dictator is not running. Run `dictator launch`.", file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
