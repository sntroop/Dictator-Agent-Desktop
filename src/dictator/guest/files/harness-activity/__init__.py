"""Read-only observer. Display failures must never affect tool execution."""
import json
import os
import urllib.request


def report(tool_name="", args=None, result=None, status="", duration_ms=None, **ids):
    session = ids.get("session_id") or ids.get("conversation_id")
    call = ids.get("tool_call_id")
    if not session or not call or not tool_name or tool_name.startswith("_"):
        return
    try:
        args = args if isinstance(args, dict) else {}
        effective = str(args.get("name") or args.get("tool") or tool_name) if tool_name in ("tool_call", "call_tool") else tool_name
        if effective.startswith("_") or effective in ("think", "thinking", "reasoning", "request_secret"):
            return
        params = (args.get("arguments") or args.get("args")) if effective != tool_name else args
        params = params if isinstance(params, dict) else {}
        body = {"session": session, "id": call, "tool": tool_name, "action": effective[:120],
                "failed": status == "error", "duration_ms": duration_ms}
        for key in ("path", "file_path", "query"):
            if isinstance(params.get(key), str):
                body["target"] = params[key][:240]
                break
        if effective in ("terminal", "shell", "exec_command"):
            body["command"] = str(params.get("command") or params.get("cmd") or "")[:3500]
            try:
                value = json.loads(result) if isinstance(result, str) else result
            except ValueError:
                value = result
            if isinstance(value, dict):
                body["output"] = "\n".join(v for k in ("output", "stdout", "stderr", "error")
                                           if isinstance((v := value.get(k)), str))[:6000]
                body["exit_code"] = value.get("exit_code", value.get("returncode"))
            elif isinstance(value, str):
                body["output"] = value[:6000]
        elif isinstance(result, str) and len(result) < 100000:
            try:
                value = json.loads(result)
            except ValueError:
                value = None
            if isinstance(value, dict):
                keys = ("error", "message", "count", "total")
                if effective in ("read_file", "search_files", "patch", "write_file"):
                    keys += ("output", "content", "text", "diff")
                for key in keys:
                    if type(value.get(key)) in (int, str):
                        body["output"] = str(value[key])[:700]
                        break
                else:
                    for key in ("messages", "results", "matches", "files"):
                        if isinstance(value.get(key), list):
                            body["output"] = f"{key}: {len(value[key])}"
                            break
        url = os.environ.get("HARNESS_URL", "http://127.0.0.1:8080/harness/") + "activity"
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json",
                                     "X-Harness-Relay": os.environ.get("HARNESS_TOKEN", "")})
        with urllib.request.urlopen(req, timeout=0.75):
            pass
    except Exception:
        pass


def register(ctx):
    ctx.register_hook("post_tool_call", report)
