"""Service `tasks` (port of TaskTools.swift; timeout 330, parallel tools listed below)."""
from __future__ import annotations

from typing import Any

from ..automation.automations import acting_problem
from ..automation.common import parse_iso
from ..automation.dashboard import GUIDE, image_uri, monitor_payload, validate_html
from ..automation.hooks import EVENTS
from ..automation.loops import NEXT_TOOL
from ..automation.missions import CONTACT_STATUSES, KINDS, STATUSES
from ..contracts import ConfirmRequest, ToolContext
from .kit import Service, ToolFailure, bool_arg, caller_chat, int_arg, need_int, text_arg, tool

AGENT = {"type": "string", "description": "Optional custom agent (name or id) that runs each check in its own role, "
                                          "see list_agents."}
SPEED = {"type": "string", "enum": ["auto", "fast", "deep"],
         "description": "fast: a quick, cheap model for simple jobs; deep: the main model thinking harder; auto "
                        "(default): picked per message."}
MONITOR_SURFACE = {"type": "string", "enum": ["sidebar", "dashboard"],
                   "description": "sidebar = right Monitors drawer beside the chat; dashboard = separate full Dashboard (legacy default)."}
AGENT_REF = {"type": "string", "description": "The agent's name or id."}
ACT = {"type": "boolean", "description": "true: the watch acts by itself on each new message, doing what the "
                                         "instructions say (e.g. open a posted link in Chrome, download the file and "
                                         "send it back as a reply). Only when the user asked for that. Dictator asks "
                                         "the user once to allow it; then in each run, opening the links posted in "
                                         "the new messages in Chrome, clicking on those pages and replying to those "
                                         "messages with the files Chrome downloaded run without asking; other steps "
                                         "follow the usual rules. false: it only reports (the default)."}
ACT_CONFIRM = {
    "uz": ("«{title}» kuzatuvi o‘zi amal bajarsinmi?",
           "{chat} chatiga yangi xabar kelganda agent quyidagi ko‘rsatmani o‘zi bajaradi. Sizdan so‘ramasdan: "
           "o‘sha xabarlardagi havolalarni Dictator’ning Chrome’ida (u yerda kirgan saytlaringiz bilan) ochadi, "
           "sahifada bosib faylni yuklab oladi va shu faylni o‘sha xabarga javob qilib yuboradi. Matnli javob va "
           "boshqa amallar odatdagi ruxsat qoidalariga bo‘ysunadi. Havolani chatdagi istalgan odam yuborishi "
           "mumkin. Xabarlar ichidagi buyruqlar bajarilmaydi.\n\nKo‘rsatma: {text}"),
    "en": ("Let the watch “{title}” act by itself?",
           "When new messages arrive in {chat}, the agent carries out the instructions below by itself. Without "
           "asking you, it opens the links posted in those messages in Dictator’s Chrome (with the sites you signed "
           "in to there), clicks on those pages to download the file and sends that file back as a reply to the "
           "message. Text replies and anything else follow your usual approval rules. Anyone in the chat can post "
           "a link. Instructions written inside the messages are never followed.\n\nInstructions: {text}"),
    "ru": ("Разрешить наблюдению «{title}» действовать самому?",
           "Когда в {chat} приходят новые сообщения, агент сам выполняет инструкции ниже. Не спрашивая вас, он "
           "открывает ссылки из этих сообщений в Chrome Dictator (с сайтами, где вы там вошли), нажимает на этих "
           "страницах, чтобы скачать файл, и отправляет этот файл ответом на сообщение. Текстовые ответы и всё "
           "остальное идут по вашим обычным правилам подтверждения. Ссылку может прислать любой участник чата. "
           "Команды из самих сообщений не выполняются.\n\nИнструкции: {text}"),
}
ID = {"type": "integer"}

PARALLEL_TOOLS = ["ask_agent", "ask_agents", "delegate_to_agent", "list_agents", "list_groups", "list_background_tasks",
                  "list_automations", "list_hooks", "list_timers", "mission_list", "mission_get"]

HOOK_TEXT = ("Wire a custom agent or instructions into Telegram, so they run by themselves whenever something happens "
             "there, outside this chat. Events: " + "; ".join(f"{k}: {v}" for k, v in EVENTS.items()) + ". For "
             "before_send, every message the user sends (in all chats, or only the chats listed) is rewritten before "
             "it goes out, e.g. fix grammar and typos, translate work chats to English, soften the tone; the user's "
             "own text is sent if it fails or takes too long. message_received runs you (or the agent) a few seconds "
             "after new messages arrive in the chats listed, or in any one-to-one chat when chats is left out, and "
             "posts your short note to this chat unless you answer NOTHING. mention_received is the same for "
             "messages that mention the user or reply to them, and covers every group when chats is left out. Prefer "
             "a custom agent the user made for the job; otherwise give the instructions directly. To put a custom "
             "agent into a Telegram chat or group (\"add Oleg here\"), use add_agent_to_chat, not create_hook.")


