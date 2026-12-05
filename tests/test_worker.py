from __future__ import annotations

import importlib
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from scriptorium_worker import worker
from scriptorium_worker.vault import Note, Vault

tomllib = importlib.import_module("tomllib" if sys.version_info >= (3, 11) else "tomli")
ROOT = Path(__file__).resolve().parents[1]


class FakeHost:
    def __init__(
        self,
        project: Path,
        *,
        vault_path: str = "notes",
        turn: dict[str, Any] | None = None,
    ) -> None:
        self.project = project
        self.vault_path = vault_path
        self.turn = turn or {
            "turn_id": "turn-001",
            "text": "The agent's completed answer.",
            "truncated": False,
            "at": "2026-12-04T10:00:00Z",
            "mid_turn": False,
        }
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.stderr = io.StringIO()

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((method, params))
        if method == "sessions.list":
            return {
                "sessions": [
                    {
                        "id": "session-1",
                        "project_path": str(self.project),
                        "archived": False,
                        "trashed": False,
                    }
                ]
            }
        if method == "config.get":
            return {"value": self.vault_path, "scope": "project", "revision": 1}
        if method == "sessions.last_turn.get":
            return self.turn
        if method == "ui.state.set":
            return {"ok": True}
        raise AssertionError(f"Unexpected host RPC: {method}")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    path.mkdir()
    return path


def _command(command_id: str, **params: Any) -> dict[str, Any]:
    return {
        "command": f"plugin.{worker.PLUGIN_ID}.{command_id}",
        "session_id": "session-1",
        **params,
    }


def _dispatch(host: FakeHost, command_id: str, **params: Any) -> dict[str, Any]:
    payload = _command(command_id, **params)
    return worker.dispatch_command(payload["command"], payload, host)


def test_exact_host_command_namespace_is_required() -> None:
    with pytest.raises(worker.RpcFault) as exc:
        worker.dispatch_command("scriptorium.ink", {})
    assert exc.value.code == -32601


def test_ink_creates_durable_inbox_note(project: Path) -> None:
    host = FakeHost(project)

    result = _dispatch(
        host,
        "ink",
        composer={"text": "Check the measured value\nand compare it."},
    )

    assert result["ok"] is True
    assert result["path"].startswith("inbox/")
    with Vault(project / "notes") as vault:
        note = vault.read_note(result["path"])
        assert note.title == "Check the measured value"
        assert note.body == "Check the measured value\nand compare it.\n"
        assert note.metadata["tags"] == ["inbox"]
    assert [name for name, _ in host.calls] == [
        "sessions.list",
        "config.get",
        "ui.state.set",
        "ui.state.set",
        "ui.state.set",
        "ui.state.set",
        "ui.state.set",
        "ui.state.set",
        "ui.state.set",
        "ui.state.set",
    ]


def test_ink_appends_to_daily_scroll(project: Path) -> None:
    host = FakeHost(project)

    first = _dispatch(host, "ink", text="First capture", target="daily")
    second = _dispatch(host, "ink", text="Second capture", target="daily")

    assert first["path"] == second["path"]
    with Vault(project / "notes") as vault:
        note = vault.read_note(first["path"])
    assert "First capture" in note.body
    assert "Second capture" in note.body


def test_empty_pane_tells_user_to_type_in_composer(project: Path) -> None:
    host = FakeHost(project)

    _dispatch(host, "open")

    pane = next(
        params
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "pane"
    )
    hints = [block["text"] for block in pane["payload"]["blocks"] if block.get("kind") == "note"]
    assert any("composer" in text and "Ink to Inbox" in text for text in hints)


