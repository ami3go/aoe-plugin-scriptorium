"""Secure, local-first Markdown vault storage for Scriptorium.

The vault module deliberately has no Git, AoE, or UI dependencies. All paths
are vault-relative and all filesystem traversal is descriptor-anchored with
no-follow opens so a symlink cannot redirect an operation outside the root.
"""

from __future__ import annotations

import errno
import fcntl
import os
import re
import stat
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from typing import Any

import yaml


class VaultError(Exception):
    """Base class for safe, user-presentable vault failures."""


class InvalidVaultPath(VaultError):
    """A supplied path is not a valid vault-relative path."""


class VaultSecurityError(VaultError):
    """A path would cross a vault security boundary."""


class VaultNotFound(VaultError):
    """A requested note or file does not exist."""


class VaultConflict(VaultError):
    """A create-only operation would overwrite an existing file."""


class VaultFormatError(VaultError):
    """A Markdown note has invalid or unsupported frontmatter."""


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _safe_relative_parts(value: str | os.PathLike[str]) -> tuple[str, ...]:
    try:
        raw = os.fspath(value)
    except TypeError as exc:
        raise InvalidVaultPath("Vault paths must be strings") from exc
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise InvalidVaultPath("Vault path is empty or invalid")
    if raw.startswith("/") or "\\" in raw:
        raise InvalidVaultPath("Vault paths must be relative POSIX paths")
    if re.search(r"%(?:2f|5c)", raw, flags=re.IGNORECASE):
        raise InvalidVaultPath("Encoded path separators are not allowed")

    parts = tuple(raw.split("/"))
    if any(part in {"", ".", ".."} for part in parts):
        raise InvalidVaultPath("Vault path contains an invalid component")
    if ":" in parts[0]:
        raise InvalidVaultPath("Drive-qualified paths are not allowed")
    for part in parts:
        if part.endswith((".", " ")):
            raise InvalidVaultPath("Vault path components cannot end in dot or space")
        if any(ord(char) < 32 or ord(char) == 127 for char in part):
            raise InvalidVaultPath("Vault path contains a control character")
    return parts


def _translate_path_error(exc: OSError) -> VaultError:
    if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
        return VaultSecurityError("Vault path contains a symlink or non-directory component")
    if exc.errno == errno.ENOENT:
        return VaultNotFound("Vault path was not found")
    if exc.errno == errno.EEXIST:
        return VaultConflict("A vault file with that name already exists")
    return VaultError("Vault filesystem operation failed")


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise VaultError("Vault write did not complete")
        view = view[written:]


