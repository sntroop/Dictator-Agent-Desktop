"""A support archive with version and health data that can be shared independently of the profile."""
import io
import json
import platform
import zipfile
from collections import Counter
from importlib.metadata import PackageNotFoundError, version

from .. import __version__
from .jsonstore import atomic_write_bytes


def export_diagnostics(harness, destination):
    packages = {}
    for name in ("PySide6", "Telethon", "aiohttp", "faster-whisper"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    report = dict(version=__version__, platform=platform.system(), os_release=platform.release(),
                  python=platform.python_version(), phase=harness.status.phase, mode=harness.config.runMode,
                  packages=packages)
    # Raw journal messages can contain user filenames, Telegram peers or message snippets.
    known = {"agent", "chat", "voice", "telegram", "proxy", "memory", "startup", "runtime", "tools", "update"}
    counts = Counter()
    for line in harness.journal.tail(1000):
        parts = line.split(maxsplit=2)
        if len(parts) >= 2:
            counts[parts[1] if parts[1] in known else "other"] += 1
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("environment.json", json.dumps(report, indent=2))
        archive.writestr("recent-event-counts.json", json.dumps(counts, sort_keys=True, indent=2))
    atomic_write_bytes(destination, buffer.getvalue())
