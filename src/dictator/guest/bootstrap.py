"""bootstrap.sh: the per-boot Hermes configuration script (port of GuestScripts.bootstrap).

The container fetches it from the host proxy before every gateway start (docker/agent/harness-init).
It carries the per-boot Hermes API key, so it is generated per boot and never cached on disk.
The `hermes()` wrapper skips `config set` lines already applied to an unchanged config.yaml, so a warm
start only re-runs what changed (upstream's "configured" stamp trick).
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass, field

from ..core.config import HarnessConfig

GUEST_PROXY = "http://127.0.0.1:8080"
PLACEHOLDER_KEY = "vm-placeholder"
AGENT_PORT = 8642
CONFIGURED_STAMP = "$HOME/.harness/configured"

REQUIRED_TOOLSETS = ["vision", "delegation", "code_execution"]
REPLACED_TOOLSETS = {"memory"}
PARALLEL_AGENTS = 3
SKILL_NUDGE_INTERVAL = 40
COMPRESSION_THRESHOLD = "0.25"
TOOL_LISTING_TOKENS = 12000
TOOL_LISTING_PERCENT = 10
GUARD_HOOK_TIMEOUT = 210
LANES = ("harness-fast", "harness-deep")
DEFERRED_TOOLS = [
    "vision_analyze", "image_generate", "text_to_speech", "web_extract", "execute_code", "delegate_task", "patch",
    "skill_manage", "session_search", "todo_list", "process_manage", "cronjob_manage", "manage_connections",
    "computer_use", "browser_exec", "browser_cdp", "browser_dialog", "browser_vault", "drive_preview", "gui_tour",
    "desktop_preview", "annotate_preview", "manage_catalog", "show_tip", "desktop_project", "close_terminal",
    "set_theme", "read_terminal", "read_window_below", "focus_pane",
]
# Skills that only make sense in Telegram for macOS (screen edits, app themes) are not installed.
SKILLS = ["proactive-jobs", "follow-ups", "daily-brief", "inbox-audit", "sender-triage", "missions"]


@dataclass
class McpService:
    """One harness MCP server in the guest (ToolCatalog.services upstream)."""
    id: str
    timeout: int
    parallel: bool = False
    parallel_tools: list[str] = field(default_factory=list)

    def server_arguments(self) -> list[str]:
        args: list[str] = []
        if self.parallel_tools:
            args.append("parallel=" + ",".join(self.parallel_tools))
        elif self.parallel:
            args.append("parallel")
        if self.parallel_tools or not self.parallel:
            wait = max(10, self.timeout - 190)
            if self.id in ("telegram", "gmail", "googlecalendar"):
                args.append(f"wait={wait}")
        return args

    @property
    def runs_in_parallel(self) -> bool:
        return self.parallel or bool(self.parallel_tools)


# Order and values from docs/study/01-vm-guest.md §1.6.
SERVICES: list[McpService] = [
    McpService("telegram", 240, parallel_tools=[
        "read_messages", "get_messages", "message_context", "search_messages", "list_chats", "search_chats",
        "unread_count", "unread_chats", "chat_info", "chat_members", "read_comments", "list_folders", "list_topics",
        "list_contacts"]),
    McpService("mac", 240),
    McpService("secrets", 240),
    McpService("tasks", 330),
    McpService("widgets", 60),
    McpService("plugins", 700),
    McpService("macmcp", 330),
    McpService("harness", 330),
    McpService("memory", 220),
    McpService("web", 200, parallel=True),
    McpService("media", 300, parallel=True),
    McpService("gmail", 400, parallel_tools=["search", "read"]),
    McpService("googlecalendar", 400, parallel_tools=["calendar_list_calendars", "calendar_list_events",
                                                       "calendar_find_free_time"]),
    McpService("phone", (30 + 3) * 60),
    McpService("packs", 600, parallel_tools=["overview", "search", "read"]),   # skill packs (dictator.packs)
]


def toolsets(config: HarnessConfig) -> list[str]:
    chosen = [t for t in config.toolsets if t not in REPLACED_TOOLSETS and (t != "web" or config.internet)]
    extra = REQUIRED_TOOLSETS + (["web"] if config.internet else [])
    return chosen + [t for t in extra if t not in chosen]


def context_length(config: HarnessConfig) -> int:
    return 272_000 if config.provider == "chatgpt" else 200_000


def q(value: str) -> str:
    return shlex.quote(value)


def bootstrap_script(config: HarnessConfig, agent_api_key: str, *, services: list[str] | None = None,
                     guard_digests: tuple[str, str] | None = None) -> str:
    """`services`: ids of the MCP services the host serves (default: all). `guard_digests`: sha256 of the
    harness-guard plugin.yaml and __init__.py the host serves, to detect tampering as upstream does."""
    llm = GUEST_PROXY + "/llm/v1"
    ctx = context_length(config)
    ts = ", ".join(toolsets(config))
    lines = [
        "#!/bin/bash",
        "set -euo pipefail",
        f"applied={CONFIGURED_STAMP}",
        'confighash() { cat "$HOME/.hermes/config.yaml" 2>/dev/null | sha256sum | cut -c1-64; }',
        'reuse=0; if [ -f "$applied" ] && [ "$(head -n 1 "$applied")" = "$(confighash)" ]; then reuse=1; fi',
        'mkdir -p "$HOME/.harness"; : > "$applied.next"',
        "hermes() { local line; line=$(printf '%q ' \"$@\"); echo \"$line\" >> \"$applied.next\"; "
        "if [ \"$reuse\" = 1 ] && grep -Fxq -- \"$line\" \"$applied\"; then return 0; fi; "
        "\"$HOME/.local/bin/hermes\" \"$@\" >/dev/null; }",
        "hermes config set model.provider custom",
        f"hermes config set model.base_url {q(llm)}",
        f"hermes config set model.api_key {PLACEHOLDER_KEY}",
        f"hermes config set model.default {q(config.model)}",
    ]
    for aux in ("vision", "compression"):
        lines += [
            f"hermes config set auxiliary.{aux}.provider custom",
            f"hermes config set auxiliary.{aux}.base_url {q(llm)}",
            f"hermes config set auxiliary.{aux}.api_key {PLACEHOLDER_KEY}",
            f"hermes config set auxiliary.{aux}.model {q(config.model)}",
        ]
    lines += [
        f"hermes config set model.context_length {ctx}",
        f"hermes config set auxiliary.compression.context_length {ctx}",
        "hermes config set compression.enabled true",
        f"hermes config set compression.threshold {COMPRESSION_THRESHOLD}",
        f"hermes config set tools.tool_search.listing_max_tokens {TOOL_LISTING_TOKENS}",
        f"hermes config set tools.tool_search.defer {q('[' + ', '.join(DEFERRED_TOOLS) + ']')}",
        f"hermes config set tools.tool_search.threshold_pct {TOOL_LISTING_PERCENT}",
        'extra=""; [ -f /var/lib/harness/computer-use ] && extra="$extra, computer_use"; '
        '[ -f /var/lib/harness/browser-tool ] && extra="$extra, browser"; true',
        f'hermes config set platform_toolsets.api_server "[{ts}$extra]" || '
        f"hermes config set platform_toolsets.api_server {q('[' + ts + ']')}",
        f"hermes config set delegation.max_concurrent_children {PARALLEL_AGENTS} || true",
    ]
    for route in LANES:
        lines += [
            f"hermes config set platforms.api_server.extra.model_routes.{route}.model {route} || true",
            f"hermes config set platforms.api_server.extra.model_routes.{route}.provider custom || true",
            f"hermes config set platforms.api_server.extra.model_routes.{route}.base_url {q(llm)} || true",
            f"hermes config unset platforms.api_server.extra.model_routes.{route}.api_key || true",
            f"hermes config set model_overrides.custom.{route}.context_window {ctx} || true",
        ]
    chatgpt = config.provider == "chatgpt"
    lines += [
        f"hermes config set skills.creation_nudge_interval {SKILL_NUDGE_INTERVAL} || true",
        f"hermes config set agent.api_max_retries {1 if chatgpt else 3} || true",
        f"hermes config set agent.auto_recovery_cycles {0 if chatgpt else 5} || true",
        f'"$HOME/.local/bin/hermes" config set API_SERVER_KEY {q(agent_api_key)} >/dev/null',
        "hermes config set API_SERVER_HOST 127.0.0.1",
        f"hermes config set API_SERVER_PORT {AGENT_PORT}",
        f"hermes config set approvals.mode {'off' if config.autoApprove or getattr(config, 'bypassPermissions', False) else 'manual'}",
        "hermes config set memory.memory_enabled false",
        "hermes config set memory.user_profile_enabled false",
        "hermes tools disable memory || true",
        'mkdir -p "$HOME/.harness" "$HOME/.config/opencode" "$HOME/work" "$HOME/widgets"',
        f'fetch() {{ mkdir -p "$(dirname "$2")"; curl -fsS --max-time 10 {GUEST_PROXY}/harness/files/$1 '
        '-o "$2.tmp" && mv "$2.tmp" "$2"; }',
        'fetch repair_db.py "$HOME/.harness/repair_db.py" && '
        '(python3 "$HOME/.harness/repair_db.py" "$HOME/.hermes" 2>&1 | /usr/local/bin/harness-log) || true',
        'fetch repair_skills.py "$HOME/.harness/repair_skills.py" && '
        '(python3 "$HOME/.harness/repair_skills.py" "$HOME/.hermes/skills" 2>&1 | /usr/local/bin/harness-log) || true',
        'fetch harness_mcp.py "$HOME/.harness/harness_mcp.py"',
    ]
    for skill in SKILLS:
        path = f'"$HOME/.hermes/skills/harness/{skill}/SKILL.md"'
        lines.append(f"[ -f {path} ] || fetch skills/{skill}.md {path} || true")
    lines += [
        'fetch SOUL.md "$HOME/.hermes/SOUL.md"',
        'fetch ASSISTANT.md "$HOME/.harness/ASSISTANT.md"',
        'for marker in /var/lib/harness/addons/*; do [ -f "$marker" ] || continue; addon=${marker##*/}; '
        'fetch "addon-$addon.md" "$HOME/.harness/addon-$addon.md" && '
        'echo "Installed $addon: read ~/.harness/addon-$addon.md for this feature." >> "$HOME/.hermes/SOUL.md" || true; done',
        'fetch harness_widgets.py "$HOME/.harness/harness_widgets.py.new"',
        '[ -e "$HOME/.local/bin/python" ] || ln -s "$(command -v python3)" "$HOME/.local/bin/python" 2>/dev/null || true',
        'if [ -f "$HOME/.harness/harness_widgets.py.new" ] && cmp -s "$HOME/.harness/harness_widgets.py.new" '
        '"$HOME/.harness/harness_widgets.py" && pgrep -u "$(id -u)" -f harness_widgets.py >/dev/null; then '
        'rm -f "$HOME/.harness/harness_widgets.py.new"; else [ -f "$HOME/.harness/harness_widgets.py.new" ] && '
        'mv -f "$HOME/.harness/harness_widgets.py.new" "$HOME/.harness/harness_widgets.py"; '
        'pkill -u "$(id -u)" -f harness_widgets.py || true; setsid python3 "$HOME/.harness/harness_widgets.py" '
        '</dev/null >>"$HOME/.harness/widgets.log" 2>&1 & fi',
        'fetch opencode.json "$HOME/.config/opencode/opencode.json" || true',
        'fetch PLUGINS.md "$HOME/.harness/PLUGINS.md" || true',
        # Hermes plugins: context folding, the guard hook, and (internet on) web search through the host.
        'mkdir -p "$HOME/.hermes/plugins/harness-context" "$HOME/.hermes/plugins/harness-guard"',
        'fetch harness-context/plugin.yaml "$HOME/.hermes/plugins/harness-context/plugin.yaml"',
        'fetch harness-context/__init__.py "$HOME/.hermes/plugins/harness-context/__init__.py"',
        'mkdir -p "$HOME/.hermes/plugins/harness-activity"',
        'fetch harness-activity/plugin.yaml "$HOME/.hermes/plugins/harness-activity/plugin.yaml"',
        'fetch harness-activity/__init__.py "$HOME/.hermes/plugins/harness-activity/__init__.py"',
        'fetch harness-guard/plugin.yaml "$HOME/.hermes/plugins/harness-guard/plugin.yaml"',
        'fetch harness-guard/__init__.py "$HOME/.hermes/plugins/harness-guard/__init__.py"',
    ]
    if guard_digests:
        for digest, name in zip(guard_digests, ("plugin.yaml", "__init__.py"), strict=True):
            what = "manifest" if name == "plugin.yaml" else "code"
            lines.append(
                f"printf '%s  %s\\n' {q(digest)} \"$HOME/.hermes/plugins/harness-guard/{name}\" | sha256sum -c --status "
                f"|| echo 'bootstrap: the guard plugin {what} is not what Dictator sent' | /usr/local/bin/harness-log")
    lines.append(f'"$HOME/.local/bin/hermes" config set plugins.hook_callback_timeout {GUARD_HOOK_TIMEOUT} >/dev/null')
    if config.internet:
        lines += [
            'mkdir -p "$HOME/.hermes/plugins/harness-web"',
            'fetch harness-web/plugin.yaml "$HOME/.hermes/plugins/harness-web/plugin.yaml"',
            'fetch harness-web/__init__.py "$HOME/.hermes/plugins/harness-web/__init__.py"',
            f'"$HOME/.local/bin/hermes" config set plugins.enabled {q("[harness-web, harness-guard, harness-context, harness-activity]")} >/dev/null',
            "hermes config set web.backend harness",
        ]
    else:
        lines += [
            'rm -rf "$HOME/.hermes/plugins/harness-web"',
            f'"$HOME/.local/bin/hermes" config set plugins.enabled {q("[harness-guard, harness-context, harness-activity]")} >/dev/null',
            "hermes config unset web.backend 2>/dev/null || true",
        ]
    wanted = [s for s in SERVICES if services is None or s.id in services]
    for svc in wanted:
        args = ", ".join(f'"{a}"' for a in ["/home/hermes/.harness/harness_mcp.py", svc.id, *svc.server_arguments()])
        lines += [
            f"hermes config set mcp_servers.{svc.id}.command /usr/bin/python3",
            f"hermes config set mcp_servers.{svc.id}.args {q('[' + args + ']')}",
            f"hermes config set mcp_servers.{svc.id}.timeout {svc.timeout}",
            f"hermes config set mcp_servers.{svc.id}.supports_parallel_tool_calls {str(svc.runs_in_parallel).lower()}",
        ]
    for svc in SERVICES:
        if svc not in wanted:
            lines.append(f"hermes config unset mcp_servers.{svc.id} 2>/dev/null || true")
    lines += _vm_server_lines(config)
    lines += [
        f'(umask 077; curl -fsS --max-time 10 {GUEST_PROXY}/harness/secrets.env -o "$HOME/.harness/secrets.env") || true',
        '{ confighash; cat "$applied.next"; } > "$applied"',
        'rm -f "$applied.next"',
        f"echo {q(f'bootstrap: hermes configured for {config.model} via the host proxy')} | /usr/local/bin/harness-log",
    ]
    return "\n".join(lines) + "\n"


def _vm_server_lines(config: HarnessConfig) -> list[str]:
    """User MCP servers inside the guest (config.vmServers), launched with only their named secrets."""
    out: list[str] = []
    launcher = ('set -a; f="$HOME/.harness/secrets.env"; if [ -n "${HARNESS_SECRETS:-}" ]; then '
                'for n in $HARNESS_SECRETS; do eval "$(grep -E "^export $n=" "$f" || true)"; done; '
                'else [ -f "$f" ] && . "$f"; fi; set +a; exec "$@"')
    for server in config.vmServers:
        sid = str(server.get("id", ""))
        if not sid or "__" in sid or not sid.replace("-", "").replace("_", "").isalnum() or len(sid) > 32:
            continue
        cmd = [str(server.get("command", ""))] + [str(a) for a in server.get("args", [])]
        secrets = " ".join(str(s) for s in server.get("secrets", []))
        prefix = [f"HARNESS_SECRETS={secrets}"] if secrets else []
        args = ["-c", launcher, f"mcp-{sid}", *cmd]
        import json

        out += [
            f"hermes config set mcp_servers.{sid}.command {q('/usr/bin/env' if prefix else '/bin/bash')}",
            f"hermes config set mcp_servers.{sid}.args {q(json.dumps(prefix + (['/bin/bash'] if prefix else []) + args))}",
            f"hermes config set mcp_servers.{sid}.timeout 120",
        ]
    for sid in config.retiredVMServers:
        out.append(f"hermes config unset mcp_servers.{sid} 2>/dev/null || true")
    return out