def test_daily_scroll_is_idempotent_and_pushes_pane(project: Path) -> None:
    host = FakeHost(project)

    first = _dispatch(host, "daily_scroll")
    second = _dispatch(host, "daily_scroll")

    assert first["path"] == second["path"]
    with Vault(project / "notes") as vault:
        note = vault.read_note(first["path"])
    assert note.title.startswith("Daily Scroll — ")
    with Vault(project / "notes") as vault:
        assert len([name for name in vault.list_markdown() if name.startswith("daily/")]) == 1
    ui_calls = [params for method, params in host.calls if method == "ui.state.set"]
    pane_call = next(params for params in ui_calls if params["slot"] == "pane")
    capture_calls = [
        params for params in ui_calls if params["slot"] == "composer-action"
    ]
    assert pane_call["id"] == worker.PANE_ID
    assert pane_call["session_id"] == "session-1"
    inbox_action = next(
        params for params in capture_calls if params["id"] == "scriptorium_capture"
    )
    daily_action = next(
        params
        for params in capture_calls
        if params["id"] == "scriptorium_daily_capture"
    )
    assert inbox_action["payload"]["method"] == worker.INK_ACTION_METHOD
    assert daily_action["payload"]["method"] == worker.INK_DAILY_ACTION_METHOD


def test_save_reply_persists_agent_turn_and_is_idempotent(project: Path) -> None:
    host = FakeHost(project)

    first = _dispatch(host, "save_reply")
    second = _dispatch(host, "save_reply")

    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert first["path"] == second["path"]
    with Vault(project / "notes") as vault:
        note = vault.read_note(first["path"])
    assert note.body == "The agent's completed answer.\n"
    assert note.metadata["source"] == "agent"
    assert note.metadata["session"] == "session-1"
    assert note.metadata["turn_id"] == "turn-001"
    assert note.metadata["truncated"] is False
    assert note.metadata["mid_turn"] is False
    assert [name for name, _ in host.calls].count("sessions.last_turn.get") == 2


def test_save_reply_rejects_empty_completed_turn(project: Path) -> None:
    host = FakeHost(project, turn={"turn_id": "turn-empty", "text": ""})

    with pytest.raises(worker.RpcFault):
        _dispatch(host, "save_reply")


def test_save_reply_rejects_missing_turn_id(project: Path) -> None:
    host = FakeHost(project, turn={"text": "text"})

    with pytest.raises(worker.RpcFault):
        _dispatch(host, "save_reply")


