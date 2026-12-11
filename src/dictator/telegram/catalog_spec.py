"""The Telegram action catalog, written by hand from study 03 §3 (upstream's telegram-tools.json is not public).

One line per tool: `t(name, group, rule, params, description, kind=, timeout=)`.

- `rule` is the default Allow/Ask rule ("allow" | "confirm"); the user's telegram-permissions.json overrides it.
- `kind` is "read" or "write" (default: "read" when the rule is allow). Writes are refused in plan turns and Lockdown.
- `params` is a compact list separated by ";": `name[!][:type][=description]`. `!` = required. Types:
  s string (default), i integer, n number, b boolean, s[] / i[] arrays, o[] array of objects, e(a|b|c) enum.
  A name without a type takes the shared definition from SHARED (chat, message_id, user, ...).
- An empty description falls back to the English subtitle from data/titles.json.

Titles and subtitles live in data/titles.json (en, ru; from upstream via catalog_gen.py) and data/titles_uz.json.
"""

from __future__ import annotations

from typing import Any

SHARED: dict[str, dict[str, Any]] = {
    "chat": {
        "type": "string",
        "description": 'The chat: "me" (Saved Messages), @username, numeric id (-100… for '
        "channels), a t.me link, or the chat's title as the user sees it.",
    },
    "message_id": {"type": "integer", "description": "Message id in that chat."},
    "message_ids": {"type": "array", "items": {"type": "integer"}, "description": "Message ids in that chat."},
    "limit": {"type": "integer", "description": "How many to return."},
    "user": {"type": "string", "description": "A person: @username, numeric id, phone (+…), or a contact's name."},
    "users": {"type": "array", "items": {"type": "string"}, "description": "People: @usernames, ids or contact names."},
    "topic": {"type": "integer", "description": "Forum topic id (from list_topics)."},
    "silent": {"type": "boolean", "description": "Send without a notification sound."},
    "text": {"type": "string", "description": "Text (Markdown: **bold**, __italic__, `code`, [link](url))."},
    "emoji": {"type": "string", "description": "An emoji, e.g. 👍."},
    "query": {"type": "string", "description": "Search text."},
    "folder": {"type": "string", "description": "Chat folder title or id (from list_folders)."},
    "link": {"type": "string", "description": "A t.me or tg:// link."},
    "data": {"type": "string", "description": "File content, base64."},
    "path": {"type": "string", "description": "A file path in the agent's machine; read and sent as data."},
    "name": {"type": "string", "description": "File name with extension."},
    "caption": {"type": "string", "description": "Caption text (Markdown)."},
    "title": {"type": "string", "description": "Title."},
    "bot": {"type": "string", "description": "A bot: @username."},
    "story_id": {"type": "integer", "description": "Story id."},
    "on": {"type": "boolean", "description": "true to turn on, false to turn off."},
    "reply_to": {"type": "integer", "description": "Message id to reply to."},
    "schedule": {"type": "string", "description": "Send later: ISO 8601 date-time (local time if no offset)."},
    "period": {"type": "integer", "description": "Seconds (0 = off)."},
}

_TYPES = {"s": "string", "i": "integer", "n": "number", "b": "boolean"}


def parse_params(spec: str) -> tuple[dict[str, Any], list[str]]:
    props: dict[str, Any] = {}
    required: list[str] = []
    for raw in (p.strip() for p in spec.split(";")):
        if not raw:
            continue
        head, _, desc = raw.partition("=")
        head = head.strip()
        name, _, typ = head.partition(":")
        if name.endswith("!"):
            name = name[:-1]
            required.append(name)
        if not typ:
            schema = dict(SHARED.get(name, {"type": "string"}))
        elif typ.startswith("e(") and typ.endswith(")"):
            schema = {"type": "string", "enum": typ[2:-1].split("|")}
        elif typ.endswith("[]"):
            inner = typ[:-2]
            schema = {"type": "array", "items": {"type": "object"} if inner == "o" else {"type": _TYPES[inner]}}
        else:
            schema = {"type": _TYPES[typ]}
        if desc:
            schema["description"] = desc.strip()
        props[name] = schema
    return props, required


SPECS: list[dict[str, Any]] = []


def t(
    name: str,
    group: str,
    rule: str,
    params: str = "",
    description: str = "",
    *,
    kind: str | None = None,
    timeout: int | None = None,
) -> None:
    props, required = parse_params(params)
    SPECS.append(
        {
            "name": name,
            "group": group,
            "rule": rule,
            "kind": kind or ("read" if rule == "allow" else "write"),
            "parameters": props,
            "required": required,
            "description": description,
            "timeout": timeout,
        }
    )


