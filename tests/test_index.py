from __future__ import annotations

from pathlib import Path

import pytest

from scriptorium_worker.index import NoteIndex, extract_tags, extract_wikilinks, validate_asset_link
from scriptorium_worker.vault import Note, Vault


def test_frontmatter_and_inline_tags_are_indexed() -> None:
    note = Note.create("Bench notes", "Measure #hardware and #lab/power.", tags=["Lab"])
    assert extract_tags(note) == {"lab", "hardware", "lab/power"}


def test_wikilinks_preserve_aliases_and_ignore_embedded_images() -> None:
    links = extract_wikilinks("See [[Power Supply|PSU]] and ![[image.png]] plus [[Missing]].")
    assert [(item.target, item.alias) for item in links] == [
        ("Power Supply", "PSU"),
        ("Missing", None),
    ]


def test_index_search_and_duplicate_link_resolution(tmp_path: Path) -> None:
    with Vault(tmp_path / "vault") as vault:
        first = Note.create("Power Supply", "A #lab note.", tags=["hardware"])
        second = Note.create("Power Supply", "Another copy.")
        other = Note.create("Contactor", "Related to [[Power Supply]].")
        p1 = vault.create_note(first, folder="lab")
        vault.create_note(second, folder="archive")
        vault.create_note(other, folder="lab")
        index = NoteIndex.build(vault)

        assert [item.path for item in index.search("related")] == [
            next(item.path for item in index.notes if item.note.title == "Contactor")
        ]
        assert len(index.search(tag="hardware")) == 1
        status, paths = index.resolve_wikilink("Power Supply")
        assert status == "ambiguous"
        assert set(paths) == {p1, next(p for p in paths if p != p1)}


def test_wikilink_unresolved_target_is_preserved(tmp_path: Path) -> None:
    with Vault(tmp_path / "vault") as vault:
        note = Note.create("Links", "See [[Not Yet Created]].")
        vault.create_note(note)
        index = NoteIndex.build(vault)
        assert index.resolve_wikilink("Not Yet Created") == ("unresolved", [])


@pytest.mark.parametrize(
    "value",
    [
        "../secret.png",
        "/tmp/file.png",
        "assets/../secret.png",
        "assets\\\\x.png",
        "https://x/y",
        "assets/%2e%2e/secret.png",
        "assets/file.png#fragment",
    ],
)
def test_attachment_link_rejects_unsafe_paths(value: str) -> None:
    with pytest.raises(ValueError):
        validate_asset_link(value)


def test_attachment_link_accepts_portable_relative_path() -> None:
    assert validate_asset_link("assets/diagrams/schematic.png") == "assets/diagrams/schematic.png"



def test_frontmatter_unknown_fields_and_task_checkboxes_round_trip(tmp_path: Path) -> None:
    raw = """---
id: stable-id
title: Compatibility
tags:
  - obsidian
custom:
  nested: true
  list:
    - one
    - two
---
- [ ] pending task
- [x] completed task
See [[Another Note|alias]].
"""
    note = Note.from_markdown(raw)
    with Vault(tmp_path / "vault") as vault:
        path = vault.create_note(note)
        saved = vault.read_note(path)

    reparsed = Note.from_markdown(saved.to_markdown())
    assert reparsed.metadata["custom"] == {
        "nested": True,
        "list": ["one", "two"],
    }
    assert "- [ ] pending task" in reparsed.body
    assert "- [x] completed task" in reparsed.body
    assert "[[Another Note|alias]]" in reparsed.body


def test_malformed_frontmatter_is_not_indexed_or_rewritten(tmp_path: Path) -> None:
    with Vault(tmp_path / "vault") as vault:
        vault.create_text("broken.md", "---\nid: [unterminated\n---\nbody")
        vault.create_note(Note.create("Healthy", "Keep this note."))
        index = NoteIndex.build(vault)

        assert [item.note.title for item in index.notes] == ["Healthy"]
        assert vault.read_text("broken.md") == "---\nid: [unterminated\n---\nbody"