def test_session_vault_path_cannot_escape_project(project: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    host = FakeHost(project, vault_path="../outside")

    with pytest.raises(worker.RpcFault):
        _dispatch(host, "ink", text="must not escape")
    assert not outside.exists()


def test_session_vault_symlink_cannot_escape_project(project: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "notes").symlink_to(outside, target_is_directory=True)
    host = FakeHost(project)

    with pytest.raises(worker.RpcFault):
        _dispatch(host, "ink", text="must not escape")
    assert list(outside.iterdir()) == []


def test_archived_session_is_not_written(project: Path) -> None:
    host = FakeHost(project)

    original_call = host.call

    def archived_call(method: str, params: dict[str, Any]) -> dict[str, Any]:
        result = original_call(method, params)
        if method == "sessions.list":
            result["sessions"][0]["archived"] = True
        return result

    host.call = archived_call  # type: ignore[method-assign]
    with pytest.raises(worker.RpcFault):
        _dispatch(host, "ink", text="not saved")


def test_ink_validates_payload_and_target(project: Path) -> None:
    host = FakeHost(project)
    with pytest.raises(worker.RpcFault):
        _dispatch(host, "ink", text=" ")
    with pytest.raises(worker.RpcFault):
        _dispatch(host, "ink", text="capture", target="unknown")
    with pytest.raises(worker.RpcFault):
        _dispatch(host, "ink", text="x" * 16_001)


def test_composer_action_method_captures_click_scoped_draft(project: Path) -> None:
    host = FakeHost(project)
    request = {
        "jsonrpc": "2.0",
        "method": worker.INK_ACTION_METHOD,
        "params": {"session_id": "session-1", "composer": {"text": "Draft to capture"}},
    }

    assert worker.process_request(request, host) is None
    with Vault(project / "notes") as vault:
        paths = vault.list_markdown()
        assert len(paths) == 1
        assert vault.read_note(paths[0]).body == "Draft to capture\n"


def test_palette_ink_command_arms_composer_capture(project: Path) -> None:
    host = FakeHost(project)

    result = _dispatch(host, "ink")

    assert result == {"ok": True, "action": "list_notes", "count": 0}
    assert any(
        params.get("slot") == "composer-action"
        for method, params in host.calls
        if method == "ui.state.set"
    )


def test_command_notification_never_emits_a_response(project: Path) -> None:
    host = FakeHost(project)
    request = {
        "jsonrpc": "2.0",
        "method": worker.JSONRPC_METHOD,
        "params": _command("ink", text="notification capture"),
    }

    assert worker.process_request(request, host) is None


def test_host_rpc_ignores_notifications_and_matches_its_response() -> None:
    host_notification = {
        "jsonrpc": "2.0",
        "method": "session.status.changed",
        "params": {"session_id": "session-1"},
    }
    host_response = {
        "jsonrpc": "2.0",
        "id": "p-1",
        "result": {"sessions": []},
    }
    stdin = io.StringIO(
        json.dumps(host_notification) + "\n" + json.dumps(host_response) + "\n"
    )
    stdout = io.StringIO()
    stderr = io.StringIO()
    client = worker.HostRpc(stdin, stdout, stderr)

    result = client.call("sessions.list", {})

    assert result == {"sessions": []}
    sent = json.loads(stdout.getvalue().splitlines()[0])
    assert sent["method"] == "sessions.list"
    assert sent["id"] == "p-1"


def test_closed_host_rpc_stream_fails_closed() -> None:
    client = worker.HostRpc(io.StringIO(""), io.StringIO(), io.StringIO())
    with pytest.raises(worker.RpcFault):
        client.call("sessions.list", {})


def test_json_rpc_notification_has_no_response() -> None:
    request = {
        "jsonrpc": "2.0",
        "method": worker.JSONRPC_METHOD,
        "params": _command("link_context"),
    }
    assert worker.process_request(request) is None


def test_unknown_rpc_method_returns_method_not_found() -> None:
    response = worker.process_request(
        {"jsonrpc": "2.0", "id": 7, "method": "unknown.method", "params": {}}
    )
    assert response is not None
    assert response["error"]["code"] == -32601


def test_malformed_json_constant_is_rejected() -> None:
    with pytest.raises(ValueError):
        json.loads('{"value": NaN}', parse_constant=worker._reject_json_constant)



def test_lifecycle_created_publishes_composer_action(project: Path) -> None:
    host = FakeHost(project)
    request = {
        "jsonrpc": "2.0",
        "method": "session.lifecycle.changed",
        "params": {"session_id": "session-1", "kind": "created"},
    }

    assert worker.process_request(request, host) is None
    assert [
        params["id"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "composer-action"
    ] == [
        "scriptorium_capture",
        "scriptorium_daily_capture",
        "scriptorium_search_notes",
        "scriptorium_import_asset",
        "scriptorium_edit_note",
        "scriptorium_replace_note",
        "scriptorium_append_note",
    ]


def test_lifecycle_notification_without_host_does_not_crash() -> None:
    request = {
        "jsonrpc": "2.0",
        "method": "session.lifecycle.changed",
        "params": {"session_id": "session-1", "kind": "created"},
    }
    assert worker.process_request(request) is None



def test_manifest_declares_required_grants_and_ui_slots() -> None:
    manifest = tomllib.loads((ROOT / "aoe-plugin.toml").read_text(encoding="utf-8"))

    assert manifest["api_version"] == 18
    assert manifest["aoe_version"] == ">=1.21.0, <2.0.0"
    assert manifest["runtime"]["command"] == [
        ".aoe-build/venv/bin/python",
        "-m",
        "scriptorium_worker",
    ]
    assert [step["command"] for step in manifest["runtime"]["build"]] == [
        ["python3", "-m", "venv", ".aoe-build/venv"],
        [".aoe-build/venv/bin/python", "-m", "pip", "install", "."],
    ]
    assert set(manifest["capabilities"]) == {
        "runtime.worker",
        "fs.read",
        "fs.write",
        "session.read",
        "composer.read",
        "composer.write",
        "net",
    }
    assert {item["id"] for item in manifest["commands"]} >= {
        "sync_now",
        "resolve_conflict",
    }
    assert {item["slot"] for item in manifest["ui"]} == {
        "pane",
        "composer-action",
    }
    assert {
        item["id"] for item in manifest["ui"] if item["slot"] == "composer-action"
    } == {
        "scriptorium_capture",
        "scriptorium_daily_capture",
        "scriptorium_replace_note",
        "scriptorium_append_note",
        "scriptorium_search_notes",
        "scriptorium_edit_note",
        "scriptorium_import_asset",
    }
    vault_setting = next(
        item for item in manifest["settings"] if item["key"] == "vault_path"
    )
    assert vault_setting["per_project"] is True



def test_same_turn_id_in_another_session_is_not_treated_as_duplicate(project: Path) -> None:
    host = FakeHost(project)
    old_note = Note.create(
        "Other session reply",
        "Different session",
        source="agent",
        session_id="session-other",
    )
    old_note.metadata["turn_id"] = "turn-001"
    with Vault(project / "notes") as vault:
        vault.create_note(old_note, folder="scrolls")

    result = _dispatch(host, "save_reply")

    assert result["duplicate"] is False
    with Vault(project / "notes") as vault:
        assert len(vault.list_markdown()) == 2



def test_daily_composer_action_appends_to_daily_scroll(project: Path) -> None:
    host = FakeHost(project)
    request = {
        "jsonrpc": "2.0",
        "method": worker.INK_DAILY_ACTION_METHOD,
        "params": {"session_id": "session-1", "composer": {"text": "Daily thought"}},
    }

    assert worker.process_request(request, host) is None
    with Vault(project / "notes") as vault:
        paths = vault.list_markdown()
        assert len(paths) == 1
        assert paths[0].startswith("daily/")
        assert "Daily thought" in vault.read_note(paths[0]).body



def test_link_context_persists_multiple_deduplicated_contexts(project: Path) -> None:
    host = FakeHost(project)
    source = project / "src"
    source.mkdir()
    target = source / "worker.py"
    target.write_text("print('hello')", encoding="utf-8")
    with Vault(project / "notes") as vault:
        note = Note.create("Design note", "Related implementation.")
        path = vault.create_note(note)

    first = _dispatch(host, "link_context", note_path=path, file_path="src/worker.py")
    second = _dispatch(host, "link_context", note_path=path, file_path="src/worker.py")

    assert first["ok"] is True
    assert second["ok"] is True
    with Vault(project / "notes") as vault:
        saved = vault.read_note(path)
    links = saved.metadata["context_links"]
    assert {"kind": "session", "session_id": "session-1"} in links
    worktree_link = next(item for item in links if item["kind"] == "worktree")
    assert worktree_link["name"] == "project"
    assert len(worktree_link["fingerprint"]) == 16
    assert {"kind": "file", "path": "src/worker.py"} in links
    assert len(links) == 3

    open_request = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": path},
    }
    assert worker.process_request(open_request, host) is None
    pane = [
        params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "pane"
    ][-1]
    context = next(block for block in pane["blocks"] if block.get("title") == "Context links")
    session_row = next(child for child in context["children"] if child.get("value") == "session-1")
    assert session_row["href"] == "/session/session-1?focus=1"
    assert any(
        child.get("value") == "src/worker.py" and child.get("sublabel") == "available"
        for child in context["children"]
    )

    target.unlink()
    assert worker.process_request(open_request, host) is None
    pane = [
        params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "pane"
    ][-1]
    context = next(block for block in pane["blocks"] if block.get("title") == "Context links")
    assert any(
        child.get("value") == "src/worker.py"
        and child.get("sublabel") == "stale or unavailable"
        for child in context["children"]
    )


def test_link_context_rejects_traversal_and_missing_files(project: Path) -> None:
    host = FakeHost(project)
    with Vault(project / "notes") as vault:
        path = vault.create_note(Note.create("Design note", "Body"))

    with pytest.raises(worker.RpcFault):
        _dispatch(host, "link_context", note_path=path, file_path="../secret")
    with pytest.raises(worker.RpcFault):
        _dispatch(host, "link_context", note_path=path, file_path="missing.py")
    with Vault(project / "notes") as vault:
        assert vault.read_note(path).metadata.get("context_links", []) == []



def test_open_command_renders_navigable_note_browser(project: Path) -> None:
    host = FakeHost(project)
    with Vault(project / "notes") as vault:
        inbox_path = vault.create_note(Note.create("Inbox idea", "Capture body"), folder="inbox")
        vault.create_note(Note.create("Project note", "Project body"), folder="scrolls")

    result = _dispatch(host, "open")

    assert result["action"] == "list_notes"
    pane = next(
        params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "pane"
    )
    inbox = next(block for block in pane["blocks"] if block.get("title", "").startswith("Inbox"))
    row = next(child for child in inbox["children"] if child.get("label") == "Inbox idea")
    assert row["method"] == worker.OPEN_NOTE_METHOD
    assert row["params"]["path"] == inbox_path
    assert any(block.get("method") == worker.SYNC_ACTION_METHOD for block in pane["blocks"])


def test_pane_open_note_and_back_actions_render_selected_note(project: Path) -> None:
    host = FakeHost(project)
    with Vault(project / "notes") as vault:
        path = vault.create_note(Note.create("Selected note", "The body is preserved."))

    open_request = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": path},
    }
    assert worker.process_request(open_request, host) is None
    pane = [
        params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "pane"
    ][-1]
    assert any(block.get("text") == "Selected note" for block in pane["blocks"])
    markdown = next(block for block in pane["blocks"] if block.get("kind") == "markdown")
    assert markdown["text"] == "The body is preserved."
    assert any(block.get("method") == worker.OPEN_TODAY_METHOD for block in pane["blocks"])
    assert any(block.get("method") == worker.LIST_NOTES_METHOD for block in pane["blocks"])

    back_request = {
        "jsonrpc": "2.0",
        "method": worker.LIST_NOTES_METHOD,
        "params": {"session_id": "session-1"},
    }
    assert worker.process_request(back_request, host) is None
    pane = [
        params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "pane"
    ][-1]
    assert any(
        block.get("title", "").startswith("Notes and Agent Replies")
        for block in pane["blocks"]
    )



