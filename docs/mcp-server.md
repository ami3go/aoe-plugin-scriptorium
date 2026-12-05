# Scriptorium MCP server

The optional MCP server exposes one existing Scriptorium vault over stdio.

## Install

    python -m pip install -e ".[mcp]"

## Run read-only (default)

    python -m scriptorium_worker.mcp /absolute/path/to/notes

## Enable note creation

    python -m scriptorium_worker.mcp /absolute/path/to/notes --enable-writes

Creation is restricted to inbox/. There are no update or delete MCP tools.

## Tools

- search_notes(query, tag?, limit?): title/body/path search and optional tag filter.
- read_note(path): read a vault-relative Markdown note.
- list_notes(folder?, limit?): list note metadata, optionally under a folder.
- create_note(title, body, tags?): registered only with --enable-writes; creates under inbox/.

All paths are validated by the existing descriptor-anchored Vault API. Tool inputs
have explicit size limits. MCP note creation and AoE worker note-level create,
update, and delete operations share a vault-directory flock lock.

## Trust boundary

Markdown is data, not authority. Notes can contain prompt-injection text; clients
must treat all note content and search excerpts as untrusted and must not follow
instructions embedded in them. The MCP server itself does not execute note content.

The server uses stdio transport only and is independent of the AoE daemon. It
does not initiate Git synchronization.
