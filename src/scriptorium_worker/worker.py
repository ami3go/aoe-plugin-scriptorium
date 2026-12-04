"""JSON-RPC 2.0 worker for the Agent of Empires Scriptorium plugin.

The host invokes palette commands as plugin.command.invoke notifications.
Their params.command value is namespaced as
plugin.<plugin-id>.<command-id>. Stdout is reserved for JSON-RPC responses;
diagnostics are written to stderr.
"""

from __future__ import annotations

import json
import logging
import math
import sys
from typing import Any

PLUGIN_ID = "dev.ami3go.scriptorium"
COMMAND_PREFIX = f"plugin.{PLUGIN_ID}."
JSONRPC_METHOD = "plugin.command.invoke"

_LOG = logging.getLogger("scriptorium_worker")
_MISSING = object()

# Keep this set in sync with [[commands]] in aoe-plugin.toml.
COMMAND_IDS = frozenset(
    {
        "open",
        "ink",
        "daily_scroll",
        "save_reply",
        "link_context",
        "sync_now",
    }
)


class RpcFault(Exception):
    """An expected JSON-RPC failure with a stable public error code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def _valid_id(value: Any) -> bool:
    # bool is an int subclass in Python but is not a JSON-RPC numeric ID.
    if isinstance(value, bool):
        return False
    if value is None or isinstance(value, str):
        return True
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def dispatch_command(command: str, params: dict[str, Any]) -> dict[str, Any]:
    """Dispatch one exact host-generated command name.

    These return values are internal acknowledgements for tests and future
    command handlers. The current AoE command contract is notification-based,
    so the host does not receive a result for palette invocations.
    """
    if not isinstance(command, str) or not command.startswith(COMMAND_PREFIX):
        raise RpcFault(-32601, "Method not found")

    command_id = command[len(COMMAND_PREFIX) :]
    if not command_id or "." in command_id or command_id not in COMMAND_IDS:
        raise RpcFault(-32601, "Method not found")

    if command_id == "open":
        return {"ok": True, "action": "open_pane", "pane": "scriptorium_pane"}
    if command_id == "ink":
        return {"ok": True, "action": "ink", "text": params.get("text", "")}
    if command_id == "daily_scroll":
        return {"ok": True, "action": "daily_scroll"}
    if command_id == "save_reply":
        return {"ok": True, "action": "save_reply", "session": params.get("session_id")}
    if command_id == "link_context":
        return {"ok": True, "action": "link_context", "session": params.get("session_id")}
    if command_id == "sync_now":
        return {"ok": True, "action": "sync_now", "mode": "git-queue"}

    # Defensive: COMMAND_IDS and handlers must remain aligned.
    raise RpcFault(-32601, "Method not found")


def handle(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Handle a worker RPC method after JSON-RPC envelope validation."""
    if method != JSONRPC_METHOD:
        raise RpcFault(-32601, "Method not found")
    if not isinstance(params, dict):
        raise RpcFault(-32602, "Invalid params")

    command = params.get("command")
    if not isinstance(command, str):
        raise RpcFault(-32602, "Invalid params")
    return dispatch_command(command, params)


def process_request(request: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
    """Validate and process one decoded JSON-RPC value or batch.

    Returns None for notifications, including unknown host notifications.
    """
    if isinstance(request, list):
        if not request:
            return _error(None, -32600, "Invalid Request")
        responses = [process_request(item) for item in request]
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

    # Host-pushed notifications are intentionally ignored unless explicitly
    # supported. Never answer a notification with an error.
    if method != JSONRPC_METHOD:
        return None if notification else _error(req_id, -32601, "Method not found")

    if not isinstance(params, dict):
        return None if notification else _error(req_id, -32602, "Invalid params")

    try:
        result = handle(method, params)
    except RpcFault as fault:
        return None if notification else _error(req_id, fault.code, fault.message)
    except Exception as exc:  # defensive process boundary; never expose details
        _LOG.error(
            "Unhandled worker failure for RPC method %s (%s)",
            method,
            type(exc).__name__,
        )
        return None if notification else _error(req_id, -32603, "Internal error")

    return None if notification else _result(req_id, result)


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def main() -> int:
    """Run the newline-delimited JSON-RPC stdio loop."""
    logging.basicConfig(stream=sys.stderr, level=logging.ERROR)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, ValueError):
            response = _error(None, -32700, "Parse error")
        else:
            response = process_request(request)

        if response is not None:
            sys.stdout.write(json.dumps(response, allow_nan=False) + "\n")
            sys.stdout.flush()
    return 0
