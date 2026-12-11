"""Owner chat tools for native message cards and reusable desktop prompts."""
from ..contracts import AssistantMessage
from ..core.chat_cards import KINDS, make_card
from .kit import ToolFailure, tool

CARD_FIELDS = {"kind": {"type": "string", "enum": list(KINDS)}, "title": {"type": "string"},
               "size": {"type": "integer", "minimum": 3, "maximum": 7},
               "target": {"type": "integer", "minimum": 3, "maximum": 7},
               "items": {"type": "array", "items": {"type": "string"}},
               "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}}


class DesktopChatTools:
    DESKTOP_TOOLS = [
        tool("check_chat_card", "Validate a native interactive card before posting it.", CARD_FIELDS, ["kind", "title"]),
        tool("send_chat_card", "Post a native interactive checklist, plan, poll, counter, table or board game into the current "
             "Dictator conversation. Use items for lists, rows for tables, or size and target for a two-player N-in-a-row game.",
             CARD_FIELDS, ["kind", "title"]),
        tool("read_chat_cards", "Read the current selections and values of cards in this desktop conversation."),
        tool("recent_desktop_visits", "Read the last 30 days of opt-in Dictator navigation. Returns screen names and "
             "chat visits in this conversation or its current project, with timestamps."),
        tool("list_prompt_shortcuts", "List the user's reusable prompt templates available in this desktop chat."),
        tool("save_prompt_shortcut", "Save a reusable prompt requested by the user. Use {{field}} for variable input; "
             "pin to show it above the composer. Include {{message}} to also use it on selected message text from its context menu. Defaults to this conversation.",
             {"title": {"type": "string"}, "prompt": {"type": "string"}, "global": {"type": "boolean"},
              "pinned": {"type": "boolean"}}, ["title", "prompt"]),
    ]

    def desktop_chat(self, ctx, *, write=False):
        scope = getattr(self.h.turns, "desktop_project_turns", {}).get(ctx.session_key)
        if not scope or ctx.source != "chat" or scope[0] != ctx.chat:
            raise ToolFailure("Open an ordinary Dictator desktop conversation.")
        if write and ctx.plan:
            raise ToolFailure("Finish plan mode before changing the desktop library.")
        return ctx.chat

    async def t_check_chat_card(self, args, ctx):
        self.desktop_chat(ctx)
        make_card(args)
        return {"valid": True}

    async def t_send_chat_card(self, args, ctx):
        chat = self.desktop_chat(ctx, write=True)
        card = make_card(args)
        if not await self.h.deliver(AssistantMessage(chat=chat, text=card["title"], card=card)):
            raise ToolFailure("The desktop chat window is unavailable.")
        return {"posted": True, "id": card["id"]}

    async def t_read_chat_cards(self, args, ctx):
        chat = self.desktop_chat(ctx)
        return {"cards": [m["card"] for m in self.h.turns.history.messages(chat) if m.get("card")][-20:]}

    async def t_recent_desktop_visits(self, args, ctx):
        chat = self.desktop_chat(ctx)
        _, members = self.h.chat_projects.current(chat)
        chats = {chat, *members}
        history = self.h.navigation
        return {"enabled": history.enabled, "visits": [v for v in history.recent()
                if v["kind"] == "screen" or v["key"] in chats][-100:]}

    async def t_list_prompt_shortcuts(self, args, ctx):
        return {"shortcuts": self.h.shortcuts.visible(self.desktop_chat(ctx))}

    async def t_save_prompt_shortcut(self, args, ctx):
        chat = self.desktop_chat(ctx, write=True)
        return self.h.shortcuts.save(args["title"], args["prompt"], "" if args.get("global") else chat,
                                     bool(args.get("pinned")))
