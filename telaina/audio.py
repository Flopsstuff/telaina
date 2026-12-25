"""Where the caller's voice comes from and where Aina's voice goes.

`LocalAudio` is the development transport: the microphone and headphones of this machine, through
PortAudio. Both directions are 16-bit mono PCM in 20 ms frames, the same as the modem path on the
Raspberry Pi, so everything above the transport is identical in both places.

Use headphones: there is no echo cancellation, and from speakers Aina would hear herself and stop.
"""
from telaina.config import ConfigError, log

FRAME_MS = 20


def _sounddevice():
    try:
        import sounddevice
    except ImportError:
        raise ConfigError("the microphone needs the `local` extra: pip install -e '.[local]'") from None
    except OSError as e:  # PortAudio itself is missing
        raise ConfigError(f"PortAudio is not available: {e}") from None
    return sounddevice


def list_devices():
    return str(_sounddevice().query_devices())


class LocalAudio:
    """Microphone frames go into `mic` (an asyncio.Queue of bytes); `playback` is played to the output."""

    def __init__(self, rate, playback, mic, loop, input_device=None, output_device=None):
        self.rate = rate
        self.playback = playback
        self.mic = mic
        self.loop = loop
        self.input_device = input_device
        self.output_device = output_device
        self._streams = []

    def _on_input(self, indata, frames, time, status):
        if status:
            log.debug("microphone: %s", status)
        self.loop.call_soon_threadsafe(self.mic.put_nowait, bytes(indata))

    def _on_output(self, outdata, frames, time, status):
        if status:
            log.debug("output: %s", status)
        data = self.playback.pop(len(outdata))
        outdata[:len(data)] = data
        if len(data) < len(outdata):
            outdata[len(data):] = bytes(len(outdata) - len(data))

    def start(self):
        sd = _sounddevice()
        common = {"samplerate": self.rate, "blocksize": self.rate * FRAME_MS // 1000, "channels": 1, "dtype": "int16"}
        try:
            self._streams = [
                sd.RawInputStream(device=self.input_device, callback=self._on_input, **common),
                sd.RawOutputStream(device=self.output_device, callback=self._on_output, **common),
            ]
            for stream in self._streams:
                stream.start()
        except sd.PortAudioError as e:
            self.stop()
            raise ConfigError(f"cannot open the audio devices at {self.rate} Hz: {e}") from None
        devices = sd.query_devices
        log.info("microphone: %s; output: %s", devices(self.input_device, "input")["name"],
                 devices(self.output_device, "output")["name"])

    def stop(self):
        for stream in self._streams:
            try:
                stream.stop()
                stream.close()
            except Exception as e:  # closing must not hide the reason the conversation ended
                log.debug("closing an audio stream: %s", e)
        self._streams = []
