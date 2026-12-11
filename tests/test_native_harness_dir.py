"""Native mode: the `~/.harness` that SOUL.md, the handbook and the tools name is where the agent's own `~` points
(Hermes keeps the user's real home), and secrets.env reaches it there with LF endings. Docker mode is unchanged."""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

from dictator.cli import installer
from dictator.core.config import HarnessConfig
from dictator.guest import bootstrap as gb
from dictator.guest.soul import handbook, soul

HARNESS_MCP = Path(gb.__file__).parent / "files" / "harness_mcp.py"
NAMED = re.compile(r"~/\.harness/([A-Za-z_.-]+\.(?:md|env))")


@pytest.fixture()
def user(tmp_path, monkeypatch):
    """A fake Windows user folder that both HOME and USERPROFILE point at, plus Dictator's data folder."""
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("DICTATOR_HOME", str(tmp_path / "dictator"))
    monkeypatch.setenv("DICTATOR_INSECURE_SECRETS", "1")
    return home


@pytest.fixture()
def runtime(user):
    from dictator.agent.native import NativeRuntime
    from dictator.core.harness import Harness
    from dictator.tools.secrets_service import SecretRequests

    harness = Harness()
    harness.components["secret_requests"] = SecretRequests(harness)
    return NativeRuntime(harness)


def test_first_native_boot_has_time_to_prepare_dependencies(runtime):
    from dictator.agent.runtime import BOOT_READY_TIMEOUT

    assert runtime.boot_ready_timeout() > BOOT_READY_TIMEOUT
    runtime.stamp.write_text("{}", encoding="utf-8")
    assert runtime.boot_ready_timeout() == BOOT_READY_TIMEOUT


async def test_installer_rejects_modified_download_and_cache(runtime, monkeypatch):
    import httpx

    from dictator.agent.native import HERMES_COMMIT, HERMES_TAG

    script = runtime.h.paths.cache / f"hermes-install-{HERMES_TAG}.ps1"
    script.write_bytes(b"modified cache")
    requested = []

    def download(request):
        requested.append(request.url.path)
        return httpx.Response(200, content=b"modified download")

    client = httpx.AsyncClient(transport=httpx.MockTransport(download))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        await runtime.install()
    assert requested == [f"/NousResearch/hermes-agent/{HERMES_COMMIT}/scripts/install.ps1"]
    assert script.read_bytes() == b"modified cache"


def test_fork_keeps_original_harness_files(runtime, user):
    original = user / ".harness" / "secrets.env"
    original.parent.mkdir()
    original.write_text("keep", encoding="utf-8")
    runtime.write_files()
    assert original.read_text(encoding="utf-8") == "keep"
    assert runtime.harness_dir == runtime.h.paths.home / "agent-home" / ".harness"


def test_guides_are_where_the_prompts_point(runtime, user):
    runtime.write_files()
    harness_dir = runtime.harness_dir
    assert (runtime.home / "SOUL.md").read_text(encoding="utf-8") == soul(runtime.h.config)
    assert (harness_dir / "ASSISTANT.md").read_text(encoding="utf-8") == handbook(runtime.h.config)
    assert (harness_dir / "PLUGINS.md").exists()
    assert (runtime.home / "harness" / "harness_mcp.py").exists()          # wiring stays in HERMES_HOME
    named = set(NAMED.findall(soul(runtime.h.config) + handbook(runtime.h.config)))
    assert {"ASSISTANT.md", "PLUGINS.md", "secrets.env"} <= named
    named.discard("MINIAPPS.md")         # the Mini Apps guide is not ported yet, in either mode
    for name in named:
        assert (harness_dir / name).is_file(), name


def test_secrets_reach_the_agent_at_boot_with_lf(runtime, user):
    requests = runtime.h.components["secret_requests"]
    requests.provide("GITHUB_TOKEN", "ghp_example'value")
    runtime.h.secrets.set("env:TGCLOUD_TOKEN", "never-for-the-agent")
    runtime.write_files()
    data = (runtime.harness_dir / "secrets.env").read_bytes()
    assert b"\r" not in data
    assert data == b"export GITHUB_TOKEN='ghp_example'\"'\"'value'\n"       # bash-quoted, host-only names left out
    requests.remove("GITHUB_TOKEN")
    runtime.write_files()
    assert (runtime.harness_dir / "secrets.env").read_bytes() == b""


