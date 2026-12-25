"""The book base Aina talks from.

`BookStore` is the whole contract the conversation depends on: the catalog, a book's card, a search
in its text and a passage by line numbers. `FileBookStore` keeps everything on the file system, in
the Bookworm layout:

    <root>/catalog.json
    <root>/<shelf>/<id>/<id>.txt        the full text; line numbers everywhere refer to this file
    <root>/<shelf>/<id>/<id>.card.md    the map of the book
    <root>/<shelf>/<id>/<id>.book.json  what Bookworm's reader extracted; the catalog is built from it

Another store (Postgres, a vector base) only has to offer the same four operations.
"""
import json
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

CATALOG_FILE = "catalog.json"
READ_MAX_LINES = 60
READ_MAX_CHARS = 8000
SNIPPET_CHARS = 400
# Too common to tell one passage from another
STOP_WORDS = frozenset("""
    что как это эта этот эти того этого где когда почему зачем или для его она они оно был была было были
    есть нет при про над под без все всё всех кто чем там тут тоже уже еще ещё если бы же ли не ни на по
    из за от до об так вот его ему ей их им мне меня тебя тебе нас вас был такой какой который которая
    the and for with that this was what who how why
""".split())


class BookNotFound(Exception):
    """No such book in the base, or the book has no such file."""


@dataclass(frozen=True)
class Book:
    id: str
    title: str
    authors: list
    kind: str  # "fiction", "nonfiction" or ""
    about: str
    shelf: str
    dir: str  # the book's folder, relative to the store root


class BookStore(Protocol):
    def catalog(self) -> list[Book]: ...

    def card(self, book_id: str) -> str: ...

    def search(self, book_id: str, query: str, limit: int = 8) -> dict: ...

    def read(self, book_id: str, from_line: int, to_line: int) -> dict: ...


def _norm(text):
    return text.lower().replace("ё", "е")


def _stems(query):
    """Crude Russian stemming: drop the ending, so «апельсина» finds «апельсин» and «апельсинов»."""
    stems = []
    for word in re.findall(r"[a-zа-я0-9]+", _norm(query)):
        if len(word) < 3 or word in STOP_WORDS:
            continue
        stem = word[:-2] if len(word) > 5 else word[:-1] if len(word) > 3 else word
        if stem not in stems:
            stems.append(stem)
    return stems


def _snippet(line, position):
    if len(line) <= SNIPPET_CHARS:
        return line
    start = max(0, position - SNIPPET_CHARS // 3)
    end = min(len(line), start + SNIPPET_CHARS)
    return ("…" if start else "") + line[start:end].strip() + ("…" if end < len(line) else "")


class FileBookStore:
    def __init__(self, root):
        self.root = Path(root)
        self._books = None
        self._lines = {}

    # --- catalog ------------------------------------------------------------

    def build_catalog(self):
        """Scan the folder for <id>.book.json files and describe each book that also has a text."""
        books = []
        for path in sorted(self.root.glob("**/*.book.json")):
            book_id = path.name.removesuffix(".book.json")
            if not (path.parent / f"{book_id}.txt").is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            meta = data.get("meta") or {}
            rel = path.parent.relative_to(self.root)
            books.append(Book(
                id=book_id,
                title=str(meta.get("title") or data.get("title_short") or book_id),
                authors=[str(a) for a in meta.get("authors") or []],
                kind=str(data.get("kind") or ""),
                about=" ".join(str(data.get("about") or "").split()),
                shelf=rel.parts[0] if len(rel.parts) > 1 else "",
                dir=rel.as_posix(),
            ))
        return books

    def write_catalog(self):
        books = self.build_catalog()
        path = self.root / CATALOG_FILE
        path.write_text(json.dumps({"books": [asdict(b) for b in books]}, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        self._books = None
        return books

    def catalog(self):
        if self._books is None:
            path = self.root / CATALOG_FILE
            if not path.is_file():
                raise BookNotFound(f"no {CATALOG_FILE} in {self.root}; build it with `telaina catalog`")
            data = json.loads(path.read_text(encoding="utf-8"))
            self._books = [Book(**item) for item in data["books"]]
        return self._books

    def _book(self, book_id):
        book_id = str(book_id).strip()
        for book in self.catalog():
            if book.id == book_id:
                return book
        raise BookNotFound(f"no book {book_id} in the catalog")

    def _file(self, book_id, suffix):
        book = self._book(book_id)
        path = self.root / book.dir / f"{book.id}.{suffix}"
        if not path.is_file():
            raise BookNotFound(f"book {book.id} has no {suffix} file")
        return path

    # --- one book -----------------------------------------------------------

    def card(self, book_id):
        return self._file(book_id, "card.md").read_text(encoding="utf-8")

    def _text(self, book_id):
        """The book's lines and their normalized copies, read once per process."""
        key = str(book_id).strip()
        if key not in self._lines:
            lines = self._file(key, "txt").read_text(encoding="utf-8").splitlines()
            self._lines[key] = (lines, [_norm(line) for line in lines])
        return self._lines[key]

    def search(self, book_id, query, limit=8):
        """Lines that hold the most query words, best first; each with its line number."""
        lines, normed = self._text(book_id)
        stems = _stems(query)
        if not stems:
            return {"query": query, "matches": 0, "hits": [], "note": "the query has no words to search for"}
        patterns = [re.compile(r"\b" + re.escape(stem)) for stem in stems]
        phrase = " ".join(_norm(query).split())
        rows = []  # (line index, [position of each stem or None])
        for index, line in enumerate(normed):
            positions = [m.start() if (m := pattern.search(line)) else None for pattern in patterns]
            if any(p is not None for p in positions):
                rows.append((index, positions))
        # A rare word says more about the place than a frequent one (a hero's name is on every page).
        counts = [sum(1 for _, positions in rows if positions[i] is not None) for i in range(len(stems))]
        weights = [math.log(1 + len(lines) / count) if count else 0.0 for count in counts]
        found = []
        for index, positions in rows:
            hit = [i for i, p in enumerate(positions) if p is not None]
            score = sum(weights[i] for i in hit)
            if len(stems) > 1 and phrase in normed[index]:
                score *= 2
            # among equal lines the shorter one is the more exact place
            found.append((-score, len(lines[index]), index, len(hit), min(positions[i] for i in hit)))
        found.sort()
        hits, taken = [], []
        for _, _, index, words, first in found:
            if any(abs(index - other) <= 1 for other in taken):
                continue
            taken.append(index)
            hits.append({"line": index + 1, "words": words, "text": _snippet(lines[index], first)})
            if len(hits) >= limit:
                break
        return {"query": query, "matches": len(found), "words_searched": len(stems), "hits": hits}

    def read(self, book_id, from_line, to_line):
        """Lines from_line..to_line (1-based, inclusive), cut at the passage limits."""
        lines, _ = self._text(book_id)
        total = len(lines)
        start = min(max(int(from_line), 1), total)
        end = min(max(int(to_line), start), total, start + READ_MAX_LINES - 1)
        out, size, last = [], 0, start - 1
        for number in range(start, end + 1):
            line = lines[number - 1]
            if out and size + len(line) > READ_MAX_CHARS:
                break
            out.append(f"{number}: {line[:READ_MAX_CHARS]}")
            size += len(line)
            last = number
        result = {"from_line": start, "to_line": last, "total_lines": total, "text": "\n".join(out)}
        if last < int(to_line) and last < total:
            result["note"] = f"cut at the passage limit; continue from line {last + 1}"
        return result
