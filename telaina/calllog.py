"""The log of telephone calls, for the owner to read.

    calls/calls.log                         one line per call, answered or not, oldest first
    calls/2026-12-25_14-22-20_552.md        one file per answered call: what it was and the whole dialogue

A line of calls.log has tab-separated fields: start time, caller's number, duration, how the call
ended (a code), the audio path, the books that were opened, and the name of the call's file.
With recording on, the audio of both sides lies next to the call's file under the same name.
"""
import json
import time
from datetime import datetime
from pathlib import Path

INDEX = "calls.log"

END_REASONS = {
    "aina_goodbye": "Аина попрощалась и положила трубку",
    "caller_hung_up": "звонящий положил трубку",
    "max_duration": "достигнут лимит времени",
    "not_answered": "звонящий сбросил до ответа",
    "not_allowed": "номер не в списке разрешённых, трубку не сняли",
    "modem_busy": "модем был занят, трубку не сняли",
    "service_stopped": "служба была остановлена",
    "xai_closed": "оборвалась сессия xAI",
}


def clock(seconds):
    seconds = int(seconds or 0)
    return f"{seconds // 60}:{seconds % 60:02d}"


def _started(record):
    return datetime.fromisoformat(record["started_at"])


def file_stem(record):
    tail = "".join(ch for ch in record.get("number") or "" if ch.isdigit())[-3:] or "hidden"
    return f"{_started(record):%Y-%m-%d_%H-%M-%S}_{tail}"


def books_of(record, catalog):
    """The books the call opened, searched or read, in the order they came up: [(id, title)]."""
    titles = {book.id: book.title for book in catalog}
    seen = []
    for entry in record.get("transcript", []):
        if entry.get("role") != "tool":
            continue
        try:
            book_id = str(json.loads(entry.get("arguments") or "{}").get("book_id") or "")
        except (json.JSONDecodeError, AttributeError):
            continue
        if book_id and book_id not in [b for b, _ in seen]:
            seen.append((book_id, titles.get(book_id, "")))
    return seen


def _tool_line(entry):
    try:
        args = json.loads(entry.get("arguments") or "{}")
    except json.JSONDecodeError:
        args = {}
    shown = ", ".join(f"«{v}»" if isinstance(v, str) and k != "book_id" else str(v) for k, v in args.items())
    return f"→ {entry['name']}({shown}) · {entry.get('chars', 0)} знаков · {entry.get('ms', 0)} мс"


def render(record, catalog=()):
    """The call's file: a header and the dialogue, with Aina's lookups in the book where they happened."""
    started = _started(record)
    reason = record.get("end_reason") or ""
    books = books_of(record, catalog)
    head = [
        ("Номер", record.get("number") or "скрыт"),
        ("Начало", f"{started:%Y-%m-%d %H:%M:%S}"),
        ("Длительность", clock(record.get("duration_s"))),
        ("Завершение", END_REASONS.get(reason, reason)),
        ("Звук", f"{record.get('audio')}, {record.get('rate')} Гц"),
        ("Голос", record.get("voice") or ""),
        ("Книги", "; ".join(f"{book_id} «{title}»" if title else book_id for book_id, title in books) or "—"),
    ]
    lines = [f"# Звонок {started:%Y-%m-%d %H:%M}", ""]
    lines += [f"- {name}: {value}" for name, value in head]
    lines += ["", "## Разговор", ""]
    for entry in record.get("transcript", []):
        stamp = f"[{clock(entry.get('t'))}]"
        if entry.get("role") == "tool":
            lines.append(f"{stamp}     {_tool_line(entry)}")
        else:
            lines.append(f"{stamp} {'Аина' if entry['role'] == 'aina' else 'Звонящий'}: {entry['text']}")
    if not record.get("transcript"):
        lines.append("(разговора не было)")
    return "\n".join(lines) + "\n"


def index_line(record, catalog=(), file_name=""):
    books = "; ".join(f"{book_id} {title}".strip() for book_id, title in books_of(record, catalog))
    fields = [f"{_started(record):%Y-%m-%d %H:%M:%S}", record.get("number") or "hidden",
              clock(record.get("duration_s")), record.get("end_reason") or "", record.get("audio") or "-",
              books or "-", file_name or "-"]
    return "\t".join(field.replace("\t", " ").replace("\n", " ") for field in fields)


def write(calls_dir, record, catalog=()):
    """Add the call to calls.log; an answered call also gets its own file. Returns that file, or None."""
    folder = Path(calls_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = None
    if record.get("answered"):
        path = folder / f"{file_stem(record)}.md"
        path.write_text(render(record, catalog), encoding="utf-8")
    with open(folder / INDEX, "a", encoding="utf-8") as index:
        index.write(index_line(record, catalog, path.name if path else "") + "\n")
    return path


def missed(number, reason):
    """The record of a call that was not answered."""
    return {"number": number, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "answered": False,
            "duration_s": 0, "end_reason": reason, "transcript": []}
