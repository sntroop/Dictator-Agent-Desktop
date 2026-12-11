"""User-started call notes. Persist audio in short segments until local transcription succeeds."""
from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import ExitStack, closing, contextmanager

import numpy as np

from .audio_core import SAMPLE_RATE, StreamResampler, wav_bytes

CHUNK_SECONDS = 10


class CallNotes:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY, chat TEXT NOT NULL, started REAL NOT NULL,
                                                 language TEXT);
                CREATE TABLE IF NOT EXISTS parts(id INTEGER PRIMARY KEY, call_id INTEGER NOT NULL
                    REFERENCES calls(id) ON DELETE CASCADE, source TEXT NOT NULL, offset REAL NOT NULL,
                    audio BLOB, text TEXT NOT NULL DEFAULT '');
                CREATE INDEX IF NOT EXISTS call_parts ON parts(call_id,offset,id);
            """)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def new(self, chat, language):
        with self.db() as db:
            return db.execute("INSERT INTO calls(chat,started,language) VALUES(?,?,?)",
                              (chat, time.time(), language)).lastrowid

    def list(self, chat):
        with self.db() as db:
            return db.execute("SELECT id,started FROM calls WHERE chat=? ORDER BY id DESC", (chat,)).fetchall()

    def forget(self, chat, call=None):
        with self.db() as db:
            db.execute("DELETE FROM calls WHERE chat=? AND (? IS NULL OR id=?)", (chat, call, call))

    def append(self, call, source, offset, data):
        with self.db() as db:
            db.execute("INSERT INTO parts(call_id,source,offset,audio) VALUES(?,?,?,?)", (call, source, offset, data))

    def transcript(self, call):
        with self.db() as db:
            return db.execute("SELECT offset,source,text FROM parts WHERE call_id=? AND text<>'' ORDER BY offset,id",
                              (call,)).fetchall()

    def pending(self, call):
        with self.db() as db:
            return db.execute("SELECT count(*) FROM parts WHERE call_id=? AND audio IS NOT NULL", (call,)).fetchone()[0]

    async def decode_one(self, call, transcriber):
        with self.db() as db:
            part = db.execute("SELECT p.id,audio,language FROM parts p JOIN calls c ON p.call_id=c.id "
                              "WHERE c.id=? AND audio IS NOT NULL ORDER BY offset,p.id LIMIT 1", (call,)).fetchone()
        if part is None:
            return False
        key, audio, language = part
        result = await transcriber.transcribe(audio, [language] if language else None)
        with self.db() as db:
            db.execute("UPDATE parts SET text=?,audio=NULL WHERE id=? AND audio IS NOT NULL", (result.text.strip(), key))
        return True


def record(store, call, mic, system, stop, ready):
    """Read only the explicitly selected WASAPI tracks. Closing the sheet signals stop."""
    import pyaudiowpatch as pa

    with ExitStack() as stack:
        audio = pa.PyAudio()
        stack.callback(audio.terminate)
        devices = {}
        if mic:
            index = audio.get_host_api_info_by_type(pa.paWASAPI)["defaultInputDevice"]
            devices["mic"] = audio.get_device_info_by_index(index)
        if system:
            devices["system"] = audio.get_default_wasapi_loopback()
        tracks = {}
        for source, device in devices.items():
            rate, channels = int(device["defaultSampleRate"]), int(device["maxInputChannels"])
            stream = audio.open(format=pa.paFloat32, channels=channels, rate=rate, input=True,
                                input_device_index=device["index"], frames_per_buffer=1024, start=False)
            stack.callback(stream.close)
            tracks[source] = (stream, channels, StreamResampler(rate), bytearray())
        offsets = dict.fromkeys(tracks, 0.0)
        target = CHUNK_SECONDS * SAMPLE_RATE * 4

        def flush(source, size):
            buf = tracks[source][3]
            samples = np.frombuffer(bytes(buf[:size]), dtype=np.float32)
            if np.any(np.abs(samples) > 0.0003):
                store.append(call, source, offsets[source], wav_bytes(samples))
            offsets[source] += len(samples) / SAMPLE_RATE
            del buf[:size]

        if stop.is_set():
            return
        for stream, *_ in tracks.values():
            stream.start_stream()
        ready()
        try:
            start = time.monotonic()
            while not stop.wait(0.03):
                for source, (stream, channels, resample, buf) in tracks.items():
                    frames = min(stream.get_read_available(), 32768)
                    if frames:
                        pcm = np.frombuffer(stream.read(frames, exception_on_overflow=False), dtype=np.float32)
                        if not buf:
                            # A silent loopback endpoint may pause instead of delivering zeroes.
                            offsets[source] = max(offsets[source], time.monotonic() - start -
                                                  frames / devices[source]["defaultSampleRate"])
                        buf.extend(resample.process(pcm.reshape(-1, channels).mean(axis=1)).tobytes())
                    while len(buf) >= target:
                        flush(source, target)
        finally:
            for source, (_, _, _, buf) in tracks.items():
                if buf:
                    flush(source, len(buf))


async def transcribe_available(store, call, transcriber, closed, progress):
    while not closed.is_set() and await store.decode_one(call, transcriber):
        progress()
        await asyncio.sleep(0)
