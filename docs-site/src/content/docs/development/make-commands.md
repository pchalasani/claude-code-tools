---
title: "Make Commands"
description: >
  Make commands for building, testing, and publishing
  claude-code-tools and its companion packages.
---

This page lists the `make` commands for developing
`claude-code-tools`, grouped by category. Run them from
the root of a [checkout of the repository](../).
`make help` prints a shorter list.

## Installation

| Command | Description |
|---------|-------------|
| `make install` | Install Python in editable mode (for development), plus `lmsh` if Cargo is present |
| `make install-gdocs` | Install with Google Docs extras |
| `make dev-install` | Install with dev dependencies (includes commitizen) |
| `make node-ui-deps` | Install `node_ui/` npm packages (needed by aichat's menus) |

## Version Bumping

These commands bump the version and install the
package, but do **not** push or publish:

| Command | Description |
|---------|-------------|
| `make patch` | Bump patch version (0.0.X) and install |
| `make minor` | Bump minor version (0.X.0) and install |
| `make major` | Bump major version (X.0.0) and install |
| `make release` | Alias for `make patch` |

## Publishing claude-code-tools (Python)

These commands do everything needed to prepare a
PyPI release: bump version, push to GitHub, create
a GitHub release, and build the package. Every command
on this page that pushes a release needs a clean `main`
that matches `origin/main`.

| Command | Description |
|---------|-------------|
| `make all-patch` | Bump patch + push + GitHub release + build |
| `make all-minor` | Bump minor + push + GitHub release + build |
| `make all-major` | Bump major + push + GitHub release + build |
| `make publish` | Publish `dist/` using the primary checkout's `.env` |
| `make release-github` | Create GitHub release from latest tag |
| `make clean` | Clean `dist/` build artifacts |

After running any `all-*` command, publish with:

```bash
make publish
```

Linked worktrees automatically use the primary checkout's `.env`. Set
`PYPI_ENV_FILE=/path/to/file` to load the token from another dotenv file.

## Standalone Python Packages

Voxtype, tmux2rex and Visual Brief have independent versions, git tags, builds,
and PyPI distributions. See [Publishing](../publishing/) for the complete release flow.

### Voxtype

- `make voxtype-version`: print the current version.
- `make voxtype-test`: run the package tests.
- `make voxtype-install`: install the package in editable mode.
- `make voxtype-build`: build the wheel and source distribution.
- `make voxtype-release BUMP=patch`: test, bump, commit, tag, push, create the
  GitHub release, and build. Use `minor` or `major` when needed.
- `make voxtype-publish`: publish `dist/voxtype-*` to PyPI.
- `make voxtype-all BUMP=patch`: release and publish in one invocation.
- `make voxtype-all-patch`: prepare a patch release. The `-minor` and `-major`
  forms select those version parts.

### tmux2rex

The `tmux2rex-*` commands mirror the Voxtype ones: `make tmux2rex-version`,
`-test`, `-install`, `-build`, `-release BUMP=patch`, `-publish`,
`-all BUMP=patch`, and `-all-patch` (or `-minor`, `-major`).

### rexpane

- `make rexpane-version`: print the current version.
- `make rexpane-test`: run the package tests.
- `make rexpane-install`: install the package in editable mode.
- `make rexpane-build`: build the wheel and source distribution.

### Visual Brief

- `make visual-brief-version`: print the current version.
- `make visual-brief-frontend`: rebuild the committed browser bundles.
- `make visual-brief-test`: verify the bundle and run the package tests.
- `make visual-brief-install`: install the package in editable mode.
- `make visual-brief-build`: verify and build the wheel and source distribution.
- `make visual-brief-release BUMP=patch`: test, bump, commit, tag, push, create
  the GitHub release, and build. Use `minor` or `major` when needed.
- `make visual-brief-publish`: publish `dist/visual_brief-*` to PyPI.
- `make visual-brief-all BUMP=patch`: release and publish in one invocation.
- `make visual-brief-all-patch`: prepare a patch release. The `-minor` and
  `-major` forms select those version parts.

## Rust Binaries

### aichat-search

| Command | Description |
|---------|-------------|
| `make aichat-search` | Build the aichat-search binary |
| `make aichat-search-install` | Build and install to `~/.cargo/bin` |
| `make aichat-search-patch` | Bump patch (0.0.X), tag, push |
| `make aichat-search-minor` | Bump minor (0.X.0), tag, push |
| `make aichat-search-major` | Bump major (X.0.0), tag, push |
| `make aichat-search-publish` | Bump, tag, push, publish to crates.io |

:::note
`make aichat-search-publish` accepts an optional
`BUMP` parameter:

```bash
make aichat-search-publish BUMP=minor
```

Default bump type is `patch`.
:::

### lmsh

| Command | Description |
|---------|-------------|
| `make lmsh` | Build the lmsh binary |
| `make lmsh-install` | Build and install to `~/.cargo/bin` |
| `make lmsh-publish` | Bump version and publish to crates.io |

## Documentation

| Command | Description |
|---------|-------------|
| `make docs-dev` | Start the Starlight docs dev server (hot reload) |
| `make docs-build` | Build the docs site to `docs-site/dist/` |
| `make docs-preview` | Preview the built docs site locally |

## Maintenance

| Command | Description |
|---------|-------------|
| `make fix-session-metadata` | Scan for sessionId mismatches (dry-run) |
| `make fix-session-metadata-apply` | Fix sessionId mismatches |
| `make delete-helper-sessions` | Find helper sessions to delete (dry-run) |
| `make delete-helper-sessions-apply` | Delete helper sessions |
| `make update-homebrew VERSION=x.y.z` | Update Homebrew formula manually |
