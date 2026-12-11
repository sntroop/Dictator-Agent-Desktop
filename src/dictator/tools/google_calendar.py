"""Google Calendar with a separate OAuth grant and owner confirmation for calendar writes."""
import datetime as dt
import json
from urllib.parse import quote

import httpx

from ..contracts import ConfirmRequest
from ..core.secrets import SecretStoreError
from .gmail import GoogleAuth
from .kit import Service, ToolFailure, caller_chat, tool

BASE = "https://www.googleapis.com/calendar/v3"
STR = {"type": "string"}
CAL = {"calendar": {"type": "string", "description": "Calendar ID, defaults to primary"}}
RANGE = {"start": {"type": "string", "description": "RFC3339 time with timezone"},
         "end": {"type": "string", "description": "RFC3339 time with timezone"}}
EVENT = {**CAL, "title": STR, "description": STR, "location": STR, **RANGE}


class CalendarAuth(GoogleAuth):
    secret_name = "google-calendar"
    service_name = "Google Calendar"
    scopes = ["openid", "email", "https://www.googleapis.com/auth/calendar.readonly",
              "https://www.googleapis.com/auth/calendar.events"]
    profile_url = "https://openidconnect.googleapis.com/v1/userinfo"
    email_field = "email"

    def client(self):
        try:
            raw = self.h.secrets.get("calendar-oauth-client")
            if raw:
                item = json.loads(raw)
                if isinstance(item, dict) and isinstance(item.get("client_id"), str) and item["client_id"].strip():
                    return item["client_id"], item.get("client_secret") or ""
                return None
        except (SecretStoreError, ValueError, OSError):
            return None
        return super().client()


def instant(text):
    try:
        value = dt.datetime.fromisoformat(text)
        if value.utcoffset() is None:
            raise ValueError
        return value.astimezone(dt.UTC)
    except (ValueError, TypeError):
        raise ToolFailure("Supply an RFC3339 time with a timezone offset.") from None


class CalendarService(Service):
    name = "googlecalendar"
    timeout = 400
    parallel = ["calendar_list_calendars", "calendar_list_events", "calendar_find_free_time"]
    instructions = "Read calendars and events, find shared availability and manage events in connected Google Calendar."
    TOOLS = [
        tool("calendar_list_calendars", "List calendars, timezone and access role.", {"page": STR}),
        tool("calendar_list_events", "List events in a time range.", {**CAL, **RANGE, "page": STR}, ["start", "end"]),
        tool("calendar_create_event", "Create an event.", EVENT, ["title", "start", "end"]),
        tool("calendar_update_event", "Update selected event fields.", {**EVENT, "id": STR}, ["id"]),
        tool("calendar_delete_event", "Delete an event by its ID.", {**CAL, "id": STR}, ["id"]),
        tool("calendar_find_free_time", "Find common available intervals across calendars.", {
            **RANGE, "calendars": {"type": "array", "items": STR}, "minutes": {"type": "integer", "minimum": 1}},
            ["start", "end", "calendars"]),
    ]

    def __init__(self, harness, auth, transport=None):
        super().__init__(harness)
        self.auth, self.transport = auth, transport

    def available(self):
        return self.auth.configured() and self.auth.signed_in()

    async def api(self, method, path, **kwargs):
        token = await self.auth.access_token()
        async with httpx.AsyncClient(timeout=30, transport=self.transport) as client:
            response = await client.request(method, BASE + path, headers={"Authorization": "Bearer " + token}, **kwargs)
        if response.is_error:
            raise ToolFailure(f"Google Calendar returned HTTP {response.status_code}.")
        return response.json() if response.content else {}

    def path(self, args):
        name = args.get("calendar", "primary")
        cal = quote(name, safe="")
        if name in ("", ".", ".."):
            raise ToolFailure("Invalid calendar ID.")
        path = f"/calendars/{cal}/events"
        if "id" in args:
            if args["id"] in ("", ".", ".."):
                raise ToolFailure("Invalid event ID.")
            path += "/" + quote(args["id"], safe="")
        return path

    async def t_calendar_list_calendars(self, args, ctx):
        return await self.api("GET", "/users/me/calendarList", params={
            "fields": "nextPageToken,items(id,summary,timeZone,accessRole,primary)", "maxResults": 100,
            **({"pageToken": args["page"]} if args.get("page") else {})})

    def interval(self, args):
        start, end = instant(args["start"]), instant(args["end"])
        if start >= end:
            raise ToolFailure("End must follow start.")
        return start, end

    async def t_calendar_list_events(self, args, ctx):
        start, end = self.interval(args)
        return await self.api("GET", self.path(args), params={"singleEvents": "true", "orderBy": "startTime",
                              "maxResults": 100, "timeMin": start.isoformat(), "timeMax": end.isoformat(),
                              "fields": "nextPageToken,items(id,summary,description,location,start,end,status,htmlLink)",
                              **({"pageToken": args["page"]} if args.get("page") else {})})

    async def change(self, method, args, ctx):
        if ctx.plan or ctx.source != "chat":
            raise ToolFailure("Change events from an owner chat outside plan mode.")
        body = {dest: args[key] for key, dest in (("title", "summary"), ("description", "description"),
                                                  ("location", "location")) if key in args}
        if "start" in args and "end" in args:
            self.interval(args)
        for key in ("start", "end"):
            if key in args:
                body[key] = {"dateTime": instant(args[key]).isoformat()}
        if method != "DELETE" and not body:
            raise ToolFailure("Supply at least one event field.")
        path = self.path(args)
        action = {"POST": "Create event", "PATCH": "Update event", "DELETE": "Delete event"}[method]
        request = ConfirmRequest(kind="calendar-write", title=action, chat=caller_chat(self.h, ctx),
                                 text=json.dumps(args, ensure_ascii=False, indent=2), allow_always=False)
        if not await self.h.approvals.approved(request):
            raise ToolFailure("Calendar change declined.")
        result = await self.api(method, path, **({"json": body} if method != "DELETE" else {}))
        return {"id": result.get("id", args.get("id")), "action": action, "link": result.get("htmlLink")}

    async def t_calendar_create_event(self, args, ctx):
        return await self.change("POST", args, ctx)

    async def t_calendar_update_event(self, args, ctx):
        return await self.change("PATCH", args, ctx)

    async def t_calendar_delete_event(self, args, ctx):
        return await self.change("DELETE", args, ctx)

    async def t_calendar_find_free_time(self, args, ctx):
        start, end = self.interval(args)
        calendars = args["calendars"]
        if not isinstance(calendars, list) or not 1 <= len(calendars) <= 50:
            raise ToolFailure("Choose 1 to 50 calendars.")
        duration = dt.timedelta(minutes=max(1, int(args.get("minutes", 30))))
        data = await self.api("POST", "/freeBusy", json={"timeMin": start.isoformat(), "timeMax": end.isoformat(),
                              "items": [{"id": cid} for cid in calendars]})
        busy = []
        for cid in calendars:
            info = data.get("calendars", {}).get(cid)
            if not info or info.get("errors"):
                raise ToolFailure(f"Availability is unknown for {cid}.")
            busy.extend((instant(item["start"]), instant(item["end"])) for item in info["busy"])
        cursor, free = start, []
        for left, right in [*sorted(busy), (end, end)]:
            left, right = min(left, end), min(right, end)
            if left - cursor >= duration:
                free.append({"start": cursor.isoformat(), "end": left.isoformat()})
            cursor = max(cursor, right)
        return {"free": free}
