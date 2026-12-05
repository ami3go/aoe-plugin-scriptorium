"""JSON-RPC 2.0 worker and durable note commands for Scriptorium.

AoE command invocations are notifications. The worker uses correlated JSON-RPC
requests on the same stdio stream for host APIs such as sessions.list,
config.get, sessions.last_turn.get, and ui.state.set.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import sys
import threading
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, TextIO
from urllib.parse import quote

from .git_sync import GitSyncError, resolve_conflict, sync_vault
from .index import NoteIndex
from .vault import Note, Vault, VaultConflict, VaultError, VaultNotFound

PLUGIN_ID = "dev.ami3go.scriptorium"
COMMAND_PREFIX = f"plugin.{PLUGIN_ID}."
JSONRPC_METHOD = "plugin.command.invoke"
INK_ACTION_METHOD = "scriptorium.ink"
INK_DAILY_ACTION_METHOD = "scriptorium.ink_daily"
OPEN_NOTE_METHOD = "scriptorium.open_note"
SEARCH_NOTES_METHOD = "scriptorium.search_notes"
LIST_NOTES_METHOD = "scriptorium.list_notes"
SYNC_ACTION_METHOD = "scriptorium.sync_now"
RESOLVE_CONFLICT_ACTION_METHOD = "scriptorium.resolve_conflict"
REPLACE_NOTE_METHOD = "scriptorium.replace_note"
APPEND_NOTE_METHOD = "scriptorium.append_note"
SEARCH_COMPOSER_METHOD = "scriptorium.search_from_composer"
EDIT_COMPOSER_METHOD = "scriptorium.prepare_note_edit"
OPEN_TODAY_METHOD = "scriptorium.open_today"
IMPORT_ASSET_METHOD = "scriptorium.import_asset"
PANE_ID = "scriptorium_pane"
_SELECTED_NOTE_PATHS: dict[str, str] = {}
_SELECTED_NOTE_LOCK = threading.Lock()
_PANE_PUBLISHED: set[str] = set()
_PANE_PUBLISHED_LOCK = threading.Lock()
MAX_CAPTURE_CHARS = 16_000
MAX_ASSET_BYTES = 10 * 1024 * 1024
ASSET_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".txt", ".csv", ".json", ".log", ".md", ".zip"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_MISSING = object()


class RpcFault(Exception):
    """An expected JSON-RPC failure with a stable public error code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class HostRpc:
    """Synchronous, correlated client for AoE host RPCs over worker stdio."""

    def __init__(
        self,
        stdin: TextIO,
        stdout: TextIO,
        stderr: TextIO,
    ) -> None:
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self._next_id = 0

    def call(self, method: str, params: dict[str, Any]) -> Any:
        self._next_id += 1
        request_id = f"p-{self._next_id}"
        request = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        }
        self.stdout.write(json.dumps(request, allow_nan=False) + "\n")
        self.stdout.flush()

        while True:
            line = self.stdin.readline()
            if not line:
                raise RpcFault(-32603, "AoE host connection closed")

            try:
                message = json.loads(line, parse_constant=_reject_json_constant)
            except (json.JSONDecodeError, ValueError):
                self.stderr.write("Ignored malformed host RPC stream message\n")
                continue

            if not isinstance(message, dict):
                continue

            # Host notifications may arrive while a request is outstanding.
            # They are fire-and-forget and must never be answered.
            if isinstance(message.get("method"), str):
                if "id" in message:
                    response = {
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "error": {"code": -32601, "message": "Method not found"},
                    }
                    self.stdout.write(json.dumps(response, allow_nan=False) + "\n")
                    self.stdout.flush()
                continue

            if message.get("id") != request_id:
                continue
            if isinstance(message.get("error"), dict):
                raise RpcFault(-32000, "AoE host request failed")
            if "result" not in message:
                raise RpcFault(-32603, "AoE host returned an invalid response")
            return message["result"]


