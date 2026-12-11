"""Map the Speko session API onto Dictator's common phone result."""
import datetime as dt


def start_body(bland):
    language = (bland.get("language") or "en").replace("_", "-")
    parts = language.split("-")
    if len(parts[0]) == 2:
        language = "-".join([parts[0].lower(), *[p.upper() if len(p) == 2 else p for p in parts[1:]]])
    return {"to": bland["phone_number"], "systemPrompt": bland["task"], "firstMessage": bland["first_sentence"],
            "intent": {"language": language}, "maxDurationSeconds": bland["max_duration"] * 60,
            "metadata": {"source": "dictator"}, **{k: bland[k] for k in ("from", "voice") if k in bland}}


def details(data):
    raw = data.get("status")
    report = data.get("report") or {}
    status = {"active": "in-progress", "created": "queued", "connecting": "ringing", "ended": "completed"}.get(raw, raw)
    if raw in ("ended", "failed"):
        if data.get("end_reason") == "sip_busy" or report.get("sip_code") in (486, 600):
            status = "busy"
        elif raw == "ended" and (data.get("end_reason") == "sip_no_answer"
                                 or report.get("contact") in ("no_answer", "not_connected", "no_response")):
            status = "no-answer"
        elif status == "completed" and not report and data.get("ended_at"):
            try:
                elapsed = dt.datetime.now(dt.UTC) - dt.datetime.fromisoformat(data["ended_at"])
                if elapsed.total_seconds() < 45:
                    status = "in-progress"
            except (TypeError, ValueError):
                pass
    lines = [f"{line['source']}: {line['text']}" for line in (data.get("transcript") or {}).get("entries", [])
             if line.get("source") in ("user", "agent") and line.get("text")]
    return {"status": status, "summary": report.get("summary"), "concatenated_transcript": "\n".join(lines),
            "call_length": (data.get("duration_seconds") or 0) / 60,
            "price": float(report.get("cost_micro_usd") or 0) / 1_000_000,
            "answered_by": "voicemail" if (report.get("voicemail") or {}).get("detected") else None}
