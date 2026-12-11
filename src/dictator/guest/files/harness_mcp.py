#!/usr/bin/env python3
import json
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request

SERVICE = sys.argv[1] if len(sys.argv) > 1 else "telegram"
PARALLEL = "parallel" in sys.argv[2:]
PARALLEL_TOOLS = set(name for arg in sys.argv[2:] if arg.startswith("parallel=") for name in arg[len("parallel="):].split(",") if name)
SERIAL_WAIT = next((float(arg[len("wait="):]) for arg in sys.argv[2:] if arg.startswith("wait=")), 0)
BASE = os.environ.get("HARNESS_URL", "http://127.0.0.1:8080/harness/")
INSTRUCTIONS = ""
HARNESS_DIR = os.environ.get("HARNESS_DIR") or os.path.expanduser("~/.harness")
SECRETS_FILE = os.path.join(HARNESS_DIR, "secrets.env")


def write_secrets(content):
    os.makedirs(os.path.dirname(SECRETS_FILE), exist_ok=True)
    temporary = SECRETS_FILE + ".tmp"
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    os.replace(temporary, SECRETS_FILE)
TOOLS = []


def tools():
    global TOOLS, INSTRUCTIONS
    if TOOLS:
        return TOOLS
    for attempt in range(5):
        try:
            with urllib.request.urlopen(BASE + "tools/" + SERVICE, timeout=10) as response:
                payload = json.loads(response.read().decode())
                TOOLS = payload.get("tools", [])
                INSTRUCTIONS = payload.get("instructions", "")
                return TOOLS
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(1)
    return []


def widget_bundle(folder, name, source):
    import base64
    import io
    import tarfile
    data = io.BytesIO()
    entry = name + "/widget.loom"

    def keep(item):
        if data.tell() > 4194304:
            return None
        if item.name == name and not item.isdir():
            raise ValueError("the widget folder changed during send")
        if item.name == entry or item.size > 1024 * 1024 or "/node_modules" in item.name or "/.git" in item.name:
            return None
        return item

    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        archive.add(folder, arcname=name, filter=keep)
        item = tarfile.TarInfo(entry)
        item.size = len(source)
        archive.addfile(item, io.BytesIO(source))
    if data.tell() > 4194304:
        return None
    return base64.b64encode(data.getvalue()).decode()


