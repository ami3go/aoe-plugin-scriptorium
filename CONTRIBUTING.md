# Contributing

## Dev setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e ".[dev]"
```

## Checks

```bash
pytest
ruff check .
```

## Plugin conventions

- Keep `aoe-plugin.toml` as the manifest source of truth.
- Plugin id stays dotted lowercase (`dev.ami3go.scriptorium` until/unless featured).
- Runtime command must remain plugin-relative (`.aoe-build/...`) so AoE does not depend on PATH.
- Notes/vault changes must remain Obsidian-compatible (plain Markdown + frontmatter).
- Do not auto-merge conflicted note bodies.

## Pull requests

- Use focused commits.
- Include tests for worker/vault behavior changes.
- Update README/docs when commands, settings, or vault layout change.
