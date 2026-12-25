import json
import unittest

from telaina.books import BookNotFound, FileBookStore
from telaina.prompt import build_instructions, render_catalog
from telaina.config import ConfigError
from telaina.tools import Toolbox, schemas
from tests.helpers import BOOK_ID, LINES, make_books


class CatalogTest(unittest.TestCase):
    def test_built_from_book_json_and_only_for_books_with_a_text(self):
        root = make_books(self, with_catalog=False)
        store = FileBookStore(root)
        with self.assertRaises(BookNotFound):
            store.catalog()
        books = store.write_catalog()
        self.assertEqual([b.id for b in books], [BOOK_ID])
        book = FileBookStore(root).catalog()[0]
        self.assertEqual((book.title, book.authors, book.kind, book.shelf, book.dir),
                         ("Сказка о щуке", ["Иван Тестов"], "fiction", "Fiction", f"Fiction/{BOOK_ID}"))
        self.assertEqual(book.about, "Сказка о мельнике и щуке.")

    def test_catalog_line_in_the_prompt(self):
        store = FileBookStore(make_books(self))
        self.assertEqual(render_catalog(store.catalog()),
                         f"- {BOOK_ID} · «Сказка о щуке» — Иван Тестов · художественная · Сказка о мельнике и щуке.")
        self.assertIn("нет ни одной", render_catalog([]))

    def test_prompt_file_is_used_whole(self):
        root = make_books(self)
        prompt = root / "prompt.md"
        prompt.write_text("Ты — Аина.\n\n{catalog}\n\nКонец.\n", encoding="utf-8")
        text = build_instructions(prompt, FileBookStore(root).catalog())
        self.assertTrue(text.startswith("Ты — Аина.\n\n- 1001 · «Сказка о щуке»"))
        self.assertTrue(text.endswith("Конец."))
        prompt.write_text("Без места для каталога", encoding="utf-8")
        with self.assertRaises(ConfigError):
            build_instructions(prompt, [])


class BookTest(unittest.TestCase):
    def setUp(self):
        self.store = FileBookStore(make_books(self))

    def test_search_finds_word_forms_and_ranks_the_rare_word_first(self):
        result = self.store.search(BOOK_ID, "щука апельсин")
        self.assertEqual(result["hits"][0]["line"], 9)  # the only line with both words
        self.assertEqual(result["hits"][0]["words"], 2)
        self.assertEqual(self.store.search(BOOK_ID, "мельницей")["hits"][0]["line"], 5)
        self.assertEqual(self.store.search(BOOK_ID, "ёлка")["matches"], 0)
        self.assertEqual(self.store.search(BOOK_ID, "и не")["hits"], [])

    def test_read_is_inclusive_and_clamped(self):
        result = self.store.read(BOOK_ID, 4, 5)
        self.assertEqual(result["text"], f"4: {LINES[3]}\n5: {LINES[4]}")
        result = self.store.read(BOOK_ID, 9, 500)
        self.assertEqual((result["from_line"], result["to_line"], result["total_lines"]), (9, 10, 10))
        self.assertNotIn("note", result)
        self.assertEqual(self.store.read(BOOK_ID, -5, 1)["text"], f"1: {LINES[0]}")

    def test_unknown_book(self):
        for run in (lambda: self.store.card("9"), lambda: self.store.search("9", "щука"),
                    lambda: self.store.read("9", 1, 2)):
            with self.assertRaises(BookNotFound):
                run()


class ToolboxTest(unittest.TestCase):
    def setUp(self):
        self.tools = Toolbox(FileBookStore(make_books(self)))

    def test_every_function_has_a_schema(self):
        names = [tool["name"] for tool in schemas()]
        self.assertEqual(names, ["open_book", "search_book", "read_book", "end_call"])
        for tool in schemas():
            self.assertEqual(tool["type"], "function")
            self.assertEqual(tool["parameters"]["type"], "object")

    def test_calls(self):
        self.assertIn("## Разделы", json.loads(self.tools.call("open_book", '{"book_id": 1001}'))["card"])
        found = json.loads(self.tools.call("search_book", '{"book_id": "1001", "query": "колесо"}'))
        self.assertEqual(found["hits"][0]["line"], 7)
        read = json.loads(self.tools.call("read_book", '{"book_id": "1001", "from_line": 1, "to_line": 2}'))
        self.assertEqual(read["to_line"], 2)
        self.assertEqual(json.loads(self.tools.call("end_call", "")), {"ok": True})

    def test_failures_are_results_not_exceptions(self):
        for name, arguments in (("open_book", '{"book_id": "9"}'), ("read_book", '{"book_id": "1001"}'),
                                ("search_book", "not json"), ("fly", "{}"), ("open_book", "[]")):
            self.assertIn("error", json.loads(self.tools.call(name, arguments)), (name, arguments))


if __name__ == "__main__":
    unittest.main()
