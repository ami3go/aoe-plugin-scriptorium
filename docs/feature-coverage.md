# Feature coverage

Status definitions:

- **Implemented**: code exists and is covered by automated tests.
- **Partially implemented**: a bounded subset exists; the remaining scope is explicit.
- **Host verification pending**: automated tests cannot establish actual AoE behavior.
- **Not implemented**: no working implementation is present.

| Feature | Implementation status | Automated test | Live host test | Remaining work |
|---|---|---|---|---|
| Manifest and worker RPC | Implemented | Yes | Pending | Confirm clean install on AoE |
| Vault persistence and path security | Implemented | Yes | Pending | Review on supported host OSes |
| Standalone MCP server | Implemented: stdio search/read/list; create tool requires explicit write opt-in and is restricted to inbox/ | Yes | Pending | Verify with Claude Code and another MCP client |
| Inbox capture | Implemented | Yes | Pending | AoE interactive smoke test |
| Daily Scroll | Implemented | Yes | Pending | AoE timezone and concurrency smoke test |
| Save Agent Reply | Disabled: needs API 32 `session.transcript.read`; reports unavailable on API 18 | Yes | N/A | Restore behind a separate API-32 build if wanted |
| Session/worktree/file context links | Partially implemented: persisted, deduplicated, displayed; session links use AoE's focus-session route and project-file stale status is shown | Yes | Pending | No documented file-viewer deep link in the pane API |
| Markdown frontmatter preservation | Implemented: unknown fields and task checkboxes round-trip | Yes | Pending | Live AoE Markdown renderer verification |
| Tags and wikilink index | Implemented: tag filters, composer-driven free-text search, resolved wikilink navigation | Yes | Pending | Live host verification; a dedicated in-pane search field is outside the current block API |
| Attachment handling | Partially implemented: secure import/copy, deterministic names, portable Markdown links, private-index Git sync, binary conflict resolution; embedded images render in Obsidian but are intentionally not loaded by AoE pane | Yes | Pending | Live host smoke test; attachment browser and inline image preview are not supported by the pane API |
| Right-side pane | Partially implemented: Inbox/Daily/Notes browser, sanitized Markdown preview, Today action, tag filters, composer search/edit, attachment import, wikilink navigation, sync/conflict actions | Yes | Pending | Live host verification; dedicated in-pane search/editor controls are outside the current block API |
| Git sync queue | Implemented: private index, serialized lock, offline queue, safe Markdown/asset allowlist, remote tree validation, dirty-worktree guard, safe local refresh | Yes | Pending | Live AoE install and real remote verification |
| Git conflict recovery | Implemented: base/local/remote Markdown snapshots and binary asset blob references, explicit local/remote choice, no automatic note-body merge | Yes | Pending | Live AoE UI and interruption smoke tests |
| Packaging/build | Implemented; CI parses and executes manifest build steps, launches worker, and checks JSON-RPC | Yes | Pending | Verify actual AoE install/update lifecycle on AoE host |
| Release readiness | Partially implemented | CI evidence | Pending | Complete live host checklist |


The Markdown index is intentionally read-only and syntactic: it does not rewrite note bodies or attempt full CommonMark/Obsidian rendering. Tag filtering, composer-driven free-text search, and resolved wikilink navigation are wired into the pane; a dedicated in-pane search field, embedded-note rendering, attachment browser, and full Obsidian behavior remain out of scope.


Composer-based note editing, Today navigation, sanitized Markdown preview, session deep links, secure attachment import, binary asset Git sync, and explicit binary conflict resolution are implemented on the current PR head. Recheck the latest CI matrix before merging. Live AoE host verification remains pending.
