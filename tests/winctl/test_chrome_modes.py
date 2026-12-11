"""Which Chrome the agent drives: the user's own (Playwright Extension, "Dictator" tab group) or a fallback window."""
from __future__ import annotations

import json

import pytest

from dictator.core.harness import Harness
from dictator.core.paths import Paths
from dictator.winctl import chrome, install
from dictator.winctl.mcp_servers import MCPServers

FAILED = ("Playwright extension did not connect within 5s after opening the connect page. Make sure the extension "
          "is installed in the Chrome profile")


async def _never(_request):
    raise AssertionError("no prompt expected")


def prefs(tmp_path, *, chrome_ok=True, edge_ok=True, profiles=("Profile 2",)):
    return chrome.ChromePrefs(tmp_path / "chrome.json", chrome=lambda: chrome_ok, edge=lambda: edge_ok,
                              profiles=lambda browser: list(profiles))


def value(args, flag):
    return args[args.index(flag) + 1]


def test_own_chrome_works_in_its_named_tab_group(tmp_path):
    plan = prefs(tmp_path).plan()
    assert plan.kind == "own" and plan.browser == "chrome" and plan.profile == "Profile 2"
    args = plan.args()
    assert "--extension" in args and value(args, "--browser") == "chrome"
    assert value(args, "--profile-dir-name") == "Profile 2"
    assert value(args, "--session-name") == "Dictator Local" and value(args, "--session-color") == "blue"
    assert "--user-data-dir" not in args and "--isolated" not in args


def test_without_the_extension_it_falls_back_to_a_separate_window(tmp_path):
    p = prefs(tmp_path, profiles=())
    plan = p.plan()
    assert plan.kind == "profile" and plan.reason == "no-extension"
    assert value(plan.args(), "--user-data-dir").endswith(".dictator-local-chrome") and "--extension" not in plan.args()
    p.set_mode("auto-incognito")
    assert p.plan().kind == "incognito" and "--isolated" in p.plan().args()


def test_fixed_modes_never_use_the_users_chrome(tmp_path):
    p = prefs(tmp_path)
    p.set_mode("profile")
    assert p.plan().kind == "profile"
    p.set_mode("incognito")
    assert p.plan().kind == "incognito"
    assert chrome.ChromePrefs(tmp_path / "chrome.json").mode == "incognito"          # kept in chrome.json
    with pytest.raises(ValueError):
        p.set_mode("everything")


def test_edge_when_there_is_no_chrome(tmp_path):
    p = prefs(tmp_path, chrome_ok=False, profiles=())
    plan = p.plan()
    assert plan.browser == "msedge" and value(plan.args(), "--browser") == "msedge"
    assert value(plan.args(), "--user-data-dir").endswith(".dictator-local-edge")
    own = prefs(tmp_path, chrome_ok=False).plan()
    assert own.kind == "own" and own.browser == "msedge"


def test_acting_watch_runs_always_use_the_separate_window(tmp_path):
    plan = prefs(tmp_path).plan(acting=True)
    assert plan.kind == "profile" and "--extension" not in plan.args()


def test_extension_profiles_last_used_first(tmp_path):
    data = tmp_path / "User Data"
    for name, has in (("Default", True), ("Profile 2", True), ("Profile 3", False), ("Profile 4", None)):
        ext = data / name / "Extensions"
        ext.mkdir(parents=True)
        if has:
            (ext / chrome.EXTENSION_ID / "0.5.0_0").mkdir(parents=True)
        elif has is None:
            (ext / chrome.EXTENSION_ID).mkdir()             # an empty folder left after removing the extension
    (data / "Local State").write_text(json.dumps({"profile": {"last_used": "Profile 2"}}), encoding="utf-8")
    assert chrome.extension_profiles(data) == ["Profile 2", "Default"]
    (data / "Local State").write_text("not json", encoding="utf-8")
    assert chrome.extension_profiles(data) == ["Default", "Profile 2"]
    assert chrome.extension_profiles(tmp_path / "missing") == []


def test_the_token_stays_in_memory(tmp_path):
    servers = MCPServers(tmp_path / "mcp.json", confirm=_never)
    p = prefs(tmp_path)
    saved = chrome.enable(servers, True, p)
    assert "--extension" in saved.args and chrome.TOKEN_ENV not in saved.env
    run = chrome.effective(saved, p, token=lambda: "s3cret")
    assert run.env[chrome.TOKEN_ENV] == "s3cret" and run.env["PLAYWRIGHT_MCP_BACKGROUND"] == "1"
    assert "s3cret" not in (tmp_path / "mcp.json").read_text(encoding="utf-8")
    acting = chrome.effective(saved, p, acting=True, token=lambda: "s3cret")
    assert acting.id == chrome.ACTING_ID and chrome.TOKEN_ENV not in acting.env
    assert "--user-data-dir" in acting.args
    assert acting.rules == saved.rules                        # the user's rules hold in every window