A, C = "allow", "confirm"

# --- chats ----------------------------------------------------------------------------------------------------------
t(
    "batch",
    "chats",
    A,
    "calls!:o[]=Up to 10 calls: [{name, arguments}]. Each runs under its own rule.",
    "Run several Telegram actions in one step (at most 10); each call is checked against its own rule.",
)
t(
    "list_chats",
    "chats",
    A,
    "limit:i;archived:b=Archived chats instead of the main list;folder",
    "List chats with their id, title, type and unread count, newest first.",
)
t(
    "search_chats",
    "chats",
    A,
    "query!;limit:i",
    "Find chats by title or username among the user's chats and public ones.",
)
t("unread_count", "chats", A, "", "Total unread messages and how many chats have them.")
t(
    "unread_chats",
    "chats",
    A,
    "limit:i=Chats to return;messages:i=Latest messages per chat",
    "Chats with unread messages and their latest messages.",
)
t("list_folders", "chats", A, "", "The user's chat folders and what they include.")
t("saved_tags", "chats", A, "", "Reaction tags used in Saved Messages.")
t("name_saved_tag", "chats", C, "emoji!=The tag's reaction emoji;title=New name (empty removes it)")
t(
    "chat_info",
    "chats",
    A,
    "chat!",
    "Details of a chat or person: title, type, username, bio/description, members, "
    "last seen, whether the user is a member or contact.",
)
t("open_chat", "screen", A, "chat!;message_id", "Open a chat (at a message) in Telegram Desktop.")
t("select_messages", "screen", A, "chat!;message_ids!")
t("open_profile", "screen", A, "chat!;tab:s", "Open a profile in Telegram Desktop.")
t("open_media", "screen", A, "chat!;message_id!")
t("recognize_text", "messages", A, "chat!;message_id!")
t("open_qr_studio", "screen", A, "chat")
t("show_search", "screen", A, "query!")
t("recent_searches", "chats", A, "")
t("clear_recent_searches", "chats", C, "")
t("show_folder", "screen", A, "folder!")
t("show_chat_search", "screen", A, "chat!;query!")
t("open_invoice_checkout", "screen", C, "chat!;message_id!")
t("payment_receipt", "messages", A, "chat!;message_id!", "Read the receipt of a payment message.")
t("current_screen", "screen", A, "")

