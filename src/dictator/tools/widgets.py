"""Desktop delivery for files, native tables and user-reviewed drafts."""
from pathlib import PurePath

from ..contracts import AssistantMessage
from ..core.card_library import validate_form
from ..core.chat_cards import make_card
from .desktop_chat import DesktopChatTools
from .kit import Service, ToolFailure, tool

STR = {"type": "string"}
FORM = {"type": "object", "description": "A native card definition. Example: {\"title\":\"Score\","
        "\"fields\":[{\"key\":\"score\",\"label\":\"Score\",\"value\":0}],"
        "\"buttons\":[{\"label\":\"+1\",\"changes\":[{\"key\":\"score\",\"op\":\"add\",\"value\":1}]}]}. "
        "Each change sets, adds or multiplies by an integer or another field's key."}


class WidgetsService(DesktopChatTools, Service):
    name = "widgets"
    timeout = 60
    TOOLS = [
        tool("list_desktop_widgets", "List installed native card designs."),
        tool("read_desktop_widget", "Open a local design, including earlier saved versions.",
             {"key": STR, "version": {"type": "integer"}}, ["key"]),
        tool("check_desktop_widget", "Validate a native interactive card design.", {"form": FORM}, ["form"]),
        tool("save_desktop_widget", "Install or edit a local reusable card with the owner's approval. Use revision "
             "0 for new cards. An older design can be restored by saving its form against the current revision.",
             {"key": STR, "revision": {"type": "integer"}, "form": FORM}, ["key", "revision", "form"]),
        tool("post_desktop_widget", "Post a working copy of a saved interactive card into this conversation.",
             {"key": STR}, ["key"]),
        tool("send_file", "Deliver a file from the agent workspace into the current desktop conversation.",
             {"path": STR, "caption": STR}, ["path"]),
        tool("show_table", "Show up to 300 rows of data in the current desktop conversation.",
             {"title": STR, "note": STR, "columns": {"type": "array", "items": STR},
              "rows": {"type": "array", "items": {"type": "array", "items": {
                  "type": ["string", "number", "boolean"]}}}}, ["rows"]),
        tool("show_review", "Preview a draft in this chat, with its destination, optional image or document details. "
             "The owner can choose a follow-up in the composer.", {key: STR for key in
                                                                   ("title", "to", "text", "image", "file", "note")}),
    ]

    async def post(self, message):
        if not await self.h.deliver(message):
            raise ToolFailure("The desktop conversation could not receive this message.")
        return {"posted": True}

    async def t_list_desktop_widgets(self, args, ctx):
        self.desktop_chat(ctx)
        return self.h.card_library.list()

    async def t_read_desktop_widget(self, args, ctx):
        self.desktop_chat(ctx)
        return self.h.card_library.get(args.get("key"), args.get("version"))

    async def t_check_desktop_widget(self, args, ctx):
        self.desktop_chat(ctx)
        form = validate_form(args.get("form"))
        return {"valid": True, "fields": len(form["fields"]), "buttons": len(form["buttons"])}

    async def t_save_desktop_widget(self, args, ctx):
        from ..contracts import ConfirmRequest

        chat = self.desktop_chat(ctx, write=True)
        form = validate_form(args.get("form"))
        request = ConfirmRequest(kind="desktop-widget", title=form["title"], chat=chat, allow_always=False,
                                 text=" · ".join(b["label"] for b in form["buttons"]))
        if not await self.h.approvals.approved(request):
            raise ToolFailure("Card installation declined.")
        return self.h.card_library.save(args.get("key"), args.get("revision"), form)

    async def t_post_desktop_widget(self, args, ctx):
        chat = self.desktop_chat(ctx, write=True)
        form = self.h.card_library.get(args.get("key"))["form"]
        card = make_card({"title": form["title"], "kind": "interactive", "form": form})
        return await self.post(AssistantMessage(chat, form["title"], card=card))

    async def t_send_file(self, args, ctx):
        chat = self.desktop_chat(ctx, write=True)
        if not isinstance(args.get("data"), str):
            raise ToolFailure("Attach the file from the agent workspace.")
        return await self.post(AssistantMessage(chat, str(args.get("caption") or "")[:8000],
                                               file={"name": args.get("name"), "data": args["data"]}))

    async def t_show_table(self, args, ctx):
        chat = self.desktop_chat(ctx, write=True)
        rows = args.get("rows")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 300:
            raise ToolFailure("Supply 1 to 300 rows.")
        if any(not isinstance(row, list) or not row or not all(type(v) in (str, int, float, bool) for v in row)
               for row in rows):
            raise ToolFailure("Each row needs text, number or boolean cells.")
        columns = args.get("columns") or []
        if not isinstance(columns, list) or not all(isinstance(c, str) for c in columns):
            raise ToolFailure("Supply column names as text.")
        width = len(columns) if columns else len(rows[0])
        if not 1 <= width <= 8 or any(len(row) != width for row in rows):
            raise ToolFailure("Each row must have the same number of cells (1 to 8).")
        data = [[str(v) for v in row] for row in rows]
        card = make_card({"kind": "table", "title": args.get("title") or "Table",
                          "rows": ([columns] if columns else []) + data})
        card["header"] = bool(columns)
        return await self.post(AssistantMessage(chat, card["title"] + ("\n\n" + str(args["note"])[:500]
                                                                      if args.get("note") else ""), card=card))

    async def t_show_review(self, args, ctx):
        chat = self.desktop_chat(ctx, write=True)
        image = None
        if args.get("image"):
            if not args.get("image_data"):
                raise ToolFailure("Attach the image bytes for the preview.")
            image = {"name": PurePath(args["image"]).name, "data": args["image_data"]}
        details = str(args.get("file_name") or "")
        body = str(args.get("text") or "")
        if not (body.strip() or details or image):
            raise ToolFailure("Provide draft text, a file or an image.")
        card = make_card({"kind": "review", "title": args.get("title") or "Preview", "text": body,
                          "to": args.get("to") or "", "note": args.get("note") or "", "file_name": details})
        return await self.post(AssistantMessage(chat, card["title"], file=image, card=card))
