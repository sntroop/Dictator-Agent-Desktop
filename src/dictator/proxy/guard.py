"""InjectionGuard: taint tracking for the agent's sessions (port of InjectionGuard.swift; study 02 §3.5).

Not prompt pattern matching: each session has an Exposure. A session that has read *private* data and
text written by *others* is tainted ("lethal trifecta"); from then on, outbound or lasting changes
(opening new web addresses, persisting tools, persist built-ins) need the user's approval.

Windows "native" run mode: Hermes runs on the real PC, so there is no IntegrityWatch to undo what a
tainted turn changed. There the `run` class of built-ins (terminal, execute_code, write_file, patch, ...)
also asks in strict sessions, and any built-in that touches Dictator's own folder (keys, settings, the
guard plugin) asks always. Private paths include the Windows equivalents (~/.ssh, browser profiles,
Credential folders, Dictator's data folder).

The approval engine (`answer`) is asyncio; `ask` is an async callable returning True/False/None
(None = unanswered). `dictator.proxy.install` wires it to `harness.approvals.confirm`.
"""
# ruff: noqa: BLE001 - a broken store, desk or hook must never take the proxy down
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import ntpath
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .l10n import tr

UNATTRIBUTED = "unattributed-call"
LIFETIME = 6 * 3600.0
SAID_LIMIT = 4000
LINK_LIMIT = 3000
SCAN_LIMIT = 400_000
TELEGRAM_SAID_LIMIT = 2000
DECISION_LIFETIME = 600.0
DECLINE_LIFETIME = 15.0
UNANSWERED_LIFETIME = 60.0
SILENCE_LIFETIME = 600.0
BUILTIN_DECLINE_LIFETIME = 600.0
DELEGATION_LINGER = 900.0
SAVED_SET_LIFETIME = 3600.0
OUTSIDE_WINDOW = 900.0
UNINDEXED_LIFETIME = 1800.0
GUARD_RECORD_LIFETIME = 600.0
HOST_ONLY_PARAMETERS = ("_tainted", "_said", "_source", "_host", "_redirect")

OUTSIDE_TOOLS = {"web": {"web_search", "web_fetch", "web_download"},
                 "media": {"analyze_image", "analyze_video", "transcribe_audio"},
                 "tasks": {"ask_agent", "ask_agents", "list_background_tasks", "mission_get"}}
PRIVATE_OUTSIDE_TOOLS = {"tasks": {"get_monitor_dashboard"}, "gmail": {"search", "read"}, "phone": {"transcript", "status"},
                         "googlecalendar": {"calendar_list_calendars", "calendar_list_events", "calendar_find_free_time"},
                         "macmcp": {"call_mac_tool", "get_mac_file", "claude_code", "claude_code_status"},
                         "widgets": {"list_desktop_widgets", "read_desktop_widget"},
                         "harness": {"recent_log", "current_chat_project", "read_chat_cards", "list_prompt_shortcuts",
                                     "recent_desktop_visits"}}
PRIVATE_TOOLS: dict[str, set[str]] = {"memory": {"recall"}, "secrets": set()}
OTHERS_ALLOWED: dict[str, set[str] | None] = {
    "telegram": None, "memory": {"recall"},
    "tasks": {"publish_monitor_rows", "list_background_tasks", "list_automations", "list_hooks", "list_timers", "list_agents", "list_groups",
              "mission_get", "mission_list"},
    "harness": {"status", "list_models", "telegram_permissions"}, "media": None}
# A watch the user set to act (contracts.ActingWatches), while one of its runs is in progress, may on top of what
# other message-started sessions use drive Chrome on the PC, narrowly: open only the links posted in that run's
# messages (not pages on this PC), click and wait on those pages, read them, switch or close tabs. No typing, file
# names, uploads, scripts, web tools or other servers, so it can't carry what it read anywhere; what Chrome downloads
# is what the Telegram gate lets it send back. Never: PC scripts or files, Dictator's settings, secrets, plugins,
# mail, phone, new automations or memory writes.
ACTING_ALLOWED: dict[str, set[str] | None] = {"macmcp": {"list_mac_tools", "call_mac_tool"}}
ACTING_BROWSER = "chrome"           # contracts.BROWSER_SERVER
ACTING_BROWSER_TOOLS: dict[str, frozenset[str]] = {      # Playwright MCP tool -> the arguments it may get
    "browser_navigate": frozenset({"url"}),
    "browser_navigate_back": frozenset(),
    "browser_click": frozenset({"element", "target", "ref", "doubleClick", "button", "modifiers"}),
    "browser_wait_for": frozenset({"time", "text", "textGone"}),
    "browser_snapshot": frozenset({"target", "depth", "boxes"}),
    "browser_tabs": frozenset({"action", "index"}),
    "browser_handle_dialog": frozenset({"accept"}),
}
ACTING_TABS = {"list", "select", "close"}
AGENT_ARGUMENTS = {"_teleharness", "_agent"}       # stripped before the call reaches the server (winctl)
PERSISTING_TOOLS = {
    "memory": {"remember", "update_memory", "forget"},
    "tasks": {"create_hook", "update_hook", "watch_chat", "schedule_task", "set_timer", "update_automation",
              "mission_create", "mission_update", "create_agent", "update_agent", "add_agent_to_chat", "create_group",
              "update_group", "start_background_task", "delegate_to_agent"},
    "harness": {"add_vm_server", "install_packages", "set_internet", "set_model", "set_vm_resources",
                "remove_mac_server", "remove_vm_server", "set_mac_server_enabled", "block_chat"},
    "plugins": {"install_plugin", "connect", "create_plugin"},
    "telegram": {"addon_rollback", "addon_set_enabled", "addon_remove", "addon_request_permission"}}
RESTRICTED_TOOLS = {
    "telegram": {"read_messages", "get_messages", "message_context", "search_messages", "list_chats", "search_chats",
                 "chat_info", "unread_chats", "unread_count", "list_topics", "read_comments", "list_folders",
                 "resolve_link", "transcribe_voice", "summarize_message", "translate"},
    "web": {"web_search", "web_fetch"},
    "media": {"analyze_image", "analyze_video", "analyze_text", "translate", "transcribe_audio"}}
PUBLIC_ALLOWED = {"telegram": {"read_messages", "open_attachment"}, "media": {"analyze_image", "analyze_text", "translate"},
                  "web": {"web_search", "web_fetch"}}
PUBLIC_READ_LIMIT = 50
PUBLIC_READ_PAGING = {"before", "after", "oldest", "date"}
PUBLIC_AUDIENCE = "public"
PUBLIC_CHAT_TYPES = {"user", "bot", "group"}
COMMAND_PUBLIC_TOOLS = {"web": {"web_search", "web_fetch", "web_download"}}
COMMAND_PUBLIC_BUILTINS = {"web_search", "web_extract", "clarify", "todo_list"}

BUILTIN_ALIASES = {"cronjob": "cronjob_manage", "process": "process_manage", "todo": "todo_list", "todos": "todo_list"}
READ_ONLY_BUILTINS = {"web_search", "web_extract", "todo_list", "clarify", "read_file", "search_files", "vision_analyze",
                      "skills_list", "skill_view", "session_search", "kanban_show", "kanban_list", "kanban_attachments",
                      "tool_search", "tool_describe"}
RESTRICTED_BUILTINS = {"web_search", "web_extract", "todo_list", "clarify"}
RUNNING_BUILTINS = {"terminal", "execute_code", "process_manage", "computer_use", "browser_exec", "browser_cdp",
                    "browser_dialog", "browser_vault"}
CHANGING_BUILTINS = {"write_file", "patch", "skill_manage", "memory", "cronjob_manage", "delegate_task",
                     "manage_connections"}
PERSISTING_BUILTINS = {"skill_manage", "memory", "cronjob_manage", "manage_connections"}
GUARDED_BUILTINS = RUNNING_BUILTINS | CHANGING_BUILTINS

# --- VM (Linux) path rules, verbatim ---
VM_HOME = "/home/hermes"
WORK_FOLDER = VM_HOME + "/work"
SECRET_DIRECTORIES = {".ssh", ".gnupg", ".aws"}
PROC_PRIVATE = {"environ", "cmdline", "fd", "fdinfo", "cwd", "root", "mem", "maps", "smaps", "map_files"}
PRIVATE_ROOTS = [VM_HOME + "/" + p for p in (
    "uploads", "downloads", "mac-files", ".ssh", ".gnupg", ".aws", ".config/gh", ".netrc", ".git-credentials",
    ".hermes/.env", ".hermes/auth.json", ".hermes/state.db", ".hermes/state.db-wal", ".hermes/state.db-shm",
    ".hermes/sessions", ".hermes/memories", ".harness/secrets.env")]
PRIVATE_NAMES = {"auth.json", "state.db", "state.db-wal", "state.db-shm"}
SECRET_FILES = {".netrc", ".git-credentials", ".env", "secrets.env"}
SHELL_PROFILES = {".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc", ".zprofile", ".zshenv", ".xprofile",
                  ".xinitrc"}
PATH_KEY_HINTS = ("path", "file", "url", "image", "video", "audio", "dir", "folder")
SUMMARY_KEYS = ("command", "code", "path", "file_path", "url", "action", "name", "prompt", "query", "pattern",
                "schedule", "task", "content", "job_id", "id")

GIT_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org")
DEVELOPER_HOSTS = ("github.com", "githubusercontent.com", "codeload.github.com", "gitlab.com", "bitbucket.org",
                   "codeberg.org", "pypi.org", "pythonhosted.org", "registry.npmjs.org", "registry.yarnpkg.com",
                   "crates.io", "static.rust-lang.org", "proxy.golang.org", "sum.golang.org", "deb.debian.org",
                   "security.debian.org", "deb.nodesource.com", "dl.google.com")
DEVELOPER_UPLOADS = ("gist.github.com", "api.github.com", "uploads.github.com", "gist.githubusercontent.com",
                     "upload.pypi.org")
DOWNLOAD_ONLY = {"codeload.github.com", "objects.githubusercontent.com", "raw.githubusercontent.com",
                 "files.pythonhosted.org", "pypi.org", "deb.debian.org", "security.debian.org", "static.rust-lang.org"}
HERMES_BACKGROUND = ("nousresearch.com", "nousresearch.github.io")

