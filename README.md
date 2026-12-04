# Scriptorium (`aoe-plugin-scriptorium`)

> *The monastery room where knowledge is inked for the empire.*

**Scriptorium** is an [Agent of Empires](https://github.com/agent-of-empires/agent-of-empires) plugin that adds a right-side note-taking panel. Notes are plain Markdown stored in your repo, compatible with [Obsidian](https://obsidian.md/), and synced across PCs with Git.

## Status

Design/MVP scaffold. The manifest, worker skeleton, and vault/sync design are in place; UI wiring follows the AoE plugin pane API.

## Features (planned MVP)

- **Right dock panel** (`Ctrl+.`) — Scrolls / Search / Today tabs, Markdown editor + preview.
- **Quick capture ("Ink")** — one input; Enter creates a scroll or appends to the Daily Scroll.
- **Obsidian-compatible vault** — plain `.md` + YAML frontmatter, `[[wikilinks]]`, `#tags`, checkboxes, assets.
- **Git sync across PCs** — local write first; serialized queue `add -> commit -> pull --rebase -> push`; conflict-safe (never auto-merge bodies).
- **Agent context hooks** — save agent replies, link notes to the current AoE session/worktree/file.

## Plugin identity

| Field | Value |
|---|---|
| Repo | `ami3go/aoe-plugin-scriptorium` |
| Plugin id | `dev.ami3go.scriptorium` (community). Reserved `agent-of-empires.scriptorium` requires featured/pinned status. |
| Display name | Scriptorium |
| Manifest | [`aoe-plugin.toml`](aoe-plugin.toml) |
| API version | 33 (`aoe_version >=1.11.0, <2.0.0`) |

## Install (when released)

```sh
aoe plugin install gh:ami3go/aoe-plugin-scriptorium
aoe plugin enable dev.ami3go.scriptorium
```

Local dev install:

```sh
aoe plugin install --dev /path/to/aoe-plugin-scriptorium
```

## Vault layout (Obsidian-compatible)

```text
notes/                       # vault root (config: vault_path), git-tracked
  inbox/
  daily/
    YYYY-MM-DD.md
  scrolls/
    <slug>.md
  assets/
  .obsidian/                 # optional; gitignore unless sharing settings
```

### Scroll format

```md
---
id: 018f3a2b-0000-7000-8000-000000000000
title: Example scroll
tags: [agent, empire]
created: 2026-12-04T17:30:00Z
updated: 2026-12-04T17:30:00Z
source: agent            # agent | user
session: <aoe-session-id>
link: <file/url>
---

Note body. Supports [[wikilinks]], #tags, and - [ ] checkboxes.
```

## Commands

| Command | ID | Description |
|---|---|---|
| Open | `open` | Open the Scriptorium side panel |
| Ink | `ink` | Quick-capture a note / append to daily scroll |
| Daily Scroll | `daily_scroll` | Open or create today's daily scroll |
| Save Agent Reply | `save_reply` | Save the latest agent reply as a scroll |
| Link Context | `link_context` | Link a note to the current session/worktree/file |
| Sync Now | `sync_now` | Run the git sync queue |

## Sync model

- **Offline-first:** local write always succeeds.
- **Serialized queue:** `git add notes && git commit -m "scribe(notes): update <title>" && git pull --rebase && git push` on save + periodic fetch.
- **Conflicts:** never auto-merge note bodies; mark note conflicted, keep both copies, surface inline resolve; push resumes after resolve.
- **Auth:** uses existing repo Git credentials/SSH.

## Development

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e ".[dev]"
pytest
ruff check .
```

Build the worker runtime (what `aoe` launches):

```bash
python -m venv .aoe-build/venv
.aoe-build/venv/bin/python -m pip install -e .
```

## Repo structure

```text
aoe-plugin.toml              # AoE plugin manifest (source of truth)
pyproject.toml               # worker package/build config
src/scriptorium_worker/      # JSON-RPC worker (stdio, ndjson)
tests/                       # worker/vault tests
docs/                        # design & architecture notes
assets/screenshots/          # marketplace/screenshots
.github/workflows/           # CI
```

## Security / trust

This is a community plugin (not featured/pinned). It requests `runtime.worker`, `session.read`, `filesystem`, and `notifications` capabilities. Review the manifest and source before granting capabilities. See [AoE plugin trust model](https://github.com/agent-of-empires/agent-of-empires/blob/main/docs/plugins.md).

## License

MIT (see [LICENSE](LICENSE)).