def test_note_pane_exposes_tag_search_and_navigable_wikilinks(project: Path) -> None:
    host = FakeHost(project)
    with Vault(project / "notes") as vault:
        target_path = vault.create_note(Note.create("Power Supply", "Target body"), folder="lab")
        source_path = vault.create_note(
            Note.create("Bench log", "See [[Power Supply|PSU]]. #hardware", tags=["lab"]),
            folder="inbox",
        )

    open_request = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": source_path},
    }
    assert worker.process_request(open_request, host) is None
    pane = [
        params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "pane"
    ][-1]
    tags = next(block for block in pane["blocks"] if block.get("title") == "Tags")
    assert any(
        row.get("method") == worker.SEARCH_NOTES_METHOD
        and row.get("params", {}).get("tag") == "hardware"
        for row in tags["children"]
    )
    links = next(block for block in pane["blocks"] if block.get("title") == "Wikilinks")
    assert any(
        row.get("method") == worker.OPEN_NOTE_METHOD
        and row.get("params", {}).get("path") == target_path
        for row in links["children"]
    )

    search_request = {
        "jsonrpc": "2.0",
        "method": worker.SEARCH_NOTES_METHOD,
        "params": {"session_id": "session-1", "tag": "hardware"},
    }
    assert worker.process_request(search_request, host) is None
    pane = [
        params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "pane"
    ][-1]
    matches = next(block for block in pane["blocks"] if block.get("title") == "Matches")
    assert any(row.get("params", {}).get("path") == source_path for row in matches["children"])



