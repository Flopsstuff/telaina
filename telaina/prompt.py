"""Aina's instructions: the prompt file as it is, with the catalog put in place of {catalog}.

The prompt file holds nothing but the prompt, and it does not change when books are added: the
list of books comes from the store's catalog at the start of every conversation. The real prompt
(prompts/aina-phone.md) is a local file outside git; prompts/aina-phone.example.md is its example.
"""
from pathlib import Path

from telaina.config import ConfigError

PLACEHOLDER = "{catalog}"
KINDS = {"fiction": "художественная", "nonfiction": "нон-фикшн"}


def catalog_line(book):
    parts = [book.id, f"«{book.title}»" + (f" — {', '.join(book.authors)}" if book.authors else "")]
    if book.kind:
        parts.append(KINDS.get(book.kind, book.kind))
    if book.about:
        parts.append(book.about)
    return "- " + " · ".join(parts)


def render_catalog(books):
    if not books:
        return "(пока нет ни одной книги)"
    return "\n".join(catalog_line(book) for book in books)


def build_instructions(prompt_file, books):
    path = Path(prompt_file)
    if not path.is_file():
        raise ConfigError(f"no prompt file at {path}; start from a copy of prompts/aina-phone.example.md")
    text = path.read_text(encoding="utf-8").strip()
    if PLACEHOLDER not in text:
        raise ConfigError(f"the prompt file has no {PLACEHOLDER} placeholder")
    return text.replace(PLACEHOLDER, render_catalog(books))
