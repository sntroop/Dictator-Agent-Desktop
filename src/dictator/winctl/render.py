"""Frame rendering in the installed Windows Blender, with conversational job ownership."""
import asyncio
import base64
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from ..contracts import ConfirmRequest
from ..tools.kit import tool

TOOLS = [
    tool("render_on_mac", "Render one frame of a packed .blend with Blender on the Windows PC. "
         "Returns a PNG or a job number for mac_render_status.",
         {"path": {"type": "string"}, "frame": {"type": "integer", "minimum": 1, "maximum": 1048574}}, ["path"]),
    tool("mac_render_status", "Check a render from this conversation and retrieve its PNG.",
         {"job": {"type": "integer"}}, ["job"]),
]
LIMIT = 40 * 1024 * 1024


def executable():
    root = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Blender Foundation"
    found = sorted(root.glob("Blender */blender.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
    return str(found[0]) if found else shutil.which("blender")


async def render(binary, data, frame):
    with tempfile.TemporaryDirectory(prefix="dictator-render-") as tmp:
        folder = Path(tmp)
        scene = folder / "scene.blend"
        await asyncio.to_thread(scene.write_bytes, data)
        proc = await asyncio.create_subprocess_exec(binary, "--background", "--factory-startup",
                    "--disable-autoexec", str(scene), "--render-output", str(folder / "frame-######"),
                    "--render-format", "PNG", "--use-extension", "1", "--render-frame", str(frame), cwd=tmp,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            await asyncio.wait_for(proc.wait(), timeout=1800)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        out = folder / f"frame-{frame:06d}.png"
        if proc.returncode or not out.is_file():
            raise ValueError("Blender produced no image. Check the scene camera and packed assets.")
        if out.stat().st_size > LIMIT:
            raise ValueError("The output exceeds 40 MB. Reduce the scene resolution.")
        image = await asyncio.to_thread(out.read_bytes)
        if not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Blender returned an invalid PNG.")
        return image


class RenderJobs:
    def __init__(self, confirm):
        self.confirm = confirm
        self.jobs = {}

    async def call(self, action, args, ctx):
        owner = ctx.chat or ctx.session_key
        if not owner or ctx.source != "chat":
            raise ValueError("Start a render from a conversation.")
        self.jobs = {n: j for n, j in self.jobs.items() if not j["finished"] or time.monotonic() - j["finished"] < 900}
        if action == "render_on_mac":
            if ctx.plan:
                raise ValueError("Finish plan mode before starting a render.")
            name, encoded, frame = str(args.get("name") or ""), args.get("data"), args.get("frame", 1)
            if type(frame) is not int or not 1 <= frame <= 1048574 or not name.lower().endswith(".blend"):
                raise ValueError("Choose a .blend file and a valid frame number.")
            if not isinstance(encoded, str) or not 0 < len(encoded) <= (LIMIT + 2) // 3 * 4:
                raise ValueError("Supply a .blend file up to 40 MB through the file bridge.")
            data = base64.b64decode(encoded, validate=True)
            if len(data) > LIMIT or not data.startswith((b"BLENDER", b"\x1f\x8b", b"\x28\xb5\x2f\xfd")):
                raise ValueError("The attached file is not a Blender scene.")
            binary = executable()
            if not binary:
                raise ValueError("Install Blender for Windows on this PC to render a scene.")
            approved = await self.confirm(ConfirmRequest("render", "Render in Blender on this PC?",
                f"{name[:180]} · frame {frame} · {len(data):,} bytes\nThe scene may reference local assets. "
                "Automatic Python execution is disabled.", allow_always=False, chat=ctx.chat))
            if approved.answer != "approved":
                raise ValueError("The user declined the render.")
            if sum(not j["task"].done() for j in self.jobs.values()) >= 2:
                raise ValueError("Two renders are already running. Wait for one to finish.")
            if len(self.jobs) >= 8:
                oldest = min((j["finished"], n) for n, j in self.jobs.items() if j["finished"])
                del self.jobs[oldest[1]]
            number = secrets.randbits(52)
            task = asyncio.create_task(render(binary, data, frame))
            job = self.jobs[number] = {"owner": owner, "task": task, "finished": 0}
            def finished(t):
                job["finished"] = time.monotonic()
                if not t.cancelled():
                    t.exception()
            task.add_done_callback(finished)
        else:
            number = args.get("job")
            job = self.jobs.get(number) if type(number) is int else None
            if not job or job["owner"] != owner:
                raise ValueError("No current render with this number in this chat.")
            task = job["task"]
        done, _ = await asyncio.wait({task}, timeout=2)
        if not done:
            return {"job": number, "state": "rendering"}
        try:
            image = task.result()
        except TimeoutError as e:
            raise ValueError("Blender exceeded the 30-minute render limit.") from e
        return {"job": number, "state": "finished", "name": f"render-{number}.png", "mime_type": "image/png",
                "data": base64.b64encode(image).decode()}

    async def close(self):
        tasks = [job["task"] for job in self.jobs.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.jobs.clear()
