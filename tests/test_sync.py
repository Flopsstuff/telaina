import json
import tempfile
import unittest
from pathlib import Path

from telaina.books import FileBookStore
from telaina.config import ConfigError
from telaina.sync import FOLDER, sync

TIME = "2026-12-20T15:11:35.160Z"


class FakeDrive:
    """Folders and files in memory, with the two operations the sync uses."""

    def __init__(self):
        self.folders = {"root": []}
        self.content = {}
        self.downloads = []

    def folder(self, parent, name, art_id=None):
        folder_id = f"{parent}/{name}"
        self.folders[folder_id] = []
        self.folders[parent].append({"id": folder_id, "name": name, "mimeType": FOLDER,
                                     "appProperties": {"art_id": art_id} if art_id else {}})
        return folder_id

    def file(self, folder_id, name, data, modified=TIME):
        file_id = f"{folder_id}/{name}"
        self.content[file_id] = data
        self.folders[folder_id] = [f for f in self.folders[folder_id] if f["name"] != name]
        self.folders[folder_id].append({"id": file_id, "name": name, "mimeType": "text/plain",
                                        "size": str(len(data)), "modifiedTime": modified})

    def book(self, shelf, book_id, folder_name=None, files=("txt", "card.md", "book.json")):
        shelf_id = f"root/{shelf}" if f"root/{shelf}" in self.folders else self.folder("root", shelf)
        folder_id = self.folder(shelf_id, folder_name or book_id, book_id)
        data = {"txt": b"Title\nAuthor\nText\n", "card.md": b"# Card\n",
                "book.json": json.dumps({"kind": "fiction", "about": "A book.",
                                         "meta": {"title": f"Book {book_id}", "authors": ["A. Author"]}}).encode()}
        for suffix in files:
            self.file(folder_id, f"{book_id}.{suffix}", data[suffix])
        self.file(folder_id, f"{book_id}.video.mp4", b"x" * 1000)  # Aina does not need it
        return folder_id

    def list(self, folder_id):
        return list(self.folders[folder_id])

    def download(self, file_id, path):
        self.downloads.append(file_id.rsplit("/", 1)[1])
        Path(path).write_bytes(self.content[file_id])
        return len(self.content[file_id])


class SyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "books"
        self.drive = FakeDrive()
        self.drive.folder("root", "authors")
        self.drive.file("root", "shelves.json", b"{}")
        self.drive.book("Fiction", "1001")
        self.drive.book("Psychology", "2002", folder_name="renamed by hand")

    def run_sync(self, **options):
        return sync(self.root, drive=self.drive, root_id="root", **options)

    def test_brings_the_three_files_of_every_book_and_builds_the_catalog(self):
        results, local_only = self.run_sync()
        self.assertEqual([(r["shelf"], r["id"], r["status"]) for r in results],
                         [("Fiction", "1001", "updated"), ("Psychology", "2002", "updated")])
        self.assertEqual(local_only, [])
        self.assertEqual(sorted(p.name for p in (self.root / "Psychology" / "2002").iterdir()),
                         ["2002.book.json", "2002.card.md", "2002.txt"])
        self.assertEqual([b.id for b in FileBookStore(self.root).catalog()], ["1001", "2002"])
        self.assertNotIn("1001.video.mp4", self.drive.downloads)

    def test_second_run_downloads_only_what_changed_on_drive(self):
        self.run_sync()
        self.drive.downloads.clear()
        results, _ = self.run_sync()
        self.assertEqual(self.drive.downloads, [])
        self.assertEqual({r["status"] for r in results}, {"current"})
        self.drive.file("root/Fiction/1001", "1001.card.md", b"# A new card\n", "2026-12-21T10:00:00.000Z")
        results, _ = self.run_sync()
        self.assertEqual(self.drive.downloads, ["1001.card.md"])
        self.assertEqual((self.root / "Fiction" / "1001" / "1001.card.md").read_bytes(), b"# A new card\n")

    def test_dry_run_writes_nothing(self):
        results, _ = self.run_sync(dry_run=True)
        self.assertEqual({r["status"] for r in results}, {"updated"})
        self.assertFalse(self.root.exists())

    def test_book_without_a_text_is_skipped_and_one_without_a_card_is_noted(self):
        self.drive.book("Fiction", "3003", files=("card.md", "book.json"))
        self.drive.book("Fiction", "4004", files=("txt", "book.json"))
        by_id = {r["id"]: r for r in self.run_sync()[0]}
        self.assertEqual((by_id["3003"]["status"], by_id["3003"]["lacking"]), ("incomplete", ["txt"]))
        self.assertFalse((self.root / "Fiction" / "3003").exists())
        self.assertTrue(by_id["4004"]["no_card"])
        self.assertIn("4004", [b.id for b in FileBookStore(self.root).catalog()])

    def test_only_some_books_and_an_unknown_id(self):
        results, _ = self.run_sync(only=["2002"])
        self.assertEqual([r["id"] for r in results], ["2002"])
        self.assertFalse((self.root / "Fiction").exists())
        with self.assertRaises(ConfigError):
            self.run_sync(only=["9"])

    def test_book_moved_to_another_shelf_and_a_book_gone_from_drive(self):
        self.run_sync()
        self.drive.folders["root/Fiction"] = []          # 1001 leaves Fiction ...
        self.drive.book("Psychology", "1001")            # ... for Psychology
        (self.root / "Misc" / "7007").mkdir(parents=True)  # was synced once, no longer on Drive
        _, local_only = self.run_sync()
        self.assertFalse((self.root / "Fiction" / "1001").exists())
        self.assertTrue((self.root / "Psychology" / "1001" / "1001.txt").is_file())
        self.assertEqual(local_only, ["7007"])
        self.assertEqual([b.dir for b in FileBookStore(self.root).catalog()], ["Psychology/1001", "Psychology/2002"])


if __name__ == "__main__":
    unittest.main()
