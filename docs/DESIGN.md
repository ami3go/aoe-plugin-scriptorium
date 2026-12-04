# Scriptorium design

## Concept
A right-side note-taking panel for Agent of Empires. Notes are stored as an Obsidian-compatible Markdown vault inside a Git repo and synced across PCs by Git.

## Naming
- Display: **Scriptorium** (AoE/medieval knowledge-room theme)
- Repo: `aoe-plugin-scriptorium`
- Plugin id (community): `dev.ami3go.scriptorium`
- Featured/reserved target: `agent-of-empires.scriptorium` (requires curated featured index pin)

## Storage
- Vault root: `notes/` (configurable `vault_path`).
- Paths: `inbox/`, `daily/YYYY-MM-DD.md`, `scrolls/<slug>.md`, `assets/`.
- File format: Markdown + YAML frontmatter (`id`, `title`, `tags`, `created`, `updated`, `source`, `session`, `link`).
- Obsidian parity: wikilinks `[[note]]`, `#tags`, checkboxes, assets folder; vault can be opened directly in Obsidian.

## Panel UI
- Right dock pane (`scriptorium_pane`), toggleable.
- Quick capture "Ink": Enter creates a new scroll or appends to daily scroll.
- Views: Scrolls, Search, Today; Markdown editor + preview.
- Actions: New Scroll, Link Context, Save Agent Reply, Reveal in Obsidian.
- Status: Synced / Ahead / Conflicted / Offline.

## Sync
- Git is source of truth; local writes always succeed.
- Serialized queue: `git add notes && git commit -m "scribe(notes): update <title>" && git pull --rebase && git push`.
- Conflicts never auto-merged; keep both versions and show inline resolve.

## AoE integration
- Manifest commands: `open`, `ink`, `daily_scroll`, `save_reply`, `link_context`, `sync_now`.
- Capabilities: `runtime.worker`, `session.read`, `filesystem`, `notifications`.
- Session linkage via `session.read` metadata (`session`, worktree/path context).
