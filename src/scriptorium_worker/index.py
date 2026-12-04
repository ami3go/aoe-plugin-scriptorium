"""Obsidian-compatible Markdown indexing helpers.

The index never rewrites note bodies. It reads plain Markdown and frontmatter
through the vault API, resolving links deterministically without changing files.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from .vault import Note, Vault, VaultError

_WIKILINK = re.compile(r"(?<!!)\[\[([^\]|#]+)(?:#[^|\]]*)?(?:\|([^\]]+))?\]\]")
_INLINE_TAG = re.compile(r"(?<![\w/])#([A-Za-z0-9][A-Za-z0-9_/-]*)")


@dataclass(frozen=True, slots=True)
class WikiLink:
    target: str
    alias: str | None = None


@dataclass(frozen=True, slots=True)
class IndexedNote:
    path: str
    note: Note
    tags: frozenset[str]
    links: tuple[WikiLink, ...]


def extract_wikilinks(markdown: str) -> tuple[WikiLink, ...]:
    """Extract Obsidian-style links, retaining unresolved targets and aliases."""
    return tuple(
        WikiLink(target=match.group(1).strip(), alias=(match.group(2) or None))
        for match in _WIKILINK.finditer(markdown)
    )


def extract_tags(note: Note) -> frozenset[str]:
    """Combine YAML tags and inline Markdown tags without altering source text."""
    tags: set[str] = set()
    raw = note.metadata.get("tags", [])
    if isinstance(raw, list):
        tags.update(
            value.strip().lstrip("#").casefold()
            for value in raw
            if isinstance(value, str) and value.strip()
        )
    tags.update(match.group(1).casefold() for match in _INLINE_TAG.finditer(note.body))
    return frozenset(tags)


class NoteIndex:
    """A read-only index over a vault snapshot."""

    def __init__(self, notes: Iterable[IndexedNote]) -> None:
        self.notes = tuple(sorted(notes, key=lambda item: item.path.casefold()))

    @classmethod
    def build(cls, vault: Vault) -> NoteIndex:
        indexed: list[IndexedNote] = []
        for path in vault.list_markdown():
            try:
                note = vault.read_note(path)
            except VaultError:
                # A malformed note remains untouched and is not indexed.
                continue
            indexed.append(
                IndexedNote(
                    path=path,
                    note=note,
                    tags=extract_tags(note),
                    links=extract_wikilinks(note.body),
                )
            )
        return cls(indexed)

    def search(self, query: str = "", *, tag: str | None = None) -> list[IndexedNote]:
        needle = query.strip().casefold()
        wanted_tag = tag.strip().lstrip("#").casefold() if tag else None
        return [
            item
            for item in self.notes
            if (not needle or needle in item.note.title.casefold()
                or needle in item.note.body.casefold()
                or needle in item.path.casefold())
            and (wanted_tag is None or wanted_tag in item.tags)
        ]

    def resolve_wikilink(self, target: str) -> tuple[str, list[str]]:
        """Return (resolved|unresolved|ambiguous, candidate vault paths)."""
        normalized = target.strip().casefold()
        if not normalized:
            return "unresolved", []
        candidates = [
            item.path
            for item in self.notes
            if item.note.title.casefold() == normalized
            or item.path.rsplit("/", 1)[-1].rsplit(".", 1)[0].casefold() == normalized
        ]
        if not candidates:
            return "unresolved", []
        if len(candidates) > 1:
            return "ambiguous", candidates
        return "resolved", candidates


def validate_asset_link(value: str) -> str:
    """Validate a portable vault-relative attachment URL under assets/."""
    if (
        not isinstance(value, str)
        or not value.startswith("assets/")
        or value.startswith("/")
        or "\\" in value
        or "\x00" in value
        or "://" in value
        or "%" in value
        or "#" in value
        or "?" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ValueError("Attachment links must be relative paths below assets/")
    return value
