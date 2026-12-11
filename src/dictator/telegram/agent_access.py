"""Owner-selected restrictions layered on top of the ordinary Telegram permission gate."""
import json

from ..core.secrets import SecretStoreError
from .catalog_spec import WRITE_ARGS
from .executor import TelegramActionError

SCOPED = frozenset({"read_messages", "search_messages", "download_media", "send_message", "get_message"})


def load(h, agent):
    try:
        raw = h.secrets.get("access-" + agent.chat_key)
        if raw is None:
            return {}
        value = json.loads(raw)
        if not isinstance(value, dict) or value.get("mode") not in ("normal", "read", "off"):
            raise ValueError
        return value
    except (SecretStoreError, ValueError, OSError):
        return {"mode": "off"}


def save(h, agent, mode, account=None, folder=None):
    if mode not in ("normal", "read", "off"):
        raise ValueError("Unknown Telegram access level.")
    scope = {"account": str(int(account)), "folder": int(folder)} if folder is not None else {}
    h.secrets.set("access-" + agent.chat_key, json.dumps({"mode": mode, **scope}))


def identity(h, ctx):
    hub = getattr(h, "components", {}).get("automation")
    if not ctx or not hub or not getattr(hub, "agents", None):
        return None
    specialist = hub.agents.for_session(ctx.session_key)
    if specialist:
        return specialist
    if ctx.agent:
        return hub.agents.find(ctx.agent)
    if ctx.chat and ctx.chat.startswith("local-"):
        profiles = getattr(h, "chat_profiles", None)
        profile = profiles.get(ctx.chat) if profiles else {}
        if profile.get("agent"):
            return hub.agents.find(profile["agent"])
    return None


async def restrict(h, executor, ctx, account, tool, params):
    agent = identity(h, ctx)
    if agent is None:
        return account
    policy = load(h, agent)
    mode = policy.get("mode")
    if mode == "off":
        raise TelegramActionError("The owner disabled Telegram access for this agent.")
    if mode == "read" and (tool.writes or any(params.get(k) not in (None, "") for k in WRITE_ARGS.get(tool.name, ()))):
        raise TelegramActionError("This agent has read-only access to Telegram.")
    if "folder" not in policy:
        return account
    if str(account) != policy["account"]:
        raise TelegramActionError("Select the Telegram account assigned to this agent's folder.")
    if tool.name == "list_chats":
        if "folder" in params and str(params["folder"]) != str(policy["folder"]):
            raise TelegramActionError("The requested folder is outside this agent's Telegram access.")
        params["folder"] = str(policy["folder"])
        return account
    if tool.name not in SCOPED or not params.get("chat"):
        raise TelegramActionError("This action is outside the agent's Telegram folder.")
    pid = await executor.peer_id_of(params["chat"], account=account)
    if pid is None or pid not in await executor.folder_peers(account, policy["folder"]):
        raise TelegramActionError("The chat is outside this agent's Telegram folder.")
    params["chat"] = str(pid)
    return account
