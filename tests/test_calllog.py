import tempfile
import unittest
from pathlib import Path

from telaina import calllog
from telaina.books import Book

CATALOG = [Book("145023", "Превращение", ["Франц Кафка"], "fiction", "", "Fiction", "Fiction/145023")]
RECORD = {
    "number": "+48000000200", "started_at": "2026-12-25T14:22:20+0100", "answered": True,
    "audio": "relay", "rate": 16000, "voice": "luna", "end_reason": "aina_goodbye", "duration_s": 95.4,
    "transcript": [
        {"t": 0.81, "role": "aina", "text": "Привет! Это Аина. О какой книге поговорим?"},
        {"t": 7.2, "role": "user", "text": "В какое насекомое превращается герой?"},
        {"t": 8.0, "role": "aina", "text": "Секунду, загляну в книгу."},
        {"t": 8.4, "role": "tool", "name": "search_book",
         "arguments": '{"book_id":"145023","query":"насекомое жук"}', "chars": 3137, "ms": 15},
        {"t": 71.0, "role": "aina", "text": "Кафка его не называет: в книге это «страшное насекомое»."},
    ],
}


class CallLogTest(unittest.TestCase):
    def test_file_of_a_call_has_the_header_and_the_whole_dialogue(self):
        text = calllog.render(RECORD, CATALOG)
        self.assertTrue(text.startswith("# Звонок 2026-12-25 14:22\n"))
        for line in ("- Номер: +48000000200", "- Длительность: 1:35",
                     "- Завершение: Аина попрощалась и положила трубку", "- Звук: relay, 16000 Гц",
                     "- Книги: 145023 «Превращение»",
                     "[0:00] Аина: Привет! Это Аина. О какой книге поговорим?",
                     "[0:07] Звонящий: В какое насекомое превращается герой?",
                     "[0:08]     → search_book(145023, «насекомое жук») · 3137 знаков · 15 мс",
                     "[1:11] Аина: Кафка его не называет: в книге это «страшное насекомое»."):
            self.assertIn(line + "\n", text)

    def test_every_call_is_a_line_of_the_index_and_an_answered_one_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = calllog.write(tmp, RECORD, CATALOG)
            self.assertEqual(path.name, "2026-12-25_14-22-20_200.md")
            self.assertIsNone(calllog.write(tmp, calllog.missed("", "not_allowed")))
            lines = (Path(tmp) / "calls.log").read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0].split("\t"), ["2026-12-25 14:22:20", "+48000000200", "1:35", "aina_goodbye",
                                                    "relay", "145023 Превращение", "2026-12-25_14-22-20_200.md"])
            self.assertEqual(lines[1].split("\t")[1:], ["hidden", "0:00", "not_allowed", "-", "-", "-"])
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["2026-12-25_14-22-20_200.md", "calls.log"])

    def test_hidden_number_and_a_call_without_a_dialogue(self):
        record = {**RECORD, "number": "", "transcript": []}
        self.assertEqual(calllog.file_stem(record), "2026-12-25_14-22-20_hidden")
        text = calllog.render(record)
        self.assertIn("- Номер: скрыт\n", text)
        self.assertIn("- Книги: —\n", text)
        self.assertIn("(разговора не было)", text)


if __name__ == "__main__":
    unittest.main()