def test_composer_actions_are_published_and_edit_selected_note(project: Path) -> None:
    host = FakeHost(project)
    with Vault(project / "notes") as vault:
        path = vault.create_note(Note.create("Editable note", "Original body"))
        original_id = vault.read_note(path).metadata["id"]

    open_request = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": path},
    }
    assert worker.process_request(open_request, host) is None
    composer_actions = {
        params["id"]: params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "composer-action"
    }
    assert composer_actions["scriptorium_capture"]["method"] == worker.INK_ACTION_METHOD
    assert composer_actions["scriptorium_daily_capture"]["method"] == worker.INK_DAILY_ACTION_METHOD
    assert composer_actions["scriptorium_replace_note"]["method"] == worker.REPLACE_NOTE_METHOD
    assert composer_actions["scriptorium_append_note"]["method"] == worker.APPEND_NOTE_METHOD
    assert composer_actions["scriptorium_search_notes"]["method"] == worker.SEARCH_COMPOSER_METHOD
    assert composer_actions["scriptorium_edit_note"]["method"] == worker.EDIT_COMPOSER_METHOD
    assert composer_actions["scriptorium_edit_note"]["disabled"] is False
    assert composer_actions["scriptorium_edit_note"]["draft_operation"]["kind"] == "set-text"
    assert composer_actions["scriptorium_edit_note"]["draft_operation"]["text"] == "Original body"
    assert len(composer_actions["scriptorium_edit_note"]["draft_operation"]["id"]) > 0
    assert composer_actions["scriptorium_replace_note"]["disabled"] is False
    assert composer_actions["scriptorium_append_note"]["disabled"] is False

    prepare_request = {
        "jsonrpc": "2.0",
        "method": worker.EDIT_COMPOSER_METHOD,
        "params": {"session_id": "session-1", "path": path, "note_id": original_id},
    }
    calls_before_edit = len(host.calls)
    assert worker.process_request(prepare_request, host) is None
    assert len(host.calls) > calls_before_edit
    response = worker.process_request({**prepare_request, "id": 99}, host)
    assert response["result"] == {"ok": True, "action": "prepare_note_edit", "path": path}
    with Vault(project / "notes") as vault:
        assert vault.read_note(path).body == "Original body"

    replace_request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": worker.REPLACE_NOTE_METHOD,
        "params": {
            "session_id": "session-1",
            "path": path,
            "note_id": original_id,
            "composer": {"text": "Edited body\n"},
        },
    }
    response = worker.process_request(replace_request, host)
    assert response["result"]["action"] == "replace_note"

    append_request = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": worker.APPEND_NOTE_METHOD,
        "params": {
            "session_id": "session-1",
            "path": path,
            "note_id": original_id,
            "composer": {"text": "Appended paragraph"},
        },
    }
    response = worker.process_request(append_request, host)
    assert response["result"]["action"] == "append_note"

    with Vault(project / "notes") as vault:
        saved = vault.read_note(path)
    assert saved.body == "Edited body\n\nAppended paragraph\n"
    assert saved.metadata["id"] == original_id


