# Changelog

## [0.1.0a1](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases/tag/v0.1.0-alpha.1) — 2026-11-14

Initial Windows Alpha release.

### Added

- Seven scoped MCP/CLI actions for official-client sync directories: list, search, read, create directory, write, inspect sync status, and refresh a file.
- Explicit local roots and a configurable protection command, with a bound synthetic-test mode for initial setup.
- Read-only roots by default; expected SHA-256 and preserved backups for updates.
- Windows ADS-aware replacement and fixed loopback metadata/download methods.
- A local setup wizard, generated launchers, and synthetic deployment acceptance receipts.

### Setup and acceptance reliability

- Reject overlapping state, sync, and cache paths before creating a synthetic marker.
- Reuse an intact marker after incomplete setup without replacing it; reject existing full or partial configuration and preserve earlier test directories.
- Wait for a new directory's ADS identity to arrive; reject any present mismatched identity.
- Retry only `file_changed` snapshot races during synthetic acceptance sync polling, within the original deadline. Record retry counts and report timeouts as failures.
- Keep immediate failure for protection, mapping, scope, and other nontransient errors.
- Document same-volume staging and safe setup retries.

### Validation

- Local automated tests: 111 passed, 2 conditional skips; source/wheel builds and isolated wheel installation passed.
- [GitHub Actions on Windows](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/runs/43610523712): 112 passed, 1 conditional skip; installation and source/wheel builds passed.
- Synthetic official-client acceptance, actual Codex CLI MCP read/status calls, and a single-file synchronization round trip completed. See [compatibility and validation scope](docs/COMPATIBILITY.md) for environment details and limits.
