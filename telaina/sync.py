"""Bring the book base from Google Drive to this machine: `telaina sync`.

The books live in Bookworm's Drive folder: <root>/<shelf>/<book folder>/<id>.txt, <id>.card.md,
<id>.book.json and many files Aina does not need (covers, videos). Drive is reached through
Bookworm's n8n webhook "Tool: Google Drive", so this machine needs no Google account: only the
webhook URL, its token and the id of the root folder. Only `list` and `download` are used.

A file is downloaded when it is missing here or differs from Drive in size or modification time
(the local file gets Drive's modification time). Nothing is deleted: a book that is gone from Drive
stays here and is reported. The catalog is rebuilt at the end.
"""
import json
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from telaina.books import FileBookStore
from telaina.config import ConfigError, load_env, log

FOLDER = "application/vnd.google-apps.folder"
WANTED = ("txt", "card.md", "book.json")  # of each book; the first and the last are required
REQUIRED = ("txt", "book.json")
WORKERS = 4
# A listing takes about a second. Now and then n8n's own request to Google hangs for its full 60 s
# and the webhook answers 500; a short timeout here and a retry get past it sooner.
LIST_TIMEOUT = 30
DOWNLOAD_TIMEOUT = 300
RETRY_PAUSES = (2, 5)  # seconds before the second and the third attempt


class Drive:
    def __init__(self, url, token):
        self.url, self.token = url, token

    def _open(self, payload, timeout):
        request = urllib.request.Request(
            self.url, data=json.dumps(payload).encode(), method="POST",
            # Cloudflare in front of n8n rejects the default Python-urllib agent (error 1010).
            headers={"Content-Type": "application/json", "X-Drive-Token": self.token,
                     "User-Agent": "telaina-sync/1.0"})
        for attempt, pause in enumerate(RETRY_PAUSES + (None,)):
            try:
                return urllib.request.urlopen(request, timeout=timeout)
            except urllib.error.HTTPError as e:
                # a wrong token or address will not get better; a busy or restarting n8n will
                if e.code not in (429, 500, 502, 503, 504) or pause is None:
                    raise ConfigError(f"Drive webhook answered HTTP {e.code} to {payload['op']}") from None
                reason = f"HTTP {e.code}"
            except (urllib.error.URLError, TimeoutError) as e:
                reason = getattr(e, "reason", e)
                if pause is None:
                    raise ConfigError(f"Drive webhook cannot be reached: {reason}") from None
            log.warning("Drive %s failed (%s), attempt %d; retrying in %ds", payload["op"], reason, attempt + 1, pause)
            time.sleep(pause)

    def list(self, folder_id):
        with self._open({"op": "list", "folderId": folder_id}, LIST_TIMEOUT) as response:
            result = json.loads(response.read() or b"{}")
        if not result.get("ok"):
            raise ConfigError(f"Drive could not list a folder: {result.get('error')}")
        return result["data"].get("files", [])

    def download(self, file_id, path):
        """Write the file's bytes to `path` through a temporary file, so a broken download leaves nothing."""
        tmp = path.with_name(path.name + ".part")
        try:
            with self._open({"op": "download", "fileId": file_id}, DOWNLOAD_TIMEOUT) as response, open(tmp, "wb") as out:
                size = 0
                while chunk := response.read(1 << 20):
                    out.write(chunk)
                    size += len(chunk)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return size


def drive_from_env():
    load_env()
    values = {name: os.environ.get(name, "").strip()
              for name in ("TELAINA_DRIVE_URL", "TELAINA_DRIVE_TOKEN", "TELAINA_DRIVE_FOLDER")}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError(f"{', '.join(missing)} not set (environment or .env file)")
    return Drive(values["TELAINA_DRIVE_URL"], values["TELAINA_DRIVE_TOKEN"]), values["TELAINA_DRIVE_FOLDER"]


def _mtime(file):
    return datetime.fromisoformat(file["modifiedTime"].replace("Z", "+00:00")).timestamp()


def _fresh(path, file):
    """True if the local file is the Drive file: same size, same modification time."""
    if not path.is_file():
        return False
    stat = path.stat()
    return stat.st_size == int(file.get("size") or -1) and abs(stat.st_mtime - _mtime(file)) < 2


def find_books(drive, root_id):
    """Every book folder on Drive: [{"id", "shelf", "folder_id"}], by shelf and id."""
    shelves = [f for f in drive.list(root_id) if f.get("mimeType") == FOLDER]
    with ThreadPoolExecutor(WORKERS) as pool:
        listings = list(pool.map(lambda shelf: drive.list(shelf["id"]), shelves))
    books = []
    for shelf, files in zip(shelves, listings):
        for f in files:
            book_id = (f.get("appProperties") or {}).get("art_id")
            if f.get("mimeType") == FOLDER and book_id:
                books.append({"id": str(book_id), "shelf": shelf["name"], "folder_id": f["id"]})
    return sorted(books, key=lambda b: (b["shelf"], int(b["id"]) if b["id"].isdigit() else 0))


def sync_book(drive, root, book, dry_run=False):
    """Bring one book's files; returns what happened to it."""
    book_id, target = book["id"], Path(root) / book["shelf"] / book["id"]
    on_drive = {f["name"]: f for f in drive.list(book["folder_id"])}
    files = {suffix: on_drive.get(f"{book_id}.{suffix}") for suffix in WANTED}
    lacking = [suffix for suffix in REQUIRED if not files[suffix]]
    if lacking:
        return {**book, "status": "incomplete", "lacking": lacking, "downloaded": [], "bytes": 0}
    # the book was moved to another shelf on Drive: move it here too, instead of keeping two copies
    for other in Path(root).glob(f"*/{book_id}"):
        if other.is_dir() and other != target and not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            other.rename(target)
    downloaded, size = [], 0
    for suffix, file in files.items():
        if not file:
            continue
        path = target / f"{book_id}.{suffix}"
        if _fresh(path, file):
            continue
        downloaded.append(suffix)
        if dry_run:
            size += int(file.get("size") or 0)
            continue
        target.mkdir(parents=True, exist_ok=True)
        size += drive.download(file["id"], path)
        os.utime(path, (_mtime(file), _mtime(file)))
    return {**book, "status": "updated" if downloaded else "current", "downloaded": downloaded, "bytes": size,
            "no_card": not files["card.md"]}


def sync(root, only=(), dry_run=False, drive=None, root_id=None):
    """Sync the whole base (or the books in `only`) and rebuild the catalog. Returns the per-book results."""
    if drive is None:
        drive, root_id = drive_from_env()
    root = Path(root)
    books = find_books(drive, root_id)
    on_drive = {book["id"] for book in books}
    if only:
        unknown = sorted(set(map(str, only)) - on_drive)
        if unknown:
            raise ConfigError(f"no such book on Drive: {', '.join(unknown)}")
        books = [book for book in books if book["id"] in set(map(str, only))]
    log.info("%d books on Drive%s", len(books), " (dry run: nothing is written)" if dry_run else "")
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda book: sync_book(drive, root, book, dry_run), books))
    local_only = sorted(path.name for path in root.glob("*/*") if path.is_dir() and path.name not in on_drive)
    if not dry_run:
        root.mkdir(parents=True, exist_ok=True)
        FileBookStore(root).write_catalog()
    return results, local_only
