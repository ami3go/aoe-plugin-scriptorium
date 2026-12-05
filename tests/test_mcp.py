from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("mcp")

from scriptorium_worker.mcp import create_server, _limit, _text  # noqa: E402
from scriptorium_worker.vault import Note, Vault  # noqa: E402


def test_server_is_read_only_by_default(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    with Vault(vault_path) as vault:
        vault.create_note(Note.create("Existing", "safe content"), folder="inbox")
    server = create_server(vault_path)
    assert "create_note" not in server._tool_manager._tools


def test_server_registers_create_only_with_opt_in(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    vault_path.mkdir()
    server = create_server(vault_path, enable_writes=True)
    assert "create_note" in server._tool_manager._tools


def test_validation_rejects_oversized_and_nul_values() -> None:
    with pytest.raises(ValueError):
        _text("x" * 50_001, "body", 50_000)
    with pytest.raises(ValueError):
        _text("bad\\x00path", "path", 100)
    with pytest.raises(ValueError):
        _limit(0, 10)


def test_server_requires_existing_directory(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        create_server(tmp_path / "missing")
