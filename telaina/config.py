"""Settings: environment variables first, then the .env file, then built-in defaults.

Secrets live in .env in the repository root (gitignored); TELAINA_ENV_FILE points at another file.
"""
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

log = logging.getLogger("telaina")

DEFAULT_VOICE = "luna"  # the built-in xAI voice the owner picked for Aina, for now
# Aina talks a little faster than the voice does by default, as in her videos (those are sped up too).
DEFAULT_SPEED = 1.2
SPEED_RANGE = (0.7, 1.5)  # what xAI accepts as audio.output.speed


class ConfigError(Exception):
    """A setting is missing or wrong; the message is safe to show as is."""


def setup_logging(verbose=False):
    logging.basicConfig(stream=sys.stderr, level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("websockets").setLevel(logging.WARNING)


def load_env():
    """Fill os.environ from the .env file without overriding what is already set."""
    path = Path(os.environ.get("TELAINA_ENV_FILE") or ROOT / ".env")
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def api_key():
    key = os.environ.get("XAI_API_KEY", "").strip()
    if not key:
        raise ConfigError("XAI_API_KEY is not set (environment or .env file)")
    return key


def _path(value, default):
    path = Path(value) if value else default
    return path if path.is_absolute() else ROOT / path


@dataclass
class Settings:
    voice: str
    rate: int
    speed: float
    books_dir: Path
    prompt_file: Path
    # telephone calls (`telaina serve`)
    callers: tuple = ()        # numbers that may call; empty means anyone
    max_seconds: int = 600     # a call is cut at this length
    audio: str = "auto"        # auto: the 16 kHz relay if it answers, else USB; or relay / usb
    calls_dir: Path = ROOT / "calls"
    record: bool = False       # keep the audio of both sides next to the call record


def load_settings(voice=None, rate=None, speed=None, books_dir=None, prompt_file=None):
    """Command-line values win over TELAINA_* variables, which win over the defaults."""
    load_env()
    env = os.environ.get
    try:
        rate = int(rate or env("TELAINA_RATE") or 16000)
    except ValueError:
        raise ConfigError("TELAINA_RATE must be a number, for example 16000") from None
    try:
        speed = float(speed or env("TELAINA_SPEED") or DEFAULT_SPEED)
    except ValueError:
        raise ConfigError("TELAINA_SPEED must be a number, for example 1.2") from None
    if not SPEED_RANGE[0] <= speed <= SPEED_RANGE[1]:
        raise ConfigError(f"TELAINA_SPEED must be between {SPEED_RANGE[0]} and {SPEED_RANGE[1]}")
    try:
        max_seconds = int(env("TELAINA_MAX_SECONDS") or 600)
    except ValueError:
        raise ConfigError("TELAINA_MAX_SECONDS must be a number of seconds, for example 600") from None
    audio = (env("TELAINA_AUDIO") or "auto").strip().lower()
    if audio not in ("auto", "relay", "usb"):
        raise ConfigError("TELAINA_AUDIO must be auto, relay or usb")
    return Settings(
        voice=voice or env("TELAINA_VOICE") or DEFAULT_VOICE,
        rate=rate,
        speed=speed,
        books_dir=_path(books_dir or env("TELAINA_BOOKS_DIR"), ROOT / "books"),
        prompt_file=_path(prompt_file or env("TELAINA_PROMPT_FILE"), ROOT / "prompts" / "aina-phone.md"),
        callers=tuple(n.strip() for n in (env("TELAINA_CALLERS") or "").split(",") if n.strip()),
        max_seconds=max_seconds,
        audio=audio,
        calls_dir=_path(env("TELAINA_CALLS_DIR"), ROOT / "calls"),
        record=(env("TELAINA_RECORD") or "").strip().lower() in ("1", "true", "yes", "on"),
    )