def test_sync_follows_the_extension(tmp_path):
    servers = MCPServers(tmp_path / "mcp.json", confirm=_never)
    found: list[str] = []
    p = chrome.ChromePrefs(tmp_path / "chrome.json", chrome=lambda: True, edge=lambda: False,
                           profiles=lambda browser: list(found))
    assert "--user-data-dir" in chrome.enable(servers, True, p).args
    found.append("Default")
    chrome.sync(servers, p)
    assert "--extension" in servers.find("chrome").args


class FakeClient:
    started: list[FakeClient] = []

    def __init__(self, command, args, env, cwd=None, on_note=None):
        self.args, self.env, self.alive = list(args), dict(env), False
        FakeClient.started.append(self)

    async def start(self):
        self.alive = True

    async def list_tools(self):
        return [{"name": "browser_navigate", "inputSchema": {"type": "object"}}]

    async def call_tool(self, tool, arguments):
        if "--extension" in self.args:
            return FAILED, True
        return f"opened {arguments.get('url')}", False

    async def stop(self):
        self.alive = False


@pytest.fixture
def fake_servers(tmp_path):
    FakeClient.started = []
    servers = MCPServers(tmp_path / "mcp.json", confirm=_never, client_factory=FakeClient)
    p = prefs(tmp_path)
    servers.adapters["chrome"] = chrome.adapter(p, token=lambda: "tok")
    chrome.enable(servers, True, p)
    return servers, p


async def test_an_unreachable_own_chrome_falls_back_and_retries_once(fake_servers):
    servers, p = fake_servers
    text = await servers.call("chrome", "browser_navigate", {"url": "https://example.org"})
    assert text.startswith("[The user's own Chrome couldn't be reached") and "opened https://example.org" in text
    own, fallback = FakeClient.started
    assert "--extension" in own.args and own.env[chrome.TOKEN_ENV] == "tok" and not own.alive
    assert "--user-data-dir" in fallback.args and chrome.TOKEN_ENV not in fallback.env
    assert p.own_failed.startswith("Playwright extension did not connect")
    again = await servers.call("chrome", "browser_navigate", {"url": "https://example.org/2"})
    assert again == "opened https://example.org/2" and len(FakeClient.started) == 2      # stays on the fallback
    catalog = await servers.catalog()
    assert "Dictator's own Chrome profile" in catalog[0]["note"]


async def test_other_errors_are_not_retried(fake_servers):
    servers, p = fake_servers
    p.set_mode("profile")
    servers.restart("chrome")

    async def broken(tool, arguments):
        return "net::ERR_NAME_NOT_RESOLVED", True
    await servers.client(servers.effective(servers.find("chrome")))
    FakeClient.started[-1].call_tool = broken
    from dictator.winctl.mcp_client import MCPError
    with pytest.raises(MCPError, match="ERR_NAME_NOT_RESOLVED"):
        await servers.call("chrome", "browser_navigate", {"url": "https://nowhere.invalid"})
    assert len(FakeClient.started) == 1 and p.own_failed == ""


async def test_acting_runs_use_their_own_process(fake_servers):
    servers, _p = fake_servers
    text = await servers.call("chrome", "browser_navigate", {"url": "https://example.org"}, acting=True)
    assert text == "opened https://example.org"
    (run,) = FakeClient.started
    assert "--user-data-dir" in run.args and "PLAYWRIGHT_MCP_OUTPUT_DIR" in run.env
    assert "chrome~acting" in servers._clients and "chrome" not in servers._clients
    servers.set_enabled("chrome", False)
    assert "chrome~acting" not in servers._clients                # a change to the server stops it as well


def test_the_component_keeps_the_token_secret(tmp_path):
    harness = Harness(Paths(tmp_path / "home"))
    install(harness)
    component = harness.components["chrome"]
    assert not component.has_token()
    component.set_token(f"{chrome.TOKEN_ENV}=abc123")
    assert harness.secrets.get(chrome.TOKEN_SECRET) == "abc123" and component.has_token()
    assert chrome.TOKEN_SECRET not in harness.secrets.env_names()       # the agent never sees it
    with pytest.raises(ValueError):
        component.set_token("two words")
    component.clear_token()
    assert not component.has_token()
    assert component.mode() == "auto"
    component.set_mode("incognito")
    assert component.plan().kind == "incognito" and "incognito" in component.describe()