# --- messages -------------------------------------------------------------------------------------------------------
t(
    "read_messages",
    "messages",
    A,
    "chat!;limit:i=Messages to return (default 20, capped by the user's max messages);before:i=Only messages older "
    "than this id;after:i=Only messages newer than this id;date:s=Day YYYY-MM-DD (messages up to the end of it);topic;"
    "oldest:b;from:s;since:s;until:s;types:s[];forwarded:e(only|exclude);forwarded_from:s;audience:e(public)",
    "Read the latest messages of a chat, newest first: id, date, sender, text, media.",
)
t("get_messages", "messages", A, "chat!;message_ids!", "Read specific messages by id.")
t(
    "message_context",
    "messages",
    A,
    "chat!;message_id!;around:i=Messages before and after (default 5)",
    "Read the messages around one message.",
)
t(
    "read_comments",
    "messages",
    A,
    "chat!;message_id!=Channel post id;limit:i",
    "Read the comments under a channel post.",
)
t("transcribe_voice", "messages", A, "chat!;message_id!", "Speech-to-text of a voice or video message.")
t("summarize_message", "messages", A, "chat!;message_id!")
t("resolve_link", "messages", A, "link!", "Open a t.me link: the chat, user or message it points to.")
t(
    "search_messages",
    "messages",
    A,
    "query:s=Search text (may be empty with type or from);chat=Limit to one chat (otherwise all chats);limit:i;"
    "from:s=Only from this sender;type:e(photo|video|file|link|voice|music|gif|poll|pinned|round|url|mention);"
    "topic;since:s;until:s;types:s[];forwarded:e(only|exclude);forwarded_from:s;offset:i;context:i",
    "Search messages in a chat or globally. Dates are UTC or durations such as 7d. Use next_offset to page.",
)
t("list_topics", "messages", A, "chat!;query:s;limit:i", "Forum topics of a group.")
t(
    "translate",
    "messages",
    A,
    "to!:s=Target language code, e.g. en, ru, uz;text:s=Text to translate;chat;message_ids",
    "Translate a text or messages with Telegram's translation.",
)
t(
    "draft_message",
    "writing",
    A,
    "chat!;text!;reply_to;topic",
    "Put a draft into a chat's input field (cloud draft); nothing is sent.",
    kind="write",
)
t("read_draft", "messages", A, "chat", "Read the cloud draft in one chat, or all drafts.")
t("quick_replies", "business", A, "")
t("send_quick_reply", "business", C, "chat!;shortcut!:s")
t(
    "send_message",
    "writing",
    C,
    "chat!;text!;reply_to;topic;silent;schedule;schedule_at:s;quote:s;effect:s;when_online:b;link_preview:b",
    "Send a text message as the user.",
)
t("edit_message", "writing", C, "chat!;message_id!;text!", "Edit one of the user's messages.")
t("delete_messages", "writing", C, "chat!;message_ids!;for_everyone:b=Also delete for the other side (default true)")
t("manage_scheduled", "writing", C, "chat!;message_ids!;action!:e(send_now|cancel)")
t(
    "forward_messages",
    "writing",
    C,
    "from_chat!:s=Source chat;to_chat!:s=Target chat;message_ids!;silent;"
    "hide_author:b=Forward without the original author",
)
t("react", "writing", C, "chat!;message_id!;emoji=Reaction emoji (empty removes the reaction)")
t(
    "send_poll",
    "writing",
    C,
    "chat!;question!:s;options!:s[];quiz_answer:i=Index of the right answer (quiz);"
    "multiple:b;anonymous:b=Default true;topic",
)
t("send_checklist", "writing", C, "chat!;title!;items!:s[];topic")
t("update_checklist", "writing", C, "chat!;message_id!;done:i[]=Item ids to mark done;undone:i[];add:s[]=New items")
t("send_location", "writing", C, "chat!;latitude!:n;longitude!:n;title:s=Venue title;address:s;topic")
t("send_sticker", "writing", C, "chat!;emoji!=A sticker for this emoji is picked from the user's sets;reply_to;topic")
t("send_custom_emoji", "writing", C, "chat!;document_id!:i=Custom emoji id;emoji!=Fallback emoji;text:s")
t("send_dice", "writing", C, "chat!;emoji:e(🎲|🎯|🏀|⚽|🎳|🎰)")
t("sticker_sets", "media", A, "")
t("add_sticker_set", "media", C, "set!:s=Short name or t.me/addstickers link")
t("remove_sticker_set", "media", C, "set!:s")
t("set_emoji_status", "account", C, "document_id:i=Custom emoji id (0 or empty clears);until:s=ISO date-time")
t("chat_themes", "storage", A, "")
t("set_chat_theme", "storage", C, "chat!;emoticon:s=Theme emoji (empty resets)")
t("wallpapers", "storage", A, "")
t("set_chat_wallpaper", "storage", C, "chat!;slug:s=Wallpaper slug from wallpapers (empty resets);for_both:b")
t("app_appearance", "storage", A, "")
t("set_app_appearance", "storage", A, "theme:s;night:b;accent:s", kind="write", timeout=120)
t("create_app_theme", "storage", A, "prompt!:s", kind="write", timeout=200)
t("remove_app_theme", "storage", C, "theme!:s")
t("app_icon", "storage", A, "icon:s", kind="write")
t("app_language", "storage", A, "", "Languages Telegram offers.")
t("set_app_language", "storage", C, "language!:s")
t("boost_status", "groups", A, "chat!")
t("boosters", "groups", A, "chat!;limit:i")
t("chat_stats", "groups", A, "chat!")
t("message_stats", "groups", A, "chat!;message_id!")
t("recent_calls", "media", A, "limit:i")
t("voice_chat", "groups", A, "chat!")
t("join_voice_chat", "groups", C, "chat!")
t("vote_poll", "writing", C, "chat!;message_id!;options!:i[]=Option indexes (empty retracts)")
t("close_poll", "writing", C, "chat!;message_id!")
t(
    "send_file",
    "media",
    C,
    "chat!;data=File content, base64 (or give path);"
    "path=The file: one in your environment (up to 40 MB), or a file on the user's Windows PC by its full path "
    "(C:\\Users\\...) of any size up to Telegram's limit, streamed from the PC;name!;caption;topic;reply_to;silent;"
    "as:e(auto|photo|document|voice|video)=How to send it (default auto)",
    "Send a file, photo, video or voice note. A file on the user's PC goes by its Windows path, up to 2000 MB "
    "(4000 MB with Premium), with no need to copy it to you first; one over 40 MB uploads in the background: the "
    "call answers uploading=true at once and the chat is told when it's sent.",
    timeout=300,
)
t(
    "download_media",
    "media",
    A,
    "chat!;message_id!",
    "Download a message's photo or file; returns base64 data.",
    timeout=300,
)
t("downloads", "media", A, "")
t("download_control", "media", A, "chat!;message_id!;action!:e(pause|resume|cancel)", kind="write")
t("start_download", "media", A, "chat!;message_id!", kind="write")
t("reveal_download", "media", A, "chat!;message_id!")
t("export_chat", "media", C, "chat!;from:s=ISO date;to:s=ISO date;limit:i", "Export a chat's messages as JSON.")
t("export_chat_html", "media", C, "chat!;from:s;to:s;limit:i", "Export a chat's messages as an HTML page.")

