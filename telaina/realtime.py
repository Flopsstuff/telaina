"""The xAI Realtime side of a conversation: session setup, server events, Aina's audio, her tools.

This module knows nothing about where the audio comes from or goes to. It takes caller audio as
PCM chunks, puts Aina's audio into a `Playback` buffer, and runs the functions she calls.
"""
import asyncio
import base64
import json
import threading
import time

import websockets

from telaina.config import ConfigError, api_key, log
from telaina.tools import END_CALL

XAI_URL = "wss://api.x.ai/v1/realtime?model=grok-voice-latest"


class XaiError(Exception):
    """The xAI session could not be set up."""


def connect():
    return websockets.connect(XAI_URL, additional_headers={"Authorization": f"Bearer {api_key()}"},
                              max_size=None)


def session_config(rate, instructions, voice, tools, with_transcription=True, speed=1.0):
    audio_in = {"format": {"type": "audio/pcm", "rate": rate}}
    if with_transcription:
        # no language hint: the caller may speak Russian, English or Polish, and a hint would bend the others
        audio_in["transcription"] = {"model": "grok-transcribe"}
    return {
        "type": "session.update",
        "session": {
            "voice": voice,
            "instructions": instructions,
            "turn_detection": {"type": "server_vad"},
            "tools": tools,
            "audio": {"input": audio_in,
                      "output": {"format": {"type": "audio/pcm", "rate": rate}, "speed": speed}},
        },
    }


async def configure(ws, rate, instructions, voice, tools, speed=1.0):
    # Transcription is optional; if the server rejects it, the conversation still works without the text.
    for with_transcription in (True, False):
        await ws.send(json.dumps(session_config(rate, instructions, voice, tools, with_transcription, speed)))
        while True:
            ev = json.loads(await ws.recv())
            if ev["type"] == "session.updated":
                log.info("session ready (rate=%s, voice=%s, speed=%s, transcription=%s)",
                         rate, voice, speed, "on" if with_transcription else "off")
                return
            if ev["type"] == "error":
                log.warning("session.update error: %s", ev.get("error", ev))
                break
    raise XaiError("could not configure the xAI session")


class Playback:
    """Aina's audio waiting to be played; cleared when the caller starts talking over her."""

    def __init__(self):
        self.buf = bytearray()
        self.lock = threading.Lock()

    def push(self, data):
        with self.lock:
            self.buf.extend(data)

    def pop(self, n):
        with self.lock:
            out = bytes(self.buf[:n])
            del self.buf[:n]
        return out

    def clear(self):
        with self.lock:
            dropped = len(self.buf)
            self.buf.clear()
        return dropped

    def pending(self):
        with self.lock:
            return len(self.buf)