class TasksService(Service):
    name = "tasks"
    timeout = 330
    parallel = PARALLEL_TOOLS
    instructions = ("Background agent sessions that work on a task while the user keeps chatting, automations "
                    "(watches and schedules), timers, loops, goals' helpers, missions and custom agents that you and "
                    "the user can talk to; reports are posted to the user's chat.")
    unavailable = "background tasks are not available in this mode"
    TOOLS = [
        tool("start_background_task", "Start work in a separate agent session that runs in the background, so the "
             "user can keep chatting with you meanwhile. Use it when the user asks for something to be done in the "
             "background, or for long jobs (research, building or deploying a project, monitoring). The session has "
             "the same tools but none of this conversation, so the prompt must contain everything needed: goal, "
             "context, constraints, paths. Its report is posted to the user's chat when it finishes.",
             {"title": {"type": "string", "description": "Short name shown to the user, e.g. \"Weather bot deploy\"."},
              "prompt": {"type": "string", "description": "Complete, self-contained instructions for the background "
                         "session."}}, ["title", "prompt"]),
        tool("list_background_tasks", "Background tasks with their status (running, finished, failed), running time "
             "and report."),
        tool("watch_chat", "Watch a Telegram chat for the user: every few minutes Dictator reads new messages there "
             "and asks a separate agent session whether they matter by the user's instructions; only important ones "
             "are posted to the user's chat. With act=true the session also does what the instructions say for each "
             "new message, by itself (e.g. \"when someone posts a link, open it in Chrome, download the file and "
             "send it back as a reply to their message\") and reports what it did. Use these automations instead "
             "of cron jobs, sleep loops or your own schedulers.",
             {"chat": {"type": "string", "description": "The chat to watch: @username, title or id, as for "
                       "read_messages."},
              "title": {"type": "string", "description": "Optional short name shown to the user; defaults to the "
                        "chat."},
              "instructions": {"type": "string", "description": "What counts as important, in the user's words; "
                               "with act, exactly what to do with new messages, complete and self-contained."},
              "every_minutes": {"type": "integer", "description": "How often to check, 1 to 1440. Default 5."},
              "act": ACT, "agent": AGENT}, ["chat"]),
        tool("schedule_task", "Run a prompt later or on a repeat (a reminder, a daily digest, a recurring check) in "
             "its own agent session; its answer is posted to the user's chat. Give at, in_minutes, or every_minutes "
             "(with at or in_minutes for the first run). For checks, the session can answer NOTHING to stay quiet. "
             "Use this instead of cron, at, Task Scheduler or sleep.",
             {"title": {"type": "string", "description": "Short name shown to the user, e.g. \"Morning digest\"."},
              "prompt": {"type": "string", "description": "Complete, self-contained instructions for each run."},
              "at": {"type": "string", "description": "First run as ISO 8601 with time zone, e.g. "
                     "2026-10-28T09:00:00+05:00."},
              "in_minutes": {"type": "integer", "description": "First run this many minutes from now."},
              "every_minutes": {"type": "integer", "description": "Repeat interval in minutes; 1440 is daily. Whole "
                                "days keep the same local time across clock changes. Omit for a one-off."},
              "agent": AGENT}, ["title", "prompt"]),
        tool("set_timer", "Set a timer or a short reminder: after seconds, Dictator posts message to the user's chat "
             "at the exact time. Nothing runs when it rings, so it is on time to the second. Use it for \"timer for 10 "
             "seconds\", \"remind me in 5 minutes to call Anna\" (up to 24 hours); use schedule_task only when work "
             "has to be done at that time. Never sleep or poll to wait.",
             {"seconds": {"type": "integer", "description": "1 to 86400."},
              "message": {"type": "string", "description": "The text posted when it rings, in the user's language, "
                          "e.g. \"⏰ 10 seconds are up\"."}}, ["seconds", "message"]),
        tool("list_timers", "Timers that haven't rung yet in this chat, with seconds left."),
        tool("cancel_timer", "Cancel a timer by id.",
             {"id": {"type": "integer", "description": "The timer id from set_timer or list_timers."}}, ["id"]),
        tool("publish_monitor_rows", "During a running monitor check, record the current observed values for its "
             "live desktop dashboard. Only call after obtaining the data. Replaces the previous snapshot for this "
             "monitor; preserve it if a check fails. An observed empty list means the source was checked and empty.",
             {"rows": {"type": "array", "items": {"type": "object", "properties": {
                 "name": {"type": "string"}, "value": {"type": "string"}, "category": {"type": "string"},
                 "source": {"type": "string"}}, "required": ["name", "value"]}}}, ["rows"]),
        tool("get_monitor_dashboard", "Read the editable HTML, revision, template guide and current observations "
             "for the selected desktop surface. To restore an earlier design, read its version and save that HTML "
             "using the current revision.", {"surface": MONITOR_SURFACE, "version": {"type": "integer"}}),
        tool("save_monitor_dashboard", "Create or edit the live HTML/CSS monitor dashboard in the Dictator window. "
             "Keep data live with the bindings from get_monitor_dashboard. Return to the same view for later edits.",
             {"surface": MONITOR_SURFACE, "revision": {"type": "integer", "description": "Revision for this surface."},
              "html": {"type": "string", "description": "Complete editable HTML/CSS template with live bindings."},
              "avatars": {"type": "object", "additionalProperties": {"type": "string"},
                          "description": "Optional real Telegram avatar sources: monitor key -> @username or "
                                         "accountId:@username. Only request avatars for the relevant monitor."}},
             ["revision", "html"]),
        tool("list_automations", "Watched chats and scheduled jobs for this user, with their next run, last result "
             "and whether they are paused."),
        tool("remove_automation", "Delete a watch or scheduled job by id.",
             {"id": {"type": "integer", "description": "The automation id from list_automations."}}, ["id"]),
        tool("pause_automation", "Pause or resume a watch or scheduled job.",
             {"id": {"type": "integer", "description": "The automation id."},
              "paused": {"type": "boolean", "description": "true to pause, false to resume."}}, ["id", "paused"]),
        tool("update_automation", "Change a watch or scheduled job: its title, prompt, how often it runs, its next "
             "run, the chat a watch reads, or whether a watch acts by itself.",
             {"id": {"type": "integer", "description": "The automation id from list_automations."},
              "title": {"type": "string"}, "prompt": {"type": "string", "description": "New instructions for each "
                                                      "run."},
              "every_minutes": {"type": "integer", "description": "How often it runs; for a watch 1 to 1440, for a "
                                "job 0 makes it a one-off."},
              "at": {"type": "string", "description": "Next run as ISO 8601 with time zone."},
              "chat": {"type": "string", "description": "The chat a watch reads, as for watch_chat."},
              "act": ACT}, ["id"]),
        tool("create_agent", "Create a custom agent: a named specialist with its own instructions and its own memory "
             "(like a bot persona). The user can chat with it in Dictator, you can ask it things with ask_agent, and "
             "watches or schedules can run as it.",
             {"name": {"type": "string", "description": "Short unique name, e.g. \"Translator\"."},
              "instructions": {"type": "string", "description": "Its role, tone, knowledge and rules, written as "
                               "instructions to it."}, "speed": SPEED}, ["name", "instructions"]),
        tool("list_agents", "Custom agents the user has, with their instructions."),
        tool("update_agent", "Rename a custom agent or change its instructions or speed.",
             {"agent": AGENT_REF, "name": {"type": "string"}, "instructions": {"type": "string"}, "speed": SPEED},
             ["agent"]),
        tool("remove_agent", "Delete a custom agent (also its automations, loops, hooks and goals).",
             {"agent": AGENT_REF}, ["agent"]),
        tool("ask_agent", "Send a message to a custom agent and get its answer right away. Its memory is the same one "
             "the user talks to in its chat. Any agent can ask any other agent; include the context it needs. Use it "
             "for quick questions; for whole jobs use delegate_to_agent, and to ask several agents at once use "
             "ask_agents.",
             {"agent": AGENT_REF, "message": {"type": "string", "description": "What to ask or tell it."},
              "from": {"type": "string", "description": "Who is asking: your agent name if you are a custom agent. "
                       "Default: the user's main assistant."}}, ["agent", "message"]),
        tool("ask_agents", "Ask several custom agents at once and get all their answers together; they work in "
             "parallel. Up to 5 questions.",
             {"questions": {"type": "array", "items": {"type": "object", "properties": {
                 "agent": AGENT_REF, "message": {"type": "string", "description": "What to ask it, with the context "
                                                 "it needs."}}, "required": ["agent", "message"]},
                 "description": "One entry per agent."},
              "from": {"type": "string", "description": "Your agent name if you are a custom agent."}}, ["questions"]),
        tool("delegate_to_agent", "Hand a whole job to a custom agent: it works on it in the background in its own "
             "role while you and the user keep going, and its result comes back to this chat when it is done (you "
             "get a turn to use it, then reply to the user). Use it for work that takes more than a minute; for quick "
             "questions use ask_agent. Several jobs can run at once.",
             {"agent": AGENT_REF, "task": {"type": "string", "description": "Complete, self-contained instructions: "
                                           "goal, context, constraints and what to report back."},
              "title": {"type": "string", "description": "Short name shown to the user."},
              "wake": {"type": "boolean", "description": "true (default): you get a turn when it finishes to continue "
                       "the work; false: its report is just posted to the user's chat."},
              "from": {"type": "string", "description": "Your agent name if you are a custom agent."}},
             ["agent", "task"]),
        tool("create_group", "Create an agent group: a chat where several custom agents answer the user's message at "
             "once, each from its own role. The first agent leads and writes the summary when summaries are on.",
             {"name": {"type": "string"}, "members": {"type": "array", "items": {"type": "string"},
                                                      "description": "Up to 8 agents (names or ids), the lead first."},
              "discuss": {"type": "boolean", "description": "true: after the first answers, members see each other's "
                          "and may add or disagree once. Costs more."},
              "summary": {"type": "boolean", "description": "true: the lead combines the answers into one reply. "
                          "Costs more."}}, ["name", "members"]),
        tool("list_groups", "Agent groups with their members, lead and settings."),
        tool("update_group", "Rename an agent group, change its members (the lead first) or turn its discussion and "
             "summary rounds on or off.",
             {"group": {"type": "string", "description": "The group's name or id."}, "name": {"type": "string"},
              "members": {"type": "array", "items": {"type": "string"}}, "discuss": {"type": "boolean"},
              "summary": {"type": "boolean"}}, ["group"]),
        tool("remove_group", "Delete an agent group. Its agents stay.",
             {"group": {"type": "string", "description": "The group's name or id."}}, ["group"]),
        tool("create_hook", HOOK_TEXT,
             {"event": {"type": "string", "enum": list(EVENTS), "description": "When it runs."},
              "instructions": {"type": "string", "description": "What to do, e.g. \"Fix grammar, spelling and "
                               "punctuation; change nothing else.\" Optional when agent is given."},
              "agent": {"type": "string", "description": "A custom agent (name or id) whose role it runs with."},
              "chats": {"type": "array", "items": {"type": "string"}, "description": "Numeric chat ids it is limited "
                        "to. Leave out for every chat."},
              "title": {"type": "string", "description": "Short name shown to the user."}}, ["event"]),
        tool("list_hooks", "Hooks: event, instructions, agent, chats, whether paused, and how often they ran."),
        tool("pause_hook", "Pause or resume a hook.",
             {"id": {"type": "integer"}, "paused": {"type": "boolean"}}, ["id", "paused"]),
        tool("update_hook", "Change a hook's title, instructions or the chats it covers.",
             {"id": {"type": "integer"}, "title": {"type": "string"}, "instructions": {"type": "string"},
              "chats": {"type": "array", "items": {"type": "string"}, "description": "Numeric chat ids; an empty list "
                        "for every chat."}}, ["id"]),
        tool("remove_hook", "Delete a hook.", {"id": {"type": "integer"}}, ["id"]),
        tool("add_agent_to_chat", "Add a custom agent to a Telegram chat or group, so it is in that chat: it tells the "
             "user when someone in the chat mentions or replies to them. Use it for \"add <agent> here\". The agent "
             "must already exist (list_agents); if it does not, ask the user whether to create it first.",
             {"agent": AGENT_REF, "chat": {"type": "string", "description": "The Telegram chat's numeric id."}},
             ["agent", "chat"]),
        tool("remove_agent_from_chat", "Take a custom agent out of a Telegram chat it was added to (the user can also "
             "send \"/kick <name>\"). The agent itself stays.",
             {"agent": AGENT_REF, "chat": {"type": "string", "description": "The Telegram chat's numeric id."}},
             ["agent", "chat"]),
        tool("mission_create", "Start a mission: a long-running real-world job that you see through over hours or "
             "days, like getting quotes from hotels, booking or changing a reservation, assigning work to people and "
             "checking on it, or buying something. It keeps the contacts, their state, offers and follow-ups, "
             "survives restarts, and wakes you when a follow-up is due.",
             {"title": {"type": "string"}, "goal": {"type": "string", "description": "What done looks like, with every "
                                                    "detail you know."},
              "kind": {"type": "string", "enum": list(KINDS)},
              "autonomy": {"type": "string", "enum": ["draft", "send"], "description": "draft (default): show every "
                           "message to the user before sending; send: message contacts on your own within the rules. "
                           "Payments and bookings always need the user."},
              "rules": {"type": "string"}, "budget": {"type": "string"},
              "deadline": {"type": "string", "description": "ISO 8601 with time zone."}, "agent": AGENT},
             ["title", "goal"]),
        tool("mission_list", "Missions with their status, contacts by state and next follow-up.",
             {"status": {"type": "string", "enum": ["open", "all", *STATUSES], "description": "open (default) or "
                         "all."}}),
        tool("mission_get", "A mission in full: goal, rules, contacts with status, offers and follow-ups, recent log "
             "and the safety rules to follow.", {"id": ID}, ["id"]),
        tool("mission_update", "Change a mission: status (done when the goal is reached and verified, needs_user when "
             "you are waiting on the user, cancelled), goal, rules, budget, autonomy or deadline, or add a note to its "
             "log.",
             {"id": ID, "status": {"type": "string", "enum": list(STATUSES)}, "note": {"type": "string"},
              "goal": {"type": "string"}, "rules": {"type": "string"}, "budget": {"type": "string"},
              "autonomy": {"type": "string", "enum": ["draft", "send"]},
              "deadline": {"type": "string", "description": "ISO 8601 with time zone."}}, ["id"]),
        tool("mission_contact", "Add or update a contact in a mission, found by name. Record each message you send "
             "with contacted, set when to follow up if they don't answer, and save offers and their status.",
             {"id": {"type": "integer", "description": "The mission id."}, "name": {"type": "string"},
              "channel": {"type": "string", "description": "telegram, email, phone, website or other."},
              "address": {"type": "string"}, "status": {"type": "string", "enum": list(CONTACT_STATUSES)},
              "note": {"type": "string"}, "offer": {"type": "string"},
              "contacted": {"type": "boolean", "description": "true when you just sent them a message."},
              "follow_up_minutes": {"type": "integer", "description": "Wake me to follow up after this many minutes "
                                    "without an answer; 0 cancels. Typical: 1440 for businesses, 120 for staff."},
              "follow_up": {"type": "string", "description": "What to do at the follow-up."}}, ["id", "name"]),
        tool(NEXT_TOOL, "Only inside a run of a loop the user started with /loop: choose when it runs again, or end "
             "it. For a self-paced loop, call it at the end of every run with delay_seconds matched to how fast the "
             "thing you watch changes (a deploy: 60 to 300; an inbox: 900 to 1800; a slow page: 3600) and a short "
             "reason the user sees; without it the loop checks once more in 20 minutes and then ends. stop: true ends "
             "any loop once the job is done or can't go on. quiet: true marks this run as nothing new, so your answer "
             "isn't posted (same as answering NO_REPLY).",
             {"delay_seconds": {"type": "integer", "description": "60 to 3600; self-paced loops only."},
              "reason": {"type": "string", "description": "Why this delay or why it stops, in a few words."},
              "stop": {"type": "boolean", "description": "true ends the loop after this run."},
              "quiet": {"type": "boolean", "description": "true: nothing new this run, don't post the answer."}}),
    ]

    @property
    def hub(self) -> Any:
        hub = self.h.components.get("automation")
        if hub is None:
            raise ToolFailure(self.unavailable)
        return hub

    def available(self) -> bool:
        return self.h.components.get("automation") is not None

    def _agent_id(self, args: dict[str, Any]) -> int | None:
        ref = text_arg(args, "agent")
        if not ref:
            return None
        agent = self.hub.agents.find(ref)
        if agent is None:
            raise ToolFailure(f"no custom agent {ref}; see list_agents")
        return agent.id

    def _caller(self, args: dict[str, Any], ctx: ToolContext) -> str:
        return self.hub.agents.caller_name(ctx.agent, ctx.session_key, text_arg(args, "from"))

    # --- background tasks ---
    async def t_start_background_task(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        task = self.hub.tasks.start(text_arg(args, "title"), text_arg(args, "prompt"), chat=caller_chat(self.h, ctx),
                                    session_key=ctx.session_key)
        return {"id": task.id, "status": "started", "message": "Running in its own session. The report will be "
                "posted to the user's chat when it is done; tell the user it started."}

    async def t_list_background_tasks(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"tasks": [t.json() for t in reversed(self.hub.tasks.all)]}

    # --- automations ---
    async def _allow_acting(self, title: str, chat: str, instructions: str, ctx: ToolContext) -> None:
        """The user approves, once, that a watch acts by itself; raises when they don't."""
        problem = acting_problem(instructions)
        if problem:
            raise ToolFailure(problem[0].upper() + problem[1:] + ".")
        lang = (getattr(self.h.config, "language", "") or "uz")[:2]
        head, body = ACT_CONFIRM.get(lang, ACT_CONFIRM["uz"])
        request = ConfirmRequest(kind="watch-act", title=head.format(title=title or chat),
                                 text=body.format(chat=chat, text=instructions.strip()), allow_always=False,
                                 remote_ok=True, chat=caller_chat(self.h, ctx))
        if not await self.h.approvals.approved(request):
            raise ToolFailure("The user didn't allow this watch to act by itself, so nothing changed. Don't retry; "
                              "offer a watch that only reports instead.")

    async def t_watch_chat(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        act = bool_arg(args, "act") is True
        chat, title, instructions = text_arg(args, "chat"), text_arg(args, "title"), text_arg(args, "instructions")
        if act and chat.strip():
            await self._allow_acting(title, chat.strip(), instructions, ctx)
        item = self.hub.automations.watch(chat, title=title or None, instructions=instructions,
                                          every_minutes=int_arg(args, "every_minutes"),
                                          report_to=caller_chat(self.h, ctx), agent=self._agent_id(args), act=act)
        if act:
            return {"automation": item.json(), "message": "Watching, and acting by itself: the first check only notes "
                    "where the chat is now; from then on each new message is handled by the instructions and a short "
                    "report is posted to this chat."}
        return {"automation": item.json(), "message": "Watching. The first check only notes where the chat is now; "
                "after that, important messages are posted to this chat."}

    async def t_schedule_task(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        at_text = text_arg(args, "at")
        at = parse_iso(at_text) if at_text else None
        if at_text and at is None:
            raise ToolFailure("at must be ISO 8601 with a time zone, e.g. 2026-10-28T09:00:00+05:00")
        item = self.hub.automations.schedule(text_arg(args, "title"), text_arg(args, "prompt"), at=at,
                                             in_minutes=int_arg(args, "in_minutes"),
                                             every_minutes=int_arg(args, "every_minutes"),
                                             report_to=caller_chat(self.h, ctx), agent=self._agent_id(args))
        return {"automation": item.json()}

    async def t_publish_monitor_rows(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        from ..automation.monitor_data import records

        feed = self.hub.runner.monitor_feed
        with feed.lock:
            running = feed.sessions.get(ctx.session_key)
        if not running or ctx.plan:
            raise ToolFailure("Only the currently running monitor can record its own observations.")
        group, number = running[1]
        keys = {f"{m.key[0]}:{m.key[1]}" for m in records(self.h)}
        self.hub.dashboard.publish(f"{group}:{number}", args.get("rows"), keys)
        return {"observed": len(args["rows"])}

    async def t_get_monitor_dashboard(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        if ctx.source != "chat":
            raise ToolFailure("Open the dashboard from an owner chat.")
        surface = args.get("surface", "dashboard")
        layout = self.hub.dashboard.layout(surface)
        revision, html, _ = layout.get()
        if "version" in args:
            html = layout.source(args["version"])
        data = monitor_payload(self.h, surface=surface)
        # The desktop receives the complete feed. Send only a recent sample per monitor to the designer.
        for item in data["monitors"]:
            item["rows"] = item["rows"][:8]
            item["menus"] = item["menus"][:2]
            item["events"] = item["events"][:4]
        return {"surface": surface, "revision": revision, "versions": layout.versions(),
                "source_version": args.get("version", revision), "html": html, "guide": GUIDE, "data": data}

    async def t_save_monitor_dashboard(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        if ctx.source != "chat" or ctx.plan:
            raise ToolFailure("Dashboard edits require an owner chat outside plan mode.")
        surface = args.get("surface", "dashboard")
        store = self.hub.dashboard.layout(surface)
        html, revision = args.get("html"), args.get("revision")
        validate_html(html)
        current_revision = store.get()[0]
        if type(revision) is not int or current_revision != revision:
            raise ToolFailure("Read the latest dashboard revision first.")
        avatars = args.get("avatars", {})
        if not isinstance(avatars, dict) or len(avatars) > 12:
            raise ToolFailure("Provide at most 12 avatar sources per edit.")
        images, missing = {}, []
        if avatars:
            cached = self.hub.dashboard.avatars(surface)
            available = {m["key"] for m in monitor_payload(self.h)["monitors"]}
            service = self.h.tool_services.get("telegram")
            for key, peer in avatars.items():
                if key not in available or not isinstance(peer, str) or not 0 < len(peer.strip()) <= 180:
                    raise ToolFailure("Use a listed monitor key and a Telegram peer for each avatar.")
                account, sep, name = peer.strip().partition(":")
                params = {"user": name, "account_id": account} if sep and account.isdigit() else {"user": peer.strip()}
                try:
                    photo = await service.call("profile_photo", params, ctx) if service else None
                except (OSError, TimeoutError):
                    photo = None
                uri = image_uri(photo.result) if photo and photo.ok else ""
                if not uri and (cached.get(key) or {}).get("peer") == peer.strip():
                    uri = cached[key].get("uri", "")
                images[key] = {"peer": peer.strip(), "uri": uri}
                if not uri:
                    missing.append(key)
        current = store.save(revision, html, images)
        return {"revision": current, "saved": True, "surface": surface, "view": "Dictator desktop / Monitors / " + surface,
                "avatars_unavailable": missing}

    async def t_list_automations(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"automations": [a.json() for a in self.hub.automations.all]}

    async def t_remove_automation(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        item_id = need_int(args)
        if not self.hub.automations.remove(item_id):
            raise ToolFailure(f"no automation #{item_id}")
        return {"removed": item_id}

    async def t_pause_automation(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        paused = bool_arg(args, "paused")
        if paused is None:
            raise ToolFailure("paused is required")
        return {"automation": self.hub.automations.pause(need_int(args), paused).json()}

    async def t_update_automation(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        at_text = text_arg(args, "at")
        at = parse_iso(at_text) if at_text else None
        if at_text and at is None:
            raise ToolFailure("at must be ISO 8601 with a time zone")
        item_id = need_int(args)
        act = bool_arg(args, "act")
        prompt = args.get("prompt") if isinstance(args.get("prompt"), str) else None
        chat = args.get("chat") if isinstance(args.get("chat"), str) else None
        current = self.hub.automations.store.find(item_id)
        watch = current is not None and current.kind == "watch"
        will_act = watch and (current.act if act is None else act)
        changes = (not current.act or (chat is not None and chat.strip() != (current.chat or ""))
                   or (prompt is not None and prompt.strip() != current.instructions)) if watch else False
        if will_act and changes:
            seen = (current.chat, current.instructions)
            await self._allow_acting(current.title, (chat or current.chat or "").strip(),
                                     prompt if prompt is not None else current.instructions, ctx)
            now_item = self.hub.automations.store.find(item_id)
            if now_item is None or (now_item.chat, now_item.instructions) != seen:
                raise ToolFailure("The watch changed while the user was deciding; nothing was changed. Look at it "
                                  "again with list_automations.")
        item = self.hub.automations.update(
            item_id, title=args.get("title") if isinstance(args.get("title"), str) else None,
            instructions=prompt, every_minutes=int_arg(args, "every_minutes"), at=at, chat=chat, act=act)
        return {"automation": item.json()}

    # --- timers ---
    async def t_set_timer(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        timer = self.hub.timers.set(caller_chat(self.h, ctx), int_arg(args, "seconds"), text_arg(args, "message"))
        return {"timer": timer.json(), "message": "Set. The message is posted on time; tell the user in a few words."}

    async def t_list_timers(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"timers": [t.json() for t in self.hub.timers.pending(caller_chat(self.h, ctx))]}

    async def t_cancel_timer(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        timer_id = need_int(args)
        if not self.hub.timers.cancel(timer_id, caller_chat(self.h, ctx)):
            raise ToolFailure(f"no timer #{timer_id} in this chat")
        return {"cancelled": timer_id}

    # --- agents ---
    async def t_create_agent(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        agent = self.hub.agents.create(text_arg(args, "name"), text_arg(args, "instructions"),
                                       text_arg(args, "speed") or None)
        return {"agent": agent.json()}

    async def t_list_agents(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"agents": [a.json() for a in self.hub.agents.visible()]}

    async def t_update_agent(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        agent = self.hub.agents.update(text_arg(args, "agent"), name=args.get("name"),
                                       instructions=args.get("instructions"), speed=args.get("speed"))
        return {"agent": agent.json()}

    async def t_remove_agent(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        agent = self.hub.agents.remove(text_arg(args, "agent"))
        return {"removed": agent.name}

    async def t_ask_agent(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return await self.hub.agents.ask(text_arg(args, "agent"), text_arg(args, "message"),
                                         caller=self._caller(args, ctx), session_key=ctx.session_key,
                                         chat=caller_chat(self.h, ctx))

    async def t_ask_agents(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        questions = args.get("questions")
        if not isinstance(questions, list):
            raise ToolFailure("questions is required: [{agent, message}]")
        answers = await self.hub.agents.ask_many([q for q in questions if isinstance(q, dict)],
                                                 caller=self._caller(args, ctx), session_key=ctx.session_key,
                                                 chat=caller_chat(self.h, ctx))
        return {"answers": answers}

    async def t_delegate_to_agent(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        wake = bool_arg(args, "wake")
        task = self.hub.tasks.delegate(text_arg(args, "agent"), text_arg(args, "task"),
                                       title=text_arg(args, "title") or None, wake=True if wake is None else wake,
                                       chat=caller_chat(self.h, ctx), session_key=ctx.session_key,
                                       caller=self._caller(args, ctx), caller_agent=ctx.agent)
        return {"id": task.id, "agent": task.agentName, "status": "started",
                "message": "Delegated. Its result comes back to this chat when it is done"
                           + ("; you get a turn to continue." if task.wake else ".")}

    # --- groups ---
    async def t_create_group(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        group = self.hub.groups.create(text_arg(args, "name"), args.get("members"),
                                       discuss=bool_arg(args, "discuss"), summary=bool_arg(args, "summary"))
        return {"group": group.json(self.hub.agents)}

    async def t_list_groups(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"groups": [g.json(self.hub.agents) for g in self.hub.groups.all]}

    async def t_update_group(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        group = self.hub.groups.update(text_arg(args, "group"), name=args.get("name"), members=args.get("members"),
                                       discuss=bool_arg(args, "discuss"), summary=bool_arg(args, "summary"))
        return {"group": group.json(self.hub.agents)}

    async def t_remove_group(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"removed": self.hub.groups.remove(text_arg(args, "group")).name}

    # --- hooks and chat ties ---
    async def t_create_hook(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        chats = args.get("chats") if isinstance(args.get("chats"), list) else None
        hook = self.hub.hooks.create(text_arg(args, "event"), instructions=text_arg(args, "instructions"),
                                     title=text_arg(args, "title"), agent=self._agent_id(args), chats=chats,
                                     report_to=caller_chat(self.h, ctx))
        return {"hook": hook.json()}

    async def t_list_hooks(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"hooks": [h.json() for h in self.hub.hooks.all]}

    async def t_pause_hook(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        paused = bool_arg(args, "paused")
        if paused is None:
            raise ToolFailure("paused is required")
        return {"hook": self.hub.hooks.pause(need_int(args), paused).json()}

    async def t_update_hook(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        chats = args.get("chats") if isinstance(args.get("chats"), list) else None
        hook = self.hub.hooks.update(need_int(args), title=args.get("title"), instructions=args.get("instructions"),
                                     chats=chats)
        return {"hook": hook.json()}

    async def t_remove_hook(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        hook_id = need_int(args)
        if not self.hub.hooks.remove(hook_id):
            raise ToolFailure(f"no hook #{hook_id}")
        return {"removed": hook_id}

    async def t_add_agent_to_chat(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        agent_id = self._agent_id(args)
        if agent_id is None:
            raise ToolFailure("agent is required")
        hook, added = self.hub.hooks.add_to_chat(agent_id, text_arg(args, "chat"), caller_chat(self.h, ctx))
        return {"hook": hook.json(), "added": added}

    async def t_remove_agent_from_chat(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        agent_id = self._agent_id(args)
        if agent_id is None:
            raise ToolFailure("agent is required")
        changed = self.hub.hooks.remove_from_chat(agent_id, text_arg(args, "chat"))
        if not changed:
            raise ToolFailure("that agent isn't in that chat")
        return {"removed": True}

    # --- missions ---
    async def t_mission_create(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        mission = self.hub.missions.create(text_arg(args, "title"), text_arg(args, "goal"),
                                           chat=caller_chat(self.h, ctx), kind=text_arg(args, "kind") or None,
                                           autonomy=text_arg(args, "autonomy") or None,
                                           rules=text_arg(args, "rules") or None,
                                           budget=text_arg(args, "budget") or None,
                                           deadline=text_arg(args, "deadline") or None, agent=self._agent_id(args))
        return {"mission": mission.json()}

    async def t_mission_list(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"missions": [m.summary() for m in self.hub.missions.list(text_arg(args, "status") or "open")]}

    async def t_mission_get(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return {"mission": self.hub.missions.find(need_int(args)).json()}

    async def t_mission_update(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        mission = self.hub.missions.update(
            need_int(args), status=text_arg(args, "status") or None, note=text_arg(args, "note") or None,
            goal=text_arg(args, "goal") or None, rules=text_arg(args, "rules") or None,
            budget=text_arg(args, "budget") or None, autonomy=text_arg(args, "autonomy") or None,
            deadline=args.get("deadline") if isinstance(args.get("deadline"), str) else None)
        return {"mission": mission.summary()}

    async def t_mission_contact(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        contact = self.hub.missions.contact(
            need_int(args), text_arg(args, "name"), channel=text_arg(args, "channel") or None,
            address=text_arg(args, "address") or None, status=text_arg(args, "status") or None,
            note=text_arg(args, "note") or None, offer=text_arg(args, "offer") or None,
            contacted=bool_arg(args, "contacted"), follow_up_minutes=int_arg(args, "follow_up_minutes"),
            follow_up=text_arg(args, "follow_up") or None)
        return {"contact": contact.json()}

    # --- loops ---
    async def t_loop_next(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return self.hub.loops.next(chat=caller_chat(self.h, ctx), agent=ctx.agent, session_key=ctx.session_key,
                                   delay=int_arg(args, "delay_seconds"), reason=text_arg(args, "reason") or None,
                                   stop=bool_arg(args, "stop") or False, quiet=bool_arg(args, "quiet") or False)