# --- organize -------------------------------------------------------------------------------------------------------
t("mark_read", "organize", C, "chat!;topic")
t("mark_unread", "organize", C, "chat!")
t("mark_all_read", "organize", C, "folder=Only this folder")
t("mute_chat", "organize", C, "chat!;minutes:i=For how long (default forever);unmute:b")
t("notification_settings", "organize", A, "")
t("notification_exceptions", "organize", A, "")
t("set_notifications", "organize", C, "kind!:e(private|groups|channels);mute:b;preview:b;sound:s")
t("set_reaction_notifications", "organize", C, "messages:e(off|contacts|all);stories:e(off|contacts|all)")
t("archive_chat", "organize", C, "chat!;unarchive:b")
t("pin_chat", "organize", C, "chat!;unpin:b")
t("pin_message", "writing", C, "chat!;message_id!;unpin:b;silent")
t("unpin_all", "writing", C, "chat!;topic")
t(
    "create_folder",
    "organize",
    C,
    "title!;emoji:s;chats:s[]=Chats to include;contacts:b;non_contacts:b;groups:b;channels:b;bots:b",
)
t("edit_folder", "organize", C, "folder!;title:s;emoji:s;add:s[]=Chats to add;remove:s[]=Chats to remove")
t("delete_folder", "organize", C, "folder!")
t("clear_history", "organize", C, "chat!;for_everyone:b")
t("auto_delete", "organize", C, "chat!;period!:i=Seconds: 0, 86400, 604800, 2678400")
t("default_auto_delete", "organize", A, "period:i=Set the default for new chats (omit to read it)")
t("delete_chat", "organize", C, "chat!;for_everyone:b")

# --- groups ---------------------------------------------------------------------------------------------------------
t("create_topic", "groups", C, "chat!;title!;icon_color:i")
t("edit_topic", "groups", C, "chat!;topic!;title:s;closed:b;hidden:b")
t("create_group", "groups", C, "title!;users;forum:b;about:s")
t("create_channel", "groups", C, "title!;about:s;public_username:s")
t("add_members", "groups", C, "chat!;users!")
t("remove_member", "groups", C, "chat!;user!")
t("edit_chat", "groups", C, "chat!;title:s;about:s")
t("invite_link", "groups", C, "chat!;title:s;expire_hours:i;usage_limit:i;request_needed:b")
t("chat_members", "groups", A, "chat!;filter:e(all|admins|bots|kicked|banned|contacts|recent);query:s;limit:i")
t("removed_members", "groups", A, "chat!;limit:i")
t("join_chat", "groups", C, "chat!=Chat, @username or invite link")
t("leave_chat", "groups", C, "chat!")
t("search_public", "people", A, "query!;limit:i", "Search public chats, channels, bots and people by name.")
t("similar_channels", "groups", A, "chat")
t("list_contacts", "people", A, "limit:i;query:s")
t("send_contact", "writing", C, "chat!;user=A contact to share;phone:s;first_name:s;last_name:s")
t("add_contact", "people", C, "user!;first_name!:s;last_name:s;phone:s;share_phone:b")
t("delete_contact", "people", C, "user!")
t("block_user", "people", C, "user!;unblock:b")
t("list_blocked", "people", A, "limit:i")

# --- news, bots, stories --------------------------------------------------------------------------------------------
t("news_feed", "news", A, "limit:i")
t("search_news", "news", A, "query!;limit:i")
t("news_feedback", "news", C, "chat!;message_id!;more:b")
t("news_interests", "news", A, "")
t("search_posts", "news", A, "query!;limit:i=Public posts across Telegram (may cost Stars beyond the free quota)")
t("bot_commands", "bots", A, "bot!")
t("start_bot", "bots", C, "bot!;start:s=Start parameter")
t("press_button", "bots", C, "chat!;message_id!;button!:s=Button text or index (0-based, row by row)")
t("inline_query", "bots", A, "bot!;query!;chat")
t("send_inline_result", "bots", C, "chat!;bot!;query!;result_id!:s")
t("list_stories", "stories", A, "user=Only this person's stories;limit:i")
t("search_stories", "stories", A, "hashtag:s;query:s;limit:i")
t("read_stories", "stories", A, "user!;story_ids:i[]", kind="write")
t(
    "post_story",
    "stories",
    C,
    "data;path;name!;caption;privacy:e(everyone|contacts|close_friends|selected);period:i=Hours visible: 6, 12, 24, 48",
    timeout=300,
)
t("story_viewers", "stories", A, "story_id!;limit:i")
t("react_story", "stories", C, "user!;story_id!;emoji")
t("reply_story", "stories", C, "user!;story_id!;text!")
t("delete_story", "stories", C, "story_ids!:i[]")

