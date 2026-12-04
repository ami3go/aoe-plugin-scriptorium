# Vault filesystem security

## Trust boundary

The configured vault root is canonicalized once and opened as a directory file
descriptor. That descriptor remains the storage boundary for the lifetime of a
Vault instance. A configured root that is itself a symlink is resolved when the
Vault is initialized; the resulting canonical directory is the user-selected
trust boundary.

Every note path is relative to that root. Absolute paths, drive-qualified paths,
parent traversal, empty path components, backslashes, control characters, and
URL-encoded slash/backslash separators are rejected.

## Filesystem operations

- Directory traversal uses descriptor-relative opens with no-follow semantics.
- A symlink in a path component is rejected; directory listing never recurses
  through symlinks.
- Reads require a regular file with one hard link. This prevents a hard link
  placed inside the vault from exposing a file whose inode is also linked
  elsewhere.
- New files are written to mode 0600 temporary files and published atomically.
  Create-only writes use an exclusive hard-link publication step so an existing
  file is never overwritten.
- Updates use same-directory atomic replacement. Deletes only unlink regular,
  single-link files.
- The vault module performs no Git commands, network requests, or subprocesses.

The implementation fails closed if the platform does not provide the required
no-follow and directory-descriptor primitives. The current AoE runtime build
targets Linux and macOS.

## Capability requirements

AoE's runtime.worker grant permits the worker to run. When the plugin is wired
to read or write a project/worktree vault outside its own plugin directory, the
manifest must additionally request the host's fs.read and fs.write
capabilities. Session metadata access is separate and requires session.read.
Git synchronization is a separate subsystem and must not be implemented by the
vault engine; its repository selection, subprocess permissions, and command
allowlist require their own review before any process.spawn grant is requested.

## Remaining hardening

The descriptor-anchored operations prevent path traversal and symlink redirection
at the vault boundary. They do not make a directory writable by mutually
untrusted local OS users safe against every possible concurrent mutation, nor
do they sandbox the plugin process from the rest of the user's account. AoE's
capability review and the operating-system account remain part of the trust
model.