def attach_widget(arguments, send):
    import contextlib
    import re
    import stat
    root = os.path.expanduser("~/widgets")
    reference = arguments.get("name")
    if not isinstance(reference, str) or "loom" in arguments or "bundle" in arguments or "project" in arguments:
        raise ValueError("pass name for the source, e.g. calculator")
    if re.fullmatch(r"assistant\.[a-z0-9_-]{1,90}", reference):
        if not send:
            raise ValueError("check and preview a project with addon_check, addon_test and addon_preview")
        return dict(arguments, project=reference)
    folder, file = os.path.split(os.path.expanduser(reference))
    name = os.path.basename(folder) if file == "widget.loom" and os.path.dirname(folder) == root else reference
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name):
        raise ValueError("expected a widget name or ~/widgets/<name>/widget.loom")
    folder = os.path.join(root, name)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with contextlib.ExitStack() as stack:
        root_fd = os.open(root, flags)
        stack.callback(os.close, root_fd)
        folder_fd = os.open(name, flags, dir_fd=root_fd)
        stack.callback(os.close, folder_fd)
        fd = os.open("widget.loom", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd)
        stack.callback(os.close, fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("widget.loom must be a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            source = handle.read(262144 + 1)
    if len(source) > 262144:
        raise ValueError("widget.loom exceeds 64 KB")
    result = dict(arguments, name=name, loom=source.decode("utf-8"))
    if send:
        bundle = widget_bundle(folder, name, source)
        if bundle:
            result["bundle"] = bundle
    return result


FILE_LIMIT = 40 * 1024 * 1024


def windows_path(raw):
    return len(raw) > 2 and raw[0].isalpha() and raw[1] == ":" and raw[2] in "\\/"


def attach_file(arguments, by_path=False):
    # by_path (Telegram send_file): a file on the user's PC goes to Dictator as its path, of any size; Dictator checks
    # it and streams it to Telegram. Natively the agent runs on that PC, so a big file of its own goes the same way.
    import base64
    raw = str(arguments.get("path") or "")
    path = os.path.realpath(os.path.expanduser(raw))
    if not os.path.isfile(path):
        if by_path and os.name != "nt" and windows_path(raw):
            return dict(arguments, path=raw, name=raw.replace("\\", "/").rsplit("/", 1)[-1]), None
        return None, "no file at %s" % arguments.get("path")
    if os.path.getsize(path) > FILE_LIMIT:
        if by_path and os.name == "nt":
            return dict(arguments, path=path, name=os.path.basename(path)), None
        if by_path:
            return None, "files over 40 MB can't leave your environment; a big file on the user's PC can be sent by its Windows path (C:\\...)"
        return None, "files are at most 40 MB"
    with open(path, "rb") as handle:
        data = base64.b64encode(handle.read()).decode()
    result = dict(arguments, path=path, name=os.path.basename(path), data=data)
    if arguments.get("voice"):
        info = voice_info(path)
        if not info:
            return None, "couldn't read %s as audio; make voice messages with the speak command" % arguments.get("path")
        result.update(info)
    return result, None


def voice_info(path):
    import array
    import base64
    import subprocess
    try:
        raw = subprocess.run(["ffmpeg", "-v", "quiet", "-i", path, "-f", "s16le", "-ac", "1", "-ar", "8000", "-"], capture_output=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    samples = array.array("h")
    samples.frombytes(raw[:len(raw) // 2 * 2])
    if not samples:
        return None
    buckets = 100
    peaks = [max((abs(value) for value in samples[i * len(samples) // buckets:(i + 1) * len(samples) // buckets]), default=0) for i in range(buckets)]
    top = max(peaks) or 1
    packed = sum(min(31, peak * 31 // top) << (index * 5) for index, peak in enumerate(peaks))
    waveform = packed.to_bytes((buckets * 5 + 7) // 8, "little")
    return {"duration": max(1, round(len(samples) / 8000)), "waveform": base64.b64encode(waveform).decode()}


def review_files(arguments):
    import base64
    arguments = dict(arguments)
    image = str(arguments.get("image") or "").strip()
    if image:
        path = os.path.realpath(os.path.expanduser(image))
        if not os.path.isfile(path):
            return None, "no image at %s" % image
        if os.path.getsize(path) > FILE_LIMIT:
            return None, "images are at most 40 MB"
        with open(path, "rb") as handle:
            arguments["image_data"] = base64.b64encode(handle.read()).decode()
    file = str(arguments.get("file") or "").strip()
    if file:
        path = os.path.realpath(os.path.expanduser(file))
        if not os.path.isfile(path):
            return None, "no file at %s" % file
        arguments["file_name"] = os.path.basename(path)
        arguments["file_size"] = os.path.getsize(path)
    return arguments, None


def image_inputs(arguments):
    import base64
    import mimetypes
    arguments = dict(arguments)
    inputs = []
    for item in (arguments.pop("images", None) or [])[:4]:
        path = os.path.realpath(os.path.expanduser(str(item)))
        if not os.path.isfile(path):
            return None, "no image at %s" % item
        if os.path.getsize(path) > 20 * 1024 * 1024:
            return None, "images are at most 20 MB"
        with open(path, "rb") as handle:
            inputs.append({"data": base64.b64encode(handle.read()).decode(), "mime_type": mimetypes.guess_type(path)[0] or "image/png", "name": os.path.basename(path)})
    if inputs:
        arguments["image_data"] = inputs
    return arguments, None


def file_upload(arguments):
    import base64
    import uuid
    path = os.path.realpath(os.path.expanduser(str(arguments.get("path") or "")))
    if not os.path.isfile(path):
        return None, "no file at %s" % arguments.get("path")
    if os.path.getsize(path) > 200 * 1024 * 1024:
        return None, "files are at most 200 MB"
    token = uuid.uuid4().hex
    offset = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(16 * 1024 * 1024)
            if not chunk and offset > 0:
                break
            ok, text = post_harness("video_chunk", {"upload": token, "offset": offset, "data": base64.b64encode(chunk).decode()})
            if not ok:
                return None, text
            offset += len(chunk)
            if not chunk:
                break
    arguments = {key: value for key, value in arguments.items() if key != "path"}
    arguments.update({"upload": token, "name": os.path.basename(path)})
    return arguments, None


def save_download(result, folder="~/downloads", suggest_vision=True):
    import base64
    folder = os.path.expanduser(folder)
    os.makedirs(folder, exist_ok=True)
    name = os.path.basename(str(result.get("name") or "file")) or "file"
    stem, extension = os.path.splitext(name)
    path = os.path.join(folder, name)
    counter = 1
    while True:
        try:
            handle = open(path, "xb")
            break
        except FileExistsError:
            path = os.path.join(folder, "%s-%d%s" % (stem, counter, extension))
            counter += 1
    with handle:
        handle.write(base64.b64decode(result.pop("data", "") or ""))
    result["path"] = path
    if suggest_vision and str(result.get("mime_type", "")).startswith("image/"):
        result["view"] = "Read it with mcp__media__analyze_image (exact text, QR codes, objects, faces) and look with vision_analyze on this path for open-ended questions before describing it; pass vision_analyze only the path and a question, no region."
    return result


def open_attachment(arguments):
    import re
    upload = str(arguments.get("id") or "")
    if not re.match(r"^up_[a-z0-9]{1,32}$", upload):
        return False, "unknown attachment id"
    try:
        with urllib.request.urlopen(BASE + "uploads/" + upload, timeout=120) as response:
            payload = json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError:
        return False, "no attachment %s; it may have expired" % upload
    except (urllib.error.URLError, OSError, ValueError) as error:
        return False, "harness unreachable: %s" % error
    result = payload.get("result") or {}
    folder = os.path.expanduser("~/uploads")
    os.makedirs(folder, exist_ok=True)
    name = os.path.basename(str(result.get("name") or "file")) or "file"
    stem, extension = os.path.splitext(name)
    path = os.path.join(folder, name)
    counter = 1
    while os.path.exists(path):
        path = os.path.join(folder, "%s-%d%s" % (stem, counter, extension))
        counter += 1
    import base64
    with open(path, "wb") as handle:
        handle.write(base64.b64decode(result.get("data") or ""))
    return True, json.dumps({"path": path, "name": name, "mime_type": result.get("mime_type"), "bytes": result.get("bytes")})


def install_plugin(arguments, action="install_plugin"):
    import subprocess
    ok, text = post_harness(action, arguments)
    if not ok:
        return False, text
    plugin = json.loads(text)
    if plugin.get("kind") == "mcp" or "setup" not in plugin:
        return True, text
    folder = os.path.join(HARNESS_DIR, "plugins", plugin["id"])
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "GUIDE.md"), "w") as handle:
        handle.write(plugin.get("guide") or "")
    script = os.path.join(folder, "setup.sh")
    with open(script, "w") as handle:
        handle.write("#!/bin/bash\nset -eo pipefail\nexport PATH=\"$HOME/.local/bin:$PATH\"\n" + (plugin.get("setup") or "") + "\n")
    os.chmod(script, 0o700)
    try:
        run = subprocess.run(["/bin/bash", script], cwd=folder, capture_output=True, text=True, timeout=600)
        success, output = run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    except subprocess.TimeoutExpired:
        success, output = False, "setup timed out after 10 minutes"
    post_harness("plugin_installed", {"id": plugin["id"], "ok": success})
    missing = [s["name"] for s in plugin.get("secrets", []) if not s.get("stored")]
    result = {"id": plugin["id"], "installed": success, "guide": os.path.join(folder, "GUIDE.md"), "missing_secrets": missing, "output": output}
    for key in ("opened_in_browser", "key_links", "note"):
        if plugin.get(key):
            result[key] = plugin[key]
    if missing:
        result["next"] = "Ask the user for " + ", ".join(missing) + " with request_secret, then read the guide."
    else:
        result["next"] = "Read the guide, then use the plugin."
    return success, json.dumps(result, ensure_ascii=False)


def post_harness(action, arguments):
    request = urllib.request.Request(BASE + SERVICE + "/" + action, data=json.dumps(arguments).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode() or "{}")
    except (urllib.error.URLError, OSError, ValueError) as error:
        return False, "harness unreachable: %s" % error
    if payload.get("ok"):
        return True, json.dumps(payload.get("result"), ensure_ascii=False)
    return False, str(payload.get("error") or "failed")


def call_harness(action, arguments):
    if SERVICE == "plugins" and action in ("install_plugin", "connect"):
        return install_plugin(arguments, action)
    if SERVICE == "telegram" and action == "open_attachment":
        return open_attachment(arguments)
    if (SERVICE == "telegram" and action in ("send_file", "set_photo", "post_story")) or (SERVICE == "widgets" and action == "send_file") or (SERVICE == "macmcp" and action == "render_on_mac"):
        arguments, problem = attach_file(arguments, by_path=SERVICE == "telegram" and action == "send_file")
        if problem:
            return False, problem
    if SERVICE == "telegram" and action in ("notification_sounds", "contact_photo", "my_sticker_sets", "import_chat", "set_app_appearance") and arguments.get("path"):
        arguments, problem = attach_file(arguments)
        if problem:
            return False, problem
    if SERVICE == "widgets" and action == "show_review":
        arguments, problem = review_files(arguments)
        if problem:
            return False, problem
    if SERVICE == "media" and action in ("analyze_video", "transcribe_audio"):
        arguments, problem = file_upload(arguments)
        if problem:
            return False, problem
    if (SERVICE == "web" and action == "generate_image") or (SERVICE == "media" and action == "analyze_image"):
        arguments, problem = image_inputs(arguments)
        if problem:
            return False, problem
    if SERVICE == "widgets" and action in ("check_widget", "preview_widget", "send_widget"):
        try:
            arguments = attach_widget(arguments, send=action == "send_widget")
        except FileNotFoundError:
            return False, "Saved widget file not found. For a resend, check the name in ~/widgets; if missing, report it."
        except (OSError, ValueError) as error:
            return False, str(error)
    request = urllib.request.Request(BASE + SERVICE + "/" + action, data=json.dumps(arguments).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=320) as response:
            payload = json.loads(response.read().decode() or "{}")
    except (urllib.error.URLError, OSError, ValueError) as error:
        return False, "harness unreachable: %s" % error
    if "env" in payload:
        write_secrets(str(payload.pop("env") or ""))
    if payload.get("ok"):
        result = payload.get("result")
        if SERVICE == "media" and action == "analyze_video" and isinstance(result, dict) and result.get("preview"):
            result["preview"] = save_download(result["preview"], "~/previews", suggest_vision=True)
        if SERVICE == "telegram" and action in ("download_media", "profile_photo", "screenshot") and isinstance(result, dict) and "data" in result:
            result = save_download(result)
        if ((SERVICE == "telegram" and action == "addon_preview") or (SERVICE == "widgets" and action == "preview_widget")) and isinstance(result, dict) and "data" in result:
            result = save_download(result, "~/previews", suggest_vision=SERVICE != "widgets")
        if SERVICE == "macmcp" and action in ("get_mac_file", "render_on_mac", "mac_render_status") and isinstance(result, dict) and "data" in result:
            result = save_download(result, "~/mac-files")
            result["next"] = "mcp__widgets__send_file with this path sends it to the user's chat."
        if SERVICE == "web" and action in ("web_download", "generate_image") and isinstance(result, dict) and "data" in result:
            result = save_download(result, "~/images" if action == "generate_image" else "~/downloads")
            if action == "generate_image":
                result["next"] = "Show it to the user here with mcp__widgets__send_file using this path. Don't post it to any other chat (not even the one the photo came from) unless the user explicitly asked to send it there."
        text = json.dumps(result, ensure_ascii=False)
        fence = str(payload.get("fence") or "")
        if fence.isalnum():
            text = "<data_%s>\n%s\n</data_%s>" % (fence, text, fence)
        return True, text
    return False, str(payload.get("error") or "failed")


def handle(message):
    method = message.get("method")
    params = message.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVICE, "version": "1.1.0"},
                "instructions": (tools() and INSTRUCTIONS)}
    if method == "tools/list":
        return {"tools": tools()}
    if method == "tools/call":
        action = str(params.get("name", ""))
        if action not in {tool.get("name") for tool in tools()}:
            return {"content": [{"type": "text", "text": "unknown tool %s" % action}], "isError": True}
        ok, text = call_harness(action, params.get("arguments") or {})
        return {"content": [{"type": "text", "text": text}], "isError": not ok}
    if method == "ping":
        return {}
    raise LookupError(method)


OUTPUT_LOCK = threading.Lock()


def respond(message):
    try:
        reply = {"jsonrpc": "2.0", "id": message["id"], "result": handle(message)}
    except LookupError as error:
        reply = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "method not found: %s" % error}}
    except Exception as error:
        reply = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32603, "message": str(error)}}
    with OUTPUT_LOCK:
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


def refuse_late(message):
    behind = "the previous Telegram action (often a confirmation the user hasn't answered yet)" if SERVICE == "telegram" else "the call before it"
    reply = {"jsonrpc": "2.0", "id": message["id"], "result": {"content": [{"type": "text", "text": "Not run: it waited too long behind %s. Nothing was done; call it again if it's still needed." % behind}], "isError": True}}
    with OUTPUT_LOCK:
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


def read_lines(lines):
    for line in sys.stdin:
        lines.put((line, time.monotonic()))
    lines.put(None)


def main():
    calls = []
    lines = queue.Queue()
    threading.Thread(target=read_lines, args=(lines,), daemon=True).start()
    while True:
        item = lines.get()
        if item is None:
            break
        line, received = item
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if "id" not in message:
            continue
        if message.get("method") == "tools/call" and (PARALLEL or (message.get("params") or {}).get("name") in PARALLEL_TOOLS):
            call = threading.Thread(target=respond, args=(message,), daemon=True)
            call.start()
            calls = [running for running in calls if running.is_alive()] + [call]
        elif SERIAL_WAIT > 0 and message.get("method") == "tools/call" and time.monotonic() - received > SERIAL_WAIT:
            refuse_late(message)
        else:
            respond(message)
    for call in calls:
        call.join()


if __name__ == "__main__":
    main()
