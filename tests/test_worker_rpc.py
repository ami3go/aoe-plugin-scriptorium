from __future__ import annotations

import io
import json
from typing import Any

import pytest

from scriptorium_worker import worker


def _request(method: str, params: Any = None, req_id: Any = 1) -> dict[str, Any]:
    request: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "id": req_id}
    if params is not None:
        request["params"] = params
    return request


@pytest.mark.parametrize("payload", ["null", "1", '"text"'])
def test_non_object_roots_are_invalid_requests(payload: str) -> None:
    response = worker.process_request(json.loads(payload))
    assert response == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Invalid Request"},
    }


@pytest.mark.parametrize(
    "rpc_envelope",
    [
        {"method": worker.JSONRPC_METHOD, "id": 1},
        {"jsonrpc": "1.0", "method": worker.JSONRPC_METHOD, "id": 1},
        {"jsonrpc": "2.0", "method": 42, "id": 1},
        {"jsonrpc": "2.0", "method": worker.JSONRPC_METHOD, "id": True},
        {"jsonrpc": "2.0", "method": worker.JSONRPC_METHOD, "id": []},
    ],
)
def test_invalid_json_rpc_envelopes_are_rejected(rpc_envelope: dict[str, Any]) -> None:
    response = worker.process_request(rpc_envelope)
    assert response is not None
    assert response["error"]["code"] == -32600


def test_request_with_string_id_preserves_id_and_result(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "handle", lambda method, params, host_rpc=None: {"ok": True})
    response = worker.process_request(
        _request(
            worker.JSONRPC_METHOD,
            {"command": f"plugin.{worker.PLUGIN_ID}.link_context"},
            req_id="host-1",
        )
    )
    assert response is not None
    assert response["id"] == "host-1"
    assert response["result"]["ok"] is True


def test_unknown_request_method_returns_method_not_found() -> None:
    response = worker.process_request(_request("unknown.method"))
    assert response is not None
    assert response["error"]["code"] == -32601


def test_json_rpc_batch_returns_only_request_responses() -> None:
    response = worker.process_request(
        [
            _request(
                worker.JSONRPC_METHOD,
                {"command": f"plugin.{worker.PLUGIN_ID}.link_context"},
                req_id=7,
            ),
            {
                "jsonrpc": "2.0",
                "method": worker.JSONRPC_METHOD,
                "params": {"command": f"plugin.{worker.PLUGIN_ID}.link_context"},
            },
        ]
    )
    assert isinstance(response, list)
    assert len(response) == 1
    assert response[0]["id"] == 7


def test_empty_batch_is_invalid_request() -> None:
    response = worker.process_request([])
    assert response is not None
    assert response["error"]["code"] == -32600


def test_notification_errors_are_suppressed() -> None:
    request = {
        "jsonrpc": "2.0",
        "method": worker.JSONRPC_METHOD,
        "params": {"command": "plugin.other.plugin.command"},
    }
    assert worker.process_request(request) is None


def test_internal_exception_details_never_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(method: str, params: dict[str, Any], host_rpc: Any = None) -> dict[str, Any]:
        raise RuntimeError("/private/path/notes.md token=secret-value")

    monkeypatch.setattr(worker, "handle", explode)
    response = worker.process_request(
        _request(
            worker.JSONRPC_METHOD,
            {"command": f"plugin.{worker.PLUGIN_ID}.link_context"},
        )
    )
    assert response is not None
    assert response["error"] == {"code": -32603, "message": "Internal error"}
    assert "/private/path" not in json.dumps(response)
    assert "secret-value" not in json.dumps(response)


def test_malformed_json_constant_is_rejected() -> None:
    with pytest.raises(ValueError):
        json.loads('{"value": NaN}', parse_constant=worker._reject_json_constant)


def test_worker_main_returns_parse_error_and_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "handle", lambda method, params, host_rpc=None: {"ok": True})
    stdin = io.StringIO(
        "{broken\n"
        + json.dumps(
            _request(
                worker.JSONRPC_METHOD,
                {"command": f"plugin.{worker.PLUGIN_ID}.link_context"},
            )
        )
        + "\n"
    )
    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(worker.sys, "stdin", stdin)
    monkeypatch.setattr(worker.sys, "stdout", stdout)
    monkeypatch.setattr(worker.sys, "stderr", stderr)

    assert worker.main() == 0
    responses = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert responses[0]["error"]["code"] == -32700
    assert responses[1]["result"]["ok"] is True
