"""Incoming telephone calls: `telaina serve` on the Raspberry Pi with the SIM7600 modem.

The service waits for a ring, answers, and runs the same conversation as `telaina talk`, with
the modem in place of the microphone and headphones. The modem layer is Telaius (the `phone`
extra): its tty ports, its PCM aligner, and its modem lock, so Telaius' own outgoing calls and
this service never talk to the modem at the same time.

While idle the service only reads the modem's second AT port (USB interface 3), where the
modem repeats its unsolicited codes (RING, +CLIP). It takes the lock and opens the ports that
Telaius uses (interface 2 for AT, 4 for call audio) only for the length of a call.

One call:  RING -> lock -> xAI session -> ATA -> audio path -> Aina greets -> ... -> hang up.
The audio path is the 16 kHz relay on the module if it answers, else USB PCM at the modem's rate.
"""
import asyncio
import glob
import re
import signal
import termios
import threading
import time
from pathlib import Path

from telaina import calllog, realtime
from telaina.books import FileBookStore
from telaina.config import ConfigError, log
from telaina.prompt import build_instructions
from telaina.talk import save_wav
from telaina.tools import Toolbox, schemas

RING_PORT = "/dev/serial/by-id/*SimTech*-if03-port0"
RELAY_RATE = 16000
RELAY_WAIT = 2.5  # seconds to wait for the first audio frames from the relay
CLIP_WAIT = 1.5  # seconds after the first RING to wait for the caller's number
ANSWER_WAIT = 15.0
RING_GAP = 8.0  # a call that has not rung for this long is over
POLL = 0.1


def _telaius():
    try:
        from telaius import lock, modem
        from telaius.errors import TelaiusError
    except ImportError:
        raise ConfigError("telephone calls need the `phone` extra: pip install -e '.[phone]'") from None
    return modem, lock, TelaiusError


def digits(number):
    """The last nine digits: how numbers are compared (+48 000 000 200 is 000000200)."""
    return re.sub(r"\D", "", number or "")[-9:]


def mask(number):
    return f"…{number[-3:]}" if number else "hidden number"


def parse_urc(text):
    """What the modem said on its own: (ringing, caller number or None, call ended)."""
    number = None
    # the standard form is +CLIP: "<number>",145,...; this modem's firmware sends +CLIP: <number>
    match = re.search(r'\+CLIP:[ \t]*"?([^",\r\n]*)', text)
    if match:
        number = match.group(1).strip()
    ended = "NO CARRIER" in text or "VOICE CALL: END" in text or "MISSED_CALL" in text
    return bool(re.search(r"^\s*RING\s*$", text, re.M)), number, ended


class RingListener:
    """Reads the unsolicited codes on the modem's second AT port."""

    def __init__(self):
        modem, _, _ = _telaius()
        paths = sorted(glob.glob(RING_PORT))
        if not paths:
            raise ConfigError("no SimTech tty for USB interface 3: is the modem connected?")
        self.port = modem.TtyPort(paths[0])
        self.at = modem.AtChannel(self.port, echo=False)
        termios.tcflush(self.port.fd, termios.TCIOFLUSH)  # codes of calls that are long over
        self.at.send("ATE0", 2)
        self.at.send("AT+CLIP=1", 2)  # show the caller's number with every RING

    def wait_ring(self, stop):
        """Block until a call rings; returns the caller's number ("" if hidden), or None when stopped."""
        while not stop.is_set():
            ringing, number, _ = parse_urc(self.at.poll(500))
            if not ringing:
                continue
            deadline = time.monotonic() + CLIP_WAIT
            while number is None and time.monotonic() < deadline:
                _, number, _ = parse_urc(self.at.poll(200))
            return number or ""
        return None

    def wait_quiet(self, stop):
        """A call we do not answer: wait until it stops ringing."""
        last = time.monotonic()
        while not stop.is_set() and time.monotonic() - last < RING_GAP:
            ringing, _, ended = parse_urc(self.at.poll(500))
            if ended:
                return
            if ringing:
                last = time.monotonic()

    def close(self):
        self.port.close()