@dataclass(slots=True)
class Note:
    """A Markdown note with YAML frontmatter and an unchanged body string."""

    metadata: dict[str, Any] = field(default_factory=dict)
    body: str = ""

    @classmethod
    def create(
        cls,
        title: str,
        body: str,
        *,
        tags: list[str] | None = None,
        source: str = "user",
        session_id: str | None = None,
        link: str | None = None,
    ) -> Note:
        if not isinstance(title, str) or not title.strip():
            raise VaultFormatError("Note title must not be empty")
        if not isinstance(body, str):
            raise VaultFormatError("Note body must be text")
        if not isinstance(source, str) or source not in {"user", "agent"}:
            raise VaultFormatError("Note source must be user or agent")
        if session_id is not None and not isinstance(session_id, str):
            raise VaultFormatError("Note session metadata must be text")
        if link is not None and not isinstance(link, str):
            raise VaultFormatError("Note link metadata must be text")
        clean_tags = [] if tags is None else tags
        if not isinstance(clean_tags, list) or any(
            not isinstance(tag, str) or not tag.strip() for tag in clean_tags
        ):
            raise VaultFormatError("Note tags must be non-empty strings")

        metadata: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "title": title.strip(),
            "tags": list(dict.fromkeys(clean_tags)),
            "created": _utc_timestamp(),
            "updated": _utc_timestamp(),
            "source": source,
        }
        if session_id is not None:
            metadata["session"] = session_id
        if link is not None:
            metadata["link"] = link
        return cls(metadata=metadata, body=body)

    @property
    def id(self) -> str:
        value = self.metadata.get("id")
        return value if isinstance(value, str) else ""

    @property
    def title(self) -> str:
        value = self.metadata.get("title")
        return value if isinstance(value, str) else ""

    def touch(self) -> None:
        self.metadata["updated"] = _utc_timestamp()

    def to_markdown(self) -> str:
        if not isinstance(self.metadata, dict) or not isinstance(self.body, str):
            raise VaultFormatError("Note metadata or body is invalid")
        try:
            frontmatter = yaml.safe_dump(
                self.metadata,
                allow_unicode=True,
                default_flow_style=False,
                sort_keys=False,
            ).rstrip("\n")
        except yaml.YAMLError as exc:
            raise VaultFormatError("Note frontmatter cannot be serialized") from exc
        return f"---\n{frontmatter}\n---\n{self.body}"

    @classmethod
    def from_markdown(cls, markdown: str) -> Note:
        if not isinstance(markdown, str):
            raise VaultFormatError("Markdown note must be text")
        match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", markdown, re.DOTALL)
        if match is None:
            raise VaultFormatError("Markdown note is missing YAML frontmatter")
        try:
            metadata = yaml.safe_load(match.group(1))
        except yaml.YAMLError as exc:
            raise VaultFormatError("Markdown frontmatter is invalid YAML") from exc
        if not isinstance(metadata, dict):
            raise VaultFormatError("Markdown frontmatter must be a YAML mapping")
        if not isinstance(metadata.get("id"), str) or not metadata["id"]:
            raise VaultFormatError("Markdown frontmatter is missing a note id")
        if not isinstance(metadata.get("title"), str) or not metadata["title"]:
            raise VaultFormatError("Markdown frontmatter is missing a title")
        return cls(metadata=metadata, body=markdown[match.end() :])


