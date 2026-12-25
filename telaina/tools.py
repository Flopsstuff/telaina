"""The functions the voice model can call during a conversation, and what runs when it does.

Three of them read the book base; `end_call` ends the conversation. Every result goes back to the
model as one JSON string. A failure is a result too ({"error": ...}), so the model can tell the
caller it did not find something instead of the conversation breaking.
"""
import json
import time

from telaina.books import BookNotFound
from telaina.config import log

END_CALL = "end_call"

_BOOK_ID = {"type": "string", "description": "Номер книги из списка твоих книг, например 3703065"}


def _function(name, description, properties=None, required=()):
    return {"type": "function", "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties or {}, "required": list(required)}}


def schemas():
    return [
        _function(
            "open_book",
            "Открыть книгу: получить её карту — разделы с номерами строк и кратким содержанием, героев и их "
            "другие имена, сюжетные линии, идеи, спорные места, саммари. Вызывай один раз на книгу, как только "
            "стало ясно, о какой книге разговор.",
            {"book_id": _BOOK_ID}, ["book_id"]),
        _function(
            "search_book",
            "Найти в тексте книги места по словам и именам. Возвращает строки с номерами, лучшие совпадения "
            "первыми. Ищи по двум-четырём характерным словам (имя, предмет, место), а не по целой фразе.",
            {"book_id": _BOOK_ID,
             "query": {"type": "string", "description": "Слова для поиска, например «Томас апельсин»"}},
            ["book_id", "query"]),
        _function(
            "read_book",
            "Прочитать кусок текста книги по номерам строк (из карты или из поиска). За один раз — "
            "небольшой кусок, до 60 строк.",
            {"book_id": _BOOK_ID,
             "from_line": {"type": "integer", "description": "Первая строка"},
             "to_line": {"type": "integer", "description": "Последняя строка"}},
            ["book_id", "from_line", "to_line"]),
        _function(
            END_CALL,
            "Положить трубку. Вызывай только после того, как вслух попрощалась с собеседником."),
    ]


class Toolbox:
    def __init__(self, store):
        self.store = store

    def call(self, name, arguments):
        """Run one function call and return its JSON output. Never raises."""
        started = time.monotonic()
        try:
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments must be an object")
            result = self._run(name, args)
        except BookNotFound as e:
            result = {"error": str(e)}
        except (KeyError, TypeError, ValueError) as e:
            result = {"error": f"bad arguments for {name}: {e}"}
        output = json.dumps(result, ensure_ascii=False)
        log.info("tool %s(%s) -> %d chars, %.0f ms%s", name, arguments, len(output),
                 (time.monotonic() - started) * 1000, f" ERROR {result['error']}" if "error" in result else "")
        return output

    def _run(self, name, args):
        if name == "open_book":
            return {"book_id": str(args["book_id"]), "card": self.store.card(args["book_id"])}
        if name == "search_book":
            return self.store.search(args["book_id"], str(args["query"]))
        if name == "read_book":
            return self.store.read(args["book_id"], int(args["from_line"]), int(args["to_line"]))
        if name == END_CALL:
            return {"ok": True}
        raise ValueError(f"unknown function {name}")
