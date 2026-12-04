"""Minimal JSON-RPC (ndjson over stdio) worker skeleton for AoE plugins.

This is the Scriptorium command surface scaffold. Methods return structured
placeholders until vault/sync/pane wiring is implemented.
"""

from __future__ import annotations

import json
import sys
from typing import Any

PLUGIN_ID = "dev.ami3go.scriptorium"


def _result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method in {"ping", "scriptorium.ping"}:
        return {"ok": True, "plugin": PLUGIN_ID}
    if method in {"status", "scriptorium.status"}:
        return {"ok": True, "plugin": PLUGIN_ID, "state": "scaffold"}
    if method in {"open", "scriptorium.open"}:
        return {"ok": True, "action": "open_pane", "pane": "scriptorium_pane"}
    if method in {"ink", "scriptorium.ink"}:
        return {"ok": True, "action": "ink", "text": params.get("text", "")}
    if method in {"daily_scroll", "scriptorium.daily_scroll"}:
        return {"ok": True, "action": "daily_scroll"}
    if method in {"save_reply", "scriptorium.save_reply"}:
        return {"ok": True, "action": "save_reply", "session": params.get("session")}
    if method in {"link_context", "scriptorium.link_context"}:
        return {"ok": True, "action": "link_context", "session": params.get("session")}
    if method in {"sync_now", "scriptorium.sync_now"}:
        return {"ok": True, "action": "sync_now", "mode": "git-queue"}
    raise KeyError(method)


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            sys.stdout.write(json.dumps(_error(None, -32700, f"parse error: {exc}")) + "\n")
            sys.stdout.flush()
            continue

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        try:
            result = handle(method, params)
        except KeyError:
            if req_id is None:
                continue
            response = _error(req_id, -32601, f"method not found: {method}")
        except Exception as exc:  # noqa: BLE001 - keep unexpected handler failures inside the worker
            if req_id is None:
                continue
            response = _error(req_id, -32000, str(exc))
        else:
            if req_id is None:
                continue
            response = _result(req_id, result)

        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()
    return 0