class PhoneCall:
    """One answered call: the modem's AT and audio ports, bridged to an xAI conversation."""

    def __init__(self, settings, number, audio="auto"):
        self.settings, self.number, self.audio = settings, number, audio
        self.modem, _, _ = _telaius()
        self.rate = RELAY_RATE if audio in ("auto", "relay") else None
        self.playback = realtime.Playback()
        self.rx, self.tx = bytearray(), bytearray()
        self.end_reason = "error"
        self.remote_hangup = threading.Event()
        self.record = {"number": number, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "answered": False}
        self._stop = threading.Event()
        self._at_lock = threading.Lock()
        self._threads = []
        self._dev = self._at = self._pcm = None
        self._aligner = None
        self._answered_at = None
        self._caller_line = None

    # --- modem ----------------------------------------------------------------

    def _send(self, cmd, wait=3):
        with self._at_lock:
            return self._at.send(cmd, wait)

    def _open(self):
        m = self.modem
        self._dev = m.open_modem()
        self._at = m.AtChannel(m.open_port(self._dev, m.IF_AT))
        self._pcm = m.open_port(self._dev, m.IF_PCM)
        if hasattr(self._pcm, "fd"):
            termios.tcflush(self._pcm.fd, termios.TCIOFLUSH)  # audio left over from an earlier call

    def _answer(self):
        """Pick up. True if the call is up; False if the caller gave up first."""
        self._send("ATE0")
        self._send("AT+CPCMREG=0")  # a run that died mid-call leaves USB audio armed
        if self.rate is None:
            self.rate = self._at.pcm_rate()
        with self._at_lock:
            self._at.send("ATA", 2)
            if "VOICE CALL: BEGIN" in self._at.buf:
                return True
            got = self._at.wait_for(["VOICE CALL: BEGIN", "NO CARRIER", "VOICE CALL: END", "ERROR"], ANSWER_WAIT)
        return got == "VOICE CALL: BEGIN"

    def _reader(self, loop, mic):
        while not self._stop.is_set():
            try:
                chunk = self._pcm.read()
            except OSError as e:
                log.warning("call audio read error: %s", e)
                time.sleep(0.05)
                continue
            chunk = self._aligner.feed(chunk)
            if chunk:
                self.rx.extend(chunk)
                loop.call_soon_threadsafe(mic.put_nowait, chunk)

    def _writer(self):
        # The modem expects a steady 20 ms cadence; send silence while Aina is quiet.
        t0 = time.monotonic()
        while not self._stop.is_set():
            frame_len = self.rate * 2 // 50
            frame = self.playback.pop(frame_len)
            frame += bytes(frame_len - len(frame))
            self.tx.extend(frame)
            try:
                self._pcm.write(frame, timeout_ms=200)
            except (OSError, TimeoutError):
                pass
            t0 += 0.02
            delay = t0 - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -1:
                t0 = time.monotonic()  # fell far behind (a stalled write): do not burst to catch up

    def _watch(self):
        while not self._stop.is_set():
            with self._at_lock:
                self._at.poll(100)
                if "VOICE CALL: END" in self._at.buf or "NO CARRIER" in self._at.buf:
                    self.remote_hangup.set()
            time.sleep(0.05)

    def _start(self, target, *args):
        self._threads.append(threading.Thread(target=target, args=args, daemon=True))
        self._threads[-1].start()

    async def _audio_path(self, loop, mic):
        """Start the call audio and settle on the relay or on USB PCM. Returns the path used."""
        self._aligner = self.modem.PcmAligner(self.rate)
        # Pump the audio port first: the relay starts its session when our frames arrive, and the
        # modem drops USB audio for the call if the host does not consume it right away.
        self._start(self._reader, loop, mic)
        self._start(self._writer)
        if self.audio in ("auto", "relay"):
            deadline = time.monotonic() + RELAY_WAIT
            while time.monotonic() < deadline and not self.rx:
                await asyncio.sleep(POLL)
            if self.rx or self.audio == "relay":
                if not self.rx:
                    log.warning("no call audio from the relay after %.1f s", RELAY_WAIT)
                return "relay"
            self.rate = await asyncio.to_thread(self._at_pcm_rate)
            self._aligner = self.modem.PcmAligner(self.rate)
            log.info("the relay does not answer; using USB audio at %d Hz", self.rate)
        await asyncio.to_thread(self._send, "AT+CPCMREG=1")
        for attempt in range(3):
            await asyncio.sleep(1.0)
            if self.rx:
                break
            log.info("no call audio from the modem yet, re-arming USB audio (attempt %d)", attempt + 1)
            await asyncio.to_thread(self._send, "AT+CPCMREG=0")
            self._aligner = self.modem.PcmAligner(self.rate)
            await asyncio.to_thread(self._send, "AT+CPCMREG=1")
        return "usb"

    def _at_pcm_rate(self):
        with self._at_lock:
            return self._at.pcm_rate()

    def _hangup(self):
        self._stop.set()
        for thread in self._threads:
            thread.join(1)
        if self._at is None:
            return
        try:
            self._at.send("AT+CHUP")
            if self.record.get("audio") == "usb":
                self._at.send("AT+CPCMREG=0")
        except (OSError, TimeoutError) as e:
            log.warning("could not hang up cleanly: %s", e)

    def _close(self):
        if self._dev is not None:
            self.modem.close_modem(self._dev, [self.modem.IF_AT, self.modem.IF_PCM])
            self._dev = self._at = self._pcm = None

    # --- the call -------------------------------------------------------------

    async def run(self, stop):
        """Answer and talk until someone hangs up. Returns the call record."""
        settings = self.settings
        store = FileBookStore(settings.books_dir)
        instructions = build_instructions(settings.prompt_file, store.catalog())
        loop = asyncio.get_running_loop()
        mic = asyncio.Queue()
        conversation = None
        try:
            # xAI first: if it cannot be reached, the call is left ringing instead of answered into silence
            async with realtime.connect() as ws:
                await asyncio.to_thread(self._open)
                rate = self.rate or await asyncio.to_thread(self._at_pcm_rate)
                self.rate = rate
                await realtime.configure(ws, rate, instructions, settings.voice, schemas(), settings.speed)
                if not await asyncio.to_thread(self._answer):
                    log.info("the caller hung up before the answer")
                    self.end_reason = "not_answered"
                    return self.record
                self._answered_at = time.monotonic()
                self.record["answered"] = True
                self.record["audio"] = await self._audio_path(loop, mic)
                if self.rate != rate:
                    await realtime.configure(ws, self.rate, instructions, settings.voice, schemas(), settings.speed)
                self.record["rate"] = self.rate
                while not mic.empty():  # what was captured while the audio path settled
                    mic.get_nowait()
                self._start(self._watch)
                conversation = realtime.Conversation(ws, Toolbox(store), self.playback, self.rate,
                                                     on_line=self._on_line)
                tasks = [asyncio.create_task(conversation.run()), asyncio.create_task(self._uplink(conversation, mic))]
                try:
                    await conversation.greet()  # the caller expects whoever picked up to speak first
                    self.end_reason = await self._until_over(conversation, tasks, stop)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except Exception as e:
            log.exception("the call failed: %s", e)
            self.end_reason = f"error: {type(e).__name__}"
        finally:
            if self._caller_line is not None:
                log.info("caller: %s", self._caller_line)
            await asyncio.to_thread(self._hangup)
            await asyncio.to_thread(self._close)
            self.record.update({
                "end_reason": self.end_reason, "ended_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "duration_s": round(time.monotonic() - self._answered_at, 1) if self._answered_at else 0,
                "voice": settings.voice, "transcript": conversation.transcript if conversation else [],
            })
        return self.record

    def _on_line(self, role, text):
        # The caller's line arrives several times while it grows; log it once, when it is complete.
        pending = self._caller_line
        if role == "user" and (pending is None or text.startswith(pending) or pending.startswith(text)):
            self._caller_line = text if pending is None or len(text) >= len(pending) else pending
            return
        if pending is not None:
            log.info("caller: %s", pending)
        self._caller_line = text if role == "user" else None
        if role == "aina":
            log.info("Aina: %s", text)

    async def _uplink(self, conversation, mic):
        pending = bytearray()
        while True:
            pending.extend(await mic.get())
            if len(pending) >= self.rate * 2 // 10:  # 100 ms per message
                await conversation.send_audio(bytes(pending))
                pending.clear()

    async def _until_over(self, conversation, tasks, stop):
        limit = self._answered_at + self.settings.max_seconds
        while time.monotonic() < limit:
            await asyncio.sleep(POLL)
            if stop.is_set():
                return "service_stopped"
            if self.remote_hangup.is_set():
                return "caller_hung_up"
            if conversation.end_requested.is_set() and self.playback.pending() == 0:
                await asyncio.sleep(0.6)  # let the last frames leave the modem
                return "aina_goodbye"
            for task in tasks:
                if task.done():
                    error = task.exception() if not task.cancelled() else None
                    log.warning("the xAI session ended during the call: %s", error or "closed")
                    return "xai_closed"
        return "max_duration"