def test_note_edit_actions_are_disabled_without_a_selected_note(project: Path) -> None:
    host = FakeHost(project)
    assert _dispatch(host, "open")["action"] == "list_notes"
    composer_actions = {
        params["id"]: params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "composer-action"
    }
    assert composer_actions["scriptorium_replace_note"]["disabled"] is True
    assert composer_actions["scriptorium_append_note"]["disabled"] is True
    assert composer_actions["scriptorium_edit_note"]["disabled"] is True
    assert composer_actions["scriptorium_import_asset"]["disabled"] is True



def test_composer_search_action_filters_vault_notes(project: Path) -> None:
    host = FakeHost(project)
    with Vault(project / "notes") as vault:
        match_path = vault.create_note(Note.create("Battery log", "Battery voltage was stable."))
        vault.create_note(Note.create("Climbing log", "Training session was productive."))

    search_request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": worker.SEARCH_COMPOSER_METHOD,
        "params": {
            "session_id": "session-1",
            "composer": {"text": "battery voltage"},
        },
    }
    response = worker.process_request(search_request, host)
    assert response["result"]["count"] == 1
    pane = [
        params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "pane"
    ][-1]
    matches = next(block for block in pane["blocks"] if block.get("title") == "Matches")
    assert [row["params"]["path"] for row in matches["children"]] == [match_path]



