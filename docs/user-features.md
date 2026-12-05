# Scriptorium — User Feature Guide

This document describes Scriptorium in terms of user-visible capabilities. It is intentionally separate from the engineering issue list and implementation details.

**Project:** [ami3go/aoe-plugin-scriptorium](https://github.com/ami3go/aoe-plugin-scriptorium)  
**Plugin ID:** `dev.ami3go.scriptorium`  
**Status snapshot:** 2026-12-05

## Status legend

- **Implemented — automated tests pass:** the feature is present in the current repository and covered by automated tests. This does not imply a live AoE host test.
- **Partially implemented:** the supported subset is available in code; limitations are listed.
- **Host verification pending:** live installation and interactive behavior have not yet been verified on an AoE host.
- **Not supported:** the current AoE API or Scriptorium scope does not provide this capability.

## 1. Capture and create notes

| User feature | What the user can do | Implementation | Automated tests | Live AoE verification |
|---|---|---|---|---|
| Ink to Inbox | Capture the current ACP composer draft into a new Markdown note in `inbox/` by explicitly clicking the Scriptorium composer action. | Implemented | Pass | Pending |
| Append to Daily | Append the click-scoped composer draft to today's Daily Scroll under a local-time heading. | Implemented | Pass | Pending |
| Daily Scroll | Create or open `daily/YYYY-MM-DD.md` in the active session's project vault without overwriting existing content. | Implemented | Pass | Pending |
| Save Agent Reply | Save the latest completed structured-agent turn as a note under `scrolls/`. Repeated saves of the same turn are idempotent. | Implemented for structured-agent sessions | Pass | Pending |
| Replace selected note | Edit text in the host composer and explicitly replace the selected note body while retaining its identity and frontmatter. | Implemented | Pass | Pending |
| Append to selected note | Append the click-scoped composer draft to the selected note. | Implemented | Pass | Pending |

**Important behavior:** composer content is read only when the corresponding action is clicked. Scriptorium does not continuously poll or monitor the composer. Save Agent Reply is limited to completed structured-agent turns; terminal sessions do not expose the structured-turn API used by this feature.

## 2. Browse and work with the vault

| User feature | What the user can do | Implementation | Automated tests | Live AoE verification |
|---|---|---|---|---|
| Markdown vault | Store notes as ordinary UTF-8 Markdown files in the active project's configured vault directory. | Implemented | Pass | Pending |
| Inbox, Daily and notes browser | Browse Inbox, Daily Scrolls, saved notes and agent replies in the Scriptorium pane. | Partially implemented | Pass | Pending |
| Markdown preview | Select a note and view host-sanitized Markdown in the pane. | Implemented | Pass | Pending |
| Today shortcut | Navigate directly to today's Daily Scroll. | Implemented | Pass | Pending |
| Tags | Extract frontmatter and inline tags and filter the note list by tag. | Implemented | Pass | Pending |
| Wikilinks | Extract wikilinks, report unresolved/ambiguous targets, and navigate uniquely resolved links. | Implemented | Pass | Pending |
| Free-text search | Search vault notes using the Search notes composer action. | Implemented through composer action | Pass | Pending |
| In-pane editing | Edit a note by loading its body into the host composer, then explicitly saving with Replace or Append. | Implemented through composer | Pass | Pending |

**UI limitation:** the current AoE pane block API does not provide a dedicated in-pane text input/editor or dedicated in-pane search field. Editing and free-text search therefore use explicit composer actions. The AoE pane's native TUI presentation is a plain-text fallback; interactive pane behavior and web dashboard rendering still require live host verification.

## 3. Link notes to work context

| User feature | What the user can do | Implementation | Automated tests | Live AoE verification |
|---|---|---|---|---|
| Link session context | Add a deduplicated reference to an AoE session to a note. | Implemented | Pass | Pending |
| Link worktree context | Store the associated project/worktree context in note metadata. | Implemented | Pass | Pending |
| Link project files | Store project-relative file references and show whether referenced files are available or stale. | Partially implemented | Pass | Pending |

Session links use AoE's documented focus-session route. Project-file references are displayed with availability status; the current pane API does not expose a documented file-viewer deep link, so Scriptorium cannot promise to open those files directly.

## 4. Attachments and Markdown interoperability

| User feature | What the user can do | Implementation | Automated tests | Live AoE verification |
|---|---|---|---|---|
| Import attachment | Import a project-relative file into `assets/` from the composer action while a note is selected. | Implemented for allowlisted file types up to 10 MiB | Pass | Pending |
| Portable attachment links | Add a relative Markdown link or image embed to the selected note. | Implemented | Pass | Pending |
| Asset synchronization | Synchronize supported assets along with Markdown notes through Git. | Implemented | Pass | Pending |
| Obsidian compatibility | Open the vault as ordinary Markdown notes with YAML frontmatter, tags, wikilinks, task lists and portable asset links. | Partially implemented | Pass | Pending |

Allowed import extensions: PNG, JPG, JPEG, GIF, WebP, PDF, TXT, CSV, JSON, LOG, MD and ZIP. Import rejects unsupported extensions, traversal, symlink sources and files larger than 10 MiB.

**Rendering boundary:** embedded image assets are intentionally not loaded by the AoE pane renderer. Obsidian can render imported image embeds from the vault. Scriptorium is not a full Obsidian runtime: community plugins, Dataview, block references, transclusion/embedded-note rendering and graph view are not implemented.

## 5. Synchronize and protect notes

| User feature | What the user can do | Implementation | Automated tests | Live AoE verification |
|---|---|---|---|---|
| Sync Now | Explicitly synchronize the vault with the configured Git upstream. | Implemented | Pass, using temporary local repositories/remotes | Pending |
| Offline-first saving | Save locally while offline; retain pending synchronization work for a later explicit sync. | Implemented | Pass | Pending |
| Safe staging | Keep Scriptorium synchronization isolated from the user's real Git index and refuse unsafe dirty-worktree states. | Implemented | Pass | Pending |
| Note conflict recovery | Inspect preserved local/remote note versions and explicitly choose which version to keep. Note bodies are not automatically merged. | Implemented | Pass | Pending |
| Asset conflict recovery | Preserve conflicting binary assets as Git blob references and require an explicit local/remote choice. | Implemented | Pass | Pending |
| Vault path protection | Reject traversal and symlink escapes; keep Scriptorium file operations inside the configured project vault. | Implemented | Pass | Pending |

Synchronization is explicit: it runs when the user selects Sync Now or completes an explicit conflict choice. Scriptorium does not silently merge note bodies or automatically push while unresolved conflicts remain.

## 6. Privacy and permissions

- Composer data is accessed only in response to the relevant user action; it is not continuously polled.
- Agent transcript access is used only when Save Agent Reply is explicitly invoked.
- Git synchronization is user-triggered.
- Vault path checks constrain Scriptorium's own file operations to the selected project vault.
- AoE filesystem grants are process-wide rather than intrinsically restricted to that vault. The manifest grant is therefore broader than the plugin's own path policy.
- Session and transcript capabilities are host-level grants and have broader reach than the one active session normally used by the workflows.

Review the requested capabilities during development installation. Do not treat application-level path checks as proof that the host permission itself is narrowly scoped.

## 7. Compatibility and release status

The manifest targets AoE API 33 and requires AoE `>=1.26.0, <2.0.0`. API 33 is available in the 1.26.1 nightly line and later API-33-capable builds; a stable 1.26.0 host without API 33 will reject the manifest.

Automated tests and packaging checks are present, but a live AoE daemon installation and interactive smoke test have not been recorded. Therefore:

- Automated implementation coverage is not the same as live host verification.
- TUI and web dashboard compatibility must not be considered confirmed.
- Release readiness remains open until the host checklist is completed and evidence is recorded.

## 8. Current user-visible feature summary

| Area | Current status |
|---|---|
| Capture and note creation | Implemented; live host verification pending |
| Vault storage and browsing | Storage implemented; pane workflow implemented with API-driven UI limitations; live verification pending |
| Markdown, tags and wikilinks | Implemented within the documented compatibility boundary; live verification pending |
| Session/worktree/file context | Implemented with project-file deep-link limitation; live verification pending |
| Attachments | Secure import and Git sync implemented; AoE inline image preview not supported |
| Git synchronization and conflict recovery | Implemented and automated-tested; live remote/host verification pending |
| AoE installation and release readiness | Not yet verified on a live host |

## Related project tracking

The engineering issues remain the source of truth for implementation work:

- [#8 — Right-side pane and AoE UI wiring / live verification](https://github.com/ami3go/aoe-plugin-scriptorium/issues/8)
- [#17 — Supported AoE host surfaces and release readiness](https://github.com/ami3go/aoe-plugin-scriptorium/issues/17)
- [Feature coverage matrix](feature-coverage.md)
- [Release checklist](release-checklist.md)

This guide describes user-facing behavior; use the feature coverage matrix and issue tracker for engineering-level acceptance criteria and progress.
