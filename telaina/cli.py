"""The `telaina` command.

    telaina talk                 talk to Aina through the microphone and headphones
    telaina probe "вопрос" ...   no microphone: Aina greets and answers typed lines; audio to a WAV
    telaina serve                answer incoming telephone calls through the modem (Raspberry Pi)
    telaina sync                 bring the books from Google Drive and rebuild the catalog
    telaina catalog              rebuild books/catalog.json from the books' book.json files
    telaina prompt               print the instructions Aina gets, catalog included
    telaina devices              list the audio devices

Exit codes: 0 success, 1 configuration or operational error, 2 usage.
"""
import argparse
import asyncio
import sys

from telaina.books import BookNotFound, FileBookStore
from telaina.config import ConfigError, load_settings, log, setup_logging
from telaina.prompt import build_instructions, catalog_line


def _device(value):
    return int(value) if value.isdigit() else value


def _parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--books", metavar="DIR", help="the book base (default: TELAINA_BOOKS_DIR or ./books)")
    common.add_argument("-v", "--verbose", action="store_true", help="debug log")
    session = argparse.ArgumentParser(add_help=False)
    session.add_argument("--voice", help="xAI voice: luna, ara, eve, ... (default: TELAINA_VOICE or luna)")
    session.add_argument("--rate", type=int, help="PCM sample rate, Hz (default: TELAINA_RATE or 16000)")
    session.add_argument("--speed", type=float, help="speech speed, 0.7-1.5 (default: TELAINA_SPEED or 1.2)")
    session.add_argument("--prompt-file", metavar="FILE", help="another prompt file for this run")

    parser = argparse.ArgumentParser(prog="telaina", description="Aina talks about books by voice.")
    sub = parser.add_subparsers(dest="command", required=True)
    talk = sub.add_parser("talk", parents=[common, session], help="talk through the microphone and headphones")
    talk.add_argument("--input-device", type=_device, metavar="ID", help="microphone: number or part of the name")
    talk.add_argument("--output-device", type=_device, metavar="ID", help="output: number or part of the name")
    probe = sub.add_parser("probe", parents=[common, session], help="typed lines instead of the microphone")
    probe.add_argument("lines", nargs="*", metavar="LINE", help="what the caller says, one turn each")
    probe.add_argument("--out", metavar="FILE.wav", default="recordings/probe.wav",
                       help="where Aina's audio goes (default: %(default)s)")
    sub.add_parser("serve", parents=[common, session], help="answer incoming telephone calls (modem)")
    sync = sub.add_parser("sync", parents=[common], help="bring the books from Google Drive")
    sync.add_argument("ids", nargs="*", metavar="BOOK_ID", help="only these books (default: all)")
    sync.add_argument("--dry-run", action="store_true", help="show what would be downloaded, write nothing")
    sub.add_parser("catalog", parents=[common], help="rebuild catalog.json from the books")
    sub.add_parser("prompt", parents=[common, session], help="print Aina's instructions")
    sub.add_parser("devices", parents=[common], help="list the audio devices")
    return parser


def _run(args):
    settings = load_settings(voice=getattr(args, "voice", None), rate=getattr(args, "rate", None),
                             speed=getattr(args, "speed", None),
                             books_dir=args.books, prompt_file=getattr(args, "prompt_file", None))
    if args.command == "devices":
        from telaina.audio import list_devices
        print(list_devices())
    elif args.command == "catalog":
        store = FileBookStore(settings.books_dir)
        books = store.write_catalog()
        for book in books:
            print(catalog_line(book))
        log.info("%d books in %s", len(books), store.root / "catalog.json")
    elif args.command == "sync":
        _sync(settings, args)
    elif args.command == "prompt":
        print(build_instructions(settings.prompt_file, FileBookStore(settings.books_dir).catalog()))
    elif args.command == "talk":
        from telaina.talk import talk
        asyncio.run(talk(settings, args.input_device, args.output_device))
    elif args.command == "serve":
        from telaina.phone import serve
        asyncio.run(serve(settings))
    elif args.command == "probe":
        from telaina.talk import probe
        asyncio.run(probe(settings, args.lines, args.out))


def _sync(settings, args):
    from telaina.sync import sync
    results, local_only = sync(settings.books_dir, args.ids, args.dry_run)
    total = 0
    for r in results:
        total += r["bytes"]
        if r["status"] == "incomplete":
            note = f"skipped: no {', '.join(r['lacking'])} on Drive"
        elif r["status"] == "updated":
            note = f"{'would download' if args.dry_run else 'downloaded'} {', '.join(r['downloaded'])}"
        else:
            note = "up to date"
        if r.get("no_card"):
            note += "; no card.md on Drive"
        print(f"{r['shelf']}/{r['id']}: {note}")
    for book_id in local_only:
        print(f"{book_id}: here but not on Drive, left as it is")
    counts = {s: sum(1 for r in results if r["status"] == s) for s in ("updated", "current", "incomplete")}
    log.info("%d updated, %d up to date, %d skipped; %.1f MB%s", counts["updated"], counts["current"],
             counts["incomplete"], total / 1e6, " to download" if args.dry_run else "")


def main(argv=None):
    args = _parser().parse_args(argv)
    setup_logging(args.verbose)
    try:
        _run(args)
    except KeyboardInterrupt:
        print(file=sys.stderr)
    except (ConfigError, BookNotFound) as e:
        log.error("%s", e)
        return 1
    except Exception as e:
        log.error("%s: %s", type(e).__name__, e)
        if args.verbose:
            raise
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
