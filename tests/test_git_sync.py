from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path

import pytest

from scriptorium_worker.git_sync import GitSyncError, resolve_conflict, sync_vault


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def make_remote(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    project = tmp_path / "project"
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=main", str(remote)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "init", "--initial-branch=main", str(project)],
        check=True,
        capture_output=True,
    )
    git(project, "config", "user.name", "Test User")
    git(project, "config", "user.email", "test@example.invalid")
    (project / "notes").mkdir()
    (project / "notes" / "base.md").write_text("base note\n", encoding="utf-8")
    git(project, "add", "notes/base.md")
    git(project, "commit", "-m", "initial")
    git(project, "remote", "add", "origin", str(remote))
    git(project, "push", "-u", "origin", "main")
    return project, remote


def remote_file(remote: Path, path: str) -> str:
    result = subprocess.run(
        ["git", "--git-dir", str(remote), "show", f"refs/heads/main:{path}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def remote_bytes(remote: Path, path: str) -> bytes:
    result = subprocess.run(
        ["git", "--git-dir", str(remote), "show", f"refs/heads/main:{path}"],
        check=True,
        capture_output=True,
    )
    return result.stdout


def test_sync_commits_only_vault_notes_and_preserves_user_index(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    (project / "notes" / "new.md").write_text("new note\n", encoding="utf-8")
    (project / "notes" / "assets").mkdir()
    asset_bytes = b"\\x89PNG\\r\\n\\x1a\\nasset-bytes"
    (project / "notes" / "assets" / "diagram.png").write_bytes(asset_bytes)
    (project / "user-change.txt").write_text("staged by user\n", encoding="utf-8")
    git(project, "add", "user-change.txt")

    blocked = sync_vault(project, project / "notes")

    assert blocked["status"] == "blocked_dirty"
    assert git(project, "diff", "--cached", "--name-only") == "user-change.txt"
    blocked_tree = subprocess.run(
        ["git", "--git-dir", str(remote), "ls-tree", "-r", "--name-only", "refs/heads/main"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "notes/new.md" not in blocked_tree
    git(project, "reset", "--", "user-change.txt")
    (project / "user-change.txt").unlink()

    result = sync_vault(project, project / "notes")

    assert result["status"] == "synced"
    assert remote_file(remote, "notes/new.md") == "new note\n"
    assert remote_bytes(remote, "notes/assets/diagram.png") == asset_bytes
    remote_tree = subprocess.run(
        ["git", "--git-dir", str(remote), "ls-tree", "-r", "--name-only", "refs/heads/main"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "user-change.txt" not in remote_tree
    assert git(project, "diff", "--cached", "--name-only") == ""
    assert sync_vault(project, project / "notes")["status"] == "up_to_date"


def test_offline_sync_is_queued_and_retried_without_losing_notes(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    unavailable = remote.with_name("remote.offline")
    remote.rename(unavailable)
    (project / "notes" / "offline.md").write_text("saved offline\n", encoding="utf-8")

    queued = sync_vault(project, project / "notes")
    assert queued["status"] == "pending"
    assert queued["pending"] is True

    unavailable.rename(remote)
    retried = sync_vault(project, project / "notes")

    assert retried["status"] == "synced"
    assert remote_file(remote, "notes/offline.md") == "saved offline\n"


def test_conflicting_note_versions_are_preserved_and_user_resolved(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    other = tmp_path / "other"
    subprocess.run(
        ["git", "clone", str(remote), str(other)],
        check=True,
        capture_output=True,
    )
    git(other, "config", "user.name", "Remote User")
    git(other, "config", "user.email", "remote@example.invalid")

    (project / "notes" / "base.md").write_text("local version\n", encoding="utf-8")
    (other / "notes" / "base.md").write_text("remote version\n", encoding="utf-8")
    git(other, "commit", "-am", "remote edit")
    git(other, "push", "origin", "main")

    result = sync_vault(project, project / "notes")

    assert result["status"] == "conflict"
    conflict_file = (
        project / ".git" / "scriptorium-sync" / "conflicts" /
        f"{result['conflict_id']}.json"
    )
    record = json.loads(conflict_file.read_text(encoding="utf-8"))
    entry = record["entries"][0]
    assert base64.b64decode(entry["base"]).decode() == "base note\n"
    assert base64.b64decode(entry["local"]).decode() == "local version\n"
    assert base64.b64decode(entry["remote"]).decode() == "remote version\n"

    resolved = resolve_conflict(
        project, project / "notes", result["conflict_id"], "base.md", "local"
    )

    assert resolved["status"] == "synced"
    assert remote_file(remote, "notes/base.md") == "local version\n"
    assert not conflict_file.exists()


def test_non_conflicting_remote_and_local_notes_are_combined(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    other = tmp_path / "other"
    subprocess.run(
        ["git", "clone", str(remote), str(other)],
        check=True,
        capture_output=True,
    )
    git(other, "config", "user.name", "Remote User")
    git(other, "config", "user.email", "remote@example.invalid")
    (other / "notes" / "remote.md").write_text("remote note\n", encoding="utf-8")
    git(other, "add", "notes/remote.md")
    git(other, "commit", "-m", "remote note")
    git(other, "push", "origin", "main")

    (project / "notes" / "local.md").write_text("local note\n", encoding="utf-8")
    result = sync_vault(project, project / "notes")

    assert result["status"] == "synced"
    assert remote_file(remote, "notes/local.md") == "local note\n"
    assert remote_file(remote, "notes/remote.md") == "remote note\n"



def test_local_queue_survives_later_upstream_configuration(tmp_path: Path) -> None:
    project = tmp_path / "project"
    subprocess.run(
        ["git", "init", "--initial-branch=main", str(project)],
        check=True,
        capture_output=True,
    )
    git(project, "config", "user.name", "Test User")
    git(project, "config", "user.email", "test@example.invalid")
    (project / "notes").mkdir()
    (project / "notes" / "base.md").write_text("base\n", encoding="utf-8")
    git(project, "add", "notes/base.md")
    git(project, "commit", "-m", "initial")
    (project / "notes" / "queued.md").write_text("queued\n", encoding="utf-8")

    queued = sync_vault(project, project / "notes")
    assert queued["status"] == "local_only"

    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=main", str(remote)],
        check=True,
        capture_output=True,
    )
    git(project, "remote", "add", "origin", str(remote))
    git(project, "push", "-u", "origin", "main")

    retried = sync_vault(project, project / "notes")
    assert retried["status"] == "synced"
    assert remote_file(remote, "notes/queued.md") == "queued\n"


def test_remote_ahead_fast_forwards_clean_worktree(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    other = tmp_path / "other"
    subprocess.run(
        ["git", "clone", str(remote), str(other)],
        check=True,
        capture_output=True,
    )
    git(other, "config", "user.name", "Remote User")
    git(other, "config", "user.email", "remote@example.invalid")
    (other / "notes" / "remote.md").write_text("remote only\n", encoding="utf-8")
    git(other, "add", "notes/remote.md")
    git(other, "commit", "-m", "remote update")
    git(other, "push", "origin", "main")

    before_head = git(project, "rev-parse", "HEAD")
    result = sync_vault(project, project / "notes")

    assert result["status"] == "fast_forwarded"
    assert git(project, "rev-parse", "HEAD") != before_head
    assert "remote only" in (project / "notes" / "remote.md").read_text(encoding="utf-8")
    assert git(project, "status", "--porcelain") == ""


def test_concurrent_sync_requests_are_serialized(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    project, _ = make_remote(tmp_path)
    (project / "notes" / "parallel.md").write_text("one note\n", encoding="utf-8")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: sync_vault(project, project / "notes"),
                range(2),
            )
        )

    assert sorted(result["status"] for result in results) == ["synced", "up_to_date"]



def test_git_sync_rejects_vault_inside_git_metadata(tmp_path: Path) -> None:
    project, _ = make_remote(tmp_path)
    forbidden = project / ".git" / "scriptorium-vault"
    forbidden.mkdir()

    from scriptorium_worker.git_sync import GitSyncError

    try:
        sync_vault(project, forbidden)
    except GitSyncError as exc:
        assert "Git metadata" in str(exc)
    else:
        raise AssertionError("vault inside .git must be rejected")


def test_git_sync_rejects_nested_repository_as_vault(tmp_path: Path) -> None:
    project, _ = make_remote(tmp_path)
    nested = project / "notes"
    git(nested, "init")

    from scriptorium_worker.git_sync import GitSyncError

    try:
        sync_vault(project, nested)
    except GitSyncError as exc:
        assert "nested Git repository" in str(exc)
    else:
        raise AssertionError("nested repository vault must be rejected")


def test_git_sync_ignores_inherited_git_dir_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, remote = make_remote(tmp_path)
    (project / "notes" / "env-safe.md").write_text("correct repository\n", encoding="utf-8")
    unrelated = tmp_path / "unrelated.git"
    subprocess.run(
        ["git", "init", "--bare", str(unrelated)],
        check=True,
        capture_output=True,
    )
    monkeypatch.setenv("GIT_DIR", str(unrelated))

    result = sync_vault(project, project / "notes")

    assert result["status"] == "synced"
    assert remote_file(remote, "notes/env-safe.md") == "correct repository\n"
    unrelated_refs = subprocess.run(
        ["git", "--git-dir", str(unrelated), "show-ref"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert unrelated_refs.returncode == 1



def test_user_staged_vault_note_is_not_duplicated_or_unstaged(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    staged_path = project / "notes" / "operator-staged.md"
    staged_path.write_text("operator-owned staged note\n", encoding="utf-8")
    git(project, "add", "notes/operator-staged.md")

    result = sync_vault(project, project / "notes")

    assert result["status"] == "blocked_dirty"
    assert git(project, "diff", "--cached", "--name-only") == "notes/operator-staged.md"
    remote_tree = subprocess.run(
        ["git", "--git-dir", str(remote), "ls-tree", "-r", "--name-only", "refs/heads/main"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "operator-staged.md" not in remote_tree



def test_git_sync_blocks_symlink_and_hardlink_notes(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("outside data\n", encoding="utf-8")
    (project / "notes" / "symlink.md").symlink_to(outside)
    (project / "notes" / "hardlink.md").hardlink_to(outside)

    result = sync_vault(project, project / "notes")

    assert result["status"] == "blocked_dirty"
    remote_tree = subprocess.run(
        ["git", "--git-dir", str(remote), "ls-tree", "-r", "--name-only", "refs/heads/main"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "symlink.md" not in remote_tree
    assert "hardlink.md" not in remote_tree
    assert outside.read_text(encoding="utf-8") == "outside data\n"


def test_git_sync_rejects_symlinked_conflict_metadata(tmp_path: Path) -> None:
    project, _ = make_remote(tmp_path)
    conflict_dir = project / ".git" / "scriptorium-sync" / "conflicts"
    conflict_dir.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text('{"do_not_read": true}', encoding="utf-8")
    (conflict_dir / "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.json").symlink_to(outside)

    with pytest.raises(GitSyncError, match="Conflict record is unreadable"):
        sync_vault(project, project / "notes")
    assert outside.read_text(encoding="utf-8") == '{"do_not_read": true}'



def test_untracked_non_vault_file_blocks_sync_without_modification(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    local_file = project / "operator-data.txt"
    local_file.write_text("must remain local\n", encoding="utf-8")
    before_head = git(project, "rev-parse", "HEAD")

    result = sync_vault(project, project / "notes")

    assert result["status"] == "blocked_dirty"
    assert local_file.read_text(encoding="utf-8") == "must remain local\n"
    assert git(project, "rev-parse", "HEAD") == before_head
    remote_head = subprocess.run(
        ["git", "--git-dir", str(remote), "rev-parse", "--verify", "refs/heads/main"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert remote_head


def test_ignored_file_collision_blocks_remote_fast_forward(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    (project / ".gitignore").write_text("cache.dat\n", encoding="utf-8")
    git(project, "add", ".gitignore")
    git(project, "commit", "-m", "ignore local cache")
    git(project, "push", "origin", "main")
    cache = project / "cache.dat"
    cache.write_text("private local cache\n", encoding="utf-8")

    other = tmp_path / "other"
    subprocess.run(
        ["git", "clone", str(remote), str(other)],
        check=True,
        capture_output=True,
    )
    git(other, "config", "user.name", "Remote User")
    git(other, "config", "user.email", "remote@example.invalid")
    (other / "cache.dat").write_text("remote tracked file\n", encoding="utf-8")
    git(other, "add", "-f", "cache.dat")
    git(other, "commit", "-m", "track cache path")
    git(other, "push", "origin", "main")

    before_head = git(project, "rev-parse", "HEAD")
    result = sync_vault(project, project / "notes")

    assert result["status"] == "blocked_dirty"
    assert cache.read_text(encoding="utf-8") == "private local cache\n"
    assert git(project, "rev-parse", "HEAD") == before_head



def test_binary_asset_conflict_preserves_blobs_and_resolves_explicitly(
    tmp_path: Path,
) -> None:
    project, remote = make_remote(tmp_path)
    assets = project / "notes" / "assets"
    assets.mkdir()
    asset = assets / "diagram.png"
    asset.write_bytes(b"base-image")
    git(project, "add", "notes/assets/diagram.png")
    git(project, "commit", "-m", "add image")
    git(project, "push", "origin", "main")

    asset.write_bytes(b"local-image")
    clone = tmp_path / "remote-clone"
    subprocess.run(
        ["git", "clone", str(remote), str(clone)],
        check=True,
        capture_output=True,
    )
    git(clone, "config", "user.name", "Remote User")
    git(clone, "config", "user.email", "remote@example.invalid")
    (clone / "notes" / "assets" / "diagram.png").write_bytes(b"remote-image")
    git(clone, "add", "notes/assets/diagram.png")
    git(clone, "commit", "-m", "remote image")
    git(clone, "push", "origin", "main")

    result = sync_vault(project, project / "notes")
    assert result["status"] == "conflict"
    assert result["paths"] == ["assets/diagram.png"]

    resolved = resolve_conflict(
        project,
        project / "notes",
        result["conflict_id"],
        "assets/diagram.png",
        "local",
    )
    assert resolved["status"] == "resolved"
    assert asset.read_bytes() == b"local-image"

    retried = sync_vault(project, project / "notes")
    assert retried["status"] == "synced"
    assert remote_bytes(remote, "notes/assets/diagram.png") == b"local-image"


def test_git_sync_refuses_unsafe_remote_symlink_inside_assets(tmp_path: Path) -> None:
    project, remote = make_remote(tmp_path)
    clone = tmp_path / "remote-clone"
    subprocess.run(
        ["git", "clone", str(remote), str(clone)],
        check=True,
        capture_output=True,
    )
    git(clone, "config", "user.name", "Remote User")
    git(clone, "config", "user.email", "remote@example.invalid")
    assets = clone / "notes" / "assets"
    assets.mkdir()
    (assets / "escape.png").symlink_to("../../outside.png")
    git(clone, "add", "notes/assets/escape.png")
    git(clone, "commit", "-m", "add unsafe symlink")
    git(clone, "push", "origin", "main")

    result = sync_vault(project, project / "notes")
    assert result["status"] == "blocked_unsafe_remote"
    assert not (project / "notes" / "assets" / "escape.png").exists()