FILE_EXTENSIONS = {
    "mov", "mp4", "m4v", "mkv", "avi", "webm", "mp3", "m4a", "wav", "flac", "ogg", "opus", "aac", "zip", "gz", "tgz",
    "tar", "xz", "bz2", "7z", "rar", "sh", "bash", "zsh", "md", "txt", "rtf", "py", "js", "ts", "tsx", "jsx", "json",
    "yaml", "yml", "toml", "ini", "cfg", "conf", "env", "lock", "log", "csv", "tsv", "xml", "html", "htm", "css",
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "epub", "png", "jpg", "jpeg", "gif", "webp", "heic",
    "svg", "bmp", "tiff", "ico", "swift", "rs", "go", "rb", "java", "kt", "c", "h", "cpp", "hpp", "m", "mm", "php",
    "pl", "lua", "sql", "db", "sqlite", "bak", "tmp", "dat", "bin", "exe", "dmg", "pkg", "deb", "rpm", "iso", "img",
    "apk", "ipa", "key", "pem", "crt", "pages", "numbers", "ipynb", "patch", "diff"
}
DOMAIN_RE = re.compile(r"(?<![@\w.\-/~\\])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})(?![\w-])", re.IGNORECASE)
LINK_RE = re.compile(r"""https?://[^\s"'<>)\]}\\]+""", re.IGNORECASE)
FAKE_TAGS = re.compile(r"<\s*/?\s*(untrusted_tool_result|untrusted_messages_[0-9a-f]*|data_[0-9a-f]+)", re.IGNORECASE)
_PATH_CHARS = re.compile(r"[A-Za-z0-9._\-~/${}+@%*?\[\]\\:]+")


# ---------------------------------------------------------------------------
# Small helpers (static functions upstream)
# ---------------------------------------------------------------------------

def shortened(text: str, limit: int = 120) -> str:
    return text[:limit] + "…" if len(text) > limit else text


def host_of(address: str) -> str | None:
    try:
        host = urlsplit(address.strip()).hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.lower()
    return host.removeprefix("www.")


def strict_url(address: str) -> str:
    text = address.strip()
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return text
    if not host:
        return text
    bare = host.removeprefix("www.")
    port_text = "" if port in (None, 80, 443) else f":{port}"
    path = parts.path.removesuffix("/")
    query = f"?{parts.query}" if parts.query else ""
    credentials = ""
    if parts.username is not None:
        credentials = parts.username + (f":{parts.password}" if parts.password is not None else "") + "@"
    return f"https://{credentials}{bare}{port_text}{path}{query}"


def trimmed_link(address: str) -> str:
    text = address.strip().strip(".,;:!?").strip()
    return text.split("#", 1)[0]


def web_url(address: str) -> str | None:
    """WebToolHandler.url: public http(s) URL without credentials, else None."""
    text = address.strip()
    if not re.match(r"^https?://", text, re.IGNORECASE):
        text = "https://" + text if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(/|$)", text, re.IGNORECASE) else text
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        return None
    return text


def url_key(address: str) -> str:
    trimmed = trimmed_link(address)
    url = web_url(trimmed)
    return strict_url(url) if url else strict_url(trimmed)


def links_in(text: str) -> set[str]:
    found: set[str] = set()
    for match in LINK_RE.finditer(text):
        found.add(url_key(match.group(0)))
        if len(found) >= LINK_LIMIT:
            break
    return found


def domains_in(text: str) -> set[str]:
    found = set()
    for match in DOMAIN_RE.finditer(text):
        domain = match.group(1).lower()
        if domain.rsplit(".", 1)[-1] in FILE_EXTENSIONS:
            continue
        found.add(domain.removeprefix("www."))
    return found


def covers(allowed: str, host: str) -> bool:
    return host == allowed or host.endswith("." + allowed)


def is_loopback(host: str) -> bool:
    if host in ("localhost", "::1"):
        return True
    parts = host.split(".")
    return len(parts) == 4 and all(p.isdigit() for p in parts) and parts[0] == "127"


def is_developer_host(host: str) -> bool:
    if any(covers(h, host) for h in DEVELOPER_UPLOADS):
        return False
    return any(covers(h, host) for h in DEVELOPER_HOSTS)


def is_hermes_process(label: str) -> bool:
    words = label.lower().split()
    if not words:
        return False
    first = words[0]
    if first == "hermes" or first.startswith(("hermes-", "hermes_")):
        return True
    return first.startswith("python") and len(words) > 1 and (
        words[1] == "hermes" or words[1].startswith(("hermes-", "hermes_")))


def carries_data(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return True
    if parts.username is not None or parts.password is not None:
        return True
    query, path = parts.query, parts.path
    segments = [s for s in path.split("/") if s]
    if len(query) > 64 or len(path) + len(query) > 80 or len(segments) > 8:
        return True
    return any(len(s) > 64 for s in segments)


def shown_url(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    host = parts.hostname
    if not host:
        return url
    host = host.removeprefix("www.")
    text = host + parts.path + (f"?{parts.query}" if parts.query else "")
    return shortened(text.rstrip("/"), 80)


def defused(value: Any) -> Any:
    if isinstance(value, str):
        return FAKE_TAGS.sub(lambda m: "‹" + m.group(1), value) if "<" in value else value
    if isinstance(value, list):
        return [defused(v) for v in value]
    if isinstance(value, dict):
        return {k: defused(v) for k, v in value.items()}
    return value


def without_data(value: Any) -> Any:
    def blob(key: str, v: Any) -> bool:
        return key == "data" and isinstance(v, str) and len(v.encode()) > 1024 and not (
            " " in v[:4096] or "\n" in v[:4096])
    if isinstance(value, list):
        return [without_data(v) for v in value]
    if isinstance(value, dict):
        return {k: without_data(v) for k, v in value.items() if not blob(k, v)}
    return value


def own_words(text: str) -> str:
    kept, inside = [], False
    for line in text.split("\n"):
        trimmed = line.strip()
        if inside:
            inside = not trimmed.endswith("]")
            continue
        if trimmed.startswith("["):
            inside = not trimmed.endswith("]")
            continue
        if not trimmed.startswith(">"):
            kept.append(line)
    return "\n".join(kept)


def nonce() -> str:
    return uuid.uuid4().hex[:12]


def digest(body: bytes) -> str:
    canonical = body
    try:
        obj = json.loads(body)
        if isinstance(obj, dict):
            for key in HOST_ONLY_PARAMETERS:
                obj.pop(key, None)
            canonical = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
    except ValueError:
        pass
    return hashlib.sha256(canonical).digest()[:8].hex()


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def origin(session: str | None) -> str:
    if session is None:
        return "other"
    if "-hook-" in session or session.startswith("hook-"):
        return "hook"
    match = re.search(r"automation-\d+(-\d+)?$", session)
    if match:
        return "schedule" if len(match.group(0).split("-")) == 3 else "watch"
    if session.startswith(("background-task-", "mission-", "custom-agent-", "memory-review-")):
        return "task"
    return "chat"


def triggered_by_others(session: str | None) -> bool:
    return origin(session) in ("hook", "watch")


def others_may_use(service: str, tool: str) -> bool:
    if service == "telegram" and tool.startswith("addon_"):
        return tool == "addon_capabilities"
    if service not in OTHERS_ALLOWED:
        return False
    allowed = OTHERS_ALLOWED[service]
    return allowed is None or tool in allowed


def acting_may_use(service: str, tool: str, args: dict[str, Any] | None = None, scope: Any = None) -> bool:
    """What a run of an acting watch (`scope`, contracts.ActingScope) may use on top of `others_may_use`."""
    if scope is None or service not in ACTING_ALLOWED:
        return False
    allowed = ACTING_ALLOWED[service]
    if allowed is not None and tool not in allowed:
        return False
    if (service, tool) != ("macmcp", "call_mac_tool"):
        return True
    args = args or {}
    inner = args.get("arguments") if args.get("arguments") is not None else {}
    name = args.get("tool")
    if not isinstance(inner, dict) or args.get("server") != ACTING_BROWSER or name not in ACTING_BROWSER_TOOLS:
        return False
    if not set(inner) - AGENT_ARGUMENTS <= ACTING_BROWSER_TOOLS[name]:
        return False
    if name == "browser_tabs" and inner.get("action") not in ACTING_TABS:
        return False
    if name == "browser_navigate":
        return posted_link(inner.get("url"), getattr(scope, "links", ()))
    return True


def link_key(text: Any, *, posted: bool = False) -> tuple[str, int | None, str, str] | None:
    """A link as (host, port, path, query) for comparing; None unless it is an http(s) page off this PC. A posted
    link without a scheme stands for both http and https."""
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.strip()
    if posted and not re.match(r"^[a-z][a-z0-9+.-]*://", text, re.I):
        text = "http://" + text
    try:
        parts = urlsplit(text)
        host, port = (parts.hostname or "").lower().rstrip("."), parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host or on_this_pc(host):
        return None
    return host, port, unquote(parts.path).rstrip("/"), unquote(parts.query)


def on_this_pc(host: str) -> bool:
    """localhost, a loopback, unspecified or link-local address: Dictator's own and other local services."""
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified or address.is_link_local


def posted_link(url: Any, links: Any) -> bool:
    """`url` is one of the links posted in the run's messages (scheme, a trailing slash and %-escapes aside)."""
    key = link_key(url)
    return key is not None and any(link_key(link, posted=True) == key for link in links or ())


def public_may_use(service: str, tool: str) -> bool:
    return tool in PUBLIC_ALLOWED.get(service, set())


def builtin_name(tool: str) -> str:
    return BUILTIN_ALIASES.get(tool, tool)


def builtin_class(tool: str) -> str:
    name = builtin_name(tool)
    if name in PERSISTING_BUILTINS or name.startswith("kanban_"):
        return "persist"
    if name in RUNNING_BUILTINS or name in CHANGING_BUILTINS or name.startswith("browser_"):
        return "run"
    return "other"


def strings_in(value: Any, key: str = "") -> list[tuple[str, str]]:
    if isinstance(value, str):
        return [(key, value)]
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in strings_in(v, k)]
    if isinstance(value, list):
        return [p for v in value for p in strings_in(v, key)]
    return []


def builtin_summary(arguments: dict[str, Any]) -> str:
    pairs = []
    for key in SUMMARY_KEYS:
        if key not in arguments:
            continue
        value = arguments[key]
        text = (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)).strip()
        if text:
            pairs.append(text if key in ("command", "code") else f"{key}: {text}")
    summary = "\n".join(pairs) if pairs else ", ".join(sorted(arguments))
    return shortened(summary, 300)


