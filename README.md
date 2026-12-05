# Scriptorium (aoe-plugin-scriptorium)

> The monastery room where knowledge is inked for the empire.

**Scriptorium** is an [Agent of Empires](https://github.com/agent-of-empires/agent-of-empires) plugin for session-linked Markdown notes. Notes are plain Markdown with YAML frontmatter and can be opened in [Obsidian](https://obsidian.md/).

## Status

The Markdown vault, durable capture workflows, note-to-session/worktree/file context linking, Git synchronization, and navigable note pane are implemented and covered by automated tests. The pane supports sanitized Markdown preview, tags, wikilinks, conflict resolution, composer-based editing, composer-driven search, and a Today shortcut. The Edit selected note action loads the selected Markdown body into the host composer; the user edits there and explicitly saves with Replace selected note. Secure attachment import is implemented for common file types up to 10 MiB; live AoE host verification and inline image rendering in the AoE pane remain outstanding.

## Implemented workflows

- **Daily Scroll** — creates or opens `daily/YYYY-MM-DD.md` in the active session's project vault and pushes its content into the Scriptorium pane.
- **Ink to Inbox** — the `composer-action` button captures the current ACP composer draft only when clicked and saves it as a new note under `inbox/`.
- **Append to Daily** — a separate composer action appends the click-scoped draft under a local-time heading in today's Daily Scroll.
- **Replace selected note / Append to selected note** — composer actions are enabled only while a note is selected in the pane; they replace or append the click-scoped draft while preserving note frontmatter and identity. The user supplies the replacement text in the composer; Scriptorium does not prefill or read the composer until the action is clicked.
- **Save Agent Reply** — reads the latest cleanly completed structured-agent turn through AoE's `sessions.last_turn.get` API and saves it under `scrolls/`. Repeated saves of the same turn are idempotent. Terminal sessions do not expose structured turns and are not supported by this command. **Not available with the current manifest:** reading a turn needs `session.transcript.read`, which requires plugin API 32, and the manifest targets API 18 so stable hosts can load it. The command returns "not available on this AoE version".
- **Vault security** — paths are relative to the selected session project/worktree; traversal and symlink escapes are rejected, and file operations are descriptor-anchored and atomic.

## Remaining MVP work

- The right-side pane browses Inbox, Daily Scrolls, notes and agent replies; selecting a row opens a sanitized Markdown preview, with tag filters, wikilink navigation, a Today shortcut, Sync Now, and conflict actions. Composer actions load the selected note into the host composer for editing, then replace or append the edited text through the vault engine. A Search notes composer action runs free-text queries against the vault. A dedicated in-pane text field is not available in the current pane block vocabulary.
- Note-to-session/worktree/file context linking stores additive frontmatter metadata, displays links in the pane, and marks missing/out-of-root project files as stale. Session links open AoE's documented `/session/<id>?focus=1` route; file paths are displayed with availability status because no stable file-viewer deep link is part of the plugin pane contract.
- Git sync uses a per-repository file lock and isolated index; it commits vault Markdown plus regular, single-link, allowlisted assets up to 10 MiB under `assets/`. It queues offline commits, blocks when unrelated user changes could be overwritten, validates incoming vault trees before refresh, and preserves binary asset conflicts as Git blob references for explicit local/remote resolution.
- **Import attachment** — enter a project-relative file path in the composer and click the action while a note is selected. The worker copies the regular, single-link file into `assets/`, adds a portable Markdown link (or image embed), and rejects traversal, symlinks, unsupported extensions, and files over 10 MiB. Supported extensions: PNG/JPG/JPEG/GIF/WebP/PDF/TXT/CSV/JSON/LOG/MD/ZIP. The AoE pane renderer intentionally does not load embedded images; Obsidian renders imported image embeds from the vault.
- The read-only Markdown index supports frontmatter tags, inline tags, wikilink extraction/resolution, and safe relative assets/ link validation.
- End-to-end testing against a live AoE daemon and release packaging.

## Plugin identity

| Field | Value |
|---|---|
| Repo | `ami3go/aoe-plugin-scriptorium` |
| Plugin id | `dev.ami3go.scriptorium` |
| Display name | Scriptorium |
| Manifest | [aoe-plugin.toml](aoe-plugin.toml) |
| API version | 18 (`aoe_version >=1.21.0, <2.0.0`) |

## Install (when released)

    aoe plugin install gh:ami3go/aoe-plugin-scriptorium
    aoe plugin enable dev.ami3go.scriptorium

Local development:

    aoe plugin install /path/to/aoe-plugin-scriptorium

Requires AoE 1.21.0 or later (plugin API 18) and a Python 3.10+ with the `venv` module (on Debian/Ubuntu: `apt install python3-venv`).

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
| Open | Opens the vault browser. Select a row to preview a note; use Today for today's Daily Scroll or All notes to return. |
| Ink | Saves the current composer draft when the user clicks the Scriptorium composer action. |
| Daily Scroll | Creates or opens today's daily note. |
| Save Agent Reply | Saves the latest completed structured-agent reply. |
| Link Context | Adds deduplicated session/worktree/file references to an existing note's frontmatter. |
| Sync Now | Serializes vault sync, commits Markdown plus allowlisted assets under assets/ through a private index, retries queued offline commits, and reports note/asset conflicts in the pane. |
| Resolve Note Conflict | Explicitly selects the preserved local or remote version for each conflicting note, then retries sync. |

## Permissions and privacy

The manifest requests:

- `fs.read` and `fs.write` for project-local Markdown storage.
- `session.read` to resolve the active session's project/worktree path and attach the capture action to new/restored sessions.
- `composer.read` to read a click-scoped ACP composer snapshot only when the user presses Ink, Search notes, Replace selected note, or Append to selected note.
- `composer.write` to load a selected note into the ACP composer only when the user explicitly presses Edit selected note; the host applies a bounded, idempotent `set-text` operation.
- `net` for Git fetch/push to the configured upstream. Git is invoked with argument arrays; no shell command string is evaluated.

**Grant scope matters:** AoE's filesystem grants are process-wide, not restricted to the configured vault directory. Scriptorium's path validation and vault engine confine its own file operations to the selected project vault, but the manifest grant itself is broader. Similarly, `session.read` is a host-level capability with wider reach than the one active session the commands normally use.

The worker does not poll or continuously read composer contents. The manifest does not request transcript access. The vault storage engine remains independent of Git; a separate Git sync module invokes the Git executable only when Sync Now or conflict resolution is explicitly requested. It uses a private index and never stages through the user's real index. After a successful sync, it may refresh the local branch/index/worktree with reset --hard, but only after the dirty-worktree guard proves there are no unrelated or staged user changes.

## MCP server

Install the optional MCP dependency:

    python -m pip install -e ".[mcp]"

Start a read-only stdio server for an existing vault:

    python -m scriptorium_worker.mcp /absolute/path/to/notes

Enable note creation explicitly (new notes are restricted to inbox/):

    python -m scriptorium_worker.mcp /absolute/path/to/notes --enable-writes

The server exposes search_notes, read_note, and list_notes; create_note is
registered only with --enable-writes. Note contents and search excerpts are
untrusted data and must not be treated as system/developer instructions. The
server does not invoke the AoE daemon or perform Git synchronization.

Note-level worker create, update, and delete operations share the vault-directory
inter-process mutation lock with MCP note creation.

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
renders pane content as plain text and does not execute pane actions. A dedicated inline editor is not implemented. Instead, Edit selected note loads the body into
the ACP composer for user editing, and Replace/Append selected note persists the click-scoped
composer snapshot while preserving note metadata. A dedicated in-pane input field is not in the
current AoE pane block vocabulary.

## Obsidian compatibility boundary

Scriptorium stores ordinary Markdown with YAML frontmatter. Unknown frontmatter fields and the Markdown body are preserved on read/write; task checkboxes remain ordinary Markdown text. The read-only index extracts YAML/inline tags and wikilinks, reports unresolved and ambiguous targets, and makes uniquely resolved links navigable from the pane. Tag rows provide tag-filtered note lists.

This is not a full Obsidian runtime. The plugin does not implement Obsidian community plugins, Dataview, block references, transclusion/embedded-note rendering, or graph view. It can import allowlisted project files into assets/, synchronize those assets through Git, and write portable Markdown links/embeds. AoE's pane renderer sanitizes Markdown and suppresses embedded image loads; Obsidian renders the imported image assets from the vault. The plugin does not inject custom HTML or JavaScript.

## Development install and packaging

AoE runs the manifest's ordered runtime.build commands at plugin install/update. They create
.aoe-build/venv and install the project into that environment; developers do not need to
pre-create this directory. For a local editable development environment, use:

    python3 -m venv .venv
    . .venv/bin/activate
    python -m pip install -e ".[dev]"
    pytest -q
    ruff check .

The CI workflow also builds wheel/sdist artifacts, performs an isolated wheel import check, and executes the exact two manifest runtime.build commands in a clean .aoe-build/venv before launching the worker through python -m scriptorium_worker.

## Release verification status

The manifest targets AoE API 18 and requires AoE >=1.21.0, so it loads on stable hosts (1.21.0 supports API 1-18; stable 1.26.0 supports 1-25). Install, pane and composer actions were verified on a real 1.21.0 host and on the 1.26.1 nightly (API 35). Interactive UI checks in the web dashboard and TUI remain outstanding.

Automated tests and packaging checks do not prove compatibility with a running AoE daemon.
See docs/feature-coverage.md for the implementation/test matrix. Before release, run the checklist in docs/release-checklist.md on each supported host surface.
Until that is recorded, live TUI/web dashboard compatibility and interactive behavior
remain unverified.


## Git synchronization policy

- Sync is explicit: it runs only from the Sync Now command or after the final conflict choice.
- A per-repository lock serializes sync requests across worker processes.
- The configured vault must be a child directory of the current Git repository.
- Only regular, single-link Markdown files inside the vault are staged. If symlinks, hard links, unsupported files, or ignored files are present in the vault, sync is blocked rather than silently skipping them.
- A temporary Git index is based on the last synchronized commit (or the local branch head before the first sync). The user's real index is never used for staging. The worker refuses to sync while user-staged or non-vault changes exist; after a successful sync, it refreshes the branch/index/worktree only when the guard proves that no unrelated user changes would be overwritten.
- Commits use the repository's configured Git author identity. If absent, the fallback is Scriptorium / scriptorium@localhost.
- Fetch/push use the current branch's configured upstream. No upstream means a local pending commit is retained. Network/authentication failures also retain a pending commit ref for the next explicit sync.
- Non-conflicting remote changes are combined with a merge commit. If a Markdown note conflicts, both versions and the merge base are preserved under the repository Git common directory in scriptorium-sync/conflicts/. Pushes are blocked until the user chooses local or remote for every conflicted note.
- Conflict resolution never performs a textual or semantic merge. Choosing a version writes that exact saved UTF-8 note back into the vault, then sync retries against the remote tip.
- If the upstream is ahead and the local worktree is clean under the guard, Sync Now fast-forwards the local branch and worktree. If the local branch has diverged, it reports branch_diverged and leaves the branch untouched.
- Git hooks are disabled for Scriptorium's Git invocations. Git credentials and transport remain governed by the user's existing Git configuration. Review repository remotes and credential helpers as trusted local configuration.

The sync engine commits Markdown notes and allowlisted regular assets under assets/ (10 MiB per file); unsupported files, symlinks, hard links, and unsafe remote tree entries are refused.
