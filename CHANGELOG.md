# Changelog

## [0.3.0a2] — 2026-11-28

### Fixed & Improved

- **Seamless Cross-Cache Discovery & Reading for Unmirrored `ShareCache` Entries (`synced` Roots)**:
  - In AnyShare 7.0 desktop setups where `autosyncpaths` (`autotype=1`) hydrates files into `ShareCache` before `localsyncpaths` (`autotype=8`) creates local `0`-byte `:isDelay` stubs, `list_directory`, `directory_tree`, `search_files`, `read_text`, `read_multiple_files`, `get_file_info`, `sync_status`, and `export_file` now transparently surface and verify non-excluded `ShareCache` entries (`exists_locally: false` in detailed listings/info) without copying files into the local root.
  - `search_files(..., content_query=...)` now searches hydrated `ShareCache` bodies when a `synced` file is either a `0`-byte local placeholder or an unmirrored cache entry.
  - `get_file_info` computes `sha256` from the verified `ShareCache` copy (`cache_size == remote_size`) when the local twin is a `0`-byte placeholder or not yet mirrored.
- **Unmirrored Cloud Collision Guard (`cache_exists_unmirrored`)**:
  - `write_text(..., expected_sha256=None)` and `stage_in_file(..., expected_sha256=None)` on `synced` roots refuse to create a new local file if a same-named file already exists in `ShareCache`, preventing AnyShare `*_YYYY_MM_DD` duplicate conflict copies.
- **Non-ASCII Windows `.cmd` Launcher Compatibility**:
  - `buaa-drive-setup` writes `.cmd` launchers with `chcp 65001 >nul` and exact CRLF (`newline=""`), fixing `cmd.exe` path/offset parsing when `--storage-root` or Python paths contain Chinese/Unicode characters.

## [0.3.0a1] — 2026-11-27

### Added

- **16-Tool Agent-First MCP Catalog, MCP Resource Templates & Guided Prompts**:
  - `health_check` (`health` CLI): single-call readiness diagnostic covering local protection gate, root/transfer-root availability, staging readiness, `127.0.0.1:10081` loopback reachability, and actionable remediation guidance without exposing host paths.
  - `directory_tree` (`tree` CLI): bounded recursive JSON tree (`depth`, `exclude_patterns`) to map project folders in one call instead of sequential `list_directory` loops.
  - `get_file_info` (`info` CLI): inspect metadata of **any** file or folder (including `.zip`, `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.png` binaries) — size, UTC `mtime_iso`, `:docId` ADS presence, placeholder detection, AnyShare `client_state_name`, and chunked streaming SHA-256 without loading bytes into LLM context.
  - `read_multiple_files` (`read-many` CLI): batch-read up to 10 permitted text files in one turn with per-file error isolation.
  - `edit_text` (`edit` CLI): surgical multi-hunk `old_text -> new_text` edits with mandatory `expected_sha256` optimistic concurrency lock, CRLF/LF line-ending preservation, `dry_run` unified diff preview, and `:docId`-preserving `ReplaceFileW` + verified backup.
  - `stage_in_file` (`stage-in` CLI) & `export_file` (`export` CLI): stream binary archives, Office documents, PDFs, images, or text files between explicitly authorized `transfer_roots` and drive roots (including automatic 0-byte cloud placeholder hydration on export and `:docId`-preserving `ReplaceFileW` on update) with zero LLM token bloat.
  - `wait_for_sync` (`wait` CLI): bounded `1..60s` sync completion waiter that automatically handles transient AnyShare ADS `file_changed` snapshot races until `Latest` and SHA-256 agreement.
  - RFC 6570 MCP Resource template `buaa-drive://{root}/{+path}` and `buaa_drive_zero_mouse_workflow` prompt.
- **Dual Root Modes (`synced` & `cache_only`) + Sync Filter Exclusion Guard**:
  - Added `mode: "cache_only"` roots that bind directly to explicitly authorized cloud directories inside AnyShare's `ShareCache` without requiring a `localsyncpath` twin.
  - Added per-root `sync_excluded_extensions`: fails fast (`sync_filter_excluded`) when an agent attempts to write a file type blocked by the desktop client's sync blacklist, automatically recommending binary-capable roots.
- **Zero-PowerShell `--state-dir` Bootstrap, `.cmd` Launchers & `--read-only` Server Mode**:
  - `buaa-drive-mcp`, `buaa-drive`, and `buaa-drive-acceptance` now accept `--state-dir <path>` directly, eliminating PowerShell cold-start overhead and `PSSecurityException` failures on Windows machines with `Restricted` execution policy; `buaa-drive-setup` generates both `.cmd` and `.ps1` launchers.
  - Added `--read-only` (`BUAA_DRIVE_READ_ONLY=1`), dynamically stripping all mutating tools from `tools/list` and blocking writes in the runtime layer.
- **Enhanced `read_text`, `list_directory` & `search_files`**:
  - `read_text` supports `start_line`/`end_line`, `head_lines`, and `tail_lines` while still returning the full-file `sha256` for immediate `edit_text` optimistic locking.
  - `list_directory` supports `sort_by` (`name` | `size` | `mtime`) and `include_details`.
  - `search_files` supports glob wildcards (`*.md`), `extensions`, `exclude_patterns`, and bounded `content_query` grep across materialized local text files.

## [0.2.0a1](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases/tag/v0.2.0-alpha.1) — 2026-11-27

### Added

- **MCP Python SDK v2 (`mcp>=2.0,<3`) & Python 3.11–3.13 support**: migrated transport from legacy `FastMCP` (`mcp==1.30.0`) to `MCPServer` with server instructions, version metadata, complete `ToolAnnotations` (`read_only_hint`, `destructive_hint`, `idempotent_hint`, `open_world_hint=False`), and PEP 561 `py.typed` marker.
- **`list_roots` MCP tool & `roots` CLI command**: discover configured root aliases, per-root write authorization, active byte/depth/extension limits, protection mode summary, and optional `127.0.0.1:10081` loopback reachability without exposing host filesystem paths or `docid` identifiers.
- **Configurable `allowed_extensions`**: defaults strictly to `[".md", ".txt"]`, while allowing local owners to opt into curated plain-text formats with UTF-8/UTF-16 validation and binary control-character rejection.
- **CLI & Bilingual Documentation**: added `--text`, `--input-file`, `--max-bytes`, `--check-client`, `--version`, strict UTF-8 `stdin`/`stdout` stream handling, and [English README](README.en.md).

### Fixed & Improved

- **Standard MCP Error Semantics**: failed tool calls set `CallToolResult.is_error = True` while preserving structured JSON payloads.
- **Upfront Same-Volume Setup Validation**: `buaa-drive-setup` verifies `--storage-root` and `--sync-root` reside on the same volume (`st_dev`) before creating markers or synthetic test folders.
- **Faster Windows Launcher Startup & Expanded CI Matrix**: Python 3.11, 3.12, and 3.13 on Windows.

## [0.1.0a1](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases/tag/v0.1.0-alpha.1) — 2026-11-14

Initial Windows Alpha release with seven scoped MCP/CLI actions, configurable local protection gate, `:docId` ADS-preserving `ReplaceFileW` updates, setup wizard, and synthetic acceptance receipts.
