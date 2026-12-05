# Release checklist

This checklist is intentionally evidence-driven. A green CI run does not substitute for
a live AoE daemon or interactive UI test.

## Automated checks

- [ ] CI is green on Python 3.10, 3.11, 3.12, and 3.13.
- [ ] Ruff passes.
- [ ] Pytest passes, including worker protocol, vault security, capture, context-link, and
      Markdown-index tests.
- [ ] Wheel and source distribution build successfully.
- [ ] The built wheel imports from an isolated target directory.
- [ ] Git sync tests pass with temporary bare remotes, without external network access.
- [ ] A test confirms user-staged non-vault changes remain untouched.
- [ ] Manifest parses on the minimum supported AoE version.
- [ ] Runtime build commands work from a clean checkout and do not depend on the local venv.

## Install commands

Run these commands from a machine with an API-33-capable AoE build (the 1.26.1 nightly line or later). Replace the local path with the checkout directory.

```bash
aoe plugin install /absolute/path/to/aoe-plugin-scriptorium
aoe plugin list
aoe plugin info dev.ami3go.scriptorium
aoe plugin logs dev.ami3go.scriptorium
```

The plugin build runs `python3 -m venv`, so the host needs the `venv` module (Debian/Ubuntu: `apt install python3-venv`). AoE 1.21.0 supports plugin API 1–18 and rejects this manifest; `aoe plugin install` takes a local directory directly, with no `--dev` flag.

Approve only the capabilities listed in `aoe-plugin.toml`. Do not use `--yes` for the first install; review the requested grants interactively. To remove the development install after testing:

```bash
aoe plugin uninstall dev.ami3go.scriptorium
```

## AoE host smoke test

Record the exact AoE version, OS, Python version, plugin commit, install source, and granted
capabilities before testing.

- [ ] Install the plugin from a local checkout using the exact commands above; record the approved capability set.
- [ ] Confirm the manifest validates and the worker starts.
- [ ] Confirm worker shutdown on daemon stop and plugin disable.
- [ ] Open today's Daily Scroll and confirm repeated opens preserve content.
- [ ] Capture multiline Unicode text to Inbox.
- [ ] Append composer text to Daily Scroll using the explicit composer action.
- [ ] Save a completed structured-agent reply and confirm repeated saves are idempotent.
- [ ] Link an existing note to the active session, worktree, and a project-relative file.
- [ ] Select a note, enter a project-relative attachment path in the composer, click Import attachment, and verify the binary appears under `assets/` with a relative Markdown link in the note.
- [ ] Verify attachment import rejects traversal, symlink sources, unsupported extensions, hard links, and files larger than 10 MiB.
- [ ] Confirm traversal and symlink escape attempts fail without writing outside the vault.
- [ ] Confirm the pane renders in the web dashboard and TUI; record differences.
- [ ] Select a note, click Edit selected note, edit its composer draft, and save with Replace selected note; verify frontmatter and note identity remain unchanged.
- [ ] Confirm web Markdown sanitization and TUI plain-text fallback.
- [ ] Confirm plugin disable/re-enable and update behavior.
- [ ] Run Sync Now against a disposable remote and verify vault Markdown and allowlisted assets are committed, while unsupported files are refused.
- [ ] Verify offline sync queues locally and retries after connectivity returns.
- [ ] Verify conflicting local/remote note versions and binary asset blobs are both preserved and an explicit user choice unblocks sync.
- [ ] Verify Git authentication failure leaves a retryable pending commit.
- [ ] Verify a clean remote-ahead branch fast-forwards the local branch and worktree.
- [ ] Verify staged changes and non-vault dirty changes block sync without changing the real index or worktree.
- [ ] Verify ignored, unsupported, symlinked, and hard-linked files inside the vault block sync.

## Not release-ready until separately implemented

- Live verification of composer-based note editing, search, attachment import, and the pane on the supported AoE host.
- Embedded-image rendering inside the AoE pane (host renderer intentionally suppresses image loads; Obsidian vault rendering is the supported path).
- Live AoE compatibility evidence for the declared host range.

## Evidence record

| Field | Value |
|---|---|
| AoE version | |
| OS / architecture | |
| Python version | |
| Plugin commit | |
| Install source | |
| Granted capabilities | |
| Web dashboard result | |
| TUI result | |
| Tester / date | |
| Logs / issue links | |
