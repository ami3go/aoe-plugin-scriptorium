# Architecture

## Components

1. **AoE manifest (`aoe-plugin.toml`)** — declares identity, capabilities, commands, settings, UI pane, and runtime entrypoint.
2. **Worker (`src/scriptorium_worker/`)** — ndjson JSON-RPC over stdio; handles commands and owns vault/sync operations.
3. **Vault service (planned)** — read/write Markdown scrolls, frontmatter, daily-note routing, search index.
4. **Sync queue (planned)** — serialized git operations with conflict detection and status reporting.
5. **Pane UI (AoE host)** — right-side panel rendered by Agent of Empires; worker provides data/actions.

## Data flow

- User/agent action -> AoE command -> worker method.
- Worker mutates `notes/` vault -> emits status/result.
- Sync queue commits/pushes/pulls -> reports Synced/Ahead/Conflicted/Offline.
- Obsidian users open the same `notes/` vault directly (no import/export).

## Safety

- No automatic merge of conflicted note bodies.
- Local-first writes; sync failures are surfaced, not destructive.
- Filesystem scope limited to configured vault path.