def save_call(settings, call, catalog):
    """Write the call into the log; with recording on, keep the audio of both sides next to its file."""
    path = calllog.write(settings.calls_dir, call.record, catalog)
    if path and settings.record and call.rate:
        save_wav(path.with_suffix(".caller.wav"), call.rate, call.rx)
        save_wav(path.with_suffix(".aina.wav"), call.rate, call.tx)
    return path


async def serve(settings):
    """Answer incoming calls until SIGTERM or Ctrl+C."""
    _, lock_module, TelaiusError = _telaius()
    catalog = FileBookStore(settings.books_dir).catalog()  # fail now, not on the first call, if there are no books
    realtime.api_key()
    allowed = {digits(n) for n in settings.callers}
    stop = threading.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    with lock_module.ModemLock("telaina: setting up"):
        listener = RingListener()
    log.info("waiting for calls (%s, voice %s, max %d s)",
             f"{len(allowed)} allowed numbers" if allowed else "any number", settings.voice, settings.max_seconds)
    audio = settings.audio
    try:
        while not stop.is_set():
            number = await asyncio.to_thread(listener.wait_ring, stop)
            if number is None:
                break
            if allowed and digits(number) not in allowed:
                log.info("call from %s: not in TELAINA_CALLERS, not answered", mask(number))
                calllog.write(settings.calls_dir, calllog.missed(number, "not_allowed"))
                await asyncio.to_thread(listener.wait_quiet, stop)
                continue
            log.info("call from %s", mask(number))
            try:
                with lock_module.ModemLock("telaina: a call"):
                    call = PhoneCall(settings, number, audio)
                    record = await call.run(stop)
            except TelaiusError as e:
                log.warning("call from %s not answered: %s", mask(number), e)
                calllog.write(settings.calls_dir, calllog.missed(number, "modem_busy"))
                await asyncio.to_thread(listener.wait_quiet, stop)
                continue
            if audio == "auto" and record.get("audio") == "usb":
                audio = "usb"  # the relay is not there: do not make every caller wait for it
            path = save_call(settings, call, catalog)
            log.info("call over: %s, %s s, audio %s -> %s", record["end_reason"], record["duration_s"],
                     record.get("audio"), path or "calls.log")
            # the codes of the call that just ended must not read as a new ring
            await asyncio.to_thread(listener.at.poll, 300)
            termios.tcflush(listener.port.fd, termios.TCIFLUSH)
    finally:
        listener.close()
    log.info("stopped")