class Conversation:
    """One conversation over an open, configured xAI session.

    `on_line(role, text)` gets every finished line of the transcript ("user" or "aina") and
    `on_tool(name, arguments, output, seconds)` every function call. `transcript` keeps both in the
    order they happened: lines as {"t", "role", "text"}, calls as {"t", "role": "tool", "name", ...}.
    """

    def __init__(self, ws, toolbox, playback, rate, on_line=None, on_tool=None, keep_audio=False):
        self.ws = ws
        self.toolbox = toolbox
        self.playback = playback
        self.rate = rate
        self.on_line = on_line
        self.on_tool = on_tool
        self.transcript = []
        self.audio = bytearray() if keep_audio else None  # everything Aina said, barge-ins included
        self.end_requested = asyncio.Event()
        self.turn_done = asyncio.Event()
        self._calls = []
        self._lines = {}
        self._growing = None  # the key of the caller's line that is still being transcribed
        self._reported = set()  # the keys of the lines that on_line has got
        self._t0 = time.monotonic()
        self._speech_stopped = None

    async def send_audio(self, pcm):
        await self.ws.send(json.dumps({"type": "input_audio_buffer.append",
                                       "audio": base64.b64encode(pcm).decode()}))

    async def greet(self):
        """Let Aina speak first."""
        self.turn_done.clear()
        await self.ws.send(json.dumps({"type": "response.create"}))

    async def say(self, text):
        """A caller's line as text instead of audio: for checks without a microphone."""
        self.turn_done.clear()
        self._add_line("user", f"typed-{len(self.transcript)}", text)
        await self.ws.send(json.dumps({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}))
        await self.ws.send(json.dumps({"type": "response.create"}))

    def _add_line(self, role, key, text, growing=False):
        """Keep the final text per conversation item; a later event for the same item replaces it.

        The transcription of the caller's speech arrives several times while the line grows, and the
        versions differ in more than their endings. `on_line` gets such a line once: when Aina's
        next line, a function call or the end of the conversation shows that it is complete.
        """
        text = (text or "").strip()
        if not text:
            return
        index = self._lines.get(key)
        if index is None:
            self._lines[key] = len(self.transcript)
            self.transcript.append({"t": round(time.monotonic() - self._t0, 2), "role": role, "text": text})
        else:
            self.transcript[index]["text"] = text
        if growing:
            if key not in self._reported:
                if self._growing not in (None, key):
                    self.flush()
                self._growing = key
            return
        self.flush()
        self._reported.add(key)
        if self.on_line:
            self.on_line(role, text)

    def flush(self):
        """Report the caller's line that was still growing."""
        key, self._growing = self._growing, None
        if key is not None and key not in self._reported:
            self._reported.add(key)
            if self.on_line:
                self.on_line("user", self.transcript[self._lines[key]]["text"])

    async def run(self):
        """Consume server events until the connection closes or the task is cancelled."""
        async for raw in self.ws:
            if isinstance(raw, bytes):
                self._audio(raw)
                continue
            ev = json.loads(raw)
            t = ev["type"]
            if t in ("response.output_audio.delta", "response.audio.delta"):
                if self._speech_stopped is not None:
                    log.info("first audio %.2fs after the caller stopped", time.monotonic() - self._speech_stopped)
                    self._speech_stopped = None
                self._audio(base64.b64decode(ev["delta"]))
            elif t == "input_audio_buffer.speech_started":
                dropped = self.playback.clear()
                if dropped:
                    log.info("caller talks over Aina (dropped %.1fs of her audio)", dropped / (self.rate * 2))
            elif t == "input_audio_buffer.speech_stopped":
                self._speech_stopped = time.monotonic()
            elif "transcript" in t and t.endswith((".done", ".completed")):
                role = "user" if "input_audio" in t else "aina"
                self._add_line(role, ev.get("item_id") or f"{role}-{len(self.transcript)}",
                               ev.get("transcript") or ev.get("text"), growing=role == "user")
            elif t == "response.function_call_arguments.done":
                self._calls.append(ev)
            elif t == "response.done":
                await self._finish_response()
            elif t == "error":
                log.warning("xai error: %s", ev.get("error", ev))

    def _audio(self, data):
        self.playback.push(data)
        if self.audio is not None:
            self.audio.extend(data)

    async def _finish_response(self):
        """Answer every function call of the response, then let the model go on with the results."""
        calls, self._calls = self._calls, []
        if calls:
            self.flush()
        if not calls:
            self.turn_done.set()
            return
        for ev in calls:
            name, arguments = ev.get("name", ""), ev.get("arguments") or "{}"
            started = time.monotonic()
            output = await asyncio.to_thread(self.toolbox.call, name, arguments)
            # the lookup takes its place in the transcript, between the lines it happened between
            self.transcript.append({"t": round(started - self._t0, 2), "role": "tool", "name": name,
                                    "arguments": arguments, "chars": len(output),
                                    "ms": round((time.monotonic() - started) * 1000)})
            if self.on_tool:
                self.on_tool(name, arguments, output, time.monotonic() - started)
            await self.ws.send(json.dumps({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": ev["call_id"], "output": output}}))
        if any(ev.get("name") == END_CALL for ev in calls):
            self.end_requested.set()
            self.turn_done.set()
            return
        await self.ws.send(json.dumps({"type": "response.create"}))


__all__ = ["ConfigError", "Conversation", "Playback", "XaiError", "configure", "connect", "session_config"]
