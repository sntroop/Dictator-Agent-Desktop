"""Telegram Mini App controls scoped to the paired owner's private bot chat."""
import asyncio
import hashlib
import re
from urllib.parse import urlsplit

from ..contracts import ConfirmRequest
from .kit import ToolFailure, caller_chat, tool
from .mini_app_files import project_files


class MiniApps:
    TOOLS_MINI = [
        tool("bot_mini_app", "Inspect the connected bot, owner's menu button and actual update delivery."),
        tool("mini_app_files", "Generate the server and loader files for an owner-only Telegram Mini App.",
             {"spec_json": {"type": "string"}}, ["spec_json"]),
        tool("set_bot_menu_app", "Ask to put an HTTPS Mini App on the paired owner's private menu button.",
             {"url": {"type": "string"}, "text": {"type": "string"}}, ["url"]),
        tool("reset_bot_menu_app", "Restore the usual menu in the owner's chat with the paired bot."),
        tool("confirm_serverless_ready", "Ask the owner to let Dictator reclaim polling after Telegram Serverless deployment."),
        tool("restore_bot_polling", "Reclaim the paired bot's updates from a webhook and verify polling."),
    ]

    def mini_access(self, ctx, write=False):
        bot = self.h.components.get("bot")
        if not bot or not bot.enabled or not bot.api or not bot.owner or not bot.bot or not bot.bot.get("username"):
            raise ToolFailure("Connect, enable and pair your bot in Dictator first.")
        if ctx.source != "chat" or (write and ctx.plan):
            raise ToolFailure("Open a conversation with Dictator to manage your Mini App.")
        if bot.owner.chat_id != bot.owner.user_id or bot.owner.user_id <= 0:
            raise ToolFailure("This feature requires a paired private owner chat.")
        return bot, bot.api, bot.owner, bot.generation

    def check_pair(self, access):
        bot, api, owner, generation = access
        if not bot.enabled or bot.api is not api or bot.owner != owner or bot.generation != generation:
            raise ToolFailure("The bot or paired owner changed. Start the operation again.")

    def mini_app_id(self):
        secret = self.h.secrets.get("TGCLOUD_TOKEN") or ""
        app, separator, token = secret.partition(":")
        return app if separator and token and re.fullmatch(r"app[0-9]{1,20}", app) else None

    async def mini_approve(self, access, ctx, title, detail):
        allowed = await self.h.approvals.approved(ConfirmRequest("mini-app", title, detail,
                    chat=caller_chat(self.h, ctx), allow_always=False, remote_ok=True))
        self.check_pair(access)
        if not allowed:
            raise ToolFailure("The owner declined the change.")

    @staticmethod
    def consent_key(bot, owner):
        return hashlib.sha256(f"{bot.token()}|{owner.user_id}".encode()).hexdigest()

    async def t_bot_mini_app(self, args, ctx):
        access = self.mini_access(ctx)
        bot, api, owner, _ = access
        button = await api.call("getChatMenuButton", {"chat_id": owner.chat_id})
        info = await api.get_webhook_info()
        self.check_pair(access)
        app = self.mini_app_id()
        menu = {"type": button.get("type"), "text": button.get("text"), "url": (button.get("web_app") or {}).get("url")}
        return {"bot": bot.bot["username"], "owner_id": owner.user_id, "paired": True, "menu_button": menu,
                "serverless_confirmed": bot.settings.value.get("miniConsent") == self.consent_key(bot, owner),
                "serverless_app": app, "serverless_token": bool(app), "updates": "webhook" if info.host else "polling",
                "webhook_host": info.host, "last_poll": bot.last_polled}

    async def t_mini_app_files(self, args, ctx):
        _, _, owner, _ = self.mini_access(ctx)
        return project_files(args.get("spec_json"), owner.user_id)

    async def set_mini_menu(self, access, ctx, button):
        _, api, owner, _ = access
        target = {"chat_id": owner.chat_id}
        current = await api.call("getChatMenuButton", target)
        self.check_pair(access)
        if current == button:
            return {"changed": False, "menu_button": button}
        detail = (button.get("text", "") + "\n" + (button.get("web_app") or {}).get("url", "")).strip() or "Default menu"
        await self.mini_approve(access, ctx, "Change your private bot menu?", f"@{access[0].bot['username']}\n{detail}")
        await api.call("setChatMenuButton", {**target, "menu_button": button})
        return {"changed": True, "menu_button": button}

    async def t_set_bot_menu_app(self, args, ctx):
        access = self.mini_access(ctx, write=True)
        url = str(args.get("url") or "").strip()
        label = str(args.get("text") or "Open").strip()
        address = urlsplit(url)
        if address.scheme != "https" or not address.hostname or address.username is not None or address.password is not None or (
                len(url) > 2048 or any(c.isspace() or ord(c) < 32 or c == "\\" for c in url)):
            raise ValueError("Give an HTTPS URL without credentials.")
        if not 1 <= len(label) <= 32 or any(ord(c) < 32 for c in label):
            raise ValueError("Use a button label of 1 to 32 characters.")
        host = address.hostname.lower().rstrip(".")
        if host == "tgcloud.ai" or host.endswith(".tgcloud.ai"):
            if host != f"{self.mini_app_id()}.tgcloud.ai" or address.port not in (443, None):
                raise ValueError("The URL must be this bot's own Telegram Serverless app.")
        return await self.set_mini_menu(access, ctx, {"type": "web_app", "text": label, "web_app": {"url": url}})

    async def t_reset_bot_menu_app(self, args, ctx):
        return await self.set_mini_menu(self.mini_access(ctx, write=True), ctx, {"type": "default"})

    async def t_confirm_serverless_ready(self, args, ctx):
        access = self.mini_access(ctx, write=True)
        bot, api, owner, _ = access
        key = self.consent_key(bot, owner)
        info = await api.get_webhook_info()
        self.check_pair(access)
        if info.host and not info.is_serverless:
            raise ValueError("A third-party webhook receives updates. Review it with restore_bot_polling first.")
        if not info.host and (not bot.last_polled or bot.now() - bot.last_polled > 2 * bot.poll_timeout + 10):
            raise ValueError("Wait for the paired bot to poll successfully first.")
        if bot.settings.value.get("miniConsent") != key:
            await self.mini_approve(access, ctx, "Restore polling after Mini App deployments?",
                                    f"@{bot.bot['username']} · Dictator may remove Telegram Serverless webhooks after a deployment.")
            bot.settings.update(lambda d: d.__setitem__("miniConsent", key))
        result = await self.reclaim(access, ctx) if info.host else {}
        return {"confirmed": True, **result}

    async def t_restore_bot_polling(self, args, ctx):
        return await self.reclaim(self.mini_access(ctx, write=True), ctx)

    async def reclaim(self, access, ctx):
        bot, api, owner, _ = access
        info = await api.get_webhook_info()
        self.check_pair(access)
        asked = False
        if info.host:
            if not (info.is_serverless and bot.settings.value.get("miniConsent") == self.consent_key(bot, owner)):
                await self.mini_approve(access, ctx, "Return this bot to Dictator polling?",
                                        f"@{bot.bot['username']} · Remove the webhook at {info.host}.")
                asked = True
            current = await api.get_webhook_info()
            self.check_pair(access)
            if current.host != info.host:
                raise ValueError("The webhook changed during confirmation. Inspect the current delivery mode.")
            await api.delete_webhook(drop_pending=False)
        self.check_pair(access)
        since = bot.now()
        bot.retry_now()
        latest = await api.get_webhook_info()
        deadline = asyncio.get_running_loop().time() + min(35, bot.poll_timeout + 5)
        while not latest.host and (bot.last_polled is None or bot.last_polled < since) and asyncio.get_running_loop().time() < deadline:
            self.check_pair(access)
            await asyncio.sleep(.25)
        self.check_pair(access)
        return {"updates": "webhook" if latest.host else "polling", "webhook_host": latest.host,
                "verified": not latest.host and bool(bot.last_polled and bot.last_polled >= since),
                "asked": asked, "changed": bool(info.host)}