class Vault:
    """Filesystem-backed Markdown vault with path and symlink containment."""

    _NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
    _DIRECTORY = getattr(os, "O_DIRECTORY", 0)
    _CLOEXEC = getattr(os, "O_CLOEXEC", 0)

    def __init__(self, root: str | os.PathLike[str]) -> None:
        requested_root = Path(root).expanduser()
        requested_root.mkdir(parents=True, exist_ok=True)
        self.root = requested_root.resolve(strict=True)
        if not self.root.is_dir():
            raise VaultError("Vault root must be a directory")
        if not self._NOFOLLOW or not self._DIRECTORY or os.open not in os.supports_dir_fd:
            raise VaultSecurityError("This platform cannot enforce safe vault path traversal")
        try:
            self._root_fd = os.open(
                self.root,
                os.O_RDONLY | self._DIRECTORY | self._NOFOLLOW | self._CLOEXEC,
            )
        except OSError as exc:
            raise VaultError("Vault root could not be opened safely") from exc
        if not stat.S_ISDIR(os.fstat(self._root_fd).st_mode):
            os.close(self._root_fd)
            raise VaultError("Vault root must be a directory")
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            os.close(self._root_fd)
            self._closed = True

    def __enter__(self) -> Vault:  # noqa: PYI034 - keep Python 3.10 compatibility
        if self._closed:
            raise VaultError("Vault is closed")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise VaultError("Vault is closed")

    def _open_directory(self, parts: tuple[str, ...], *, create: bool) -> int:
        self._ensure_open()
        fd = os.dup(self._root_fd)
        flags = os.O_RDONLY | self._DIRECTORY | self._NOFOLLOW | self._CLOEXEC
        try:
            for part in parts:
                if create:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                try:
                    next_fd = os.open(part, flags, dir_fd=fd)
                except OSError as exc:
                    raise _translate_path_error(exc) from None
                if not stat.S_ISDIR(os.fstat(next_fd).st_mode):
                    os.close(next_fd)
                    raise VaultSecurityError("Vault path component is not a directory")
                os.close(fd)
                fd = next_fd
            return fd
        except Exception:
            os.close(fd)
            raise

    def _open_parent(
        self, path: str | os.PathLike[str], *, create: bool
    ) -> tuple[int, str]:
        parts = _safe_relative_parts(path)
        parent_fd = self._open_directory(parts[:-1], create=create)
        return parent_fd, parts[-1]

    def _read_bytes(self, path: str | os.PathLike[str]) -> bytes:
        parent_fd, name = self._open_parent(path, create=False)
        fd = -1
        try:
            try:
                fd = os.open(
                    name,
                    os.O_RDONLY | self._NOFOLLOW | self._CLOEXEC,
                    dir_fd=parent_fd,
                )
            except OSError as exc:
                raise _translate_path_error(exc) from None
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise VaultSecurityError("Vault reads require a regular, unlinked file")
            chunks: list[bytes] = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            if fd >= 0:
                os.close(fd)
            os.close(parent_fd)

    def read_text(self, path: str | os.PathLike[str]) -> str:
        try:
            return self._read_bytes(path).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise VaultFormatError("Vault file is not valid UTF-8") from exc

    def _write_temp(self, parent_fd: int, name: str, data: bytes) -> str:
        temp_name = f".{name}.{uuid.uuid4().hex}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | self._NOFOLLOW | self._CLOEXEC
        fd = -1
        try:
            fd = os.open(temp_name, flags, 0o600, dir_fd=parent_fd)
            _write_all(fd, data)
            os.fsync(fd)
            return temp_name
        except (OSError, VaultError) as exc:
            created = fd >= 0
            if created:
                os.close(fd)
                fd = -1
            if created:
                try:
                    os.unlink(temp_name, dir_fd=parent_fd)
                except FileNotFoundError:
                    pass
            if isinstance(exc, VaultError):
                raise
            raise VaultError("Vault file could not be written") from exc
        finally:
            if fd >= 0:
                os.close(fd)

    def read_bytes(self, path: str | os.PathLike[str]) -> bytes:
        """Read a regular, single-link file without following its final path."""
        return self._read_bytes(path)

    def write_bytes(self, path: str | os.PathLike[str], content: bytes) -> None:
        """Atomically replace a regular file without following its final path."""
        if not isinstance(content, bytes):
            raise VaultFormatError("Vault content must be bytes")
        parent_fd, name = self._open_parent(path, create=True)
        temp_name: str | None = None
        try:
            try:
                existing = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            if existing is not None and (
                stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode)
            ):
                raise VaultSecurityError("Vault writes require a regular file target")
            temp_name = self._write_temp(parent_fd, name, content)
            try:
                os.replace(
                    temp_name,
                    name,
                    src_dir_fd=parent_fd,
                    dst_dir_fd=parent_fd,
                )
            except OSError as exc:
                raise VaultError("Vault file could not be published atomically") from exc
            temp_name = None
            os.fsync(parent_fd)
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name, dir_fd=parent_fd)
                except FileNotFoundError:
                    pass
            os.close(parent_fd)

    def create_bytes(self, path: str | os.PathLike[str], content: bytes) -> None:
        """Atomically create a new binary file, refusing to replace any existing entry."""
        if not isinstance(content, bytes):
            raise VaultFormatError("Vault content must be bytes")
        parent_fd, name = self._open_parent(path, create=True)
        temp_name: str | None = None
        try:
            try:
                existing = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            if existing is not None:
                if stat.S_ISLNK(existing.st_mode):
                    raise VaultSecurityError("Vault create target cannot be a symlink")
                raise VaultConflict("A vault file with that name already exists")
            temp_name = self._write_temp(parent_fd, name, content)
            try:
                os.link(
                    temp_name,
                    name,
                    src_dir_fd=parent_fd,
                    dst_dir_fd=parent_fd,
                    follow_symlinks=False,
                )
            except FileExistsError:
                raise VaultConflict("A vault file with that name already exists") from None
            except OSError as exc:
                raise VaultError("Vault file could not be published atomically") from exc
            os.unlink(temp_name, dir_fd=parent_fd)
            temp_name = None
            os.fsync(parent_fd)
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name, dir_fd=parent_fd)
                except FileNotFoundError:
                    pass
            os.close(parent_fd)

    def write_text(self, path: str | os.PathLike[str], content: str) -> None:
        """Atomically replace a regular UTF-8 text file."""
        if not isinstance(content, str):
            raise VaultFormatError("Vault content must be text")
        self.write_bytes(path, content.encode("utf-8"))

    def create_text(self, path: str | os.PathLike[str], content: str) -> None:
        """Atomically create a new UTF-8 text file."""
        if not isinstance(content, str):
            raise VaultFormatError("Vault content must be text")
        self.create_bytes(path, content.encode("utf-8"))

    def delete_text(self, path: str | os.PathLike[str]) -> None:
        parent_fd, name = self._open_parent(path, create=False)
        try:
            try:
                info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                raise VaultNotFound("Vault file was not found") from None
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise VaultSecurityError("Vault delete requires a regular, unlinked file")
            try:
                os.unlink(name, dir_fd=parent_fd)
                os.fsync(parent_fd)
            except OSError as exc:
                raise VaultError("Vault file could not be deleted") from exc
        finally:
            os.close(parent_fd)

    def list_markdown(self) -> list[str]:
        """List Markdown files without following symlinks or hard-linked files."""
        self._ensure_open()
        found: list[str] = []

        def walk(directory_fd: int, prefix: str, depth: int) -> None:
            if depth > 64:
                raise VaultSecurityError("Vault directory nesting exceeds the safety limit")
            try:
                names = sorted(os.listdir(directory_fd))
            except OSError as exc:
                raise VaultError("Vault directory could not be listed") from exc
            for name in names:
                if name in {".", ".."}:
                    continue
                try:
                    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                relative = f"{prefix}/{name}" if prefix else name
                if stat.S_ISLNK(info.st_mode):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    try:
                        child_fd = os.open(
                            name,
                            os.O_RDONLY | self._DIRECTORY | self._NOFOLLOW | self._CLOEXEC,
                            dir_fd=directory_fd,
                        )
                    except OSError as exc:
                        raise VaultSecurityError(
                            "Vault directory changed during listing"
                        ) from exc
                    try:
                        walk(child_fd, relative, depth + 1)
                    finally:
                        os.close(child_fd)
                elif (
                    stat.S_ISREG(info.st_mode)
                    and info.st_nlink == 1
                    and name.casefold().endswith(".md")
                ):
                    found.append(relative)

        root_fd = os.dup(self._root_fd)
        try:
            walk(root_fd, "", 0)
        finally:
            os.close(root_fd)
        return found

    @contextmanager
    def _mutation_lock(self):
        """Serialize note-level mutations across worker and MCP processes."""
        self._ensure_open()
        name = ".scriptorium-mutation.lock"
        flags = os.O_CREAT | os.O_RDWR | self._NOFOLLOW | self._CLOEXEC
        try:
            fd = os.open(name, flags, 0o600, dir_fd=self._root_fd)
        except OSError as exc:
            raise VaultSecurityError("Vault mutation lock could not be opened safely") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise VaultSecurityError(
                    "Vault mutation lock must be a regular single-link file"
                )
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def create_note(self, note: Note, *, folder: str = "scrolls") -> str:
        if not isinstance(note, Note) or not note.id or not note.title:
            raise VaultFormatError("create_note requires a note with an id and title")
        folder_parts = _safe_relative_parts(folder)
        slug = re.sub(
            r"[^\w-]+",
            "-",
            unicodedata.normalize("NFKC", note.title).casefold(),
            flags=re.UNICODE,
        )
        slug = re.sub(r"-+", "-", slug).strip("-_")[:64] or "note"
        path = "/".join((*folder_parts, f"{slug}-{note.id[:8]}.md"))
        with self._mutation_lock():
            self.create_text(path, note.to_markdown())
        return path

    def read_note(self, path: str | os.PathLike[str]) -> Note:
        return Note.from_markdown(self.read_text(path))

    def update_note(self, path: str | os.PathLike[str], note: Note) -> None:
        if not isinstance(note, Note):
            raise VaultFormatError("update_note requires a Note")
        with self._mutation_lock():
            existing = self.read_note(path)
            if existing.id != note.id:
                raise VaultConflict("Updated note id does not match the stored note")
            note.touch()
            self.write_text(path, note.to_markdown())

    def delete_note(self, path: str | os.PathLike[str]) -> None:
        with self._mutation_lock():
            self.delete_text(path)