# --- account and misc -----------------------------------------------------------------------------------------------
t("my_profile", "account", A, "", "The user's own profile: name, username, phone, bio, Premium.")
t("premium_limits", "account", A, "")
t("profile_photo", "media", A, "user=Person or chat (default: the user);big:b", timeout=180)
t("stars_balance", "account", A, "")
t("stars_history", "account", A, "limit:i;inbound:b;outbound:b")
t("message_counts", "messages", A, "chat!;by:e(type|sender|date)=default type")
t("member_info", "groups", A, "chat!;user!")
t("peer_trust_info", "people", A, "user!")
t("audience_stats", "groups", A, "chat!")
t("public_shares", "groups", A, "chat!;message_id;story_id;limit:i")
t("giveaway_status", "account", A, "chat!;message_id!")
t("post_author", "groups", A, "chat!;message_id!")
t("gift_code_info", "account", A, "code!:s")
t("account_checkup", "account", A, "", "Yes/no facts about account safety: 2-step verification, recovery email.")
t("collectible_info", "account", A, "username:s;phone:s")
t("export_stars_history", "account", A, "limit:i")
t("stars_subscriptions", "account", A, "")
t("profile_gifts", "account", A, "user;limit:i")
t("update_profile", "account", C, "first_name:s;last_name:s;bio:s")
t("set_photo", "groups", C, "chat=Chat whose photo to set (default: the user's profile);data;path;name", timeout=300)
t("active_sessions", "account", A, "")
t("web_sessions", "account", A, "")
t("privacy_settings", "account", A, "key:e(last_seen|phone|photo|forwards|calls|groups|bio|birthday|voice)")
t(
    "set_privacy",
    "account",
    C,
    "key!:e(last_seen|phone|photo|forwards|calls|groups|bio|birthday|voice);"
    "value!:e(everybody|contacts|nobody);allow_users;disallow_users",
)
t("call", "people", C, "user!;video:b")
t(
    "set_admin",
    "groups",
    C,
    "chat!;user!;demote:b;title:s=Admin title;rights:s[]=change_info, post, edit, delete, "
    "ban, invite, pin, manage_call, add_admins, anonymous, topics, stories",
)
t("member_tag", "groups", C, "chat!;user!;tag:s")
t("restrict_member", "groups", C, "chat!;user!;action!:e(mute|unmute|ban|unban|kick);until:s=ISO date-time")
t(
    "chat_permissions",
    "groups",
    C,
    "chat!;send_messages:b;send_media:b;send_stickers:b;send_polls:b;embed_links:b;"
    "invite_users:b;pin_messages:b;change_info:b;manage_topics:b",
)
t("group_sticker_set", "groups", C, "chat!;set:s=Short name (empty removes)")
t("channel_direct_messages", "groups", C, "chat!;on!:b;price:i")
t("suggested_posts", "groups", A, "chat!;limit:i")
t("review_suggested_post", "groups", C, "chat!;message_id!;approve!:b")
t("my_boosts", "groups", A, "")
t("give_boost", "groups", C, "chat!")
t("join_requests", "groups", A, "chat!;limit:i")
t("review_join_request", "groups", C, "chat!;user=One person (omit for all);approve!:b")
t("admin_log", "groups", A, "chat!;query:s;limit:i")
t(
    "chat_options",
    "groups",
    C,
    "chat!;slow_mode:i=Seconds;join_requests:b;join_to_send:b;no_forwards:b;"
    "signatures:b;hidden_history:b;reactions:s[]=Allowed reactions (empty = none)",
)
t("message_link", "messages", A, "chat!;message_id!;thread:b")
t("read_receipts", "messages", A, "chat!;message_id!")
t("reaction_list", "messages", A, "chat!;message_id!;emoji;limit:i")
t("scheduled_messages", "messages", A, "chat!")
t("common_groups", "people", A, "user!;limit:i")
t("set_username", "account", C, "username!:s=New username without @ (empty removes);chat=Set it for this chat instead")
t("usernames", "account", A, "chat")
t("open_in_app", "screen", C, "link!", "Open a tg:// or t.me link in Telegram Desktop.")