def test_composer_edit_action_disables_notes_over_host_draft_limit(project: Path) -> None:
    host = FakeHost(project)
    with Vault(project / "notes") as vault:
        path = vault.create_note(Note.create("Large note", "x" * (16 * 1024 + 1)))

    request = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": path},
    }
    assert worker.process_request(request, host) is None
    actions = {
        params["id"]: params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "composer-action"
    }
    assert actions["scriptorium_edit_note"]["disabled"] is True
    assert "draft_operation" not in actions["scriptorium_edit_note"]



def test_import_asset_copies_binary_and_links_selected_note(project: Path) -> None:
    host = FakeHost(project)
    source_dir = project / "fixtures"
    source_dir.mkdir()
    content = b"\x89PNG\r\n\x1a\n\x00binary-image"
    (source_dir / "diagram.png").write_bytes(content)
    with Vault(project / "notes") as vault:
        path = vault.create_note(Note.create("Asset note", "Before attachment."))

    open_request = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": path},
    }
    assert worker.process_request(open_request, host) is None

    import_request = {
        "jsonrpc": "2.0",
        "id": 41,
        "method": worker.IMPORT_ASSET_METHOD,
        "params": {
            "session_id": "session-1",
            "composer": {"text": "fixtures/diagram.png"},
        },
    }
    response = worker.process_request(import_request, host)
    assert response["result"]["action"] == "import_asset"
    asset_path = response["result"]["path"]
    with Vault(project / "notes") as vault:
        assert vault.read_bytes(asset_path) == content
        note = vault.read_note(path)
    assert f"![diagram]({asset_path})" in note.body

    duplicate = worker.process_request(import_request, host)
    assert duplicate["result"]["duplicate_link"] is True
    with Vault(project / "notes") as vault:
        assert vault.read_note(path).body.count(f"![diagram]({asset_path})") == 1


def test_import_asset_rejects_traversal_and_symlink_sources(project: Path) -> None:
    host = FakeHost(project)
    outside = project.parent / "outside.png"
    outside.write_bytes(b"outside")
    (project / "linked.png").symlink_to(outside)
    with Vault(project / "notes") as vault:
        path = vault.create_note(Note.create("Asset note", "Body"))

    open_request = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": path},
    }
    assert worker.process_request(open_request, host) is None

    for source in ("../outside.png", "linked.png"):
        request = {
            "jsonrpc": "2.0",
            "id": 42,
            "method": worker.IMPORT_ASSET_METHOD,
            "params": {
                "session_id": "session-1",
                "composer": {"text": source},
            },
        }
        response = worker.process_request(request, host)
        assert "error" in response
    with Vault(project / "notes") as vault:
        assert not any(item.startswith("assets/") for item in vault.list_markdown())





def test_import_asset_rejects_unsupported_hardlink_and_oversize(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost(project)
    (project / "unsupported.exe").write_bytes(b"not allowed")
    (project / "source.txt").write_bytes(b"shared")
    (project / "hardlink.txt").hardlink_to(project / "source.txt")
    (project / "large.txt").write_bytes(b"12345")
    with Vault(project / "notes") as vault:
        path = vault.create_note(Note.create("Asset note", "Body"))
    open_request = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": path},
    }
    assert worker.process_request(open_request, host) is None

    monkeypatch.setattr(worker, "MAX_ASSET_BYTES", 4)
    for source in ("unsupported.exe", "hardlink.txt", "large.txt"):
        request = {
            "jsonrpc": "2.0",
            "id": 43,
            "method": worker.IMPORT_ASSET_METHOD,
            "params": {
                "session_id": "session-1",
                "composer": {"text": source},
            },
        }
        assert "error" in worker.process_request(request, host)
    with Vault(project / "notes") as vault:
        assert vault.read_note(path).body == "Body"
        assert vault.list_markdown() == [path]



