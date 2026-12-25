"""A conversation with Aina from this machine: by voice (`talk`) or by typed lines (`probe`)."""
import asyncio
import json
import sys
import time
import wave
from pathlib import Path

from telaina import realtime
from telaina.audio import LocalAudio
from telaina.books import FileBookStore
from telaina.config import log
from telaina.prompt import build_instructions
from telaina.tools import Toolbox, schemas

SEND_FRAMES = 5  # microphone frames per message to xAI: 100 ms
DRAIN_POLL = 0.1
TURN_WAIT = 90.0  # seconds a typed line may take, book lookups included


def _show_line(role, text):
    print(f"{'Аина' if role == 'aina' else 'Ты'}: {text}", flush=True)


def _show_tool(name, arguments, output, seconds):
    try:
        args = ", ".join(f"{k}={v!r}" for k, v in json.loads(arguments).items())
    except (json.JSONDecodeError, AttributeError):
        args = arguments
    print(f"   [{name}({args}) → {len(output)} знаков, {seconds * 1000:.0f} мс]", flush=True)


def _setup(settings):
    store = FileBookStore(settings.books_dir)
    books = store.catalog()
    instructions = build_instructions(settings.prompt_file, books)
    log.info("books: %d; prompt: %d chars", len(books), len(instructions))
    return Toolbox(store), instructions


def save_wav(path, rate, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(data))


async def _drain(playback):
    """Let what Aina has already said play to the end."""
    while playback.pending():
        await asyncio.sleep(DRAIN_POLL)
    await asyncio.sleep(0.3)


async def talk(settings, input_device=None, output_device=None):
    """Microphone and headphones: talk until Aina hangs up or Ctrl+C."""
    toolbox, instructions = _setup(settings)
    playback = realtime.Playback()
    mic = asyncio.Queue()
    audio = LocalAudio(settings.rate, playback, mic, asyncio.get_running_loop(), input_device, output_device)
    async with realtime.connect() as ws:
        await realtime.configure(ws, settings.rate, instructions, settings.voice, schemas(),
                                 settings.speed)
        conversation = realtime.Conversation(ws, toolbox, playback, settings.rate, _show_line, _show_tool)

        async def pump_mic():
            pending = bytearray()
            frame = settings.rate * 2 // 50
            while True:
                pending.extend(await mic.get())
                if len(pending) >= frame * SEND_FRAMES:
                    await conversation.send_audio(bytes(pending))
                    pending.clear()

        audio.start()
        tasks = [asyncio.create_task(conversation.run()), asyncio.create_task(pump_mic())]
        ended = asyncio.create_task(conversation.end_requested.wait())
        try:
            print("Разговор начался. Ctrl+C — закончить.", file=sys.stderr, flush=True)
            await conversation.greet()
            done, _ = await asyncio.wait([ended, *tasks], return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task is not ended and task.exception():
                    raise task.exception()
            if ended in done:
                await _drain(playback)
        finally:
            for task in (ended, *tasks):
                task.cancel()
            audio.stop()
    return conversation.transcript


async def probe(settings, lines, out=None):
    """No microphone: Aina greets, then answers each typed line. Her audio goes to a WAV file."""
    toolbox, instructions = _setup(settings)
    playback = realtime.Playback()
    async with realtime.connect() as ws:
        await realtime.configure(ws, settings.rate, instructions, settings.voice, schemas(),
                                 settings.speed)
        conversation = realtime.Conversation(ws, toolbox, playback, settings.rate, _show_line, _show_tool,
                                             keep_audio=True)
        events = asyncio.create_task(conversation.run())
        try:
            await conversation.greet()
            await _turn(conversation, events)
            for line in lines:
                if conversation.end_requested.is_set():
                    break
                started = time.monotonic()
                await conversation.say(line)
                await _turn(conversation, events)
                log.info("turn took %.1fs", time.monotonic() - started)
        finally:
            events.cancel()
    if out:
        save_wav(out, settings.rate, conversation.audio)
        log.info("saved %.1fs of Aina's audio to %s", len(conversation.audio) / (settings.rate * 2), out)
    return conversation.transcript


async def _turn(conversation, events):
    """Wait until Aina has finished her turn, tool calls included."""
    waiter = asyncio.create_task(conversation.turn_done.wait())
    done, _ = await asyncio.wait([waiter, events], timeout=TURN_WAIT, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    if events in done:
        if events.exception():
            raise events.exception()
        raise realtime.XaiError("the xAI session closed in the middle of a turn")
    if not done:
        raise realtime.XaiError(f"no end of turn from xAI in {TURN_WAIT:.0f}s")
