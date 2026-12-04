from __future__ import annotations

import importlib
import io
import json
import sys
from pathlib import Path

import pytest

from scriptorium_worker import worker

tomllib = importlib.import_module("tomllib" if sys.version_info >= (3, 11) else "tomli")


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "dev.ami3go.scriptorium"
COMMANDS = {
    "open",
    "ink",
    "daily_scroll",
    "save_reply",
    "link_context",
    "sync_now",
}


def _request(method: str, params: object | None = None, req_id: object = 1) -> dict:
    request = {"jsonrpc": "2.0", "method": method, "id": req_id}
    if params is not None:
        request["params"] = params
    return request


def _run(monkeypatch: pytest.MonkeyPatch, payload: str) -> tuple[str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(worker.sys, "stdin", io.StringIO(payload))
    monkeypatch.setattr(worker.sys, "stdout", stdout)
    monkeypatch.setattr(worker.sys, "stderr", stderr)
    worker.main()
    return stdout.getvalue(), stderr.getvalue()


def _decode_lines(value: str) -> list[dict]:
    return [json.loads(line) for line in value.splitlines()]


def test_manifest_matches_supported_aoe_schema() -> None:
    manifest = tomllib.loads((ROOT / "aoe-plugin.toml").read_text(encoding="utf-8"))

    assert manifest["capabilities"] == ["runtime.worker"]
    assert {item["id"] for item in manifest["commands"]} == COMMANDS
    assert {item["key"] for item in manifest["settings"]} == {
        "vault_path",
        "auto_commit",
        "pull_interval_seconds",
        "daily_note_format",
    }
    assert manifest["ui"] == [
        {"slot": "pane", "id": "scriptorium_pane", "title": "Scriptorium", "icon": "scroll"}
    ]
    assert manifest["runtime"]["kind"] == "command"
    assert manifest["runtime"]["command"] == [
        ".aoe-build/venv/bin/python",
        "-m",
        "scriptorium_worker",
    ]
    assert all(isinstance(step["command"], list) for step in manifest["runtime"]["build"])


@pytest.mark.parametrize("command_id", sorted(COMMANDS))
def test_exact_host_command_namespace_dispatches(command_id: str) -> None:
    command = f"plugin.{PLUGIN_ID}.{command_id}"
    result = worker.handle(
        worker.JSONRPC_METHOD,
        {"command": command, "session_id": "session-1", "text": "hello"},
    )
    assert result["ok"] is True


@pytest.mark.parametrize(
    "command",
    [
        "open",
        "scriptorium.open",
        "plugin.other.scriptorium.open",
        f"plugin.{PLUGIN_ID}.unknown",
        f"plugin.{PLUGIN_ID}.open.extra",
        "",
    ],
)
def test_non_host_or_unknown_command_names_are_rejected(command: str) -> None:
    with pytest.raises(worker.RpcFault) as exc:
        worker.dispatch_command(command, {})
    assert exc.value.code == -32601


def test_host_command_invocation_notification_has_no_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = {
        "jsonrpc": "2.0",
        "method": worker.JSONRPC_METHOD,
        "params": {"command": f"plugin.{PLUGIN_ID}.open", "session_id": "s1"},
    }
    stdout, _ = _run(monkeypatch, json.dumps(request) + "\n")
    assert stdout == ""


def test_request_with_string_id_is_answered_and_id_is_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = _request(
        worker.JSONRPC_METHOD,
        {"command": f"plugin.{PLUGIN_ID}.open"},
        req_id="host-1",
    )
    stdout, _ = _run(monkeypatch, json.dumps(request) + "\n")
    response = _decode_lines(stdout)[0]
    assert response["id"] == "host-1"
    assert response["result"]["pane"] == "scriptorium_pane"


def test_unknown_request_method_returns_method_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout, _ = _run(monkeypatch, json.dumps(_request("unknown.method")) + "\n")
    response = _decode_lines(stdout)[0]
    assert response["error"]["code"] == -32601


@pytest.mark.parametrize("payload", ["null", "1", '"text"'])
def test_non_object_roots_return_invalid_request(
    monkeypatch: pytest.MonkeyPatch, payload: str
) -> None:
    stdout, _ = _run(monkeypatch, payload + "\n")
    response = _decode_lines(stdout)[0]
    assert response["error"]["code"] == -32600
    assert response["id"] is None


@pytest.mark.parametrize(
    "rpc_request",
    [
        {"method": worker.JSONRPC_METHOD, "id": 1},
        {"jsonrpc": "1.0", "method": worker.JSONRPC_METHOD, "id": 1},
        {"jsonrpc": "2.0", "method": 42, "id": 1},
        {"jsonrpc": "2.0", "method": worker.JSONRPC_METHOD, "id": True},
        {"jsonrpc": "2.0", "method": worker.JSONRPC_METHOD, "id": []},
    ],
)
def test_invalid_envelopes_return_invalid_request(
    monkeypatch: pytest.MonkeyPatch, rpc_request: dict
) -> None:
    stdout, _ = _run(monkeypatch, json.dumps(rpc_request) + "\n")
    response = _decode_lines(stdout)[0]
    assert response["error"]["code"] == -32600



def test_json_rpc_batch_returns_responses_for_requests_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = [
        _request(
            worker.JSONRPC_METHOD,
            {"command": f"plugin.{PLUGIN_ID}.open"},
            req_id=7,
        ),
        {
            "jsonrpc": "2.0",
            "method": worker.JSONRPC_METHOD,
            "params": {"command": f"plugin.{PLUGIN_ID}.ink"},
        },
    ]
    stdout, _ = _run(monkeypatch, json.dumps(request) + "\\n")
    responses = _decode_lines(stdout)
    assert len(responses) == 1
    assert isinstance(responses[0], list)
    assert responses[0][0]["id"] == 7


def test_empty_json_rpc_batch_is_invalid_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout, _ = _run(monkeypatch, "[]\\n")
    response = _decode_lines(stdout)[0]
    assert response["error"]["code"] == -32600

def test_invalid_params_return_invalid_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = _request(worker.JSONRPC_METHOD, ["not", "an", "object"])
    stdout, _ = _run(monkeypatch, json.dumps(request) + "\n")
    response = _decode_lines(stdout)[0]
    assert response["error"]["code"] == -32602


def test_notification_errors_are_suppressed(monkeypatch: pytest.MonkeyPatch) -> None:
    request = {
        "jsonrpc": "2.0",
        "method": worker.JSONRPC_METHOD,
        "params": {"command": "plugin.wrong.namespace.open"},
    }
    stdout, _ = _run(monkeypatch, json.dumps(request) + "\n")
    assert stdout == ""


def test_malformed_json_returns_parse_error(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout, _ = _run(monkeypatch, "{not-json}\n")
    response = _decode_lines(stdout)[0]
    assert response["error"]["code"] == -32700
    assert response["error"]["message"] == "Parse error"


def test_internal_exception_details_are_not_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(method: str, params: dict) -> dict:
        raise RuntimeError("/private/path/notes.md token=secret-value")

    monkeypatch.setattr(worker, "handle", explode)
    request = _request(
        worker.JSONRPC_METHOD,
        {"command": f"plugin.{PLUGIN_ID}.open"},
    )
    stdout, stderr = _run(monkeypatch, json.dumps(request) + "\n")
    response = _decode_lines(stdout)[0]

    assert response["error"] == {"code": -32603, "message": "Internal error"}
    assert "/private/path" not in stdout
    assert "secret-value" not in stdout
    assert "/private/path" not in stderr
    assert "secret-value" not in stderr
    assert "RuntimeError" in stderr


def test_worker_continues_after_bad_line(monkeypatch: pytest.MonkeyPatch) -> None:
    malformed = "{broken"
    valid = _request(
        worker.JSONRPC_METHOD,
        {"command": f"plugin.{PLUGIN_ID}.open"},
    )
    stdout, _ = _run(monkeypatch, malformed + "\n" + json.dumps(valid) + "\n")
    responses = _decode_lines(stdout)
    assert [item["error"]["code"] for item in responses[:1]] == [-32700]
    assert responses[1]["result"]["ok"] is True