# --- business -------------------------------------------------------------------------------------------------------
t("business_settings", "business", A, "")
t(
    "set_business_hours",
    "business",
    C,
    "timezone!:s=IANA zone, e.g. Asia/Tashkent;hours:o[]=[{day: 0-6 (Mon=0), "
    'open: "09:00", close: "18:00"}] (empty clears)',
)
t("set_business_location", "business", C, "address:s=Empty clears;latitude:n;longitude:n")
t(
    "set_greeting_message",
    "business",
    C,
    "shortcut:s=Quick reply shortcut with the text (empty clears);no_activity_days:i",
)
t("set_away_message", "business", C, "shortcut:s=Quick reply shortcut (empty clears);offline_only:b")
t("set_business_intro", "business", C, "title:s;description:s")
t("create_quick_reply", "business", C, "shortcut!:s;text!")
t("delete_quick_reply", "business", C, "shortcut!:s")
t("business_links", "business", A, "")
t("create_business_link", "business", C, "message!:s=Prefilled text;title:s")
t("edit_business_link", "business", C, "link!;message:s;title:s")
t("delete_business_link", "business", C, "link!")
t("disconnect_business_bot", "business", C, "")

# --- mini apps ------------------------------------------------------------------------------------------------------
t("mini_apps", "miniapps", A, "")
t("mini_app_read", "miniapps", A, "")
t("mini_app_click", "miniapps", A, "target!:s", kind="write")
t("mini_app_type", "miniapps", C, "target!:s;text!")
t("mini_app_scroll", "miniapps", A, "direction:s")
t("mini_app_button", "miniapps", A, "button!:s", kind="write")
t("close_mini_app", "miniapps", A, "", kind="write")
t("mini_app_script", "miniapps", C, "script!:s")

# --- folders, stories, storage, links -------------------------------------------------------------------------------
t("folder_links", "organize", A, "folder!")
t("add_shared_folder", "organize", C, "link!")
t("share_folder", "organize", C, "folder!;title:s;chats:s[]")
t("revoke_folder_link", "organize", C, "folder!;link!")
t("story_archive", "stories", A, "limit:i")
t("show_story_on_profile", "stories", C, "story_ids!:i[];on!:b")
t("storage_usage", "storage", A, "")
t("clear_cache", "storage", C, "")
t("set_keep_media", "storage", C, "days!:i")
t("auto_download", "storage", A, "")
t("set_auto_download", "storage", C, "on!:b")
t("invite_links", "groups", A, "chat!;revoked:b;limit:i")
t("edit_invite_link", "groups", C, "chat!;link!;title:s;expire_hours:i;usage_limit:i;request_needed:b")
t("revoke_invite_link", "groups", C, "chat!;link!")
t("delete_invite_link", "groups", C, "chat!;link=One revoked link (omit to delete all revoked)")
t("invite_link_joins", "groups", A, "chat!;link;limit:i")
t(
    "report",
    "groups",
    C,
    "chat!;message_ids;reason:e(spam|violence|pornography|child_abuse|copyright|fake|drugs|"
    "personal_details|other);comment:s",
)
t("live_locations", "messages", A, "chat!;limit:i")
t("inactive_chats", "chats", A, "")
t("set_forum", "groups", C, "chat!;on!:b")
t("app_settings", "storage", A, "")
t("set_app_settings", "storage", C, "setting!:s;value!:s")
t("search_settings", "screen", A, "query!")
t("open_setting", "screen", A, "setting!:s")
t("app_version", "storage", A, "")
t("chat_translation", "organize", C, "chat!;on!:b")
t("do_not_translate", "organize", A, "languages:s[]", kind="write")
t("poll_option", "writing", C, "chat!;message_id!;add:s;remove:i")
t("save_media", "media", C, "chat!;message_id!;unsave:b")
t("delete_member_messages", "groups", C, "chat!;user!")
t("topic_action", "groups", C, "chat!;topic!;action!:e(pin|unpin|delete|read)")
t("send_as", "writing", C, "chat!;as=Channel or user to send as (omit to list choices)")
t("dismiss_chat_bar", "organize", C, "chat!")
t("chat_settings", "groups", C, "chat!;protected:b=Restrict saving content;signatures:b;hidden_history:b")
t("convert_to_supergroup", "groups", C, "chat!")
t("start_voice_chat", "groups", C, "chat!;title:s;schedule")
t("contact_note", "people", C, "user!;note:s")
t("saved_messages_view", "organize", C, "by_chat!:b")
t("hide_ads", "organize", C, "on!:b")
t("similar_bots", "bots", A, "bot!")
t("chat_business_bot", "business", C, "chat!;action!:e(pause|resume|remove)")
t("name_color", "account", C, "color:i;background_emoji:i;profile:b;chat")
t("affiliate_programs", "bots", A, "bot;limit:i")
t("story_albums", "stories", A, "user")
t("main_profile_tab", "account", C, "tab!:s")
t("suggest_birthday", "people", C, "user!;day!:i;month!:i;year:i")
t("fact_check", "writing", C, "chat!;message_id!;text=Empty removes it")
t("antispam_mistake", "groups", C, "chat!;message_id!")
t("revenue", "groups", A, "chat!")
t("notification_sounds", "media", A, "path;data;name", kind="read")
t("contact_photo", "people", C, "user!;data;path;suggest:b")
t("my_sticker_sets", "media", C, "title!;short_name:s;stickers!:o[]=[{path or data, emoji}]")
t("import_chat", "account", C, "path!;chat!", timeout=600)
t("communities", "groups", A, "")
t("share_live_location", "writing", C, "chat!;latitude!:n;longitude!:n;minutes!:i=15, 60, 480 or more")
t("my_bots", "bots", A, "")
t("network_usage", "storage", A, "")
t("my_location", "account", A, "")
t("qr_code", "account", A, "link:s")
t("personal_channel", "account", C, "chat=Channel (empty removes)")
t("profile_music", "account", C, "chat;message_id")
t("poll_voters", "messages", A, "chat!;message_id!;option:i;limit:i")
t("contact_birthdays", "people", A, "")
t("switch_account", "account", A,
  "account:s=Account user id or name (omit to list); count_only:b=Return only the live number of connected accounts",
  "List the Telegram accounts signed in to Dictator and their current connection status. "
  "Call with no arguments to get connected_count and accounts. Pass account only to switch the default.")
