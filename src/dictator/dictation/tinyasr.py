"""Offline TinyASR using the upstream recognizer's WebAssembly C ABI."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import numpy as np

from ..contracts import Transcript
from .audio_core import read_wav, resample

REVISION = "58079749c5b6b7a42b5fba3a7d14f9e65af2baa1"
SOURCE = f"https://raw.githubusercontent.com/dkaraush/tinyasr/{REVISION}"
ASSETS = {
    "web/tinyasr.wasm": "09807c5c2b8f031bccbafd93175b11929e3dd66be72a6f0c854f7eabda53245e",
    "models/en-ru-uk.tzf.gz": "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53",
    "models/silero_vad.onnx.gz": "cf8770c9376f65ffb8c6667bbca0edb993d9768902b3a0200b1041bcb16adaa4",
}
LANGUAGES = ("ru", "uk", "en")
_INSTALL = threading.Lock()
_DECODE = threading.Lock()
_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tinyasr")


@lru_cache(maxsize=1)
def _module(path):
    from wasmtime import Engine, Module

    engine = Engine()
    return engine, Module.from_file(engine, str(path))


class TinyASR:
    def __init__(self, cache):
        self.folder = Path(cache) / "tinyasr" / REVISION

    @property
    def ready(self):
        return all((self.folder / Path(asset).name).is_file() for asset in ASSETS)

    def install(self):
        with _INSTALL:
            self.folder.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=self.folder) as temp, httpx.Client(timeout=60, follow_redirects=True) as http:
                for asset, digest in ASSETS.items():
                    target = self.folder / Path(asset).name
                    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
                        continue
                    staged = Path(temp) / target.name
                    checksum = hashlib.sha256()
                    with http.stream("GET", f"{SOURCE}/{asset}") as response, staged.open("wb") as out:
                        response.raise_for_status()
                        for chunk in response.iter_bytes(256 * 1024):
                            out.write(chunk)
                            checksum.update(chunk)
                            if out.tell() > 40 * 1024 ** 2:
                                raise ValueError(f"Unexpected size for {target.name}")
                    if checksum.hexdigest() != digest:
                        raise ValueError(f"Checksum mismatch for {target.name}")
                    os.replace(staged, target)

    def submit(self, clip, languages):
        return _WORKER.submit(self.decode, clip, languages)

    def decode(self, clip, languages=()):
        from wasmtime import Func, FuncType, Instance, Store, ValType

        if not self.ready:
            raise RuntimeError("Install TinyASR in dictation settings.")
        if len(clip) > 900 * 16000:
            raise ValueError("The dictation is too long.")
        if not len(clip):
            return Transcript("", "", 0)
        with _DECODE:
            engine, module = _module(self.folder / "tinyasr.wasm")
            with Store(engine) as store:
                store.set_limits(memory_size=768 * 1024 ** 2)
                clock = Func(store, FuncType([], [ValType.f64()]), time.monotonic)
                api = Instance(store, module, [clock]).exports(store)
                memory = api["memory"]

                def call(name, *args):
                    return api["tinyasr_" + name](store, *args)

                def put(data):
                    ptr = call("alloc", len(data))
                    memory.write(store, data, ptr)
                    return ptr, len(data)

                def string(ptr):
                    if not ptr:
                        return ""
                    chunks = bytearray()
                    while len(chunks) < 4 * 1024 ** 2:
                        offset = ptr + len(chunks)
                        part = memory.read(store, offset, offset + 4096)
                        head, end, _ = part.partition(b"\0")
                        chunks.extend(head)
                        if end:
                            return chunks.decode("utf-8")
                        if not part:
                            break
                    raise ValueError("Malformed TinyASR result")

                def model_data(name):
                    with gzip.open(self.folder / name, "rb") as data:
                        return put(data.read())

                model = model_data("en-ru-uk.tzf.gz")
                vad = model_data("silero_vad.onnx.gz")
                error = call("alloc", 256)
                models = call("load", *model, *vad, error, 256)
                if not models:
                    raise RuntimeError(string(error) or "TinyASR could not load the model")
                call("dealloc", *model)
                call("dealloc", *vad)
                allowed = [lang for lang in languages if lang in LANGUAGES] or list(LANGUAGES)
                language, _ = put((",".join(allowed) + "\0").encode("ascii"))
                samples, size = put(np.asarray(clip, dtype="<f4").tobytes())
                decoder = call("file_new", models, samples, size // 4, language, 1)
                if not decoder:
                    raise RuntimeError("TinyASR could not open the recording")
                call("dealloc", samples, size)
                segments = []
                while segment := call("file_next", decoder):
                    words = json.loads(string(segment))
                    segments.append("".join(("" if word.get("join") else " ") + word["text"] for word in words).strip())
                detected = string(call("file_lang", decoder))
                call("file_free", decoder)
                return Transcript(" ".join(s for s in segments if s), detected, 0)

    async def transcribe(self, wav, languages=()):
        def run():
            samples, rate = read_wav(wav)
            return self.decode(resample(samples, rate), languages)

        return await asyncio.to_thread(run)