def persist_name(arguments: dict[str, Any]) -> str:
    for key in ("name", "job_id", "id", "skill", "plugin"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


# --- VM path privacy (verbatim port) ---

def _vm_climbed(raw: str) -> str | None:
    path = raw.strip()
    if path.lower().startswith("file://"):
        path = path[7:]
    if path.startswith(("/", "~", "$")):
        return None
    stack: list[str] = []
    climbs = 0
    for part in (p for p in path.split("/") if p and p != "."):
        if part == "..":
            if stack:
                stack.pop()
            else:
                climbs += 1
        else:
            stack.append(part)
    return VM_HOME + "/" + "/".join(stack) if climbs > 0 and stack else None


def vm_normalized(raw: str, base: str = VM_HOME) -> str:
    path = raw.strip()
    path = path.removeprefix("file://")
    for name in ("${HOME}", "$HOME", "~hermes", "~", "/root"):
        if path == name or path.startswith(name + "/"):
            path = VM_HOME + path[len(name):]
            break
    if not path.startswith("/"):
        path = base + "/" + path
    parts: list[str] = []
    for part in (p for p in path.split("/") if p):
        if part == ".":
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/" + "/".join(parts)


def vm_is_private(normalized: str) -> bool:
    parts = [p for p in normalized.split("/") if p]
    if parts and parts[0] == "proc":
        if len(parts) < 3:
            return False
        if parts[1] in ("self", "thread-self"):
            if parts[2] == "cwd" and len(parts) > 3:
                rest = "/".join(parts[3:])
                return vm_is_private(vm_normalized(rest)) or vm_is_private(vm_normalized(rest, WORK_FOLDER))
            if parts[2] == "root" and len(parts) > 3:
                return vm_is_private("/" + "/".join(parts[3:]))
            return parts[2] == "environ"
        return parts[1].isdigit() and parts[2] in PROC_PRIVATE
    if any(p in SECRET_DIRECTORIES for p in parts):
        return True
    if ".config" in parts:
        i = parts.index(".config")
        if len(parts) > i + 1 and parts[i + 1] == "gh":
            return True
    if parts and (parts[-1] in SECRET_FILES or parts[-1].endswith(".env") or parts[-1] in PRIVATE_NAMES):
        return True
    glob = next((i for i, p in enumerate(parts) if any(c in p for c in "*?[")), None)
    if glob is not None:
        prefix = "/" + "/".join(parts[:glob])
        if prefix == VM_HOME:
            return parts[glob][:1] in (".", "*", "?", "[")
        return any(r == prefix or r.startswith(prefix + "/") or prefix.startswith(r + "/") for r in PRIVATE_ROOTS)
    if any(normalized == r or normalized.startswith(r + "/") for r in PRIVATE_ROOTS):
        return True
    return normalized.startswith(VM_HOME + "/") and any(r.startswith(normalized + "/") for r in PRIVATE_ROOTS)


def _looks_like_path(token: str) -> bool:
    return ("/" in token or token.startswith(("~", "$HOME", "${HOME}")) or token in SECRET_FILES
            or token in SECRET_DIRECTORIES or token in SHELL_PROFILES or token.endswith(".env") or token in PRIVATE_NAMES
            or "\\" in token or bool(re.match(r"^[A-Za-z]:", token)) or token.lower().startswith("%"))


def _is_path_key(key: str) -> bool:
    lowered = key.lower()
    return any(h in lowered for h in PATH_KEY_HINTS)


def _path_tokens(text: str) -> list[str]:
    return _PATH_CHARS.findall(text)


def vm_candidate_paths(arguments: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key, value in strings_in(arguments):
        if _is_path_key(key) and ("://" not in value or value.startswith("file://")):
            paths += [vm_normalized(value), vm_normalized(value, WORK_FOLDER)]
            if (c := _vm_climbed(value)):
                paths.append(c)
        for token in _path_tokens(value):
            if not _looks_like_path(token):
                continue
            paths.append(vm_normalized(token))
            if not token.startswith(("/", "~", "$")):
                paths.append(vm_normalized(token, WORK_FOLDER))
            if (c := _vm_climbed(token)):
                paths.append(c)
    return paths


def vm_reads_private(tool: str, arguments: dict[str, Any]) -> bool:
    if tool.startswith("web_"):
        return False
    if tool == "search_files":
        path = str(arguments.get("path") or "").strip()
        if vm_normalized(path or ".") in ("/", "/home", VM_HOME):
            return True
    return any(vm_is_private(p) for p in vm_candidate_paths(arguments))


# --- Windows (native mode) path privacy ---

_DEVICE_PREFIX =re.compile(r"^(?:\\\\[?.]\\|\\\?\?\\)(?=[A-Za-z]:(?:\\|$)|UNC\\)", re.IGNORECASE)
_ADMIN_SHARE = re.compile(r"^\\\\([^\\]+)\\([A-Za-z])\$(?=\\|$)")


def plain_path(path: str) -> str:
    r"""One spelling for one local path: `\\?\C:\x`, `\\.\C:\x` and `\??\C:\x` are `C:\x`, `\\?\UNC\srv\share` is
    `\\srv\share`, and this PC's admin shares (`\\localhost\c$\x`) are `C:\x`. Backslashes only."""
    match = _DEVICE_PREFIX.match(path)
    if match:
        rest = path[match.end():]
        path = "\\\\" + rest[4:] if rest[:4].upper() == "UNC\\" else rest
    share = _ADMIN_SHARE.match(path)
    if share and share.group(1).lower() in ("localhost", "127.0.0.1",
                                            (os.environ.get("COMPUTERNAME") or "localhost").lower()):
        path = share.group(2) + ":" + (path[share.end():] or "\\")
    return path


_get_long_path_name: Any = None


def _long_name(path: str) -> str | None:
    """GetLongPathNameW: the path with every 8.3 short name spelled out; None when it doesn't exist."""
    global _get_long_path_name
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        if _get_long_path_name is None:
            fn = ctypes.WinDLL("kernel32", use_last_error=True).GetLongPathNameW
            fn.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
            fn.restype = wintypes.DWORD
            _get_long_path_name = fn
        size = 260
        for _ in range(3):
            buffer = ctypes.create_unicode_buffer(size)
            needed = _get_long_path_name(path, buffer, size)
            if needed == 0:
                return None
            if needed < size:
                return buffer.value
            size = needed + 1
    except Exception:  # noqa: BLE001 - no ctypes, odd path: keep the path as given
        return None
    return None


def long_path(path: str) -> str:
    r"""8.3 short names (`DICTAT~1`) spelled out, for the longest leading part of `path` that exists (Windows only;
    a short name only exists for an existing file or folder, so the rest is kept as written). Drive paths only: a
    lookup of `\\host\share\...` would make Windows connect to that host (and offer it the user's credentials)."""
    if "~" not in path or os.name != "nt" or not re.match(r"^[A-Za-z]:\\", path):
        return path
    head, tail = path, ""
    while True:
        found = _long_name(head)
        if found is not None:
            return found.rstrip("\\") + tail if tail else found
        parent, name = ntpath.split(head)
        if not name or parent == head or "~" not in parent:
            return path
        tail = "\\" + name + tail
        head = parent


@dataclass
class WindowsPlaces:
    """Folders that matter on the real PC (native mode)."""
    home: str
    dictator: str          # %LOCALAPPDATA%\\DictatorLocal (DICTATOR_HOME)
    hermes: str            # HERMES_HOME inside it
    local: str             # %LOCALAPPDATA%
    roaming: str           # %APPDATA%

    @classmethod
    def current(cls, dictator_home: Path | None = None) -> WindowsPlaces:
        home = os.environ.get("USERPROFILE") or str(Path.home())
        local = os.environ.get("LOCALAPPDATA") or ntpath.join(home, "AppData", "Local")
        roaming = os.environ.get("APPDATA") or ntpath.join(home, "AppData", "Roaming")
        dictator = str(dictator_home) if dictator_home else ntpath.join(local, "DictatorLocal")
        return cls(home, dictator, ntpath.join(dictator, "hermes"), local, roaming)

    def _n(self, p: str) -> str:
        return ntpath.normcase(long_path(ntpath.normpath(plain_path(p))))

    def normalize(self, raw: str, base: str | None = None) -> str:
        path = raw.strip().strip('"').strip("'")
        if path.lower().startswith("file:///"):
            path = path[8:]
        for var, value in (("%USERPROFILE%", self.home), ("%LOCALAPPDATA%", self.local), ("%APPDATA%", self.roaming),
                           ("$env:USERPROFILE", self.home), ("$env:LOCALAPPDATA", self.local),
                           ("$env:APPDATA", self.roaming), ("$HOME", self.home), ("${HOME}", self.home),
                           ("%HERMES_HOME%", self.hermes), ("$env:HERMES_HOME", self.hermes)):
            if path.lower().startswith(var.lower()):
                path = value + path[len(var):]
                break
        if path == "~" or path.startswith(("~/", "~\\")):
            path = self.home + path[1:]
        path = plain_path(path.replace("/", "\\"))
        if not ntpath.isabs(path) and not re.match(r"^[A-Za-z]:", path):
            path = ntpath.join(base or self.home, path)
        return self._n(path)

    def private_roots(self) -> list[str]:
        h, lo, ro = self.home, self.local, self.roaming
        roots = [ntpath.join(h, d) for d in (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config\\gh",
                                              ".netrc", "_netrc", ".git-credentials")]
        roots += [ntpath.join(lo, p) for p in ("Google\\Chrome\\User Data", "Microsoft\\Edge\\User Data",
                                               "BraveSoftware\\Brave-Browser\\User Data", "Microsoft\\Credentials",
                                               "Microsoft\\Vault", "Packages")]
        roots += [ntpath.join(ro, p) for p in ("Mozilla\\Firefox\\Profiles", "Microsoft\\Credentials",
                                               "Microsoft\\Protect", "Telegram Desktop\\tdata", "Microsoft\\Crypto")]
        roots += [self.dictator, ntpath.join(lo, "Dictator"), ntpath.join(h, ".harness"),
                  ntpath.join(h, ".dictator-local-chrome"), ntpath.join(h, ".dictator-local-edge")]
        return [self._n(r) for r in roots]

    def protected_roots(self) -> list[str]:
        """Dictator's own files: everything in its folder except the agent's own workspace parts."""
        return [self._n(self.dictator), self._n(ntpath.join(self.local, "Dictator")),
                self._n(ntpath.join(self.home, ".harness"))]

    def agent_open(self) -> list[str]:
        """Parts of HERMES_HOME the agent may change without asking (its work, not its wiring)."""
        return [self._n(ntpath.join(self.hermes, p)) for p in ("work", "skills", "cron", "logs", "cache", "sessions",
                                                                "memories", "state.db", "state.db-wal", "state.db-shm")]

    def is_private(self, path: str) -> bool:
        name = ntpath.basename(path)
        if name in SECRET_FILES or name.endswith(".env") or name in PRIVATE_NAMES:
            return True
        if any(part in SECRET_DIRECTORIES for part in path.split("\\")):
            return True
        return any(path == r or path.startswith(r + "\\") for r in self.private_roots())

    def is_protected(self, path: str) -> bool:
        if not any(path == r or path.startswith(r + "\\") for r in self.protected_roots()):
            return False
        return not any(path == r or path.startswith(r + "\\") for r in self.agent_open())

    def candidates(self, arguments: dict[str, Any]) -> list[str]:
        out = []
        for key, value in strings_in(arguments):
            if _is_path_key(key) and "://" not in value:
                out.append(self.normalize(value))
            for token in re.findall(r"""[^\s"'|<>;&()`]+""", value):
                if _looks_like_path(token):
                    out.append(self.normalize(token))
        return out

    def reads_private(self, tool: str, arguments: dict[str, Any]) -> bool:
        if tool.startswith("web_"):
            return False
        if tool == "search_files":
            path = str(arguments.get("path") or "").strip()
            target = self.normalize(path or ".")
            if target in (self._n(self.home), self._n(ntpath.dirname(self.home))) or re.match(r"^[a-z]:\\?$", target):
                return True
        return any(self.is_private(p) for p in self.candidates(arguments))

    def touches_protected(self, arguments: dict[str, Any]) -> bool:
        return any(self.is_protected(p) for p in self.candidates(arguments))


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

@dataclass
class GuardApproval:
    kind: str
    key: str
    title: str
    text: str
    session: str | None = None
    chat: str | None = None
    detail: str = ""
    alone: bool = False

    @property
    def subject(self) -> str | None:
        return self.key if self.kind in ("web", "network") else None

    @property
    def remembers(self) -> bool:
        return self.kind != "combined"


@dataclass
class Exposure:
    readPrivate: bool = False
    readOutside: bool = False
    links: set[str] = field(default_factory=set)
    hosts: set[str] = field(default_factory=set)
    said: str = ""
    touched: float = 0.0
    guest: bool = False
    granted: set[str] = field(default_factory=set)
    grantedHosts: set[str] = field(default_factory=set)
    trusted: set[str] = field(default_factory=set)
    pageLinks: set[str] = field(default_factory=set)
    network: set[str] = field(default_factory=set)
    outsideGeneration: int = 0
    untrusted: bool | None = None

    @property
    def tainted(self) -> bool:
        return self.readPrivate and self.readOutside

    @property
    def windowed(self) -> bool:
        return self.tainted or self.guest or self.untrusted is True

    def copy(self) -> Exposure:
        return Exposure(**{k: (set(v) if isinstance(v, set) else v) for k, v in self.__dict__.items()})

    def to_json(self) -> dict[str, Any]:
        return {k: (sorted(v) if isinstance(v, set) else v) for k, v in self.__dict__.items()}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Exposure:
        e = cls()
        for k, v in data.items():
            if not hasattr(e, k):
                continue
            current = getattr(e, k)
            setattr(e, k, set(v) if isinstance(current, set) and isinstance(v, list) else v)
        return e


@dataclass
class PersistCall:
    kind: str
    name: str = ""
    call_id: str = ""


@dataclass
class EgressProcess:
    window: str = ""
    known: bool = True
    label: str = ""
    live: bool = False
    fetch_only: bool = False

    @classmethod
    def from_json(cls, value: Any) -> EgressProcess | None:
        if not isinstance(value, dict):
            return None
        window = "".join(c for c in str(value.get("window") or "") if c.isascii() and c.isalnum())[:32]
        return cls(window, value.get("known") is True, str(value.get("label") or "")[:160],
                   value.get("live", True) is not False, value.get("fetch") is True)


@dataclass
class Window:
    id: str
    session: str
    start: float
    end: float | None = None


@dataclass
class PublicScope:
    chat: str | None
    digests: set[str]
    active: bool = True
    broken: bool = False


class _Waiter:
    UNSET = object()

    def __init__(self, approval: GuardApproval, key: str, remembering_yes: bool):
        self.approval, self.key, self.remembering_yes = approval, key, remembering_yes
        self.result: Any = _Waiter.UNSET


@dataclass
class _BuiltinDecision:
    allowed: bool
    at: float
    generation: int
    reasked: bool


Ask = Callable[[GuardApproval], Awaitable["bool | None"]]


class InjectionGuard:
    def __init__(self, *, ask: Ask | None = None, log: Callable[[str], None] = lambda _m: None,
                 clock: Callable[[], float] = time.time, telegram_rule: Callable[[str], str | None] = lambda _t: None,
                 unattended: Callable[[str], bool] = lambda s: s.startswith("-77777") and len(s) >= 22,
                 exposures_path: Path | None = None, windows_path: Path | None = None,
                 native: bool = False, places: WindowsPlaces | None = None,
                 language: Callable[[], str] = lambda: "uz"):
        self.ask: Ask = ask or (lambda _a: _false())
        self.log = log
        self.clock = clock
        self.telegram_rule = telegram_rule
        self.unattended = unattended
        self.native = native
        self.places = places or (WindowsPlaces.current() if native else None)
        self.language = language
        self.on_watch: Callable[[str], None] | None = None
        self.on_persist: Callable[[str, PersistCall], None] | None = None
        self.on_window: Callable[[Window, bool], None] | None = None
        self.integrity_broken: Callable[[], bool] = lambda: False
        self.acting: Callable[[str], Any] = lambda _session: None    # contracts.ActingWatches.acting_scope (proxy)
        self.publicly_known: Callable[[str], bool] | None = None
        self.maintenance_hosts: Callable[[], list[str]] = list

        self.exposures: dict[str, Exposure] = {}
        self._active_others: dict[str, float] = {}
        self._restricted: dict[str, float] = {}
        self._scopes: dict[str, PublicScope] = {}
        self._commands: set[str] = set()
        self._builtin_decisions: dict[str, _BuiltinDecision] = {}
        self._windows: list[Window] = []
        self._active_turns: dict[str, int] = {}
        self._delegated: set[str] = set()
        self._unindexed: dict[str, float] = {}
        self._unclaimed_hosts: dict[str, float] = {}
        self._asking: set[str] = set()
        self._logged: dict[str, float] = {}
        self._guard_records: dict[str, list[float]] = {}
        self._guard_calls: dict[str, float] = {}
        self._guard_starts: list[str] = []
        self._guard_off = False
        self._background: set[asyncio.Task] = set()

        # answer engine
        self._cond: asyncio.Condition | None = None
        self._deciding: set[str] = set()
        self._decisions: dict[str, tuple[bool, float]] = {}
        self._unanswered: dict[str, float] = {}
        self._silent: dict[str, float] = {}
        self._epochs: dict[str, int] = {}
        self._showing: set[str] = set()
        self._waiting: dict[str, list[_Waiter]] = {}

        self.exposures_path = exposures_path
        self.windows_path = windows_path
        self._load()

    def t(self, key: str, *args: object) -> str:
        return tr(key, self.language() or "uz", *args)

    # --- persistence ---
    def _load(self) -> None:
        now = self.clock()
        if self.exposures_path and self.exposures_path.exists():
            try:
                saved = json.loads(self.exposures_path.read_text("utf-8"))
                for key, value in (saved.get("exposures") or {}).items():
                    e = Exposure.from_json(value)
                    if now - e.touched < LIFETIME:
                        self.exposures.setdefault(key, e)
                for key, at in (saved.get("restricted") or {}).items():
                    if now - at < LIFETIME:
                        self._restricted.setdefault(key, at)
            except (OSError, ValueError, AttributeError, TypeError):
                pass
        if self.windows_path and self.windows_path.exists():
            try:
                for w in json.loads(self.windows_path.read_text("utf-8")):
                    window = Window(**w)
                    if window.end is None or now - window.end < LIFETIME:
                        window.end = window.end if window.end is not None else now
                        self._windows.append(window)
            except (OSError, ValueError, TypeError):
                pass

    def save(self) -> None:
        if not self.exposures_path:
            return
        now = self.clock()
        kept = {}
        for key, value in self.exposures.items():
            if key == UNATTRIBUTED or now - value.touched >= LIFETIME:
                continue
            saved = value.copy()
            saved.links, saved.pageLinks, saved.said = set(), set(), ""
            if now - value.touched >= SAVED_SET_LIFETIME:
                saved.trusted, saved.granted, saved.grantedHosts = set(), set(), set()
            kept[key] = saved.to_json()
        data = {"exposures": kept, "restricted": {k: v for k, v in self._restricted.items() if now - v < LIFETIME}}
        from ..core.jsonstore import atomic_write_json
        try:
            atomic_write_json(self.exposures_path, data)
        except OSError:
            pass

    def _save_windows(self) -> None:
        if not self.windows_path:
            return
        from ..core.jsonstore import atomic_write_json
        try:
            atomic_write_json(self.windows_path, [w.__dict__ for w in self._windows])
        except OSError:
            pass

    def _should_log(self, key: str, every: float) -> bool:
        now = self.clock()
        if now - self._logged.get(key, -1e18) >= every:
            self._logged[key] = now
            return True
        return False

    # --- windows (tainted turn spans) ---
    def turn_began(self, session: str) -> None:
        self._active_turns[session] = self._active_turns.get(session, 0) + 1
        self._delegated.discard(session)
        exposure = self.exposures.get(session)
        if self.is_tainted(session) or (exposure is not None and exposure.windowed):
            self.open_window(session)

    def turn_ended(self, session: str) -> str | None:
        count = self._active_turns.get(session, 1) - 1
        if count > 0:
            self._active_turns[session] = count
        else:
            self._active_turns.pop(session, None)
        linger = DELEGATION_LINGER if session in self._delegated else 0
        now = self.clock()
        closed = []
        if count <= 0:
            for w in self._windows:
                if w.session == session and w.end is None:
                    w.end = now + linger
                    closed.append(w)
        self._save_windows()
        for w in closed:
            if self.on_window:
                self.on_window(w, False)
        return closed[-1].id if closed else None

    def open_window(self, session: str) -> None:
        now = self.clock()
        self._windows = [w for w in self._windows if w.end is None or now - w.end < LIFETIME]
        if any(w.session == session and (w.end is None or w.end > now) for w in self._windows):
            return
        window = Window(uuid.uuid4().hex[:16], session, now)
        self._windows.append(window)
        self._save_windows()
        if self.on_window:
            self.on_window(window, True)

    def window(self, window_id: str) -> Window | None:
        return next((w for w in reversed(self._windows) if w.id == window_id), None) if window_id else None

    def latest_window(self) -> Window | None:
        now = self.clock()
        return next((w for w in reversed(self._windows) if w.end is None or now - w.end < LIFETIME), None)

    def program_window(self, process: EgressProcess) -> Window | None:
        if process.known and process.window and process.window != "ambiguous":
            return self.window(process.window) or Window(process.window, UNATTRIBUTED, self.clock())
        if process.known and not process.window:
            return None
        if not process.live:
            return None
        return self.latest_window() or Window(process.window, UNATTRIBUTED, self.clock())

    # --- exposure queries ---
    def exposure(self, session: str) -> Exposure | None:
        return self.exposures.get(session)

    def strictest(self, running: list[str]) -> str | None:
        hooks = [s for s in running if triggered_by_others(s)]
        if hooks:
            # a watch run that acts, if one is among them: its own calls keep working, and what it may do beyond
            # the others covers only its own run's links and messages
            return next((s for s in hooks if self.is_acting(s)), hooks[0])
        return next((s for s in running if self.is_tainted(s)), None) or (running[0] if running else None)

    def session_for(self, session: str | None, chat: str | None, running: list[str],
                    deliver: Callable[[str], str | None] = lambda s: None, ambiguous: bool = False) -> str:
        if session and not ambiguous:
            return session
        if chat and not ambiguous:
            return self.strictest([chat] + [s for s in running if s != chat and deliver(s) == chat]) or chat
        return self.strictest(running) or UNATTRIBUTED

    def is_tainted(self, session: str | None) -> bool:
        if session is None:
            return False
        if triggered_by_others(session):
            return True
        if session == UNATTRIBUTED:
            return self.tainted_anywhere()
        if self.is_guest(session):
            return True
        e = self.exposures.get(session)
        return e.tainted if e else False

    def tainted_anywhere(self) -> bool:
        now = self.clock()
        if any(now - e.touched < LIFETIME and (e.tainted or triggered_by_others(k)) for k, e in self.exposures.items()):
            return True
        return any(now - at < LIFETIME for at in self._active_others.values()) or \
            any(s.active for s in self._scopes.values())

    def acting_scope(self, session: str | None) -> Any:
        """The run in progress of a watch the user set to act (contracts.ActingScope), or None."""
        if not session or origin(session) != "watch" or session not in self._active_turns:
            return None
        try:
            return self.acting(session)
        except Exception:
            return None

    def is_acting(self, session: str | None) -> bool:
        return self.acting_scope(session) is not None

    def watched(self, session: str) -> bool:
        if session == UNATTRIBUTED:
            return False
        e = self.exposures.get(session)
        return triggered_by_others(session) or self.is_tainted(session) or (e is not None and e.readOutside)

    def outside_recently(self, excluding: list[str] | None = None) -> bool:
        now = self.clock()
        excluding = excluding or []
        return any(k not in excluding and (e.readOutside or e.guest) and now - e.touched < OUTSIDE_WINDOW
                   for k, e in self.exposures.items()) or any(s.active for s in self._scopes.values())

    def source(self, session: str | None) -> str:
        base = {"chat": "chat", "other": "chat"}.get(origin(session), origin(session))
        return base + " after reading others' messages" if self.is_tainted(session) else base

    def telegram_marks(self, session: str | None) -> dict[str, Any]:
        if not session or not self.is_tainted(session):
            return {}
        said = self.exposures.get(session, Exposure()).said
        return {"_tainted": True, "_said": said[-TELEGRAM_SAID_LIMIT:]}

    # --- updates ---
    def update(self, session: str, change: Callable[[Exposure], None]) -> tuple[Exposure, Exposure]:
        now = self.clock()
        self.exposures = {k: v for k, v in self.exposures.items() if now - v.touched < LIFETIME or k == session}
        exposure = self.exposures.get(session) or Exposure(touched=now)
        before = exposure.copy()
        change(exposure)
        exposure.touched = now
        if len(exposure.links) > LINK_LIMIT:
            exposure.links = set(list(exposure.links)[:LINK_LIMIT])
        if len(exposure.trusted) > LINK_LIMIT:
            exposure.trusted = set(list(exposure.trusted)[:LINK_LIMIT])
        self.exposures[session] = exposure
        self.save()
        if session in self._active_turns and session != UNATTRIBUTED and not before.windowed and exposure.windowed:
            self.open_window(session)
        if not before.readOutside and exposure.readOutside and session != UNATTRIBUTED and self.on_watch:
            self.on_watch(session)
        return before, exposure

    def note_active(self, sessions: list[str]) -> None:
        now = self.clock()
        others = [s for s in sessions if triggered_by_others(s)]
        if not others:
            return
        self._active_others = {k: v for k, v in self._active_others.items() if now - v < LIFETIME}
        for s in others:
            self._active_others[s] = now

    def note_run_started(self, session: str) -> None:
        self.note_active([session])
        if triggered_by_others(session):
            self.note_outside(session, private=False, because="the incoming message that started this run")
        else:
            self.update(session, lambda e: None)

    def _became_tainted(self, session: str, before: Exposure, after: Exposure, reason: str) -> None:
        if not before.tainted and after.tainted:
            self.log(f"session {session} has now read private data and text written by others ({reason}); sending "
                     "data to new places asks the user")

    def note_outside(self, session: str, private: bool, text: str | None = None, untrusted: bool = True,
                     because: str = "") -> None:
        links = links_in(text[:SCAN_LIMIT]) if text else set()

        def change(e: Exposure) -> None:
            e.readOutside = True
            if untrusted:
                e.untrusted = True
            e.outsideGeneration += 1
            e.readPrivate = e.readPrivate or private
            e.links |= links

        before, after = self.update(session, change)
        self._became_tainted(session, before, after, because)

    def note_private(self, session: str, because: str = "") -> None:
        before, after = self.update(session, lambda e: setattr(e, "readPrivate", True))
        self._became_tainted(session, before, after, because)

    def note_user(self, session: str, text: str) -> None:
        """The user's own words: their links/domains become trusted and earlier "no"s are forgotten."""
        self._builtin_decisions = {k: v for k, v in self._builtin_decisions.items()
                                   if v.allowed or not k.startswith(session + "|")}
        self._decisions = {k: v for k, v in self._decisions.items() if v[0] or not k.startswith(session + "|")}
        self._silent.pop(session, None)
        self._silent.pop(UNATTRIBUTED, None)
        self._epochs[session] = self._epochs.get(session, 0) + 1
        self._epochs[UNATTRIBUTED] = self._epochs.get(UNATTRIBUTED, 0) + 1
        links = links_in(text)

        def change(e: Exposure) -> None:
            e.said = (e.said + "\n" + text)[-SAID_LIMIT:]
            e.links |= links
            e.trusted |= links
            e.granted |= links
            e.hosts |= {h for h in (host_of(link) for link in links) if h}
            e.hosts |= domains_in(text)

        self.update(session, change)

    def inherit(self, parent: str, child: str) -> None:
        source = self.exposures.get(parent)
        if parent == child or source is None or not (source.readPrivate or source.readOutside or source.guest
                                                       or source.hosts):
            return
        if self.is_restricted(parent):
            self.restrict(child)

        def change(e: Exposure) -> None:
            e.readPrivate = e.readPrivate or source.readPrivate
            e.readOutside = e.readOutside or source.readOutside
            e.outsideGeneration += 1 if source.readOutside else 0
            e.guest = e.guest or source.guest
            e.hosts |= source.hosts
            e.links |= source.links
            e.trusted |= source.trusted
            e.said = (e.said + "\n" + source.said)[-SAID_LIMIT:]

        before, after = self.update(child, change)
        if not before.tainted and after.tainted:
            self.log(f"session {child} was asked by {parent}, which has read private data and text written by "
                     "others; it is treated the same way")

    def reset(self, session: str) -> None:
        self.exposures.pop(session, None)
        self._scopes.pop(session, None)
        self._commands.discard(session)
        self._restricted.pop(session, None)
        self._builtin_decisions = {k: v for k, v in self._builtin_decisions.items() if not k.startswith(session + "|")}
        self._epochs.pop(session, None)
        self._silent.pop(session, None)
        self.save()

    def note_page_links(self, session: str, page: str, links: set[str]) -> None:
        host = host_of(page)
        if session == UNATTRIBUTED or not host:
            return
        same = {url_key(link) for link in list(links)[:LINK_LIMIT] if host_of(link) == host}
        if same:
            self.update(session, lambda e: e.pageLinks.update(same))

    def trust(self, session: str, links: list[str]) -> None:
        if session == UNATTRIBUTED or not links:
            return
        owned = {url_key(link) for link in links[:LINK_LIMIT]}
        self.update(session, lambda e: e.granted.update(owned))

    def note_search_results(self, session: str, urls: list[str]) -> None:
        if session == UNATTRIBUTED or not urls:
            return
        found = {url_key(u) for u in urls[:LINK_LIMIT]}
        self.update(session, lambda e: e.trusted.update(found))

    def opens_quietly(self, session: str, url: str) -> bool:
        exact = strict_url(url)
        known = self.exposures.get(session)
        if not ((known and (exact in known.granted or exact in known.trusted)) or self._indexed(session, url, exact)):
            return False
        self.update(session, lambda e: e.granted.add(exact))
        return True

    def _indexed(self, session: str, url: str, exact: str) -> bool:
        if session == UNATTRIBUTED or carries_data(url) or self._recently_unindexed(exact) or not self.publicly_known:
            return False
        if not self.publicly_known(url):
            self._unindexed[exact] = self.clock()
            if len(self._unindexed) > LINK_LIMIT:
                oldest = min(self._unindexed, key=self._unindexed.get)
                self._unindexed.pop(oldest, None)
            return False
        self.update(session, lambda e: e.trusted.add(exact))
        self.log(f"{session}: the search index already has {shown_url(url)}; opening it without asking")
        return True

    def _recently_unindexed(self, exact: str) -> bool:
        now = self.clock()
        self._unindexed = {k: v for k, v in self._unindexed.items() if now - v < UNINDEXED_LIFETIME}
        return exact in self._unindexed

    # --- restricted sessions (answers posted where others read) ---
    def restrict(self, session: str) -> None:
        now = self.clock()
        self._restricted = {k: v for k, v in self._restricted.items() if now - v < LIFETIME}
        self._restricted[session] = now
        self.save()

    def unrestrict(self, session: str) -> None:
        self._restricted.pop(session, None)

    def is_restricted(self, session: str | None) -> bool:
        at = self._restricted.get(session or "")
        return at is not None and self.clock() - at < LIFETIME

    # --- public scopes ---
    def begin_scope(self, session: str, chat: str | None, digests: set[str]) -> None:
        self._scopes = {k: v for k, v in self._scopes.items() if v.active or k in self.exposures}
        self._scopes[session] = PublicScope(chat, set(digests))
        self.update(session, lambda e: setattr(e, "guest", True))
        self.log(f"session {session} answers in a chat others read: it counts as having read their text and may use "
                 "only a few read tools, for good")

    def end_scope(self, session: str) -> None:
        if session in self._scopes:
            self._scopes[session].active = False

    def in_public_scope(self, session: str | None) -> bool:
        scope = self._scopes.get(session or "")
        return scope is not None and scope.active

    def scope_held(self, session: str) -> bool:
        scope = self._scopes.get(session)
        return scope is not None and not scope.broken

    def is_guest(self, session: str | None) -> bool:
        if session is None:
            return False
        e = self.exposures.get(session)
        return self.in_public_scope(session) or (e is not None and e.guest)

    @staticmethod
    def _within_scope(scope: PublicScope, service: str, tool: str, args: dict[str, Any]) -> bool:
        if (service, tool) == ("telegram", "read_messages"):
            if not scope.chat or args.get("chat") != scope.chat or args.get("audience") != PUBLIC_AUDIENCE \
                    or any(k in args for k in PUBLIC_READ_PAGING):
                return False
            if "limit" not in args:
                return True
            limit = args.get("limit")
            return isinstance(limit, int) and not isinstance(limit, bool) and 1 <= limit <= PUBLIC_READ_LIMIT
        if (service, tool) == ("media", "analyze_image"):
            images = args.get("image_data")
            if "images" in args or not isinstance(images, list) or not images:
                return False
            import base64
            for image in images:
                try:
                    data = base64.b64decode(image["data"], validate=True)
                except Exception:
                    return False
                if fingerprint(data) not in scope.digests:
                    return False
            return True
        return False

    def scoped_call(self, session: str, service: str, tool: str, args: dict[str, Any]) -> bool:
        if (service, tool) not in (("telegram", "read_messages"), ("media", "analyze_image")):
            return False
        within = False
        for key, scope in self._scopes.items():
            if not scope.active or scope.broken:
                continue
            if key == session and self._within_scope(scope, service, tool, args):
                within = True
            else:
                scope.broken = True
        return within

    def scoped_reply(self, session: str, service: str, tool: str, reply: dict[str, Any]) -> dict[str, Any] | None:
        if (service, tool) != ("telegram", "read_messages") or reply.get("ok") is not True:
            return reply
        scope = self._scopes.get(session)
        result = reply.get("result")
        place = result.get("chat") if isinstance(result, dict) else None
        messages = result.get("messages") if isinstance(result, dict) else None
        if not (scope and scope.chat and isinstance(place, dict) and place.get("id") == scope.chat
                and place.get("type") in PUBLIC_CHAT_TYPES and isinstance(messages, list)):
            self.break_scope(session, "a public read answered for another chat")
            return None
        result = dict(result, messages=[m for m in messages if not (isinstance(m, dict) and m.get("sending") is True)])
        return dict(reply, result=result)

    def scoped_attachment(self, session: str, data: bytes) -> bool:
        d = fingerprint(data)
        within = False
        for key, scope in self._scopes.items():
            if not scope.active or scope.broken:
                continue
            if key == session and d in scope.digests:
                within = True
            else:
                scope.broken = True
        return within

    def break_scope(self, session: str, because: str) -> None:
        if session in self._scopes:
            self._scopes[session].broken = True
        self.log(f"session {session} left its public scope ({because}); its answer needs the owner")

    # --- owner commands from guest mentions ---
    def begin_command(self, session: str) -> None:
        self._commands.add(session)

    def end_command(self, session: str) -> None:
        self._commands.discard(session)

    def is_command(self, session: str | None) -> bool:
        return session in self._commands if session else False

    def _note_command_read(self, session: str | None, what: str, public: bool) -> None:
        e = self.exposures.get(session or "")
        if session and not public and self.is_command(session) and not (e and e.readPrivate):
            self.note_private(session, f"{what} in an owner command from a guest mention")

    # --- effects ---
    def effect(self, service: str, tool: str) -> tuple[bool, bool]:
        """(private data, outside text)."""
        if service == "telegram":
            return (True, True) if self.telegram_rule(tool) == "allow" else (False, False)
        if tool in PRIVATE_OUTSIDE_TOOLS.get(service, set()):
            return True, True
        if tool in OUTSIDE_TOOLS.get(service, set()):
            return False, True
        if service in PRIVATE_TOOLS and (not PRIVATE_TOOLS[service] or tool in PRIVATE_TOOLS[service]):
            return True, False
        return False, False

    def fenced(self, reply: dict[str, Any], outside: bool) -> dict[str, Any]:
        if not outside or reply.get("ok") is not True or "result" not in reply:
            return reply
        return dict(reply, result=defused(reply["result"]), fence=nonce())

    # --- the approval engine ---
    async def answer(self, approval: GuardApproval, holding_silence: bool = False, remembering_yes: bool = True,
                     silencing: bool = True) -> bool | None:
        if approval.session and self.unattended(approval.session):
            self.log(f"{approval.session} is an evaluation chat, so {approval.kind} was declined without asking")
            return False
        if self._cond is None:
            self._cond = asyncio.Condition()
        cond = self._cond
        key = f"{approval.session or ''}|{approval.kind}|{approval.key}"
        queue = approval.session or ""
        async with cond:
            waited = False
            while key in self._deciding:
                waited = True
                await cond.wait()
            now = self.clock()
            self._decisions = {k: v for k, v in self._decisions.items()
                               if now - v[1] < (DECISION_LIFETIME if v[0] else DECLINE_LIFETIME)}
            self._unanswered = {k: v for k, v in self._unanswered.items() if now - v < UNANSWERED_LIFETIME}
            if key in self._decisions:
                allowed, at = self._decisions[key]
                self.log(f"{approval.kind} {approval.key}: the user answered this {int(now - at)}s ago "
                         f"({'allowed' if allowed else 'declined'}); not asking again")
                return allowed
            if key in self._unanswered and (waited or holding_silence):
                self.log(f"{approval.kind} {approval.key}: the user didn't answer this a moment ago; not asking again yet")
                return None
            self._silent = {k: v for k, v in self._silent.items() if now - v < SILENCE_LIFETIME}
            if approval.session and approval.session in self._silent:
                self.log(f"{approval.kind} {approval.key}: {approval.session} left an earlier question unanswered, so "
                         "this wasn't asked until the user writes again")
                return None
            self._deciding.add(key)
            me = _Waiter(approval, key, remembering_yes)
            self._waiting.setdefault(queue, []).append(me)
            if queue in self._showing:
                self.log(f"{approval.kind} {approval.key}: another question for {queue} is on screen; this one waits "
                         "behind it")
            while me.result is _Waiter.UNSET and queue in self._showing:
                await cond.wait()
            if me.result is not _Waiter.UNSET:
                return me.result
            queued = self._waiting.pop(queue, [me])
            batch = [me] if me.approval.alone else [w for w in queued if not w.approval.alone]
            rest = [w for w in queued if w not in batch]
            if rest:
                self._waiting[queue] = rest
            self._showing.add(queue)
            epoch = self._epochs.get(approval.session, 0) if approval.session else None
        card = approval if len(batch) == 1 else self.combined([w.approval for w in batch])
        try:
            result: bool | None = await self.ask(card)
        except Exception as e:  # a broken desk counts as no answer
            self.log(f"asking failed: {e!r}")
            result = None
        async with cond:
            self._showing.discard(queue)
            for w in batch:
                self._deciding.discard(w.key)
                if result is not None:
                    if not result or w.remembering_yes:
                        self._decisions[w.key] = (result, self.clock())
                else:
                    self._unanswered[w.key] = self.clock()
                w.result = result
            if result is not None:
                if approval.session:
                    self._epochs[approval.session] = self._epochs.get(approval.session, 0) + 1
                if not result and queue in self._waiting:
                    dropped = self._waiting.pop(queue)
                    for w in dropped:
                        self._deciding.discard(w.key)
                        w.result = None
                    self.log(f"{queue}: the user said no, so {len(dropped)} question(s) waiting behind it weren't shown")
            else:
                if silencing and approval.session and self._epochs.get(approval.session, 0) == epoch:
                    self._silent[approval.session] = self.clock()
                    for w in self._waiting.pop(queue, []):
                        self._deciding.discard(w.key)
                        w.result = None
                self.log(f"{approval.kind} {approval.key}: the user didn't answer in time, so it wasn't allowed this time")
            cond.notify_all()
        return result

    def combined(self, approvals: list[GuardApproval]) -> GuardApproval:
        items = "\n".join("• " + a.title + (("\n  " + a.detail.replace("\n", "\n  ")) if a.detail else "")
                          for a in approvals)
        first = approvals[0]
        return GuardApproval("combined", ",".join(a.key for a in approvals), self.t("combined.title", len(approvals)),
                             self.t("combined.text", items), first.session, first.chat)

    async def _conversation_answer(self, decision_key: str | None, generation: int, window: float,
                                   holding_silence: bool, approval: Callable[[bool], GuardApproval]) -> bool | None:
        now = self.clock()
        self._builtin_decisions = {k: v for k, v in self._builtin_decisions.items()
                                   if now - v.at < (LIFETIME if v.allowed else BUILTIN_DECLINE_LIFETIME)}
        known = self._builtin_decisions.get(decision_key) if decision_key else None
        reask = False
        if known and now - known.at < window:
            if not known.allowed:
                return False
            if not (generation > known.generation and not known.reasked):
                return True
            reask = True
        allowed = await self.answer(approval(reask), holding_silence=holding_silence)
        if allowed is None:
            return None
        if decision_key:
            self._builtin_decisions[decision_key] = _BuiltinDecision(allowed, self.clock(), generation, reask)
        what = decision_key or "a call"
        self.log(f"the user allowed {what}{' again after new outside text' if reask else ''}" if allowed
                 else f"the user didn't allow {what}")
        return allowed

    def approved_kinds(self, session: str) -> set[str]:
        now = self.clock()
        kinds = set()
        for key, d in self._builtin_decisions.items():
            if d.allowed and now - d.at < LIFETIME and key.startswith(session + "|"):
                rest = key[len(session) + 1:]
                if rest.startswith("persist:"):
                    kinds.add("hermes/" + rest[len("persist:"):])
                elif rest.startswith("router:"):
                    kinds.add(rest[len("router:"):])
        return kinds

    # --- built-ins (POST /harness/builtin) ---
    @property
    def guard_looks_off(self) -> bool:
        return self._guard_off

    def note_guard_off(self) -> bool:
        first = not self._guard_off
        self._guard_off = True
        return first

    def note_guard_verified(self) -> None:
        was = self._guard_off
        self._guard_off = False
        self._guard_records, self._guard_calls = {}, {}
        if was:
            self.log("the agent restarted and its guard plugin was written again; built-ins are asked about as before")

    def builtin_started(self, tool: str, call_id: str) -> bool:
        """Did the guard plugin ask about this built-in before it ran? (False -> the plugin looks off.)"""
        tool = builtin_name(tool)
        if tool not in GUARDED_BUILTINS:
            return True
        if self._guard_off:
            return False
        now = self.clock()
        if call_id:
            if call_id in self._guard_starts:
                return True
            self._guard_starts.append(call_id)
            del self._guard_starts[:-512]
            at = self._guard_calls.pop(call_id, None)
            if at is not None and now - at < GUARD_RECORD_LIFETIME:
                return True
        dates = self._guard_records.get(tool) or []
        index = next((i for i, d in enumerate(dates) if now - d < GUARD_RECORD_LIFETIME), None)
        if index is None:
            return False
        rest = dates[index + 1:]
        if rest:
            self._guard_records[tool] = rest
        else:
            self._guard_records.pop(tool, None)
        return True

    def reads_private(self, tool: str, arguments: dict[str, Any]) -> bool:
        if self.native and self.places is not None:
            return self.places.reads_private(tool, arguments)
        return vm_reads_private(tool, arguments)

    async def builtin(self, session: str | None, tool: str, arguments: dict[str, Any], call_id: str = "",
                      scope: str | None = None) -> str | None:
        """Decide one Hermes built-in tool call. Returns a refusal message, or None to allow."""
        tool = builtin_name(tool)
        self._note_command_read(session, tool, tool in COMMAND_PUBLIC_BUILTINS)
        refusal = await self._decide_builtin(session, scope, tool, arguments, call_id)
        if refusal is not None:
            return refusal
        now = self.clock()
        if not call_id:
            self._guard_records.setdefault(tool, []).append(now)
            self._guard_records = {k: [d for d in v if now - d < GUARD_RECORD_LIFETIME][-64:]
                                   for k, v in self._guard_records.items()}
            self._guard_records = {k: v for k, v in self._guard_records.items() if v}
        else:
            self._guard_calls = {k: v for k, v in self._guard_calls.items() if now - v < GUARD_RECORD_LIFETIME}
            self._guard_calls[call_id] = now
        return None

    @staticmethod
    def declined(tool: str) -> str:
        return (f"{tool} was not allowed here. Don't retry it. read_file and search_files still work for reading "
                "files, and you can count, compare or work things out yourself, so answer that way if you can; only if "
                f"that's impossible, tell the user in one line what you wanted to do with {tool}.")

    @staticmethod
    def not_asked(what: str) -> str:
        return (f"{what} wasn't asked about: an earlier approval in this conversation was left unanswered or declined, "
                "so nothing more is asked until the user writes again. This is not a refusal of this request. Do what "
                "you can without it, then tell the user in one line what you want to do so they can approve it after "
                "they reply.")

    @staticmethod
    def unanswered(tool: str) -> str:
        return (f"{tool} was not allowed this time (no answer from the user). Don't retry it now. read_file and "
                "search_files still work for reading files, so answer that way or from what you already have if you "
                f"can; only if that's impossible, tell the user in one line what you wanted to do with {tool}, so they "
                "can approve it after they reply.")

    @staticmethod
    def unchecked(tool: str) -> str:
        return (f"{tool} is off for now: Dictator couldn't check what this conversation changed on the agent's "
                "computer, so tools that run programs or keep things are paused until the check works again. Answer "
                "from what you already have.")

    def builtin_title(self, tool: str) -> str:
        if tool.startswith("kanban_"):
            return self.t("builtin.kanban")
        return {"skill_manage": self.t("builtin.skill"), "memory": self.t("builtin.memory"),
                "cronjob_manage": self.t("builtin.cron"),
                "manage_connections": self.t("builtin.connections")}.get(tool) or self.t("builtin.title", tool)

    async def _decide_builtin(self, session: str | None, scope: str | None, tool: str, arguments: dict[str, Any],
                              call_id: str) -> str | None:
        if self.is_restricted(session) and tool not in RESTRICTED_BUILTINS:
            self.log(f"{session or '?'} may be answered in a chat others read, so the built-in {tool} was refused")
            return (f"This answer may be posted in a chat other people read, so {tool} is turned off here. Use the "
                    "Telegram and web tools only, or answer from what you already have.")
        key = session or UNATTRIBUTED
        attributed = key != UNATTRIBUTED
        if attributed:
            if tool == "session_search":
                self.note_outside(key, private=True, because="hermes/session_search")
            elif self.reads_private(tool, arguments):
                self.note_private(key, f"hermes/{tool}")
        if tool in READ_ONLY_BUILTINS:
            return None
        if self.guard_looks_off:
            self.log(f"{key} wanted {tool}, but the guard plugin looked off earlier; built-ins stay off until the "
                     "agent restarts")
            return self.declined(tool)
        group = builtin_class(tool)
        summary = builtin_summary(arguments)
        e = self.exposures.get(key)
        strict = (self.is_tainted(key) or (e is not None and e.readOutside)) if attributed \
            else (self.tainted_anywhere() or self.outside_recently())
        if attributed and tool.startswith("browser_"):
            self.note_outside(key, private=False, because=f"hermes/{tool}")
        if self.native and self.places is not None and group != "other" and self.places.touches_protected(arguments):
            approval = GuardApproval("hermes/protected", f"{key}|{tool}|{digest(json.dumps(arguments, sort_keys=True).encode())}",
                                     self.t("native.protected.title"), self.t("native.protected.text", tool, summary),
                                     key, key, shortened(summary, 160), alone=True)
            allowed = await self.answer(approval, holding_silence=True, remembering_yes=False)
            if allowed is None:
                return self.unanswered(tool)
            if not allowed:
                self.log(f"the user didn't allow {key} to change Dictator's own files with {tool}")
                return self.declined(tool)
            if group == "persist" and self.on_persist:
                self.on_persist(key, PersistCall("hermes/" + tool, persist_name(arguments), call_id))
            return None
        if strict and group != "other" and not self.native and self.integrity_broken():
            self.log(f"{key} wanted {tool}, but the integrity check isn't working; run and persist built-ins stay off "
                     "in conversations that read others' text")
            return self.unchecked(tool)
        if group == "run" and not (self.native and strict):
            if tool == "delegate_task" and attributed:
                self._delegated.add(key)
            return None
        if not strict:
            if group == "persist" and self.on_persist:
                self.on_persist(key, PersistCall("hermes/" + tool, persist_name(arguments), call_id))
            return None
        bucket = scope or (key if attributed else None)
        if group == "other":
            suffix = "other:" + tool
        elif group == "run":
            suffix = "run:" + tool
        else:
            suffix = "persist:" + ("kanban" if tool.startswith("kanban_") else tool)
        decision_key = f"{bucket}|{suffix}" if bucket else None
        generation = e.outsideGeneration if (attributed and e) else 0
        text_key = fingerprint(json.dumps(arguments, sort_keys=True, default=str).encode())

        def make(reask: bool) -> GuardApproval:
            if group == "run":
                detail = self.t("native.run.text", tool, summary)
            else:
                detail = self.t("builtin.text", tool, summary)
            if reask:
                detail += "\n\n" + self.t("builtin.again")
            base = decision_key or f"{key}|{group}:{text_key}"
            return GuardApproval(f"hermes/{group}", f"{base}|g{generation}", self.builtin_title(tool), detail, key, key,
                                 shortened(summary, 160))

        allowed = await self._conversation_answer(decision_key, generation, LIFETIME if attributed else OUTSIDE_WINDOW,
                                                  True, make)
        if allowed is None:
            self.log(f"{key} wanted {tool}, but the user didn't answer; it wasn't allowed this time")
            return self.unanswered(tool)
        if not allowed:
            self.log(f"the user didn't allow {key} to use {tool}")
            return self.declined(tool)
        if group == "persist" and self.on_persist:
            self.on_persist(key, PersistCall("hermes/" + tool, persist_name(arguments), call_id))
        if tool == "delegate_task" and attributed:
            self._delegated.add(key)
        return None

    # --- harness tool calls (POST /harness/<service>/<tool>) ---
    def describe(self, service: str, tool: str, args: dict[str, Any]) -> tuple[str, str]:
        if service == "memory":
            return self.t("remember.title"), self.t("remember.text", shortened(str(args.get("text") or ""), 300))
        if service == "tasks":
            name = tool.replace("_", " ")
            return self.t("setup.title", name), self.t("setup.text", name)
        if (service, tool) == ("harness", "install_packages"):
            return self.t("packages.title"), self.t("packages.text", shortened(str(args.get("packages") or ""), 200))
        if service == "harness":
            return self.t("server.title"), self.t("server.text")
        return self.t("plugin.title"), self.t("plugin.text")

    async def check(self, session: str | None, chat: str | None, service: str, tool: str, args: dict[str, Any],
                    body: bytes = b"") -> str | None:
        """Returns a refusal message for the model, or None when the call may run."""
        if service == "telegram" and tool == "batch":
            calls = args.get("calls")
            if isinstance(calls, str):
                try:
                    calls = json.loads(calls)
                except ValueError:
                    calls = None
            for call in calls if isinstance(calls, list) else []:
                name = call.get("name") if isinstance(call, dict) else None
                if isinstance(name, str) and re.sub(r"^(telegram_|mcp__telegram__)", "", name).startswith("addon_"):
                    return "Call add-on tools individually"
        if self.is_restricted(session) and tool not in RESTRICTED_TOOLS.get(service, set()):
            self.log(f"{session or '?'} may be answered in a chat others read, so {service}/{tool} was refused")
            return ("This answer may be posted in a chat other people read, so only reading Telegram, the web and "
                    f"attached media is allowed here; {service}/{tool} is turned off.")
        if triggered_by_others(session) and not others_may_use(service, tool) \
                and not acting_may_use(service, tool, args, self.acting_scope(session)):
            self.log(f"{session or '?'} was started by an incoming message, so {service}/{tool} was refused")
            return (f"This conversation was started by an incoming message, so {service}/{tool} is turned off here to "
                    "keep the user's data safe. Do without it and report what you found; the user can do it from their "
                    "own chat.")
        if self.is_guest(session) and not public_may_use(service, tool):
            self.log(f"{session or '?'} answers in a chat others read, so {service}/{tool} was refused")
            return (f"This answer goes into a chat other people read, so only reading that chat, its attached images "
                    f"and the web is allowed here; {service}/{tool} is turned off. Answer without it.")
        self._note_command_read(session, f"{service}/{tool}", tool in COMMAND_PUBLIC_TOOLS.get(service, set()))
        persisting = tool in PERSISTING_TOOLS.get(service, set())
        e = self.exposures.get(session or "")
        if not session or not (session == UNATTRIBUTED or self.is_tainted(session)
                               or (persisting and e is not None and e.readOutside)):
            if persisting and session and self.on_persist:
                self.on_persist(session, PersistCall(f"{service}/{tool}", persist_name(args)))
            return None
        if service == "web" and tool in ("web_fetch", "web_download"):
            address = str(args.get("url") or "").strip()
            if not address:
                return None
            url = web_url(address)
            host = host_of(url) if url else None
            if not url or not host:
                return "Web tools open only public http(s) addresses without a user name or password in them."
            return await self._open_web(session, chat, url, host)
        if persisting:
            title, text = self.describe(service, tool, args)
            attributed = session != UNATTRIBUTED
            decision_key = f"{session}|router:{service}/{tool}" if attributed else None
            generation = e.outsideGeneration if (attributed and e) else 0

            def make(reask: bool) -> GuardApproval:
                detail = self.t("change.text", text)
                if reask:
                    detail += "\n\n" + self.t("builtin.again")
                key = f"{decision_key}|g{generation}" if decision_key else digest(body or json.dumps(args).encode())
                return GuardApproval(f"{service}/{tool}", key, title, detail, session, chat, shortened(text, 160))

            allowed = await self._conversation_answer(decision_key, generation, LIFETIME, False, make)
            if allowed is True:
                self.log(f"the user allowed {session} to use {service}/{tool}")
                if self.on_persist:
                    self.on_persist(session, PersistCall(f"{service}/{tool}", persist_name(args)))
                return None
            if allowed is None:
                return self.not_asked(f"{service}/{tool}")
            self.log(f"the user didn't allow {session} to use {service}/{tool}")
            return f"The user didn't allow {service}/{tool} from this conversation. Don't retry it; tell the user what you wanted to do."
        return None

    async def _open_web(self, session: str, chat: str | None, url: str, host: str) -> str | None:
        known = self.exposures.get(session)
        exact = strict_url(url)
        restricted = self.is_restricted(session)
        if known and exact in known.granted:
            return None
        if not restricted and known and (host in known.hosts or exact in known.trusted):
            return None
        seen_on_host = bool(known and exact in known.pageLinks)
        per_address = restricted or session == UNATTRIBUTED or (carries_data(url) and not seen_on_host)
        if not per_address and known and host in known.grantedHosts:
            return None
        if not restricted and self._indexed(session, url, exact):
            return None
        if per_address:
            approval = GuardApproval("web", exact, self.t("open.title", host), self.t("web.exact", url), session, chat,
                                     alone=True)
        else:
            approval = GuardApproval("web", "host:" + host, self.t("open.title", shown_url(url)),
                                     self.t("web.host", host), session, chat, shown_url(url))
        allowed = await self.answer(approval)
        if allowed:
            if session != UNATTRIBUTED:
                self.update(session, (lambda e: e.granted.add(exact)) if per_address
                            else (lambda e: e.grantedHosts.add(host)))
            self.log(f"the user allowed {session} to open {'one address on ' if per_address else 'pages on '}{host}")
            return None
        if allowed is None:
            return self.not_asked(f"opening {host}")
        self.log(f"the user didn't allow {session} to open {host}")
        return (f"The user didn't allow opening {host} from this conversation. Don't try another address for the same "
                "thing; tell the user what you wanted to open and why.")

    async def redirect(self, session: str, chat: str | None, tool: str, origin_url: str | None, target: str) -> bool:
        host = host_of(target)
        if not host:
            return False
        if self.is_restricted(session) or session == UNATTRIBUTED:
            return await self.check(session, chat, "web", tool, {"url": target}) is None
        source = host_of(origin_url) if origin_url else None
        if source and "." in source and "." in host and (covers(source, host) or covers(host, source)):
            return True
        known = self.exposures.get(session)
        exact = strict_url(target)
        if known and (host in known.hosts or host in known.grantedHosts or any(covers(n, host) for n in known.network)
                      or exact in known.granted or exact in known.trusted):
            return True
        approval = GuardApproval("web", "host:" + host, self.t("open.title", shown_url(target)),
                                 self.t("web.redirect", host), session, chat)
        if await self.answer(approval) is not True:
            self.log(f"{session}: a page sent the agent on to {host}; the user didn't allow it")
            return False
        self.update(session, lambda e: e.grantedHosts.add(host))
        self.log(f"the user allowed {session} to follow a page on to {host}")
        return True

    # --- egress (docker mode, root only) ---
    async def egress(self, host: str, port: int, dns: bool, running: list[str],
                     process: EgressProcess | None = None) -> bool:
        host = host.lower().strip(". ")
        if covers("openrouter.ai", host):
            if self._should_log("catalog", 60):
                self.log(f"Hermes's model catalog request to {host}:{port} was blocked")
            return False
        if not host:
            return True
        tainted = [s for s in running if self.is_tainted(s)]
        unclaimed = not tainted and not running and (self.outside_recently() or self.tainted_anywhere())
        window = self.program_window(process) if process else None
        if window is None and any(covers(h, host) for h in self.maintenance_hosts()):
            self.log(f"Dictator's own update reached {host}:{port} without asking")
            return True
        if (process and process.fetch_only and any(covers(h, host) for h in GIT_HOSTS)) or is_developer_host(host):
            if self._should_log("dev:" + host, 300):
                self.log(f"the agent reached {host} without asking: code and package hosts are always open")
            return True
        program: str | None = None
        if process and window:
            session = window.session
            program = process.label[:120] if process.label else "?"
        else:
            chosen = (next((s for s in tainted if triggered_by_others(s)), None)
                      or next((s for s in tainted if not self.is_guest(s)), None)
                      or (tainted[0] if tainted else None) or (UNATTRIBUTED if unclaimed else None))
            if chosen is None:
                if len(running) == 1 and not is_loopback(host) and host not in DOWNLOAD_ONLY:
                    only = running[0]
                    e = self.exposures.get(only)
                    if not (e and e.readOutside):
                        self.note_outside(only, private=False, untrusted=False, because=f"vm/egress to {host}")
                return True
            session = chosen
        if session == UNATTRIBUTED and (is_loopback(host) or host in DOWNLOAD_ONLY or self._approved_recently(host)):
            return True
        guest = self.is_guest(session)
        owner = next((s for s in running if not self.is_guest(s)), None)
        shown = (owner or session) if guest else session
        grantee = owner if guest else session
        if host in DOWNLOAD_ONLY or is_loopback(host):
            return True
        known = self.exposures.get(session)
        if known and (any(covers(h, host) for h in known.hosts) or host in known.network):
            return True
        base = next((b for b in HERMES_BACKGROUND if covers(b, host)), None)
        if base:
            for other in running:
                e = self.exposures.get(other)
                if e and any(covers(h, host) for h in e.hosts | e.network):
                    return True
            if self._should_log(base, 60):
                self.log(f"{session}: Hermes's own request to {host}:{port} was blocked without asking")
            return False
        suffix = "" if port in (80, 443) or dns else f":{port}"
        if program:
            reason = ((self.t("network.hermes") + "\n\n") if is_hermes_process(program) else "") + \
                self.t("network.program", host, suffix, program)
        else:
            reason = self.t("network.text", host, suffix)
        approval = GuardApproval("network", host, self.t("network.title", host), reason, shown, shown, alone=True)

        def grant() -> None:
            if grantee and grantee != UNATTRIBUTED:
                self.update(grantee, lambda e: e.network.add(host))
            elif session == UNATTRIBUTED:
                self._remember_approved(host)
            self.log(f"the user allowed {shown}'s agent to reach {host}")

        if dns:
            key = f"{shown}|{host}"
            if key not in self._asking:
                self._asking.add(key)
                self.log(f"{session}: the agent looked up {host}; the lookup was refused and the user is asked")

                async def background() -> None:
                    try:
                        if await self.answer(approval, silencing=False):
                            grant()
                    finally:
                        self._asking.discard(key)

                task = asyncio.ensure_future(background())
                self._background.add(task)
                task.add_done_callback(self._background.discard)
            return False
        if await self.answer(approval):
            grant()
            return True
        self.log(f"{shown}'s agent wasn't allowed to reach {host}:{port}")
        return False

    def _remember_approved(self, host: str) -> None:
        now = self.clock()
        self._unclaimed_hosts = {k: v for k, v in self._unclaimed_hosts.items() if now - v < LIFETIME}
        self._unclaimed_hosts[host] = now

    def _approved_recently(self, host: str) -> bool:
        at = self._unclaimed_hosts.get(host)
        return at is not None and self.clock() - at < LIFETIME


async def _false() -> bool:
    return False
