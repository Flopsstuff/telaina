"""A tiny book base on disk, so the tests need no real books. xAI is only ever tested live: `telaina probe`."""
import json
import tempfile
from pathlib import Path

BOOK_ID = "1001"
LINES = [
    "Сказка о щуке",
    "Иван Тестов",
    "",
    "Глава первая",
    "Старая щука жила в омуте под мельницей, и никто в деревне не мог её поймать.",
    "Мельник Прохор каждое утро приносил к воде корку хлеба.",
    "Однажды весной река вышла из берегов и унесла мельничное колесо.",
    "Глава вторая",
    "Прохор поймал щуку на апельсиновую корку и тут же отпустил её.",
    "Дочь мельника Варя говорила, что щука исполнила её желание.",
]
CARD = "# Сказка о щуке\n*Иван Тестов*\n\n## Разделы\n1. **Глава первая** — строки 4–7\n2. **Глава вторая** — строки 8–10\n"


def make_books(test, with_catalog=True):
    """Create <tmp>/Fiction/1001/ with a text, a card and a book.json; returns the store root."""
    from telaina.books import FileBookStore
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    folder = root / "Fiction" / BOOK_ID
    folder.mkdir(parents=True)
    (folder / f"{BOOK_ID}.txt").write_text("\n".join(LINES) + "\n", encoding="utf-8")
    (folder / f"{BOOK_ID}.card.md").write_text(CARD, encoding="utf-8")
    (folder / f"{BOOK_ID}.book.json").write_text(json.dumps({
        "schema": 3, "kind": "fiction", "about": "Сказка о мельнике  и щуке.",
        "meta": {"id": int(BOOK_ID), "title": "Сказка о щуке", "authors": ["Иван Тестов"]},
    }, ensure_ascii=False), encoding="utf-8")
    # a book.json without a text is not a book Aina can talk about
    orphan = root / "Misc" / "2002"
    orphan.mkdir(parents=True)
    (orphan / "2002.book.json").write_text(json.dumps({"meta": {"title": "Без текста"}}), encoding="utf-8")
    if with_catalog:
        FileBookStore(root).write_catalog()
    return root

