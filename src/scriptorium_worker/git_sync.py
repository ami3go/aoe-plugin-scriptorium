"""Conservative, serialized Git synchronization for Scriptorium Markdown vaults and assets.

All commits are built with a private index. The user's real index and worktree are
never reset, checked out, or staged by this module. Divergent Markdown notes are
preserved as base64 snapshots; binary asset conflicts retain Git blob references.
Both require an explicit local/remote choice.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import Any

from .vault import Vault, VaultNotFound

_TIMEOUT = 30
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_CONFLICT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SYNC_ASSET_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".txt", ".csv", ".json", ".log", ".md", ".zip"}
_SYNC_ASSET_MAX_BYTES = 10 * 1024 * 1024


class GitSyncError(Exception):
    """A safe, user-facing Git synchronization failure."""


def _git(
    root: Path,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: int = _TIMEOUT,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    command = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-C",
        str(root),
        *args,
    ]
    process_env = os.environ.copy()
    process_env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
        }
    )
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_PREFIX",
    ):
        process_env.pop(key, None)
    if env:
        process_env.update(env)
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=process_env,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitSyncError("Git executable is not installed or is not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitSyncError("Git operation timed out; local notes were preserved") from exc
    if check and result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise GitSyncError(detail[:500] or "Git operation failed")
    return result


def _out(result: subprocess.CompletedProcess[bytes]) -> str:
    return result.stdout.decode("utf-8", "replace").strip()


def _repo_paths(project_root: Path, vault_root: Path) -> tuple[Path, Path, Path]:
    try:
        project = project_root.resolve(strict=True)
        vault = vault_root.resolve(strict=True)
    except OSError as exc:
        raise GitSyncError("Project or vault directory is unavailable") from exc
    root_result = _git(project, ["rev-parse", "--show-toplevel"])
    repo = Path(_out(root_result)).resolve(strict=True)
    if not vault.is_relative_to(repo) or vault == repo:
        raise GitSyncError("Vault must be a child directory of the Git repository")
    if ".git" in vault.relative_to(repo).parts:
        raise GitSyncError("Vault cannot be placed inside Git metadata")
    vault_repo = Path(
        _out(_git(vault, ["rev-parse", "--show-toplevel"]))
    ).resolve(strict=True)
    if vault_repo != repo:
        raise GitSyncError("Vault cannot cross into a nested Git repository")
    common_text = _out(_git(project, ["rev-parse", "--git-common-dir"]))
    common = Path(common_text)
    if not common.is_absolute():
        common = (project / common).resolve(strict=True)
    else:
        common = common.resolve(strict=True)
    return repo, vault, common


def _vault_rel(repo: Path, vault: Path) -> str:
    relative = vault.relative_to(repo).as_posix()
    if not relative or relative.startswith("../"):
        raise GitSyncError("Vault is outside the repository")
    return relative


@contextlib.contextmanager
def _repo_lock(sync_dir: Path) -> Iterator[None]:
    sync_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sync_dir.is_symlink():
        raise GitSyncError("Git sync metadata directory must not be a symlink")
    lock_path = sync_dir / "lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "r+b", closefd=False) as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        os.close(fd)




def _path_is_in_vault(path: str, vault_rel: str) -> bool:
    return path == vault_rel or path.startswith(vault_rel + "/")


def _is_syncable_relative(relative_path: str) -> bool:
    if (
        not relative_path
        or "\\" in relative_path
        or "\x00" in relative_path
        or PurePosixPath(relative_path).is_absolute()
        or any(part in {"", ".", ".."} for part in relative_path.split("/"))
    ):
        return False
    normalized = relative_path
    if normalized.casefold().endswith(".md"):
        return True
    if not normalized.startswith("assets/"):
        return False
    suffix = PurePosixPath(normalized).suffix.casefold()
    return suffix in _SYNC_ASSET_EXTENSIONS


def _nul_paths(result: subprocess.CompletedProcess[bytes]) -> set[str]:
    return {
        item.decode("utf-8", "surrogateescape")
        for item in result.stdout.split(b"\0")
        if item
    }


def _working_tree_guard(repo: Path, vault: Path, vault_rel: str) -> str | None:
    """Refuse a hard refresh if any non-vault or staged user work could be lost."""
    staged = _nul_paths(
        _git(repo, ["diff", "--cached", "--name-only", "-z"])
    )
    if staged:
        return "Staged changes are present. Commit or unstage them before syncing."

    changed = _nul_paths(_git(repo, ["diff", "--name-only", "-z"]))
    outside_changes = sorted(
        path for path in changed if not _path_is_in_vault(path, vault_rel)
    )
    if outside_changes:
        return (
            "Unstaged changes outside the vault are present. "
            "Commit or stash them before syncing."
        )

    safe_files = {f"{vault_rel}/{path}" for path in _note_files(vault)}
    unsupported_changes = [
        path
        for path in changed
        if _path_is_in_vault(path, vault_rel)
        and (
            not _is_syncable_relative(path[len(vault_rel) + 1 :])
            or (path not in safe_files and (repo / path).exists())
        )
    ]
    if unsupported_changes:
        return (
            "Unsupported, oversized, symlinked, or hard-linked files exist inside the vault. "
            "Only regular single-link Markdown notes and allowlisted assets up to 10 MiB can be synchronized."
        )
    untracked = _nul_paths(
        _git(repo, ["ls-files", "--others", "--exclude-standard", "-z"])
    )
    unsafe_untracked = sorted(path for path in untracked if path not in safe_files)
    if unsafe_untracked:
        return (
            "Untracked or unsupported files are present. Only regular single-link "
            "Markdown notes and allowlisted assets inside the vault can be synchronized."
        )

    ignored = _nul_paths(
        _git(
            repo,
            [
                "ls-files",
                "--others",
                "--ignored",
                "--exclude-standard",
                "-z",
                "--",
                f":(literal){vault_rel}",
            ],
        )
    )
    if ignored:
        return "Ignored files exist inside the vault. Move or remove them before syncing."

    tracked = _git(
        repo,
        ["ls-files", "-s", "-z", "--", f":(literal){vault_rel}"],
    )
    for record in tracked.stdout.split(b"\0"):
        if not record:
            continue
        try:
            mode, path_bytes = record.split(b"\t", 1)
            path = path_bytes.decode("utf-8", "surrogateescape")
            file_mode = mode.split(b" ", 1)[0]
        except ValueError:
            return "Git returned an invalid vault index entry."
        if file_mode == b"120000":
            return "Tracked symlinks inside the vault must be removed before syncing."
        target = repo / path
        try:
            info = target.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or info.st_nlink != 1:
            return "Symlinked or hard-linked files inside the vault must be removed before syncing."
    return None




def _reset_conflicts_with_ignored_files(repo: Path, commit: str) -> list[str]:
    ignored = _nul_paths(
        _git(repo, ["ls-files", "--others", "--ignored", "--exclude-standard", "-z"])
    )
    if not ignored:
        return []
    target_paths = _nul_paths(
        _git(repo, ["ls-tree", "-r", "--name-only", "-z", commit])
    )
    target_folded = {path.casefold() for path in target_paths}
    return sorted(path for path in ignored if path.casefold() in target_folded)




def _validate_sync_tree(repo: Path, vault_rel: str, commit: str) -> str | None:
    """Reject unsupported, linked, or oversized entries arriving from a remote tree."""
    result = _git(
        repo,
        ["ls-tree", "-r", "-z", commit, "--", f":(literal){vault_rel}"],
    )
    prefix = vault_rel + "/"
    for record in result.stdout.split(b"\\0"):
        if not record:
            continue
        try:
            separator = b"\t" if b"\t" in record else br"\t"
            metadata, path_bytes = record.split(separator, 1)
            fields = metadata.split()
            if len(fields) < 3:
                raise ValueError("incomplete tree entry")
            mode, object_type, oid = fields[:3]
            path = path_bytes.decode("utf-8", "surrogateescape")
        except ValueError as exc:
            detail = f"len={len(record)} head={record[:64]!r}"
            return f"The upstream vault tree contains an unsupported Git entry ({detail}): {exc}"
        except UnicodeDecodeError:
            return "The upstream vault tree contains an invalid path encoding."
        if not path.startswith(prefix):
            return "The upstream vault tree contains a path outside the configured vault."
        relative = path[len(prefix) :]
        if (
            mode not in {b"100644", b"100755"}
            or object_type != b"blob"
            or not _is_syncable_relative(relative)
        ):
            return (
                "The upstream vault contains an unsupported file type or path. "
                "Only regular Markdown notes and allowlisted assets are accepted."
            )
        if relative.startswith("assets/"):
            try:
                size = int(_out(_git(repo, ["cat-file", "-s", oid.decode("ascii")])))
            except (GitSyncError, UnicodeDecodeError, ValueError):
                return "The upstream vault contains an unreadable asset object."
            if size > _SYNC_ASSET_MAX_BYTES:
                return "The upstream vault contains an asset larger than the 10 MiB limit."
    return None


def _safe_reset(
    repo: Path,
    vault: Path,
    vault_rel: str,
    commit: str,
) -> str | None:
    guard = _working_tree_guard(repo, vault, vault_rel)
    if guard:
        return guard
    tree_error = _validate_sync_tree(repo, vault_rel, commit)
    if tree_error:
        return tree_error
    collisions = _reset_conflicts_with_ignored_files(repo, commit)
    if collisions:
        return (
            "Ignored files would be overwritten by the Git refresh: "
            + ", ".join(collisions[:10])
        )
    try:
        _git(repo, ["reset", "--hard", commit])
    except GitSyncError as exc:
        return str(exc)
    return None


def _branch_info(repo: Path) -> tuple[str, str | None, str | None]:
    branch_result = _git(repo, ["symbolic-ref", "--quiet", "--short", "HEAD"], check=False)
    if branch_result.returncode:
        raise GitSyncError("Git sync requires an attached branch; detached HEAD is not supported")
    branch = _out(branch_result)
    if (
        not _BRANCH_RE.fullmatch(branch)
        or ".." in branch
        or branch.endswith("/")
        or _git(repo, ["check-ref-format", f"refs/heads/{branch}"], check=False).returncode
    ):
        raise GitSyncError("Current Git branch name is not safe for synchronization")
    remote_result = _git(repo, ["config", "--get", f"branch.{branch}.remote"], check=False)
    merge_result = _git(repo, ["config", "--get", f"branch.{branch}.merge"], check=False)
    remote = _out(remote_result) if remote_result.returncode == 0 else None
    merge_ref = _out(merge_result) if merge_result.returncode == 0 else None
    if merge_ref and (
        not merge_ref.startswith("refs/heads/")
        or _git(repo, ["check-ref-format", merge_ref], check=False).returncode
    ):
        raise GitSyncError("Configured upstream must be a valid remote branch")
    if remote and remote.startswith("-"):
        raise GitSyncError("Configured Git remote name is not safe for synchronization")
    return branch, remote, merge_ref


def _sync_ref(remote: str | None, merge_ref: str | None, branch: str, kind: str) -> str:
    key = hashlib.sha256(
        f"{remote or 'local'}\0{merge_ref or branch}".encode()
    ).hexdigest()[:24]
    return f"refs/scriptorium/{kind}/{key}"


def _pending_ref(remote: str | None, merge_ref: str | None, branch: str) -> str:
    key = hashlib.sha256(branch.encode()).hexdigest()[:24]
    return f"refs/scriptorium/pending/{key}"


def _synced_ref(remote: str | None, merge_ref: str | None, branch: str) -> str:
    return _sync_ref(remote, merge_ref, branch, "synced")


def _pending_commit(repo: Path, ref: str) -> str | None:
    result = _git(repo, ["rev-parse", "--verify", ref], check=False)
    return _out(result) if result.returncode == 0 else None


def _update_pending(repo: Path, ref: str, commit: str | None) -> None:
    if commit:
        _git(repo, ["update-ref", ref, commit])
    else:
        _git(repo, ["update-ref", "-d", ref], check=False)


def _note_files(vault: Path) -> list[str]:
    """List safe Markdown notes and bounded allowlisted assets for Git sync."""
    found: list[str] = []

    def walk(directory: Path, prefix: str) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError as exc:
            raise GitSyncError("Vault could not be enumerated safely") from exc
        for entry in entries:
            if entry.is_symlink():
                continue
            relative = f"{prefix}/{entry.name}" if prefix else entry.name
            if entry.is_dir(follow_symlinks=False):
                walk(Path(entry.path), relative)
                continue
            if not entry.is_file(follow_symlinks=False):
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise GitSyncError("Vault file changed during enumeration") from exc
            if info.st_nlink != 1:
                continue
            if entry.name.casefold().endswith(".md") or (
                relative.startswith("assets/")
                and _is_syncable_relative(relative)
                and info.st_size <= _SYNC_ASSET_MAX_BYTES
            ):
                found.append(relative)

    walk(vault, "")
    return found


def _identity(repo: Path) -> tuple[str, str]:
    name = _out(_git(repo, ["config", "--get", "user.name"], check=False))
    email = _out(_git(repo, ["config", "--get", "user.email"], check=False))
    return name or "Scriptorium", email or "scriptorium@localhost"


def _commit_tree(
    repo: Path,
    tree: str,
    parents: list[str],
    message: str,
) -> str:
    name, email = _identity(repo)
    args = ["-c", f"user.name={name}", "-c", f"user.email={email}", "commit-tree", tree]
    for parent in parents:
        args.extend(["-p", parent])
    args.extend(["-m", message])
    return _out(_git(repo, args))


def _snapshot_commit(
    repo: Path,
    vault: Path,
    vault_rel: str,
    base: str,
    sync_dir: Path,
) -> str | None:
    fd, index_path = tempfile.mkstemp(prefix="index-", dir=sync_dir)
    os.close(fd)
    os.unlink(index_path)
    index_env = {"GIT_INDEX_FILE": index_path}
    try:
        _git(repo, ["read-tree", base], env=index_env)
        current = _note_files(vault)
        # A note already staged by the user belongs to their Git workflow. Do
        # not duplicate it in the Scriptorium commit or alter the real index.
        staged_result = _git(
            repo,
            ["diff", "--cached", "--name-only", "-z", "--", f":(literal){vault_rel}"],
        )
        staged = {
            item.decode("utf-8", "surrogateescape")
            for item in staged_result.stdout.split(b"\0")
            if item
        }
        tracked_result = _git(
            repo,
            ["ls-files", "-z", "--", f":(literal){vault_rel}"],
            env=index_env,
        )
        tracked = {
            item.decode("utf-8", "surrogateescape")
            for item in tracked_result.stdout.split(b"\0")
            if item
        }
        prefix = vault_rel + "/"
        current_repo_paths = {
            f"{vault_rel}/{path}" for path in current
        }
        for relative in current:
            path = f"{vault_rel}/{relative}"
            if path not in staged:
                _git(repo, ["add", "--", f":(literal){path}"], env=index_env)
        for old_path in sorted(tracked - current_repo_paths - staged):
            if old_path.startswith(prefix) and _is_syncable_relative(old_path[len(prefix) :]):
                _git(
                    repo,
                    ["rm", "--cached", "-f", "--ignore-unmatch", "--", f":(literal){old_path}"],
                    env=index_env,
                    check=False,
                )
        tree = _out(_git(repo, ["write-tree"], env=index_env))
        base_tree = _out(_git(repo, ["rev-parse", f"{base}^{{tree}}"]))
        if tree == base_tree:
            return None
        return _commit_tree(
            repo,
            tree,
            [base],
            "Scriptorium: synchronize vault notes",
        )
    finally:
        try:
            os.unlink(index_path)
        except FileNotFoundError:
            pass


def _fetch(repo: Path, remote: str, merge_ref: str) -> str:
    branch_name = merge_ref.removeprefix("refs/heads/")
    tracking = f"refs/remotes/{remote}/{branch_name}"
    _git(
        repo,
        ["fetch", "--no-tags", remote, f"+{merge_ref}:{tracking}"],
        timeout=60,
    )
    return _out(_git(repo, ["rev-parse", "--verify", tracking]))


def _is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return _git(repo, ["merge-base", "--is-ancestor", older, newer], check=False).returncode == 0



def _snapshot_base(
    repo: Path,
    pending: str | None,
    synced_ref: str,
    head: str,
) -> str:
    if pending:
        return pending
    synced = _pending_commit(repo, synced_ref)
    if synced and not _is_ancestor(repo, synced, head):
        return synced
    return head



def _conflict_dir(sync_dir: Path) -> Path:
    path = sync_dir / "conflicts"
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink():
        raise GitSyncError("Conflict directory must not be a symlink")
    return path



def _read_conflict_record(path: Path) -> dict[str, Any]:
    fd = -1
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise GitSyncError("Conflict record is not a regular, unlinked file")
        with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as handle:
            value = json.load(handle)
        if not isinstance(value, dict):
            raise GitSyncError("Conflict record has an invalid structure")
        return value
    except (OSError, json.JSONDecodeError) as exc:
        raise GitSyncError("Conflict record is unreadable") from exc
    finally:
        if fd >= 0:
            os.close(fd)


def _existing_conflicts(sync_dir: Path) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    directory = _conflict_dir(sync_dir)
    for path in sorted(directory.glob("*.json")):
        record = _read_conflict_record(path)
        result.append(
            {
                "conflict_id": record.get("conflict_id"),
                "paths": [
                    item.get("path")
                    for item in record.get("entries", [])
                    if isinstance(item, dict)
                ],
            }
        )
    return result


def _show(repo: Path, commit: str, path: str) -> bytes | None:
    result = _git(repo, ["show", f"{commit}:{path}"], check=False)
    return result.stdout if result.returncode == 0 else None


def _save_conflict(
    repo: Path,
    sync_dir: Path,
    vault_rel: str,
    local_commit: str,
    remote_commit: str,
    conflict_paths: list[str],
) -> dict[str, Any]:
    base_result = _git(repo, ["merge-base", local_commit, remote_commit])
    base = _out(base_result)
    prefix = vault_rel + "/"
    entries: list[dict[str, Any]] = []
    for path in conflict_paths:
        if not path.startswith(prefix):
            continue
        relative = path[len(prefix) :]
        if not _is_syncable_relative(relative):
            continue
        if relative.casefold().endswith(".md"):
            versions = {
                "base": _show(repo, base, path),
                "local": _show(repo, local_commit, path),
                "remote": _show(repo, remote_commit, path),
            }
            entries.append(
                {
                    "path": relative,
                    **{
                        key: base64.b64encode(value).decode("ascii") if value is not None else None
                        for key, value in versions.items()
                    },
                    "resolved": False,
                }
            )
        else:
            blob_ids: dict[str, str | None] = {}
            for label, commit in (("base", base), ("local", local_commit), ("remote", remote_commit)):
                result = _git(repo, ["rev-parse", "--verify", f"{commit}:{path}"], check=False)
                blob_ids[f"{label}_blob"] = _out(result) if result.returncode == 0 else None
            entries.append({"path": relative, **blob_ids, "resolved": False})
    if not entries:
        raise GitSyncError("Git reported a conflict outside the Scriptorium notes/assets vault")
    conflict_id = uuid.uuid4().hex
    record = {
        "conflict_id": conflict_id,
        "vault_rel": vault_rel,
        "local_commit": local_commit,
        "remote_commit": remote_commit,
        "entries": entries,
    }
    destination = _conflict_dir(sync_dir) / f"{conflict_id}.json"
    temporary = destination.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2), encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, destination)
    return {
        "status": "conflict",
        "conflict_id": conflict_id,
        "paths": [item["path"] for item in entries],
        "message": "Conflicting notes were preserved; choose local or remote for each path.",
    }


def _merge_pending(
    repo: Path,
    sync_dir: Path,
    vault_rel: str,
    pending: str,
    remote_commit: str,
) -> tuple[str | None, dict[str, Any] | None]:
    if _is_ancestor(repo, pending, remote_commit):
        return remote_commit, None
    if _is_ancestor(repo, remote_commit, pending):
        return pending, None
    result = _git(
        repo,
        ["merge-tree", "--write-tree", "--name-only", pending, remote_commit],
        check=False,
    )
    lines = result.stdout.decode("utf-8", "surrogateescape").splitlines()
    tree = lines[0].strip() if lines else ""
    if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40,64}", tree):
        merged = _commit_tree(
            repo,
            tree,
            [remote_commit, pending],
            "Scriptorium: reconcile remote vault updates",
        )
        return merged, None
    if result.returncode == 1 and re.fullmatch(r"[0-9a-f]{40,64}", tree):
        conflict_paths: list[str] = []
        for line in lines[1:]:
            if not line:
                break
            conflict_paths.append(line)
        return None, _save_conflict(
            repo, sync_dir, vault_rel, pending, remote_commit, conflict_paths
        )
    raise GitSyncError("Git could not safely analyze the remote merge")


def sync_vault(project_root: Path, vault_root: Path) -> dict[str, Any]:
    """Commit safe vault Markdown and assets, fetch/merge/push, and refresh a clean worktree."""
    repo, vault, common = _repo_paths(project_root, vault_root)
    vault_rel = _vault_rel(repo, vault)
    sync_dir = common / "scriptorium-sync"
    with _repo_lock(sync_dir):
        conflicts = _existing_conflicts(sync_dir)
        if conflicts:
            return {"status": "conflict", "conflicts": conflicts}

        guard_message = _working_tree_guard(repo, vault, vault_rel)
        if guard_message:
            return {
                "status": "blocked_dirty",
                "pending": False,
                "message": guard_message,
            }

        branch, remote, merge_ref = _branch_info(repo)
        pending_ref = _pending_ref(remote, merge_ref, branch)
        synced_ref = _synced_ref(remote, merge_ref, branch)
        pending = _pending_commit(repo, pending_ref)
        head = _out(_git(repo, ["rev-parse", "HEAD"]))

        if pending and not _is_ancestor(repo, head, pending):
            if _is_ancestor(repo, pending, head):
                _update_pending(repo, pending_ref, None)
                pending = None
            else:
                return {
                    "status": "branch_diverged",
                    "pending": True,
                    "message": (
                        "The local branch moved independently of the queued vault commit. "
                        "Reconcile the branch before retrying sync."
                    ),
                }

        if not remote or not merge_ref:
            base = _snapshot_base(repo, pending, synced_ref, head)
            commit = _snapshot_commit(repo, vault, vault_rel, base, sync_dir)
            pending = commit or pending
            _update_pending(repo, pending_ref, pending)
            return {
                "status": "local_only" if pending else "up_to_date",
                "pending": bool(pending),
                "message": (
                    "No upstream is configured; local notes remain queued for later sync."
                    if pending
                    else "Vault is unchanged."
                ),
            }

        try:
            remote_commit = _fetch(repo, remote, merge_ref)
            remote_tree_error = _validate_sync_tree(repo, vault_rel, remote_commit)
            if remote_tree_error:
                return {
                    "status": "blocked_unsafe_remote",
                    "pending": bool(pending),
                    "message": remote_tree_error,
                }
        except GitSyncError as exc:
            base = _snapshot_base(repo, pending, synced_ref, head)
            commit = _snapshot_commit(repo, vault, vault_rel, base, sync_dir)
            pending = commit or pending
            _update_pending(repo, pending_ref, pending)
            return {
                "status": "pending" if pending else "offline",
                "pending": bool(pending),
                "message": (
                    str(exc)
                    if pending
                    else "Remote unavailable; no local changes to queue."
                ),
            }

        if pending and _is_ancestor(repo, pending, remote_commit):
            reset_error = _safe_reset(repo, vault, vault_rel, remote_commit)
            if reset_error:
                return {
                    "status": "blocked_dirty",
                    "pending": True,
                    "message": reset_error,
                }
            _update_pending(repo, pending_ref, None)
            _update_pending(repo, synced_ref, remote_commit)
            return {
                "status": "fast_forwarded",
                "pending": False,
                "commit": remote_commit,
                "message": (
                    "The upstream already contains the queued notes; local branch refreshed."
                ),
            }

        if not _is_ancestor(repo, head, remote_commit):
            return {
                "status": "branch_diverged",
                "pending": bool(pending),
                "message": (
                    "The local branch is ahead of or diverged from its upstream. "
                    "Reconcile the branch manually before syncing."
                ),
            }

        if pending is None:
            base = _snapshot_base(repo, None, synced_ref, head)
            pending = _snapshot_commit(repo, vault, vault_rel, base, sync_dir)
            if pending is None:
                if head != remote_commit:
                    reset_error = _safe_reset(repo, vault, vault_rel, remote_commit)
                    if reset_error:
                        return {
                            "status": "blocked_dirty",
                            "pending": False,
                            "message": reset_error,
                        }
                    _update_pending(repo, synced_ref, remote_commit)
                    return {
                        "status": "fast_forwarded",
                        "pending": False,
                        "commit": remote_commit,
                        "message": "Local branch refreshed from the upstream.",
                    }
                _update_pending(repo, synced_ref, remote_commit)
                return {"status": "up_to_date", "pending": False}

        _update_pending(repo, pending_ref, pending)
        for attempt in range(2):
            merged, conflict = _merge_pending(
                repo, sync_dir, vault_rel, pending, remote_commit
            )
            if conflict:
                _update_pending(repo, pending_ref, pending)
                return conflict
            assert merged is not None
            tree_error = _validate_sync_tree(repo, vault_rel, merged)
            if tree_error:
                _update_pending(repo, pending_ref, pending)
                return {
                    "status": "blocked_unsafe_remote",
                    "pending": True,
                    "message": tree_error,
                }
            ignored_collisions = _reset_conflicts_with_ignored_files(repo, merged)
            if ignored_collisions:
                _update_pending(repo, pending_ref, pending)
                return {
                    "status": "blocked_dirty",
                    "pending": True,
                    "message": (
                        "Ignored files would be overwritten by the synchronized commit: "
                        + ", ".join(ignored_collisions[:10])
                    ),
                }
            try:
                _git(
                    repo,
                    ["push", remote, f"{merged}:{merge_ref}"],
                    timeout=60,
                )
                _update_pending(repo, pending_ref, None)
                _update_pending(repo, synced_ref, merged)
                reset_error = _safe_reset(repo, vault, vault_rel, merged)
                if reset_error:
                    return {
                        "status": "synced_refresh_failed",
                        "pending": False,
                        "commit": merged,
                        "message": (
                            "Remote sync succeeded, but the local worktree was not refreshed: "
                            + reset_error
                        ),
                    }
                return {
                    "status": "synced",
                    "pending": False,
                    "commit": merged,
                    "message": "Vault notes synchronized and the local branch refreshed.",
                }
            except GitSyncError:
                if attempt:
                    _update_pending(repo, pending_ref, pending)
                    return {
                        "status": "pending",
                        "pending": True,
                        "message": (
                            "Push was rejected or the remote is unavailable; "
                            "local notes remain queued."
                        ),
                    }
                try:
                    remote_commit = _fetch(repo, remote, merge_ref)
                except GitSyncError:
                    _update_pending(repo, pending_ref, pending)
                    return {
                        "status": "pending",
                        "pending": True,
                        "message": (
                            "Remote changed or became unavailable; local notes remain queued."
                        ),
                    }
                if not _is_ancestor(repo, head, remote_commit):
                    _update_pending(repo, pending_ref, pending)
                    return {
                        "status": "branch_diverged",
                        "pending": True,
                        "message": (
                            "The upstream changed to a branch that cannot be safely "
                            "fast-forwarded from the current local branch."
                        ),
                    }
        _update_pending(repo, pending_ref, pending)
        return {"status": "pending", "pending": True}



def resolve_conflict(
    project_root: Path,
    vault_root: Path,
    conflict_id: str,
    relative_path: str,
    choice: str,
) -> dict[str, Any]:
    """Resolve one conflicting Markdown note by explicitly selecting a saved version."""
    if not _CONFLICT_ID_RE.fullmatch(conflict_id):
        raise GitSyncError("Invalid conflict identifier")
    if choice not in {"local", "remote"}:
        raise GitSyncError("Conflict choice must be local or remote")
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or "\\" in relative_path
        or "\x00" in relative_path
        or PurePosixPath(relative_path).is_absolute()
        or any(part in {"", ".", ".."} for part in relative_path.split("/"))
    ):
        raise GitSyncError("Conflict path must be a clean vault-relative path")
    repo, vault, common = _repo_paths(project_root, vault_root)
    vault_rel = _vault_rel(repo, vault)
    sync_dir = common / "scriptorium-sync"
    with _repo_lock(sync_dir):
        record_path = _conflict_dir(sync_dir) / f"{conflict_id}.json"
        record = _read_conflict_record(record_path)
        if record.get("vault_rel") != vault_rel:
            raise GitSyncError("Conflict record belongs to a different vault")
        entry = next(
            (
                item for item in record.get("entries", [])
                if isinstance(item, dict) and item.get("path") == relative_path
            ),
            None,
        )
        if entry is None:
            raise GitSyncError("Path is not part of this conflict")
        encoded = entry.get(choice)
        blob_id = entry.get(f"{choice}_blob")
        target = vault / Path(*Path(relative_path).parts)
        if not target.is_relative_to(vault):
            raise GitSyncError("Conflict path escapes the vault")
        with Vault(vault) as store:
            if blob_id is not None:
                if not isinstance(blob_id, str) or not re.fullmatch(r"[0-9a-f]{40,64}", blob_id):
                    raise GitSyncError("Conflict asset blob reference is invalid")
                data = _git(repo, ["cat-file", "blob", blob_id]).stdout
                if relative_path.casefold().endswith(".md"):
                    try:
                        store.write_text(relative_path, data.decode("utf-8"))
                    except UnicodeDecodeError as exc:
                        raise GitSyncError("Selected note version is not valid UTF-8") from exc
                else:
                    store.write_bytes(relative_path, data)
            elif encoded is None:
                try:
                    store.delete_text(relative_path)
                except VaultNotFound:
                    pass
            else:
                data = base64.b64decode(encoded, validate=True)
                if relative_path.casefold().endswith(".md"):
                    try:
                        store.write_text(relative_path, data.decode("utf-8"))
                    except UnicodeDecodeError as exc:
                        raise GitSyncError("Selected note version is not valid UTF-8") from exc
                else:
                    store.write_bytes(relative_path, data)
        entry["resolved"] = True
        entry["choice"] = choice
        temporary = record_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, indent=2), encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, record_path)
        remaining = [
            item for item in record.get("entries", [])
            if isinstance(item, dict) and not item.get("resolved")
        ]
        if remaining:
            return {
                "status": "conflict",
                "conflict_id": conflict_id,
                "remaining": [item.get("path") for item in remaining],
            }
        record_path.unlink()
        branch, remote, merge_ref = _branch_info(repo)
        _update_pending(repo, _pending_ref(remote, merge_ref, branch), None)
        _update_pending(
            repo,
            _synced_ref(remote, merge_ref, branch),
            record.get("remote_commit"),
        )
    # Re-snapshot the user's explicit choices against the current remote tip.
    return sync_vault(project_root, vault_root)
