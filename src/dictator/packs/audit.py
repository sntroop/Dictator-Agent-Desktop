"""A security check of the agent's own setup (the audit side of ECC's AgentShield, for Dictator's Hermes).

Looks at what could make the agent act against the user without them noticing: skills (the agent writes some
itself, sometimes from web pages), shell hooks and Hermes plugins that run code on every tool call, MCP servers,
inline-shell skills, and Dictator's own permission switches. Read-only: it reports, the user decides.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from . import materialize, shield
from .manager import HOOKS_DIR
from .text import t

OWN_PLUGINS = frozenset({"harness-web", "harness-guard", "harness-context", "harness-activity"})
MAX_SKILLS = 400


def _finding(area: str, severity: str, title: str, detail: str = "", path: str = "") -> dict[str, Any]:
    return {"area": area, "severity": severity, "title": title, "detail": detail[:400], "path": path}


def _config(hermes_home: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load((hermes_home / "config.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def audit(harness: Any, hermes_home: Path | None) -> dict[str, Any]:
    out: list[dict[str, Any]] = []
    cfg = harness.config
    if getattr(cfg, "lockdown", False):
        out.append(_finding("dictator", "low", t("audit.lockdown", harness)))
    if harness.bypass_permissions():
        out.append(_finding("dictator", "medium", t("audit.bypass", harness), t("audit.bypass.d", harness)))
    if getattr(cfg, "autoApprove", False):
        out.append(_finding("dictator", "medium", t("audit.auto", harness), t("audit.auto.d", harness)))
    if hermes_home is None or not hermes_home.is_dir():
        out.append(_finding("agent", "low", t("audit.remote", harness), t("audit.remote.d", harness)))
        return _report(out, 0)
    hermes = _config(hermes_home)
    own_services = set(getattr(harness, "tool_services", {}) or {})
    # shell hooks
    hooks = hermes.get("hooks")
    marker = str(Path(*HOOKS_DIR))
    if isinstance(hooks, dict):
        for event, entries in hooks.items():
            for e in entries if isinstance(entries, list) else []:
                command = str(e.get("command", "")) if isinstance(e, dict) else str(e)
                if marker not in command:
                    out.append(_finding("hooks", "high", t("audit.hook", harness, event=event),
                                        t("audit.hook.d", harness, command=command), "config.yaml"))
    if hermes.get("hooks_auto_accept") is True:
        out.append(_finding("hooks", "high", t("audit.hook_auto", harness),
                            "hooks_auto_accept: true in config.yaml", "config.yaml"))
    skills_cfg = hermes.get("skills") if isinstance(hermes.get("skills"), dict) else {}
    if skills_cfg.get("inline_shell") is True:
        out.append(_finding("skills", "high", t("audit.inline", harness),
                            "skills.inline_shell: true in config.yaml", "config.yaml"))
    for extra in skills_cfg.get("external_dirs") or []:
        out.append(_finding("skills", "medium", t("audit.external", harness), str(extra), "config.yaml"))
    # MCP servers and plugins
    servers = hermes.get("mcp_servers") if isinstance(hermes.get("mcp_servers"), dict) else {}
    for sid, spec in servers.items():
        if sid in own_services:
            continue
        command = ""
        if isinstance(spec, dict):
            command = " ".join(str(x) for x in [spec.get("command", ""), *(spec.get("args") or [])] if x) \
                or str(spec.get("url", ""))
        out.append(_finding("mcp", "medium", t("audit.mcp", harness, sid=sid),
                            t("audit.mcp.d", harness, command=command), "config.yaml"))
    plugins_dir = hermes_home / "plugins"
    if plugins_dir.is_dir():
        for p in sorted(plugins_dir.iterdir()):
            if p.is_dir() and p.name not in OWN_PLUGINS:
                out.append(_finding("plugins", "high", t("audit.plugin", harness, name=p.name),
                                    t("audit.plugin.d", harness), str(p)))
    # skills
    skills_root = hermes_home / "skills"
    scanned = 0
    if skills_root.is_dir():
        bundled = _bundled(skills_root)
        packs = {p.name for p in skills_root.iterdir() if (p / materialize.MANIFEST).exists()}
        for md in sorted(skills_root.rglob("SKILL.md"))[:MAX_SKILLS]:
            folder = md.parent
            scanned += 1
            found = [f for f in shield.scan_folder(folder) if f.severity in ("block", "high", "medium")]
            if not found:
                continue
            worst = shield.verdict(found)
            severity = {"blocked": "high", "risky": "high", "caution": "medium"}[worst]
            rel = folder.relative_to(skills_root).as_posix()
            top = rel.split("/", 1)[0]
            origin = ("bundled" if folder.name in bundled else "dictator" if top == "harness"
                      else "pack" if top in packs else "agent")
            if origin == "agent" and severity == "medium":
                severity = "high"                    # the agent wrote it, possibly from a web page
            label = t(f"origin.{origin}", harness, pack=top)
            out.append(_finding("skills", severity, t("audit.skill", harness, rel=rel, origin=label,
                                                      title=found[0].title),
                                "; ".join(f"{f.title} ({f.file}:{f.line}: {f.excerpt[:80]})" for f in found[:3]),
                                str(folder)))
    return _report(out, scanned)


def _bundled(skills_root: Path) -> set[str]:
    try:
        lines = (skills_root / ".bundled_manifest").read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {line.split(":", 1)[0].strip() for line in lines if line.strip()}


def _report(findings: list[dict[str, Any]], scanned: int) -> dict[str, Any]:
    order = {"block": 0, "high": 1, "medium": 2, "low": 3}
    findings.sort(key=lambda f: order.get(f["severity"], 9))
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in ("high", "medium", "low")}
    return {"skills_scanned": scanned, "counts": counts, "findings": findings[:80]}