def test_lockdown_empties_secrets_like_the_container(runtime, user):
    runtime.h.components["secret_requests"].provide("GITHUB_TOKEN", "ghp_example_value")
    runtime.h.config_store.set(lockdown=True)
    runtime.write_files()
    assert (runtime.harness_dir / "secrets.env").read_bytes() == b""


def test_stale_copies_from_the_old_locations_go(runtime, user):
    old_secrets = runtime.workspace / ".harness" / "secrets.env"
    old_guide = runtime.home / "harness" / "ASSISTANT.md"
    for path in (old_secrets, old_guide):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old", encoding="utf-8")
    runtime.write_files()
    assert not old_secrets.exists() and not old_guide.exists()


def test_mcp_servers_write_into_the_agents_harness_dir(runtime, user):
    runtime.api_port = 1
    runtime.h.tool_services.update({"secrets": object(), "plugins": object()})     # only membership matters
    settings, _unset = runtime.settings(2, "token")
    envs = [json.loads(v) for k, v in settings if k.startswith("mcp_servers.") and k.endswith(".env")]
    assert envs
    for env in envs:
        assert env["HARNESS_DIR"] == str(runtime.harness_dir)
        assert env["HOME"] == str(runtime.workspace)            # downloads and previews stay in the workspace


def load_harness_mcp(name: str):
    spec = importlib.util.spec_from_file_location(name, HARNESS_MCP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_harness_mcp_honours_harness_dir_and_writes_lf(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_DIR", str(tmp_path / "agent" / ".harness"))
    module = load_harness_mcp("harness_mcp_native")
    assert module.SECRETS_FILE == str(tmp_path / "agent" / ".harness" / "secrets.env")
    module.write_secrets("export A='1'\nexport B='2'\n")
    assert Path(module.SECRETS_FILE).read_bytes() == b"export A='1'\nexport B='2'\n"


def test_harness_mcp_in_the_container_keeps_home(monkeypatch):
    monkeypatch.delenv("HARNESS_DIR", raising=False)
    module = load_harness_mcp("harness_mcp_docker")
    path = module.os.path
    assert path.normpath(module.SECRETS_FILE) == path.normpath(path.expanduser("~/.harness/secrets.env"))


def test_docker_mode_is_unchanged():
    cfg = HarnessConfig(runMode="docker")
    assert "Then `source ~/.harness/secrets.env` and use the variable." in handbook(cfg)
    assert "~/.harness/ASSISTANT.md" in soul(cfg)
    script = gb.bootstrap_script(cfg, "key")
    assert 'fetch ASSISTANT.md "$HOME/.harness/ASSISTANT.md"' in script
    assert '/harness/secrets.env -o "$HOME/.harness/secrets.env"' in script
    assert "HARNESS_DIR" not in script


def test_native_handbook_loads_secrets_in_bash():
    book = handbook(HarnessConfig())
    assert "`source ~/.harness/secrets.env && …`" in book and "bash on Windows too" in book
    assert "Then `source ~/.harness/secrets.env` and use the variable." not in book


def test_remove_data_takes_the_agents_files_but_not_others(user):
    harness_dir = user / ".harness"
    (harness_dir / "plugins" / "github").mkdir(parents=True)
    (harness_dir / "plugins" / "github" / "GUIDE.md").write_text("guide", encoding="utf-8")
    for name in ("secrets.env", "ASSISTANT.md", "PLUGINS.md"):
        (harness_dir / name).write_text("x", encoding="utf-8")
    (harness_dir / "notes.txt").write_text("someone else's", encoding="utf-8")
    installer.remove_agent_files(harness_dir)
    assert sorted(p.name for p in harness_dir.iterdir()) == ["notes.txt"]
    (harness_dir / "notes.txt").unlink()
    (harness_dir / "secrets.env").write_text("x", encoding="utf-8")
    installer.remove_agent_files(harness_dir)
    assert not harness_dir.exists()
