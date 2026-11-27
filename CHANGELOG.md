# Changelog

## [0.2.0a1] — 2026-11-27

### Added

- **MCP Python SDK v2 (`mcp>=2.0,<3`) & Python 3.11–3.13 support**: migrated transport from legacy `FastMCP` (`mcp==1.30.0`) to `MCPServer` with server instructions, version metadata, complete `ToolAnnotations` (`read_only_hint`, `destructive_hint`, `idempotent_hint`, `open_world_hint=False`), and PEP 561 `py.typed` marker.
- **`list_roots` MCP tool & `roots` CLI command**: discover configured root aliases, per-root write authorization, active byte/depth/extension limits, protection mode summary, and optional `127.0.0.1:10081` loopback reachability without exposing host filesystem paths or `docid` identifiers.
- **Configurable `allowed_extensions`**: defaults strictly to `[".md", ".txt"]`, while allowing local owners to opt into curated plain-text formats (`.markdown`, `.json`, `.jsonl`, `.yaml`, `.yml`, `.toml`, `.csv`, `.tsv`, `.rst`, `.tex`) with UTF-8/UTF-16 validation and binary control-character rejection.
- **CLI & Bilingual Documentation**: added `--text`, `--input-file`, `--max-bytes`, `--check-client`, `--version`, and strict UTF-8 `stdin`/`stdout` stream handling on Windows consoles; added [English README](README.en.md).

### Fixed & Improved

- **Standard MCP Error Semantics**: failed tool calls now set `CallToolResult.is_error = True` while preserving the structured `{"ok": false, "error": ..., "message": ...}` JSON payload; successful calls uniformly include `"ok": true`.
- **Upfront Same-Volume Setup Validation**: `buaa-drive-setup` now verifies `--storage-root` and `--sync-root` reside on the same volume (`st_dev`) before creating markers or synthetic test folders, preventing cross-drive `ReplaceFileW` failures later.
- **Faster Windows Launcher Startup**: pre-creates `temp` during setup and removes duplicate Python cold-start invocations in generated `Start-CLI.ps1`, `Start-MCP.ps1`, and `Run-Acceptance.ps1` while preserving mandatory protection verification inside every entry point.
- **Expanded CI Matrix**: GitHub Actions now runs synthetic tests across Python 3.11, 3.12, and 3.13 on Windows and verifies isolated wheel contents and installation.

## [0.1.0a1](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases/tag/v0.1.0-alpha.1) — 2026-11-14

Initial Windows Alpha release.

### Added

- Seven scoped MCP/CLI actions for official-client sync directories: list, search, read, create directory, write, inspect sync status, and refresh a file.
- Explicit local roots and a configurable protection command, with a bound synthetic-test mode for initial setup.
- Read-only roots by default; expected SHA-256 and preserved backups for updates.
- Windows ADS-aware replacement and fixed loopback metadata/download methods.
- A local setup wizard, generated launchers, and synthetic deployment acceptance receipts.