t("search_sticker_sets", "media", A, "query!;limit:i")
t("featured_sticker_sets", "media", A, "limit:i")
t("quick_reaction", "account", A, "emoji=Set the default reaction (omit to read it)")
t("edit_story", "stories", C, "story_id!;caption;data;path;name")
t("hide_stories", "stories", C, "user!;unhide:b")
t("my_profile_photos", "account", A, "limit:i")
t("archive_settings", "organize", A, "keep_unmuted:b;keep_folders:b;archive_new:b")
t("reorder_folders", "organize", C, "order!:s[]=Folder titles or ids in the new order")
t("saved_stickers", "media", A, "")
t("folder_tags", "organize", C, "on!:b")
t("close_friends", "people", C, "users!=The new close friends list")
t("privacy_exceptions", "account", A, "key!:e(last_seen|phone|photo|forwards|calls|groups|bio|birthday|voice)")
t("frequent_contacts", "people", A, "limit:i")
t("clear_call_history", "media", C, "revoke:b")
t("story_stealth", "stories", C, "past:b;future:b")
t("arrange_profile_gift", "account", C, "gift!:s;pin:b;hide:b")
t("reorder_sticker_sets", "media", C, "order!:s[]=Short names in the new order")
t("unread_mentions", "messages", A, "chat;limit:i")
t("muted_chats", "chats", A, "limit:i")
t("screenshot", "screen", A, "")

# --- on-screen, widgets, add-ons (Telegram for macOS only) ----------------------------------------------------------
t("player_state", "screen", A, "")
t("player_control", "screen", A, "action!:s", kind="write")
t("call_state", "screen", A, "")
t("call_control", "screen", A, "action!:s", kind="write")
t("end_call", "screen", C, "")
t("voice_chat_state", "screen", A, "")
t("voice_chat_control", "screen", A, "action!:s", kind="write")
t("leave_voice_chat", "screen", C, "chat")
t("list_shortcuts", "widgets", A, "")
t("save_shortcut", "widgets", C, "title!;script!:s")
t("pin_shortcut", "widgets", C, "id!:s")
t("delete_shortcut", "widgets", C, "id!:s")
t("shortcut_screen", "widgets", A, "")
t("run_shortcut", "widgets", C, "id!:s")
t("widgets_list", "widgets", A, "")
t("widget_read", "widgets", A, "id!:s")
t("widget_click", "widgets", A, "id!:s;target!:s", kind="write")
t("widget_keys", "widgets", A, "id!:s;keys!:s", kind="write")
t("widget_script", "widgets", A, "id!:s;script!:s", kind="write")
t("ui_snapshot", "screen", A, "")
t("ui_press", "screen", C, "target!:s")
t("ui_action", "screen", C, "target!:s;action!:s")
t("ui_set_value", "screen", C, "target!:s;value!:s")
t("ui_scroll", "screen", C, "target:s;direction!:s")
t("ui_focus", "screen", C, "target!:s")
for _n in (
    "loom_docs",
    "loom_strings",
    "loom_list_screens",
    "loom_read_screen",
    "loom_check",
    "loom_render",
    "loom_version",
    "loom_pending_changes",
    "loom_read_components",
):
    t(_n, "addons", A, "id:s")
