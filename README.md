# Scriptorium (aoe-plugin-scriptorium)

> The monastery room where knowledge is inked for the empire.

**Scriptorium** is an [Agent of Empires](https://github.com/agent-of-empires/agent-of-empires) plugin for session-linked Markdown notes. Notes are plain Markdown with YAML frontmatter and can be opened in [Obsidian](https://obsidian.md/).

## Status

The standalone Markdown vault engine and the first durable capture workflows are implemented. The AoE worker can create Inbox notes, maintain Daily Scrolls, save completed structured-agent replies, and publish a pane/composer action. Git synchronization, a full note browser/editor, search, and note-context linking remain in progress.

## Implemented workflows

- **Daily Scroll** — creates or opens `daily/YYYY-MM-DD.md` in the active session's project vault and pushes its content into the Scriptorium pane.
- **Ink to Inbox** — the `composer-action` button captures the current ACP composer draft only when clicked and saves it as a new note under `inbox/`.
- **Append to Daily** — a separate composer action appends the click-scoped draft under a local-time heading in today's Daily Scroll.
- **Save Agent Reply** — reads the latest cleanly completed structured-agent turn through AoE's `sessions.last_turn.get` API and saves it under `scrolls/`. Repeated saves of the same turn are idempotent. Terminal sessions do not expose structured turns and are not supported by this command.
- **Vault security** — paths are relative to the selected session project/worktree; traversal and symlink escapes are rejected, and file operations are descriptor-anchored and atomic.

## Remaining MVP work

- Full right-side note browser/editor with search, preview, and note selection.
- Note-to-session/worktree/file context linking is implemented through the link_context command; links are stored as additive frontmatter metadata and file paths are project-relative.
- Serialized Git synchronization, conflict detection, and recovery.
- Attachment import and a rich Markdown editor/preview remain planned. The read-only Markdown index supports frontmatter tags, inline tags, wikilink extraction/resolution, and safe relative assets/ link validation.
- End-to-end testing against a live AoE daemon and release packaging.

## Plugin identity

| Field | Value |
|---|---|
| Repo | `ami3go/aoe-plugin-scriptorium` |
| Plugin id | `dev.ami3go.scriptorium` |
| Display name | Scriptorium |
| Manifest | [aoe-plugin.toml](aoe-plugin.toml) |
| API version | 33 (`aoe_version >=1.11.0, <2.0.0`) |

## Install (when released)

    aoe plugin install gh:ami3go/aoe-plugin-scriptorium
    aoe plugin enable dev.ami3go.scriptorium

Local development:

    aoe plugin install --dev /path/to/aoe-plugin-scriptorium

## Vault layout

The `vault_path` setting is per-project and defaults to `notes`, relative to the active session's project/worktree root.

    notes/
      inbox/
      daily/
        YYYY-MM-DD.md
      scrolls/
        <slug>-<id>.md
      assets/

## Note format

    ---
    id: <uuid>
    title: Example scroll
    tags: [agent, empire]
    created: <RFC3339 timestamp>
    updated: <RFC3339 timestamp>
    source: agent
    session: <aoe-session-id>
    turn_id: <aoe-completed-turn-id>
    ---

    Markdown body with [[wikilinks]], #tags, and task lists.

## Commands

| Command | Behavior |
|---|---|
| Open | Opens today's Daily Scroll in the Scriptorium pane. |
| Ink | Saves the current composer draft when the user clicks the Scriptorium composer action. |
| Daily Scroll | Creates or opens today's daily note. |
| Save Agent Reply | Saves the latest completed structured-agent reply. |
| Link Context | Adds deduplicated session/worktree/file references to an existing note's frontmatter. |
| Sync Now | Planned; Git synchronization is not implemented yet. |

## Permissions and privacy

The manifest requests:

- `fs.read` and `fs.write` for project-local Markdown storage.
- `session.read` to resolve the active session's project/worktree path and attach the capture action to new/restored sessions.
- `session.transcript.read` to read the latest completed structured-agent turn when Save Agent Reply is explicitly invoked.
- `composer.read` to read a click-scoped ACP composer snapshot only when the user presses Ink.

**Grant scope matters:** AoE's filesystem grants are process-wide, not restricted to the configured vault directory. Scriptorium's path validation and vault engine confine its own file operations to the selected project vault, but the manifest grant itself is broader. Similarly, `session.read` and `session.transcript.read` are host-level capabilities with wider reach than the one active session the commands normally use.

The worker does not poll or continuously read composer contents. Transcript access is used only by Save Agent Reply. The vault engine itself does not invoke Git or spawn subprocesses.

## Development

    python -m venv .venv
    source .venv/bin/activate
    python -m pip install -U pip
    python -m pip install -e ".[dev]"
    pytest
    ruff check .

## License

MIT (see LICENSE).


## Markdown interoperability

The vault stores ordinary Markdown and preserves the note body byte-for-byte when reading it.
The read-only index extracts YAML frontmatter tags and inline tags, parses wikilinks
(including aliases), and reports links as resolved, unresolved, or ambiguous. Duplicate titles
are not silently selected. Attachment URLs accepted by the helper must be relative paths under
assets/; the plugin does not yet import/copy attachments or render embedded images in its pane.

AoE's pane renderer supports host-sanitized Markdown in the web dashboard. The native TUI
renders pane content as plain text and does not execute pane actions. A custom editable note
browser is not yet implemented; do not treat the current pane as a full editor.

## Development install and packaging

AoE runs the manifest's ordered runtime.build commands at plugin install/update. They create
.aoe-build/venv and install the project into that environment; developers do not need to
pre-create this directory. For a local editable development environment, use:

    python3 -m venv .venv
    . .venv/bin/activate
    python -m pip install -e ".[dev]"
    pytest -q
    ruff check .

The CI workflow also builds wheel/sdist artifacts and performs an isolated wheel import check.

## Release verification status

Automated tests and packaging checks do not prove compatibility with a running AoE daemon.
See docs/feature-coverage.md for the implementation/test matrix. Before release, run the checklist in docs/release-checklist.md on each supported host surface.
Until that is recorded, live TUI/web dashboard compatibility and interactive behavior
remain unverified.
