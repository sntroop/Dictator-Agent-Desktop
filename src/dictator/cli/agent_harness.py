"""agent-harness: the developer CLI (port of Sources/AgentHarness/main.swift; docs/study/07 §4).

  agent-harness run [--mode native|docker]   run headless (Ctrl-C stops); approvals that need a UI are declined
  agent-harness status                        status of the running app (or of the config when it isn't running)
  agent-harness ask <chat> <text...>          one turn through the client API, streamed
  agent-harness start|stop|restart|reset      agent lifecycle in the running app
  agent-harness provision                     install Hermes (native) or build the images (docker)
  agent-harness journal [-n N]                last journal lines
  agent-harness config show | set <key> <value>
  agent-harness secret set llm                read the model key from stdin into DPAPI storage
  agent-harness secret env list|set NAME|remove NAME
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from ..core.paths import Paths
from .client import ApiClient, NotRunning

LOOSENING = {"internet": "true", "autoApprove": "true", "lockdown": "false"}


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def cmd_run(args) -> int:
    from ..app.wiring import build_harness

    async def main() -> None:
        harness = build_harness(mode=args.mode, headless=True)
        await harness.start()
        runtime = harness.components.get("runtime")
        if runtime is not None:
            await runtime.start()
        print(f"Dictator {harness.status.phase}: {harness.status.detail}  (Ctrl-C to stop)", flush=True)
        try:
            await asyncio.Event().wait()
        finally:
            if runtime is not None:
                await runtime.stop()
            await harness.stop()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    return 0


def cmd_status(args) -> int:
    try:
        _print(ApiClient().get("/v1/status"))
    except NotRunning:
        from ..core.config import ConfigStore

        cfg = ConfigStore(Paths.default()).load()
        _print({"running": False, "mode": cfg.runMode, "model": cfg.model, "provider": cfg.provider})
    return 0


def cmd_ask(args) -> int:
    api = ApiClient()
    for line in api.stream("/v1/message", {"chat": args.chat, "text": " ".join(args.text), "stream": True}):
        if "delta" in line:
            print(line["delta"], end="", flush=True)
        elif "progress" in line and line["progress"].get("type") == "tool":
            p = line["progress"]
            print(f"\n  {p.get('emoji', '')} {p.get('label') or p.get('tool')} [{p.get('status')}]", file=sys.stderr)
        elif "error" in line:
            print(f"\nerror: {line['error']}", file=sys.stderr)
            return 1
        elif "reply" in line:
            print()
    return 0


def cmd_desktop(args) -> int:
    body = {"chat": getattr(args, "chat", ""), "text": " ".join(getattr(args, "text", [])),
            "account": getattr(args, "account", None)}
    result = ApiClient().post(f"/v1/desktop/{args.cmd}", body)
    _print(result)
    return int("error" in result)


def cmd_lifecycle(args) -> int:
    _print(ApiClient().post(f"/v1/agent/{args.cmd}"))
    return 0


def cmd_provision(args) -> int:
    from ..app.wiring import build_harness

    async def main() -> None:
        harness = build_harness(mode=args.mode, headless=True)
        harness.on_status(lambda s: print(f"[{s.phase}] {s.detail}", flush=True))
        runtime = harness.components["runtime"]
        await runtime.install()

    asyncio.run(main())
    return 0


def cmd_journal(args) -> int:
    try:
        lines = ApiClient().get("/v1/journal", lines=args.n)["lines"]
    except NotRunning:
        from ..core.journal import Journal

        lines = Journal(Paths.default().journal).tail(args.n)
    print("\n".join(lines))
    return 0


def cmd_config(args) -> int:
    from ..core.config import ConfigStore, HarnessConfig

    store = ConfigStore(Paths.default())
    cfg = store.load()
    if args.action == "show":
        _print(cfg.to_json())
        return 0
    key, raw = args.key, args.value
    if key not in HarnessConfig.field_names():
        print(f"unknown setting {key}", file=sys.stderr)
        return 2
    if key in LOOSENING and raw.lower() == LOOSENING[key]:
        print(f"{key}: loosening a safety setting must be approved in the Dictator app (Settings).", file=sys.stderr)
        return 3
    current = getattr(cfg, key)
    value: object
    if isinstance(current, bool):
        value = raw.lower() in ("1", "true", "on", "yes")
    elif isinstance(current, int):
        value = int(raw)
    elif isinstance(current, list):
        value = [s.strip() for s in raw.split(",") if s.strip()]
    else:
        value = raw
    store.set(**{key: value})
    print(f"{key} = {value!r}")
    return 0


def cmd_secret(args) -> int:
    from ..core.secrets import SecretStore

    store = SecretStore(Paths.default().ensure().secrets)
    if args.kind == "set" and args.name == "llm":
        value = sys.stdin.readline().strip()
        if not value:
            print("no key on stdin", file=sys.stderr)
            return 2
        # the configured provider's own key; the shared `llm` only when there is no key-using provider yet
        # (the proxy then gives it to the provider it is set up for, never to another vendor or a custom endpoint)
        from ..core.config import ConfigStore
        from ..proxy.providers import PROVIDERS, key_account, provider

        try:
            p = provider(ConfigStore(Paths.default()).load().provider)
        except Exception:  # noqa: BLE001 - no config yet
            p = None
        name = "llm"
        if p is not None and p.id in PROVIDERS and not (p.sign_in or p.is_local or p.is_custom):
            name = key_account(p.id)
        store.set(name, value)
        print(f"model key saved for {p.title if name != 'llm' and p is not None else 'the next provider set up'}")
        return 0
    if args.kind == "env":
        if args.name == "list":
            print("\n".join(store.env_names()))
        elif args.name == "set" and args.extra:
            store.set("env:" + args.extra, sys.stdin.readline().rstrip("\r\n"))
            print(f"{args.extra} saved")
        elif args.name == "remove" and args.extra:
            print("removed" if store.delete("env:" + args.extra) else "not found")
        else:
            return 2
        return 0
    return 2


def main(argv: list[str] | None = None) -> int:
    from ..core.tls import use_system_certs

    use_system_certs()
    p = argparse.ArgumentParser(prog="agent-harness", description="Dictator for Windows developer CLI")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--mode", choices=["native", "docker"])
    r.set_defaults(fn=cmd_run)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    from . import evals

    ev = sub.add_parser("eval", help="Compare synthetic cases on the configured model with the previous run")
    ev.add_argument("--suite", choices=tuple(evals.SUITES), default="default")
    ev.add_argument("--case", choices=tuple(evals.CASES))
    ev.add_argument("--list", action="store_true")
    ev.add_argument("--json", action="store_true")
    ev.set_defaults(fn=evals.command)
    a = sub.add_parser("ask")
    a.add_argument("chat")
    a.add_argument("text", nargs="+")
    a.set_defaults(fn=cmd_ask)
    op = sub.add_parser("open", help="Open a Dictator conversation from a Windows shortcut")
    op.add_argument("chat", nargs="?", default="")
    op.set_defaults(fn=cmd_desktop)
    draft = sub.add_parser("draft", help="Append to an editable desktop draft")
    draft.add_argument("text", nargs="+")
    draft.add_argument("--chat", default="")
    draft.set_defaults(fn=cmd_desktop)
    unread = sub.add_parser("unread", help="Read Telegram unread counts for a connected account")
    unread.add_argument("--account")
    unread.set_defaults(fn=cmd_desktop)
    for name in ("start", "stop", "restart", "reset"):
        sub.add_parser(name).set_defaults(fn=cmd_lifecycle)
    pv = sub.add_parser("provision")
    pv.add_argument("--mode", choices=["native", "docker"])
    pv.set_defaults(fn=cmd_provision)
    j = sub.add_parser("journal")
    j.add_argument("-n", type=int, default=100)
    j.set_defaults(fn=cmd_journal)
    c = sub.add_parser("config")
    c.add_argument("action", choices=["show", "set"])
    c.add_argument("key", nargs="?")
    c.add_argument("value", nargs="?")
    c.set_defaults(fn=cmd_config)
    s = sub.add_parser("secret")
    s.add_argument("kind", choices=["set", "env"])
    s.add_argument("name")
    s.add_argument("extra", nargs="?")
    s.set_defaults(fn=cmd_secret)
    args = p.parse_args(argv)
    if args.cmd == "config" and args.action == "set" and (not args.key or args.value is None):
        p.error("config set needs <key> <value>")
    try:
        return args.fn(args)
    except NotRunning as e:
        print(f"{e}. Start the Dictator app first.", file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
