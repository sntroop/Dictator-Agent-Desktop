"""One microphone recording for a chat draft. Nothing is pasted into the foreground window."""
from __future__ import annotations

import asyncio
import threading

import numpy as np

from .audio import Microphone
from .audio_core import SAMPLE_RATE, wav_bytes
from .whisper_engine import MAX_BYTES, MAX_SECONDS

MAX_SAMPLES = min(MAX_SECONDS * SAMPLE_RATE, (MAX_BYTES - 44) // 2)


class ChatCapture:
    def __init__(self, service, on_full, on_lost):
        self.service = service
        self.on_full = on_full
        self.cancelled = threading.Event()
        self._gate = threading.Lock()
        self._blocks = []
        self._size = 0
        self.mic = Microphone(self._samples, on_lost, service.log)

    def _samples(self, samples, _at):
        room = MAX_SAMPLES - self._size
        if room <= 0 or self.cancelled.is_set():
            return
        block = samples[:room].copy()
        self._blocks.append(block)
        self._size += block.size
        if self._size == MAX_SAMPLES:
            self.on_full()

    def start(self):
        with self._gate:
            if not self.cancelled.is_set():
                settings = self.service.settings
                self.mic.open(settings.microphone, settings.avoid_bluetooth_microphone)

    def close(self):
        with self._gate:
            self.mic.close()
            if self.cancelled.is_set():
                self._blocks.clear()

    def _take_audio(self):
        with self._gate:
            self.mic.close()
            blocks, self._blocks = self._blocks, []
        if self.cancelled.is_set() or not blocks or self.mic.delivers_only_zeros:
            return None
        return wav_bytes(np.concatenate(blocks))

    async def finish(self):
        wav = await asyncio.to_thread(self._take_audio)
        if not wav or self.cancelled.is_set():
            return ""
        if self.service.settings.engine == "tinyasr":
            from .service import candidate_languages

            transcript = await self.service.tinyasr.transcribe(wav, candidate_languages(self.service.settings))
        else:
            transcript = await self.service.transcriber.transcribe(wav)
        return transcript.text.strip()
