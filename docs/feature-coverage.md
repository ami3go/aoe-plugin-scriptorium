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
| Inbox capture | Implemented | Yes | Pending | AoE interactive smoke test |
| Daily Scroll | Implemented | Yes | Pending | AoE timezone and concurrency smoke test |
| Save Agent Reply | Implemented for structured-agent last-turn API | Yes | Pending | Verify on live structured sessions |
| Session/worktree/file context links | Partially implemented | Yes | Pending | Add UI navigation, lookup, and stale-link UX |
| Markdown frontmatter preservation | Implemented | Yes | Pending | Broader fixture coverage |
| Tags and wikilink index | Implemented: tag-filter rows and resolved wikilink navigation in note pane | Yes | Pending | Free-text search UI and live host verification |
| Attachment handling | Partially implemented | Path validation only | Pending | Import/copy, asset browser, preview |
| Right-side pane | Partially implemented: browser, preview, tag filters, wikilink navigation, composer-based replace/append, sync/conflict actions | Yes | Pending | Inline editor, free-text search field, live host verification |
| Git sync queue | Implemented for Markdown notes | Yes | Pending | Live AoE install and real remote verification |
| Git conflict recovery | Implemented with explicit local/remote choice | Yes | Pending | Live AoE UI and interruption smoke tests |
| Packaging/build | Implemented and CI executes exact manifest build steps in a clean venv | Yes | Pending | Verify actual AoE install/update lifecycle on AoE host |
| Release readiness | Partially implemented | CI evidence | Pending | Complete live host checklist |


The Markdown index is intentionally read-only and syntactic: it does not rewrite note bodies or attempt full CommonMark/Obsidian rendering. Search and link resolution are library-level primitives until the web note browser is implemented.