for _n in ("loom_write_screen", "loom_edit_screen", "loom_revert_screen"):
    t(_n, "addons", C, "id!:s;edits:o[];request:s;dry_run:b;apply:b")
for _n in ("addon_capabilities", "addon_list", "addon_read", "addon_history", "addon_inspect"):
    t(_n, "addons", A, "id:s")
for _n in ("addon_new", "addon_write", "addon_check", "addon_test", "addon_preview"):
    t(_n, "addons", A, "id:s;source:s", kind="write")
t("addon_apply", "addons", C, "id!:s;summary!:s", timeout=180)
for _n in ("addon_rollback", "addon_set_enabled", "addon_remove", "addon_request_permission"):
    t(_n, "addons", C, "id!:s", timeout=180)

# ---------------------------------------------------------------------------------------------------------------------
# Policy facts the dispatcher enforces (study 03 §3.12).

# Still ask under Full Access: deleting, editing, blocking, leaving chats, privacy and admin changes, starting a live
# location share.
FULL_ACCESS_ASKS = frozenset(
    {
        "edit_message",
        "delete_messages",
        "clear_history",
        "delete_chat",
        "delete_folder",
        "delete_story",
        "edit_story",
        "delete_contact",
        "delete_invite_link",
        "revoke_invite_link",
        "revoke_folder_link",
        "delete_quick_reply",
        "delete_business_link",
        "delete_member_messages",
        "clear_call_history",
        "manage_scheduled",
        "block_user",
        "leave_chat",
        "remove_member",
        "set_privacy",
        "close_friends",
        "set_admin",
        "restrict_member",
        "chat_permissions",
        "chat_settings",
        "chat_options",
        "set_forum",
        "convert_to_supergroup",
        "review_join_request",
        "share_live_location",
        "edit_chat",
        "set_username",
        "update_profile",
        "set_photo",
        "report",
        "import_chat",
        "disconnect_business_bot",
        "chat_business_bot",
        "unpin_all",
        "mark_all_read",
    }
)

# Evaluation chats (-77777…, ≥22 chars) are read-only: only these (EvalChats.readActions upstream).
EVAL_READ_ACTIONS = frozenset(
    {
        "list_chats",
        "search_chats",
        "list_folders",
        "current_screen",
        "ui_snapshot",
        "get_messages",
        "search_messages",
        "list_topics",
        "search_public",
        "list_contacts",
        "search_news",
        "search_posts",
        "list_stories",
        "search_sticker_sets",
        "list_shortcuts",
    }
)

# Lockdown: Telegram tools run only when their catalog rule is allow and they are not interactive/building ones.
LOCKDOWN_INTERACTIVE = frozenset(
    {
        "widget_click",
        "widget_keys",
        "widget_script",
        "mini_app_click",
        "mini_app_button",
        "close_mini_app",
        "player_control",
        "call_control",
        "voice_chat_control",
        "download_control",
        "start_download",
        "app_icon",
        "set_app_appearance",
        "create_app_theme",
    }
)
LOCKDOWN_BUILDING = frozenset({"addon_new", "addon_write", "addon_check", "addon_test", "addon_preview"})

# Reads that harness_mcp.py may run in parallel (study 01 §1.6).
PARALLEL_READS = [
    "read_messages",
    "get_messages",
    "message_context",
    "search_messages",
    "list_chats",
    "search_chats",
    "unread_count",
    "unread_chats",
    "chat_info",
    "chat_members",
    "read_comments",
    "list_folders",
    "list_topics",
    "list_contacts",
]

# Actions that read by default but change a setting when given these arguments: such a call is treated as a write
# with at least an Ask rule.
WRITE_ARGS: dict[str, tuple[str, ...]] = {
    "default_auto_delete": ("period",),
    "archive_settings": ("keep_unmuted", "keep_folders", "archive_new"),
    "quick_reaction": ("emoji",),
    "notification_sounds": ("path", "data"),
}

# Developer-only upstream tools the agent never sees.
DEVELOPER_ONLY = frozenset({"loom_write_components", "loom_demo"})
