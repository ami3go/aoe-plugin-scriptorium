from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from scriptorium_worker.vault import (
    InvalidVaultPath,
    Note,
    Vault,
    VaultConflict,
    VaultError,
    VaultFormatError,
    VaultNotFound,
    VaultSecurityError,
)


@pytest.fixture
def vault(tmp_path: Path):
    with Vault(tmp_path / "notes") as instance:
        yield instance


def test_note_frontmatter_round_trip_preserves_markdown_body() -> None:
    note = Note.create(
        "A title with spaces",
        "First paragraph.\n\n- [ ] task\n[[wikilink]] #tag\n",
        tags=["agent", "research"],
        source="agent",
        session_id="session-123",
        link="src/main.py",
    )
    note.metadata["custom"] = {"owner": "operator", "pinned": True}

    restored = Note.from_markdown(note.to_markdown())

    assert restored.metadata["id"] == note.id
    assert restored.metadata["title"] == note.title
    assert restored.metadata["tags"] == ["agent", "research"]
    assert restored.metadata["source"] == "agent"
    assert restored.metadata["session"] == "session-123"
    assert restored.metadata["link"] == "src/main.py"
    assert restored.metadata["custom"] == {"owner": "operator", "pinned": True}
    assert restored.body == note.body


def test_note_rejects_invalid_frontmatter() -> None:
    with pytest.raises(VaultFormatError):
        Note.from_markdown("# no frontmatter")
    with pytest.raises(VaultFormatError):
        Note.from_markdown("---\n- a list\n---\nbody")
    with pytest.raises(VaultFormatError):
        Note.from_markdown("---\ntitle: Missing ID\n---\nbody")


def test_create_read_update_list_delete_note(vault: Vault) -> None:
    note = Note.create("Bench measurements", "Measured values: 1.23 V")
    path = vault.create_note(note)

    assert path.startswith("scrolls/")
    assert vault.read_note(path).body == "Measured values: 1.23 V"
    assert vault.list_markdown() == [path]

    loaded = vault.read_note(path)
    loaded.body += "\nAdditional observation."
    previous_updated = loaded.metadata["updated"]
    vault.update_note(path, loaded)

    updated = vault.read_note(path)
    assert updated.body.endswith("Additional observation.")
    assert updated.metadata["updated"] >= previous_updated

    vault.delete_note(path)
    assert vault.list_markdown() == []
    with pytest.raises(VaultNotFound):
        vault.read_note(path)


def test_duplicate_titles_create_distinct_files(vault: Vault) -> None:
    first = Note.create("Same title", "first")
    second = Note.create("Same title", "second")

    first_path = vault.create_note(first)
    second_path = vault.create_note(second)

    assert first_path != second_path
    assert vault.read_note(first_path).body == "first"
    assert vault.read_note(second_path).body == "second"


def test_create_text_is_exclusive_and_write_text_replaces_atomically(vault: Vault) -> None:
    vault.create_text("inbox/capture.md", "first")
    with pytest.raises(VaultConflict):
        vault.create_text("inbox/capture.md", "must not replace")

    vault.write_text("inbox/capture.md", "second")
    assert vault.read_text("inbox/capture.md") == "second"


def test_new_files_use_private_permissions(vault: Vault) -> None:
    vault.create_text("private.md", "private")
    mode = stat.S_IMODE(os.stat(vault.root / "private.md").st_mode)
    assert mode == 0o600


@pytest.mark.parametrize(
    "path",
    [
        "",
        "../outside.md",
        "notes/../../outside.md",
        "/tmp/outside.md",
        "C:/outside.md",
        "notes\\outside.md",
        "notes/%2foutside.md",
        "notes/%5Coutside.md",
        "./note.md",
        "notes//note.md",
        "notes/../note.md",
    ],
)
def test_invalid_relative_paths_are_rejected(vault: Vault, path: str) -> None:
    with pytest.raises(InvalidVaultPath):
        vault.write_text(path, "must not escape")


def test_symlink_directory_cannot_escape_vault(vault: Vault, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (vault.root / "escape").symlink_to(outside, target_is_directory=True)

    with pytest.raises(VaultSecurityError):
        vault.write_text("escape/pwned.md", "outside")
    assert not (outside / "pwned.md").exists()


def test_symlink_file_cannot_be_read_or_overwritten(vault: Vault, tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("keep me", encoding="utf-8")
    (vault.root / "link.md").symlink_to(outside)

    with pytest.raises(VaultSecurityError):
        vault.read_text("link.md")
    with pytest.raises(VaultSecurityError):
        vault.write_text("link.md", "overwrite")
    with pytest.raises(VaultSecurityError):
        vault.delete_text("link.md")
    assert outside.read_text(encoding="utf-8") == "keep me"


def test_hardlinked_file_is_not_read_as_vault_content(vault: Vault, tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("external content", encoding="utf-8")
    os.link(outside, vault.root / "linked.md")

    with pytest.raises(VaultSecurityError):
        vault.read_text("linked.md")


def test_markdown_listing_does_not_follow_symlink_directories(
    vault: Vault, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("secret", encoding="utf-8")
    (vault.root / "linked-dir").symlink_to(outside, target_is_directory=True)
    vault.create_text("visible.md", "visible")

    assert vault.list_markdown() == ["visible.md"]


def test_closed_vault_rejects_operations(tmp_path: Path) -> None:
    instance = Vault(tmp_path / "notes")
    instance.close()
    with pytest.raises(VaultError):
        instance.read_text("note.md")



def test_write_rejects_parent_directory_symlink_swap_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scriptorium_worker import vault as vault_module

    root = tmp_path / "vault"
    outside = tmp_path / "outside"
    outside.mkdir()
    with Vault(root) as instance:
        original_open = os.open
        swapped = False

        def racing_open(path, flags, *args, **kwargs):
            nonlocal swapped
            if path == "notes" and kwargs.get("dir_fd") is not None and not swapped:
                source = root / "notes"
                moved = root / "notes-before-swap"
                os.rename(source, moved)
                os.symlink(outside, source)
                swapped = True
            return original_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(vault_module.os, "open", racing_open)
        with pytest.raises(VaultError):
            instance.write_text("notes/escape.md", "must not escape")
        assert swapped
        assert not (outside / "escape.md").exists()



def test_binary_vault_operations_create_read_and_replace(tmp_path: Path) -> None:
    with Vault(tmp_path / "vault") as vault:
        vault.create_bytes("assets/image.png", b"\x89PNG\x00first")
        assert vault.read_bytes("assets/image.png") == b"\x89PNG\x00first"
        vault.write_bytes("assets/image.png", b"\x89PNG\x00second")
        assert vault.read_bytes("assets/image.png") == b"\x89PNG\x00second"
        with pytest.raises(VaultConflict):
            vault.create_bytes("assets/image.png", b"do not replace")