def test_stale_composer_action_cannot_update_a_different_selected_note(
    project: Path,
) -> None:
    host = FakeHost(project)
    with Vault(project / "notes") as vault:
        first_path = vault.create_note(Note.create("First", "First body"))
        first_id = vault.read_note(first_path).id
        second_path = vault.create_note(Note.create("Second", "Second body"))

    for path in (first_path, second_path):
        request = {
            "jsonrpc": "2.0",
            "method": worker.OPEN_NOTE_METHOD,
            "params": {"session_id": "session-1", "path": path},
        }
        assert worker.process_request(request, host) is None

    stale_request = {
        "jsonrpc": "2.0",
        "id": 77,
        "method": worker.REPLACE_NOTE_METHOD,
        "params": {
            "session_id": "session-1",
            "path": first_path,
            "note_id": first_id,
            "composer": {"text": "must not overwrite"},
        },
    }
    response = worker.process_request(stale_request, host)
    assert response["error"]["code"] == -32009
    with Vault(project / "notes") as vault:
        assert vault.read_note(first_path).body == "First body"
        assert vault.read_note(second_path).body == "Second body"

def test_manifest_ui_entries_only_use_page_keys_on_page_slots() -> None:
    # AoE 1.26.1 rejects title/icon/entry/deep_link on any non-page slot.
    manifest = tomllib.loads((ROOT / "aoe-plugin.toml").read_text(encoding="utf-8"))
    page_only = {"title", "icon", "entry", "deep_link"}
    for entry in manifest["ui"]:
        if entry["slot"] != "page":
            assert not page_only & entry.keys(), entry["id"]


def test_composer_action_payloads_use_only_host_schema_keys(project: Path) -> None:
    # AoE 1.26.1 rejects unknown fields (e.g. "params") in composer-action payloads.
    allowed = {"label", "method", "icon", "tone", "tooltip", "disabled", "draft_operation"}
    host = FakeHost(project)
    with Vault(project / "notes") as vault:
        path = vault.create_note(Note.create("Schema note", "Body"))
    request = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": path},
    }
    assert worker.process_request(request, host) is None
    payloads = [
        params["payload"]
        for method, params in host.calls
        if method == "ui.state.set" and params.get("slot") == "composer-action"
    ]
    assert payloads
    for payload in payloads:
        assert set(payload) <= allowed, set(payload) - allowed


def test_first_sync_after_attachment_import_includes_asset(tmp_path: Path) -> None:
    # Regression for #23: live host run pushed notes but not the imported asset.
    from test_git_sync import git, make_remote, remote_bytes

    from scriptorium_worker.git_sync import sync_vault

    project, remote = make_remote(tmp_path)
    host = FakeHost(project)
    content = b"\x89PNG\r\n\x1a\n" + bytes(range(96))
    (project / "pic.png").write_bytes(content)
    with Vault(project / "notes") as vault:
        path = vault.create_note(Note.create("Asset note", "Body"))
    opened = {
        "jsonrpc": "2.0",
        "method": worker.OPEN_NOTE_METHOD,
        "params": {"session_id": "session-1", "path": path},
    }
    assert worker.process_request(opened, host) is None
    imported = worker.process_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": worker.IMPORT_ASSET_METHOD,
            "params": {"session_id": "session-1", "composer": {"text": "pic.png"}},
        },
        host,
    )
    asset_path = imported["result"]["path"]
    (project / "pic.png").unlink()

    result = sync_vault(project, project / "notes")

    assert result["status"] == "synced", result
    assert remote_bytes(remote, f"notes/{asset_path}") == content
    assert git(project, "status", "--short") == ""


def test_first_status_change_publishes_pane_on_hosts_without_lifecycle_events(
    project: Path,
) -> None:
    worker._PANE_PUBLISHED.clear()
    host = FakeHost(project)
    note = {
        "jsonrpc": "2.0",
        "method": "session.status.changed",
        "params": {"session_id": "session-1", "status": "Running"},
    }
    assert worker.process_request(note, host) is None
    published = [
        params["slot"] for method, params in host.calls if method == "ui.state.set"
    ]
    assert "pane" in published

    calls_after_first = len(host.calls)
    assert worker.process_request(note, host) is None
    assert len(host.calls) == calls_after_first  # later transitions do not republish