def _result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def _valid_id(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if value is None or isinstance(value, str):
        return True
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _require_host(host_rpc: HostRpc | Any | None) -> Any:
    if host_rpc is None:
        raise RpcFault(-32603, "Host RPC is unavailable")
    return host_rpc


def _selected_note_for_action(
    vault: Vault,
    session_id: Any,
    params: dict[str, Any],
) -> tuple[str, Note]:
    with _SELECTED_NOTE_LOCK:
        path = _SELECTED_NOTE_PATHS.get(session_id) if isinstance(session_id, str) else None
    if not path:
        raise RpcFault(-32004, "Select a note in the Scriptorium pane first")
    expected_path = params.get("path")
    expected_note_id = params.get("note_id")
    if expected_path is not None and expected_path != path:
        raise RpcFault(-32009, "The selected note changed; refresh the pane before saving")
    try:
        note = vault.read_note(path)
    except VaultError as exc:
        raise RpcFault(-32004, "The selected note is no longer available") from exc
    if expected_note_id is not None and expected_note_id != note.id:
        raise RpcFault(-32009, "The selected note changed; refresh the pane before saving")
    return path, note


def _session_and_vault(host_rpc: Any, session_id: Any) -> tuple[dict[str, Any], Vault]:
    if not isinstance(session_id, str) or not session_id.strip():
        raise RpcFault(-32602, "A session_id is required")

    sessions_result = host_rpc.call("sessions.list", {})
    sessions = sessions_result.get("sessions") if isinstance(sessions_result, dict) else None
    if not isinstance(sessions, list):
        raise RpcFault(-32603, "AoE returned an invalid session list")
    session = next(
        (
            item
            for item in sessions
            if isinstance(item, dict) and item.get("id") == session_id
        ),
        None,
    )
    if session is None:
        raise RpcFault(-32004, "Session was not found")
    if session.get("trashed") or session.get("archived"):
        raise RpcFault(-32004, "Archived or trashed sessions cannot be used")

    project_path = session.get("project_path")
    if not isinstance(project_path, str) or not project_path:
        raise RpcFault(-32004, "Session has no project directory")
    try:
        project_root = Path(project_path).resolve(strict=True)
    except OSError as exc:
        raise RpcFault(-32004, "Session project directory is unavailable") from exc
    if not project_root.is_dir():
        raise RpcFault(-32004, "Session project directory is unavailable")

    config = host_rpc.call(
        "config.get",
        {"key": "vault_path", "project_path": str(project_root)},
    )
    configured_path = config.get("value") if isinstance(config, dict) else None
    if configured_path is None:
        configured_path = "notes"
    if (
        not isinstance(configured_path, str)
        or not configured_path
        or "\\" in configured_path
        or "\x00" in configured_path
    ):
        raise RpcFault(-32603, "Configured vault path is invalid")

    raw_parts = configured_path.split("/")
    relative = PurePosixPath(configured_path)
    if (
        relative.is_absolute()
        or any(part in {"", ".", ".."} for part in raw_parts)
        or (raw_parts and ":" in raw_parts[0])
    ):
        raise RpcFault(-32603, "Vault path must be a clean relative project path")

    candidate = (project_root / Path(*relative.parts)).resolve(strict=False)
    if not candidate.is_relative_to(project_root):
        raise RpcFault(-32603, "Vault path escapes the session project")

    try:
        vault = Vault(candidate)
    except VaultError as exc:
        raise RpcFault(-32603, "Vault could not be opened safely") from exc
    return session, vault


def _daily_note(vault: Vault, day: str) -> tuple[str, Note]:
    path = f"daily/{day}.md"
    try:
        return path, vault.read_note(path)
    except VaultNotFound:
        note = Note.create(f"Daily Scroll — {day}", "", tags=["daily"])
        try:
            vault.create_text(path, note.to_markdown())
            return path, note
        except VaultConflict:
            return path, vault.read_note(path)







def _push_composer_capture(
    host_rpc: Any,
    session_id: str,
    *,
    selected_note: Note | None = None,
    selected_path: str | None = None,
) -> None:
    edit_text = selected_note.body if selected_note is not None else ""
    edit_allowed = (
        selected_note is not None
        and selected_path is not None
        and len(edit_text.encode("utf-8")) <= 16 * 1024
    )
    edit_operation_id = (
        "scriptorium-edit-"
        + hashlib.sha256(
            (
                f"{selected_path}\\0{selected_note.id}\\0"
                f"{selected_note.metadata.get('updated', '')}\\0{edit_text}"
            ).encode()
        ).hexdigest()[:24]
        if edit_allowed and selected_note is not None and selected_path is not None
        else None
    )
    actions = [
        (
            "scriptorium_capture",
            {
                "label": "Ink to Inbox",
                "method": INK_ACTION_METHOD,
                "icon": "inbox",
                "tooltip": "Save the current composer draft as a new Inbox note.",
            },
        ),
        (
            "scriptorium_daily_capture",
            {
                "label": "Append to Daily",
                "method": INK_DAILY_ACTION_METHOD,
                "icon": "calendar-plus",
                "tooltip": "Append the current composer draft to today's Daily Scroll.",
            },
        ),
        (
            "scriptorium_search_notes",
            {
                "label": "Search notes",
                "method": SEARCH_COMPOSER_METHOD,
                "icon": "search",
                "tooltip": "Search the vault using the current composer text.",
            },
        ),
        (
            "scriptorium_import_asset",
            {
                "label": "Import attachment",
                "method": IMPORT_ASSET_METHOD,
                "icon": "paperclip",
                "tooltip": (
                    "Enter a project-relative file path in the composer, then import it "
                    "into this note's assets."
                    if selected_note is not None
                    else "Select a note before importing an attachment."
                ),
                "disabled": selected_note is None,
            },
        ),
        (
            "scriptorium_edit_note",
            {
                "label": "Edit selected note",
                "method": EDIT_COMPOSER_METHOD,
                "icon": "edit-3",
                "tooltip": (
                    "Load the selected note into the composer. Edit it there, "
                    "then choose Replace selected note to save."
                    if edit_allowed
                    else "Select a note no larger than 16 KiB to edit it in the composer."
                ),
                "disabled": not edit_allowed,
                **(
                    {
                        "draft_operation": {
                            "kind": "set-text",
                            "id": edit_operation_id,
                            "text": edit_text,
                        }
                    }
                    if edit_allowed
                    else {}
                ),
            },
        ),
        (
            "scriptorium_replace_note",
            {
                "label": "Replace selected note",
                "method": REPLACE_NOTE_METHOD,
                "icon": "save",
                "tooltip": "Replace the selected note body with the current composer draft.",
                "disabled": selected_note is None,
            },
        ),
        (
            "scriptorium_append_note",
            {
                "label": "Append to selected note",
                "method": APPEND_NOTE_METHOD,
                "icon": "file-plus",
                "tooltip": "Append the current composer draft to the selected note.",
                "disabled": selected_note is None,
            },
        ),
    ]
    for action_id, payload in actions:
        try:
            host_rpc.call(
                "ui.state.set",
                {
                    "slot": "composer-action",
                    "id": action_id,
                    "session_id": session_id,
                    "payload": payload,
                },
            )
        except RpcFault:
            host_rpc.stderr.write(
                f"Scriptorium could not publish composer action {action_id}\n"
            )


def _read_project_asset(project_root: Path, relative_path: str) -> tuple[str, bytes]:
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or "\\" in relative_path
        or "\x00" in relative_path
        or PurePosixPath(relative_path).is_absolute()
        or any(part in {"", ".", ".."} for part in relative_path.split("/"))
    ):
        raise RpcFault(-32602, "Attachment path must be a clean project-relative path")
    suffix = PurePosixPath(relative_path).suffix.casefold()
    if suffix not in ASSET_EXTENSIONS:
        raise RpcFault(-32602, "Attachment type is not supported")
    root = project_root.resolve(strict=True)
    directory_flag = getattr(os, "O_DIRECTORY", 0)
    nofollow_flag = getattr(os, "O_NOFOLLOW", 0)
    cloexec_flag = getattr(os, "O_CLOEXEC", 0)
    root_fd = os.open(root, os.O_RDONLY | directory_flag | cloexec_flag)
    parent_fd = root_fd
    file_fd = -1
    try:
        parts = relative_path.split("/")
        for part in parts[:-1]:
            child_fd = os.open(
                part,
                os.O_RDONLY | directory_flag | nofollow_flag | cloexec_flag,
                dir_fd=parent_fd,
            )
            if parent_fd != root_fd:
                os.close(parent_fd)
            parent_fd = child_fd
        file_fd = os.open(
            parts[-1],
            os.O_RDONLY | nofollow_flag | cloexec_flag,
            dir_fd=parent_fd,
        )
        before = os.fstat(file_fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise RpcFault(-32602, "Attachment must be a regular, single-link file")
        if before.st_size > MAX_ASSET_BYTES:
            raise RpcFault(-32602, "Attachment exceeds the 10 MiB import limit")
        content = bytearray()
        while True:
            chunk = os.read(file_fd, min(64 * 1024, MAX_ASSET_BYTES + 1 - len(content)))
            if not chunk:
                break
            content.extend(chunk)
            if len(content) > MAX_ASSET_BYTES:
                raise RpcFault(-32602, "Attachment exceeds the 10 MiB import limit")
        after = os.fstat(file_fd)
        if (
            before.st_dev != after.st_dev
            or before.st_ino != after.st_ino
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or len(content) != after.st_size
        ):
            raise RpcFault(-32009, "Attachment changed while it was being imported")
        return PurePosixPath(relative_path).name, bytes(content)
    except FileNotFoundError as exc:
        raise RpcFault(-32004, "Attachment file was not found") from exc
    except OSError as exc:
        raise RpcFault(-32004, "Attachment could not be read safely") from exc
    finally:
        if file_fd >= 0:
            os.close(file_fd)
        if parent_fd != root_fd:
            os.close(parent_fd)
        os.close(root_fd)


def _import_asset(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    relative_path = _composer_text(params, allow_empty=False).strip()
    if len(relative_path) > 1024:
        raise RpcFault(-32602, "Attachment path is too long")
    session, vault = _session_and_vault(host_rpc, session_id)
    try:
        note_path, note = _selected_note_for_action(vault, session_id, params)

        filename, content = _read_project_asset(Path(session["project_path"]), relative_path)
        suffix = PurePosixPath(filename).suffix.casefold()
        stem = PurePosixPath(filename).stem
        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip(".-_") or "attachment"
        digest = hashlib.sha256(content).hexdigest()[:12]
        destination = f"assets/{safe_stem}-{digest}{suffix}"
        try:
            vault.create_bytes(destination, content)
        except VaultConflict:
            if vault.read_bytes(destination) != content:
                raise RpcFault(-32009, "A different attachment already occupies the destination")
        link = (
            f"![{safe_stem}]({destination})"
            if suffix in IMAGE_EXTENSIONS
            else f"[{safe_stem}{suffix}]({destination})"
        )
        already_linked = link in note.body
        if not already_linked:
            separator = (
                ""
                if not note.body or note.body.endswith("\n\n")
                else "\n" if note.body.endswith("\n") else "\n\n"
            )
            note.body = f"{note.body}{separator}{link}\n"
            vault.update_note(note_path, note)
        _push_vault_pane(
            host_rpc,
            session_id,
            vault,
            selected_path=note_path,
            project_root=Path(session["project_path"]),
        )
        return {
            "ok": True,
            "action": "import_asset",
            "path": destination,
            "note_path": note_path,
            "bytes": len(content),
            "duplicate_link": already_linked,
        }
    finally:
        vault.close()


def _prepare_note_edit(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    session, vault = _session_and_vault(host_rpc, session_id)
    try:
        path, note = _selected_note_for_action(vault, session_id, params)
        if len(note.body.encode("utf-8")) > 16 * 1024:
            raise RpcFault(-32009, "The selected note exceeds the host composer edit limit")
        _push_vault_pane(
            host_rpc,
            session_id,
            vault,
            selected_path=path,
            project_root=Path(session["project_path"]),
        )
        return {"ok": True, "action": "prepare_note_edit", "path": path}
    finally:
        vault.close()


def _composer_text(params: dict[str, Any], *, allow_empty: bool) -> str:
    composer = params.get("composer")
    if not isinstance(composer, dict) or not isinstance(composer.get("text"), str):
        raise RpcFault(-32602, "The composer snapshot is missing")
    text = composer["text"]
    if len(text) > MAX_CAPTURE_CHARS or "\x00" in text:
        raise RpcFault(-32602, "Composer text is too large or contains invalid characters")
    if not allow_empty and not text.strip():
        raise RpcFault(-32602, "Composer text must not be empty")
    return text


def _update_selected_note(
    host_rpc: Any,
    params: dict[str, Any],
    *,
    append: bool,
) -> dict[str, Any]:
    session_id = params.get("session_id")
    text = _composer_text(params, allow_empty=not append)
    session, vault = _session_and_vault(host_rpc, session_id)
    try:
        path, note = _selected_note_for_action(vault, session_id, params)
        if append:
            separator = (
                ""
                if not note.body or note.body.endswith("\n\n")
                else "\n" if note.body.endswith("\n") else "\n\n"
            )
            note.body = f"{note.body}{separator}{text.rstrip()}\n"
        else:
            note.body = text
        vault.update_note(path, note)
        _push_vault_pane(
            host_rpc,
            session_id,
            vault,
            selected_path=path,
            project_root=Path(session["project_path"]),
        )
        return {
            "ok": True,
            "action": "append_note" if append else "replace_note",
            "path": path,
        }
    finally:
        vault.close()




def _daily_scroll(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    session, vault = _session_and_vault(host_rpc, session_id)
    try:
        day = datetime.now().astimezone().date().isoformat()
        path, note = _daily_note(vault, day)
        _push_vault_pane(
            host_rpc,
            session_id,
            vault,
            selected_path=path,
            project_root=Path(session["project_path"]),
        )
        return {"ok": True, "action": "daily_scroll", "path": path, "note_id": note.id}
    finally:
        vault.close()


def _ink(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    text = params.get("text")
    if text is None:
        composer = params.get("composer")
        text = composer.get("text") if isinstance(composer, dict) else None
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_CAPTURE_CHARS:
        raise RpcFault(-32602, "Ink requires non-empty text of at most 16000 characters")
    if "\x00" in text:
        raise RpcFault(-32602, "Ink text contains an invalid character")

    target = params.get("target", "inbox")
    if not isinstance(target, str) or target not in {"inbox", "daily"}:
        raise RpcFault(-32602, "Ink target must be inbox or daily")

    session, vault = _session_and_vault(host_rpc, session_id)
    try:
        if target == "daily":
            day = datetime.now().astimezone().date().isoformat()
            path, note = _daily_note(vault, day)
            timestamp = datetime.now().astimezone().strftime("%H:%M")
            separator = "\n\n" if note.body.strip() else ""
            note.body = (
                f"{note.body.rstrip()}{separator}## {timestamp}\n\n{text.strip()}\n"
            )
            vault.update_note(path, note)
        else:
            title = params.get("title")
            if not isinstance(title, str) or not title.strip():
                title = next(
                    (
                        line.strip().lstrip("#").strip()
                        for line in text.splitlines()
                        if line.strip()
                    ),
                    "Quick capture",
                )[:100]
            note = Note.create(title, text.rstrip() + "\n", tags=["inbox"])
            path = vault.create_note(note, folder="inbox")

        _push_vault_pane(
            host_rpc,
            session_id,
            vault,
            selected_path=path,
            project_root=Path(session["project_path"]),
        )
        return {"ok": True, "action": "ink", "path": path, "note_id": note.id}
    finally:
        vault.close()


def _save_reply(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        raise RpcFault(-32602, "A session_id is required")

    try:
        turn = host_rpc.call("sessions.last_turn.get", {"session_id": session_id})
    except RpcFault as exc:
        # Reading transcripts needs session.transcript.read (plugin API 32+), which
        # this manifest does not request so that stable AoE hosts can load it.
        raise RpcFault(
            -32004,
            "Save Agent Reply is not available on this AoE version",
        ) from exc
    if not isinstance(turn, dict):
        raise RpcFault(-32603, "AoE returned an invalid transcript response")
    turn_id = turn.get("turn_id")
    text = turn.get("text")
    if not isinstance(turn_id, str) or not turn_id:
        raise RpcFault(-32603, "AoE returned an invalid turn identifier")
    if not isinstance(text, str) or not text.strip():
        raise RpcFault(-32004, "The session has no completed text reply to save")

    session, vault = _session_and_vault(host_rpc, session_id)
    try:
        turn_key = json.dumps([session_id, turn_id], ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(turn_key.encode()).hexdigest()[:20]
        path = f"scrolls/agent-reply-{digest}.md"
        try:
            existing = vault.read_note(path)
        except VaultNotFound:
            existing = None
        if existing is not None:
            if (
                existing.metadata.get("turn_id") == turn_id
                and existing.metadata.get("session") == session_id
            ):
                _push_vault_pane(
                    host_rpc,
                    session_id,
                    vault,
                    selected_path=path,
                    project_root=Path(session["project_path"]),
                )
                return {"ok": True, "action": "save_reply", "path": path, "duplicate": True}
            raise RpcFault(-32009, "An unrelated note already occupies the reply path")

        ended_at = turn.get("at")
        stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        note = Note.create(
            f"Agent reply — {stamp}",
            text.rstrip() + "\n",
            tags=["agent", "reply"],
            source="agent",
            session_id=session_id,
        )
        note.metadata["turn_id"] = turn_id
        if isinstance(ended_at, str):
            note.metadata["turn_ended_at"] = ended_at
        note.metadata["truncated"] = bool(turn.get("truncated", False))
        note.metadata["mid_turn"] = bool(turn.get("mid_turn", False))
        try:
            vault.create_text(path, note.to_markdown())
        except VaultConflict:
            existing = vault.read_note(path)
            if (
                existing.metadata.get("turn_id") != turn_id
                or existing.metadata.get("session") != session_id
            ):
                raise RpcFault(-32009, "An unrelated note already occupies the reply path")
            _push_vault_pane(
                host_rpc,
                session_id,
                vault,
                selected_path=path,
                project_root=Path(session["project_path"]),
            )
            return {"ok": True, "action": "save_reply", "path": path, "duplicate": True}
        _push_vault_pane(
            host_rpc,
            session_id,
            vault,
            selected_path=path,
            project_root=Path(session["project_path"]),
        )
        return {"ok": True, "action": "save_reply", "path": path, "duplicate": False}
    finally:
        vault.close()


def _link_context(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    note_path = params.get("note_path")
    file_path = params.get("file_path")
    if not isinstance(note_path, str) or not note_path:
        raise RpcFault(-32602, "Link Context requires a vault-relative note path")

    session, vault = _session_and_vault(host_rpc, session_id)
    project_root = Path(session["project_path"]).resolve(strict=True)
    try:
        try:
            note = vault.read_note(note_path)
        except VaultError as exc:
            raise RpcFault(-32004, "The note to link was not found") from exc

        additions: list[dict[str, Any]] = [
            {"kind": "session", "session_id": session_id},
            {
                "kind": "worktree",
                "name": project_root.name,
                "fingerprint": hashlib.sha256(str(project_root).encode()).hexdigest()[:16],
            },
        ]
        if file_path is not None:
            if (
                not isinstance(file_path, str)
                or not file_path
                or "\\" in file_path
                or "\x00" in file_path
                or PurePosixPath(file_path).is_absolute()
                or any(part in {"", ".", ".."} for part in file_path.split("/"))
            ):
                raise RpcFault(-32602, "File context must be a clean project-relative path")
            try:
                candidate = (
                    project_root / Path(*PurePosixPath(file_path).parts)
                ).resolve(strict=True)
            except OSError as exc:
                raise RpcFault(-32004, "File context is unavailable") from exc
            if not candidate.is_relative_to(project_root) or not candidate.is_file():
                raise RpcFault(-32602, "File context is outside the project or is not a file")
            additions.append({"kind": "file", "path": file_path})

        current = note.metadata.get("context_links", [])
        normalized = [item for item in current if isinstance(item, dict)] if isinstance(current, list) else []
        for addition in additions:
            if addition not in normalized:
                normalized.append(addition)
        note.metadata["context_links"] = normalized
        vault.update_note(note_path, note)
        _push_vault_pane(
            host_rpc,
            session_id,
            vault,
            selected_path=note_path,
            project_root=project_root,
        )
        return {
            "ok": True,
            "action": "link_context",
            "path": note_path,
            "link_count": len(normalized),
        }
    finally:
        vault.close()


def _context_file_status(project_root: Path, relative_path: Any) -> str:
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or "\\" in relative_path
        or "\x00" in relative_path
        or PurePosixPath(relative_path).is_absolute()
        or any(part in {"", ".", ".."} for part in relative_path.split("/"))
    ):
        return "stale"
    try:
        root = project_root.resolve(strict=True)
        target = (root / Path(*PurePosixPath(relative_path).parts)).resolve(strict=False)
        return "available" if target.is_relative_to(root) and target.is_file() else "stale"
    except OSError:
        return "stale"


def _push_vault_pane(
    host_rpc: Any,
    session_id: str,
    vault: Vault,
    *,
    selected_path: str | None = None,
    notice: str | None = None,
    notice_tone: str = "neutral",
    conflicts: list[dict[str, Any]] | None = None,
    project_root: Path | None = None,
) -> None:
    """Render a navigable note browser or selected-note preview using AoE pane blocks."""
    blocks: list[dict[str, Any]] = [{"kind": "heading", "text": "Scriptorium vault"}]
    if notice:
        blocks.append({"kind": "note", "tone": notice_tone, "text": notice})
    if conflicts:
        conflict_children: list[dict[str, Any]] = []
        for conflict in conflicts:
            conflict_id = conflict.get("conflict_id")
            for path in conflict.get("paths", []):
                if not isinstance(conflict_id, str) or not isinstance(path, str):
                    continue
                conflict_children.extend(
                    [
                        {"kind": "row", "label": path, "icon": "file-warning", "tone": "warn"},
                        {
                            "kind": "action",
                            "label": "Keep local",
                            "icon": "laptop",
                            "method": RESOLVE_CONFLICT_ACTION_METHOD,
                            "params": {
                                "conflict_id": conflict_id,
                                "path": path,
                                "choice": "local",
                            },
                        },
                        {
                            "kind": "action",
                            "label": "Keep remote",
                            "icon": "cloud-download",
                            "method": RESOLVE_CONFLICT_ACTION_METHOD,
                            "params": {
                                "conflict_id": conflict_id,
                                "path": path,
                                "choice": "remote",
                            },
                        },
                    ]
                )
        blocks.append(
            {
                "kind": "section",
                "title": "Unresolved note conflicts",
                "tone": "warn",
                "children": conflict_children,
            }
        )

    selected_note_for_actions: Note | None = None
    if selected_path is not None:
        try:
            note = vault.read_note(selected_path)
            selected_note_for_actions = note
            with _SELECTED_NOTE_LOCK:
                _SELECTED_NOTE_PATHS[session_id] = selected_path
        except VaultError:
            with _SELECTED_NOTE_LOCK:
                _SELECTED_NOTE_PATHS.pop(session_id, None)
            blocks.append(
                {"kind": "note", "tone": "danger", "text": "The selected note is unavailable."}
            )
        else:
            blocks.extend(
                [
                    {
                        "kind": "action",
                        "label": "All notes",
                        "icon": "arrow-left",
                        "method": LIST_NOTES_METHOD,
                    },
                    {
                        "kind": "action",
                        "label": "Today",
                        "icon": "calendar-days",
                        "method": OPEN_TODAY_METHOD,
                    },
                    {"kind": "heading", "text": note.title},
                    {
                        "kind": "row",
                        "label": "Vault path",
                        "value": selected_path,
                        "icon": "file-text",
                    },
                    {
                        "kind": "markdown",
                        "text": note.body[:40_000] or "_This note is empty._",
                    },
                    *(
                        [
                            {
                                "kind": "section",
                                "title": "Context links",
                                "children": [
                                    {
                                        "kind": "row",
                                        "label": "Session",
                                        "value": link.get("session_id", ""),
                                        "href": f"/session/{quote(link.get('session_id', ''), safe='')}?focus=1",
                                        "icon": "terminal",
                                    }
                                    for link in note.metadata.get("context_links", [])
                                    if isinstance(link, dict) and link.get("kind") == "session"
                                    and isinstance(link.get("session_id"), str)
                                ]
                                + [
                                    {
                                        "kind": "row",
                                        "label": f"Worktree: {link.get('name', 'project')}",
                                        "value": str(link.get("fingerprint", "")),
                                        "icon": "git-branch",
                                    }
                                    for link in note.metadata.get("context_links", [])
                                    if isinstance(link, dict) and link.get("kind") == "worktree"
                                ]
                                + [
                                    {
                                        "kind": "row",
                                        "label": "File",
                                        "value": link.get("path", ""),
                                        "sublabel": (
                                            "available"
                                            if project_root is not None
                                            and _context_file_status(
                                                project_root, link.get("path")
                                            ) == "available"
                                            else "stale or unavailable"
                                        ),
                                        "icon": "file",
                                    }
                                    for link in note.metadata.get("context_links", [])
                                    if isinstance(link, dict) and link.get("kind") == "file"
                                    and isinstance(link.get("path"), str)
                                ],
                            }
                        ]
                        if isinstance(note.metadata.get("context_links"), list)
                        and note.metadata.get("context_links")
                        else []
                    ),
                    {"kind": "divider"},
                    {
                        "kind": "action",
                        "label": "Sync Now",
                        "icon": "refresh-cw",
                        "method": SYNC_ACTION_METHOD,
                    },
                ]
            )
            index = NoteIndex.build(vault)
            indexed_note = next(
                (item for item in index.notes if item.path == selected_path),
                None,
            )
            if indexed_note is not None and indexed_note.tags:
                blocks.append(
                    {
                        "kind": "section",
                        "title": "Tags",
                        "children": [
                            {
                                "kind": "row",
                                "label": f"#{tag}",
                                "icon": "tag",
                                "method": SEARCH_NOTES_METHOD,
                                "params": {"tag": tag},
                            }
                            for tag in sorted(indexed_note.tags)
                        ],
                    }
                )
            if indexed_note is not None and indexed_note.links:
                link_children: list[dict[str, Any]] = []
                for link in indexed_note.links:
                    state, candidates = index.resolve_wikilink(link.target)
                    label = link.alias or link.target
                    if state == "resolved":
                        link_children.append(
                            {
                                "kind": "row",
                                "label": label,
                                "sublabel": candidates[0],
                                "icon": "link",
                                "method": OPEN_NOTE_METHOD,
                                "params": {"path": candidates[0]},
                            }
                        )
                    elif state == "ambiguous":
                        link_children.append(
                            {
                                "kind": "note",
                                "tone": "warn",
                                "text": f"Ambiguous link: {link.target}",
                            }
                        )
                        link_children.extend(
                            {
                                "kind": "row",
                                "label": candidate,
                                "icon": "file-text",
                                "method": OPEN_NOTE_METHOD,
                                "params": {"path": candidate},
                            }
                            for candidate in candidates
                        )
                    else:
                        link_children.append(
                            {
                                "kind": "note",
                                "tone": "warn",
                                "text": f"Unresolved link: [[{link.target}]]",
                            }
                        )
                blocks.append(
                    {
                        "kind": "section",
                        "title": "Wikilinks",
                        "children": link_children,
                    }
                )
    else:
        with _SELECTED_NOTE_LOCK:
            _SELECTED_NOTE_PATHS.pop(session_id, None)
        paths = vault.list_markdown()
        notes: list[tuple[str, Note]] = []
        for path in paths:
            try:
                notes.append((path, vault.read_note(path)))
            except VaultError:
                continue
        notes.sort(
            key=lambda item: str(item[1].metadata.get("updated", "")),
            reverse=True,
        )
        if not notes:
            blocks.append(
                {
                    "kind": "note",
                    "text": (
                        "No notes yet. Type your note in the composer, then "
                        "click Ink to Inbox or Append to Daily to save it."
                    ),
                }
            )
        else:
            groups = (
                ("Inbox", [item for item in notes if item[0].startswith("inbox/")]),
                ("Daily Scrolls", [item for item in notes if item[0].startswith("daily/")]),
                (
                    "Notes and Agent Replies",
                    [
                        item
                        for item in notes
                        if not item[0].startswith(("inbox/", "daily/"))
                    ],
                ),
            )
            for title, items in groups:
                if not items:
                    continue
                children = [
                    {
                        "kind": "row",
                        "label": note.title,
                        "sublabel": path,
                        "icon": "file-text",
                        "method": OPEN_NOTE_METHOD,
                        "params": {"path": path},
                    }
                    for path, note in items[:50]
                ]
                blocks.append(
                    {
                        "kind": "section",
                        "title": f"{title} ({len(items)})",
                        "children": children,
                        "collapsible": True,
                        "collapsed": title != "Inbox",
                    }
                )
        blocks.extend(
            [
                {"kind": "divider"},
                {
                    "kind": "action",
                    "label": "Today",
                    "icon": "calendar-days",
                    "method": OPEN_TODAY_METHOD,
                },
                {
                    "kind": "action",
                    "label": "Sync Now",
                    "icon": "refresh-cw",
                    "method": SYNC_ACTION_METHOD,
                    "params": {"session_id": session_id},
                },
            ]
        )

    payload = {
        "title": "Scriptorium",
        "default_location": "right",
        "icon": "notebook-pen",
        "blocks": blocks,
    }
    try:
        host_rpc.call(
            "ui.state.set",
            {
                "slot": "pane",
                "id": PANE_ID,
                "session_id": session_id,
                "payload": payload,
            },
        )
    except RpcFault:
        host_rpc.stderr.write("Scriptorium saved the note, but the pane could not refresh\n")


    _push_composer_capture(
        host_rpc,
        session_id,
        selected_note=selected_note_for_actions,
        selected_path=selected_path,
    )


def _open_note(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    path = params.get("path")
    if not isinstance(path, str) or not path:
        raise RpcFault(-32602, "Open Note requires a vault-relative path")
    session, vault = _session_and_vault(host_rpc, session_id)
    try:
        try:
            vault.read_note(path)
        except VaultError as exc:
            raise RpcFault(-32004, "The selected note could not be opened") from exc
        _push_vault_pane(
            host_rpc,
            session_id,
            vault,
            selected_path=path,
            project_root=Path(session["project_path"]),
        )
        return {"ok": True, "action": "open_note", "path": path}
    finally:
        vault.close()


def _list_notes(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    session, vault = _session_and_vault(host_rpc, session_id)
    try:
        _push_vault_pane(host_rpc, session_id, vault, project_root=Path(session["project_path"]))
        return {"ok": True, "action": "list_notes", "count": len(vault.list_markdown())}
    finally:
        vault.close()



def _search_notes(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    query = params.get("query", "")
    tag = params.get("tag")
    if not isinstance(query, str) or (tag is not None and not isinstance(tag, str)):
        raise RpcFault(-32602, "Search query and tag must be text")
    if not query.strip() and not (isinstance(tag, str) and tag.strip()):
        raise RpcFault(-32602, "Search requires a query or tag")
    _, vault = _session_and_vault(host_rpc, session_id)
    try:
        index = NoteIndex.build(vault)
        matches = index.search(query, tag=tag)
        blocks: list[dict[str, Any]] = [
            {"kind": "heading", "text": "Search results"},
            {
                "kind": "note",
                "text": f"{len(matches)} result(s) for {query or '#' + str(tag)}",
            },
            {
                "kind": "action",
                "label": "All notes",
                "icon": "arrow-left",
                "method": LIST_NOTES_METHOD,
            },
        ]
        if matches:
            blocks.append(
                {
                    "kind": "section",
                    "title": "Matches",
                    "children": [
                        {
                            "kind": "row",
                            "label": item.note.title,
                            "sublabel": item.path,
                            "icon": "file-text",
                            "method": OPEN_NOTE_METHOD,
                            "params": {"path": item.path},
                        }
                        for item in matches[:100]
                    ],
                }
            )
        else:
            blocks.append({"kind": "note", "text": "No matching notes."})
        host_rpc.call(
            "ui.state.set",
            {
                "slot": "pane",
                "id": PANE_ID,
                "session_id": session_id,
                "payload": {
                    "title": "Scriptorium",
                    "default_location": "right",
                    "icon": "notebook-pen",
                    "blocks": blocks,
                },
            },
        )
        with _SELECTED_NOTE_LOCK:
            _SELECTED_NOTE_PATHS.pop(session_id, None)
        _push_composer_capture(host_rpc, session_id)
        return {"ok": True, "action": "search_notes", "count": len(matches)}
    finally:
        vault.close()




def _search_from_composer(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    query = _composer_text(params, allow_empty=False).strip()
    if not query:
        raise RpcFault(-32602, "Enter a search term in the composer first")
    return _search_notes(
        host_rpc,
        {"session_id": params.get("session_id"), "query": query},
    )


def _sync_now(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    session, vault = _session_and_vault(host_rpc, session_id)
    vault_root = vault.root
    project_root = Path(session["project_path"])
    vault.close()
    try:
        result = sync_vault(project_root, vault_root)
    except GitSyncError as exc:
        raise RpcFault(-32020, str(exc)) from exc
    status = result.get("status", "unknown")
    details = result.get("message", status.replace("_", " ").capitalize())
    if result.get("paths"):
        details += "\n\nConflicting notes:\n" + "\n".join(
            f"- {path}" for path in result["paths"]
        )
    if result.get("conflicts"):
        details += "\n\nUnresolved conflicts:\n" + "\n".join(
            f"- {item.get('conflict_id')}: {', '.join(item.get('paths', []))}"
            for item in result["conflicts"]
        )
    with Vault(vault_root) as refreshed_vault:
        _push_vault_pane(
            host_rpc,
            session_id,
            refreshed_vault,
            notice=details,
            notice_tone=(
                "warn"
                if status in {"conflict", "pending", "offline", "error"}
                else "success"
            ),
            conflicts=result.get("conflicts") or (
                [{"conflict_id": result["conflict_id"], "paths": result.get("paths", [])}]
                if result.get("conflict_id") else []
            ),
            project_root=project_root,
        )
    return {"ok": status not in {"error"}, "action": "sync_now", **result}


def _resolve_note_conflict(host_rpc: Any, params: dict[str, Any]) -> dict[str, Any]:
    session_id = params.get("session_id")
    conflict_id = params.get("conflict_id")
    note_path = params.get("path")
    choice = params.get("choice")
    if not all(isinstance(value, str) and value for value in (conflict_id, note_path, choice)):
        raise RpcFault(-32602, "Resolve Conflict requires conflict_id, path, and choice")
    session, vault = _session_and_vault(host_rpc, session_id)
    vault_root = vault.root
    project_root = Path(session["project_path"])
    vault.close()
    try:
        result = resolve_conflict(
            project_root, vault_root, conflict_id, note_path, choice
        )
    except GitSyncError as exc:
        raise RpcFault(-32020, str(exc)) from exc
    status = result.get("status", "unknown")
    details = result.get("message", status.replace("_", " ").capitalize())
    if result.get("remaining"):
        details += "\n\nStill unresolved:\n" + "\n".join(
            f"- {path}" for path in result["remaining"]
        )
    with Vault(vault_root) as refreshed_vault:
        _push_vault_pane(
            host_rpc,
            session_id,
            refreshed_vault,
            notice=details,
            notice_tone="warn" if status == "conflict" else "success",
            conflicts=result.get("conflicts") or (
                [{"conflict_id": result["conflict_id"], "paths": result.get("remaining", [])}]
                if result.get("conflict_id") and result.get("remaining") else []
            ),
            project_root=project_root,
        )
    return {"ok": True, "action": "resolve_conflict", **result}


def dispatch_command(
    command: str,
    params: dict[str, Any],
    host_rpc: HostRpc | Any | None = None,
) -> dict[str, Any]:
    """Dispatch an exact host-generated command name."""
    if not isinstance(command, str) or not command.startswith(COMMAND_PREFIX):
        raise RpcFault(-32601, "Method not found")
    command_id = command[len(COMMAND_PREFIX) :]
    if not command_id or "." in command_id:
        raise RpcFault(-32601, "Method not found")

    if command_id == "open":
        return _list_notes(_require_host(host_rpc), params)
    if command_id == "daily_scroll":
        return _daily_scroll(_require_host(host_rpc), params)
    if command_id == "ink":
        if "text" in params or "composer" in params:
            return _ink(_require_host(host_rpc), params)
        return _list_notes(_require_host(host_rpc), params)
    if command_id == "save_reply":
        return _save_reply(_require_host(host_rpc), params)
    if command_id == "link_context":
        return _link_context(_require_host(host_rpc), params)
    if command_id == "sync_now":
        return _sync_now(_require_host(host_rpc), params)
    if command_id == "resolve_conflict":
        return _resolve_note_conflict(_require_host(host_rpc), params)
    raise RpcFault(-32601, "Method not found")


def handle(
    method: str,
    params: dict[str, Any],
    host_rpc: HostRpc | Any | None = None,
) -> dict[str, Any]:
    if method != JSONRPC_METHOD:
        raise RpcFault(-32601, "Method not found")
    if not isinstance(params, dict):
        raise RpcFault(-32602, "Invalid params")
    command = params.get("command")
    if not isinstance(command, str):
        raise RpcFault(-32602, "Invalid params")
    return dispatch_command(command, params, host_rpc)


def process_request(
    request: Any,
    host_rpc: HostRpc | Any | None = None,
) -> dict[str, Any] | list[dict[str, Any]] | None:
    """Process one JSON-RPC value; host notifications never receive replies."""
    if isinstance(request, list):
        if not request:
            return _error(None, -32600, "Invalid Request")
        responses = [process_request(item, host_rpc) for item in request]
        return [item for item in responses if item is not None] or None
    if not isinstance(request, dict):
        return _error(None, -32600, "Invalid Request")

    req_id = request.get("id", _MISSING)
    notification = req_id is _MISSING
    if request.get("jsonrpc") != "2.0":
        return _error(req_id if _valid_id(req_id) else None, -32600, "Invalid Request")
    method = request.get("method")
    if not isinstance(method, str) or not method:
        return _error(req_id if _valid_id(req_id) else None, -32600, "Invalid Request")
    if not notification and not _valid_id(req_id):
        return _error(None, -32600, "Invalid Request")

    params = request.get("params", {})
    if not isinstance(params, (dict, list)):
        return None if notification else _error(req_id, -32602, "Invalid params")
    if method in {
        OPEN_NOTE_METHOD,
        SEARCH_NOTES_METHOD,
        LIST_NOTES_METHOD,
        REPLACE_NOTE_METHOD,
        APPEND_NOTE_METHOD,
        SEARCH_COMPOSER_METHOD,
        EDIT_COMPOSER_METHOD,
        IMPORT_ASSET_METHOD,
        OPEN_TODAY_METHOD,
        SYNC_ACTION_METHOD,
        RESOLVE_CONFLICT_ACTION_METHOD,
    }:
        if not isinstance(params, dict):
            return None if notification else _error(req_id, -32602, "Invalid params")
        try:
            if method == OPEN_NOTE_METHOD:
                result = _open_note(_require_host(host_rpc), params)
            elif method == SEARCH_NOTES_METHOD:
                result = _search_notes(_require_host(host_rpc), params)
            elif method == LIST_NOTES_METHOD:
                result = _list_notes(_require_host(host_rpc), params)
            elif method == SYNC_ACTION_METHOD:
                result = _sync_now(_require_host(host_rpc), params)
            elif method == REPLACE_NOTE_METHOD:
                result = _update_selected_note(
                    _require_host(host_rpc), params, append=False
                )
            elif method == APPEND_NOTE_METHOD:
                result = _update_selected_note(
                    _require_host(host_rpc), params, append=True
                )
            elif method == SEARCH_COMPOSER_METHOD:
                result = _search_from_composer(_require_host(host_rpc), params)
            elif method == EDIT_COMPOSER_METHOD:
                result = _prepare_note_edit(_require_host(host_rpc), params)
            elif method == IMPORT_ASSET_METHOD:
                result = _import_asset(_require_host(host_rpc), params)
            elif method == OPEN_TODAY_METHOD:
                result = _daily_scroll(_require_host(host_rpc), params)
            else:
                result = _resolve_note_conflict(_require_host(host_rpc), params)
        except RpcFault as fault:
            if notification:
                if host_rpc is not None:
                    host_rpc.stderr.write(f"Scriptorium pane action rejected: {fault.message}\n")
                return None
            return _error(req_id, fault.code, fault.message)
        except Exception as exc:  # noqa: BLE001 - contain pane action failures
            if host_rpc is not None:
                host_rpc.stderr.write(
                    f"Unhandled Scriptorium pane action failure ({type(exc).__name__})\n"
                )
            return None if notification else _error(req_id, -32603, "Internal error")
        return None if notification else _result(req_id, result)

    if method in {INK_ACTION_METHOD, INK_DAILY_ACTION_METHOD}:
        if not isinstance(params, dict):
            return None if notification else _error(req_id, -32602, "Invalid params")
        action_params = params
        if method == INK_DAILY_ACTION_METHOD:
            action_params = {**params, "target": "daily"}
        try:
            result = _ink(_require_host(host_rpc), action_params)
        except RpcFault as fault:
            if notification:
                if host_rpc is not None:
                    host_rpc.stderr.write(f"Scriptorium capture rejected: {fault.message}\n")
                return None
            return _error(req_id, fault.code, fault.message)
        except Exception as exc:  # noqa: BLE001 - contain action failures
            if host_rpc is not None:
                host_rpc.stderr.write(
                    f"Unhandled Scriptorium action failure ({type(exc).__name__})\n"
                )
            return None if notification else _error(req_id, -32603, "Internal error")
        return None if notification else _result(req_id, result)

    if method == "session.status.changed" and notification:
        # Hosts older than plugin API 19 send no lifecycle events, so the first status
        # change seen for a session is what publishes its pane and composer actions.
        if host_rpc is not None and isinstance(params, dict):
            session_id = params.get("session_id")
            if isinstance(session_id, str) and session_id:
                with _PANE_PUBLISHED_LOCK:
                    first_seen = session_id not in _PANE_PUBLISHED
                    _PANE_PUBLISHED.add(session_id)
                if first_seen:
                    try:
                        _list_notes(host_rpc, {"session_id": session_id})
                    except RpcFault as fault:
                        host_rpc.stderr.write(f"Scriptorium pane publish skipped: {fault.message}\n")
        return None
    if method == "session.lifecycle.changed" and notification:
        if (
            host_rpc is not None
            and isinstance(params, dict)
            and params.get("kind") in {
                "created", "unarchived", "restored", "workspace_changed"
            }
        ):
            session_id = params.get("session_id")
            if isinstance(session_id, str) and session_id:
                _list_notes(host_rpc, {"session_id": session_id})
        return None
    if method != JSONRPC_METHOD:
        return None if notification else _error(req_id, -32601, "Method not found")
    if not isinstance(params, dict):
        return None if notification else _error(req_id, -32602, "Invalid params")

    try:
        result = handle(method, params, host_rpc)
    except RpcFault as fault:
        if notification:
            if host_rpc is not None:
                host_rpc.stderr.write(f"Scriptorium command rejected: {fault.message}\n")
            return None
        return _error(req_id, fault.code, fault.message)
    except Exception as exc:  # noqa: BLE001 - contain unexpected worker failures
        if host_rpc is not None:
            host_rpc.stderr.write(f"Unhandled Scriptorium failure ({type(exc).__name__})\n")
        return None if notification else _error(req_id, -32603, "Internal error")
    return None if notification else _result(req_id, result)


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def main() -> int:
    """Run the newline-delimited JSON-RPC stdio loop."""
    host_rpc = HostRpc(sys.stdin, sys.stdout, sys.stderr)
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        if not line.strip():
            continue
        try:
            request = json.loads(line, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, ValueError):
            response = _error(None, -32700, "Parse error")
        else:
            response = process_request(request, host_rpc)

        if response is not None:
            sys.stdout.write(json.dumps(response, allow_nan=False) + "\n")
            sys.stdout.flush()
    return 0
