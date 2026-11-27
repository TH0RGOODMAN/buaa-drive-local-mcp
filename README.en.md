# BUAA Drive Local MCP / CLI (`buaa-drive-local-mcp`)

[![Windows CI](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/TH0RGOODMAN/buaa-drive-local-mcp?include_prereleases&label=release)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)](pyproject.toml)
[![MCP SDK](https://img.shields.io/badge/MCP%20SDK-v2-6e56cf)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**[简体中文](README.md)** · English

**Scoped, zero-mouse local MCP server and CLI for BUAA Cloud Drive (AnyShare) Windows sync and direct cloud-cache directories.**

`buaa-drive-local-mcp` connects MCP-capable AI agents (Codex, Claude Code, Cursor, Antigravity, etc.) to explicitly authorized directories managed by the official BUAA Cloud Drive (AnyShare) Windows desktop client — without reading user credentials, scraping browser sessions, or falling back to brittle GUI/mouse automation.

---

## Key Capabilities (`v0.3.0a1`)

1. **On-Demand Cloud Placeholder Hydration**: Automatically detects `0`-byte AnyShare cloud placeholders and hydrates them via the official client's fixed loopback endpoints (`127.0.0.1:10081` `GetInfoByPath` & `RequestDownloadFile`) while blocking accidental empty-file overwrites.
2. **NTFS `:docId`-Preserving Atomic Edits**: Uses Win32 `ReplaceFileW` with mandatory `expected_sha256` optimistic concurrency locks and verified same-volume backups, offering both full `write_text` and surgical `edit_text` (CRLF/LF-preserving with `dry_run` unified diff previews).
3. **Dual Root Modes (`synced` & `cache_only`) + Binary File Staging**: Supports paired local sync folders (`synced`) as well as unmapped cloud folders inside AnyShare's `ShareCache` (`cache_only`), streaming `.zip`, `.pdf`, `.docx`, `.xlsx`, `.pptx`, and image files via authorized `transfer_roots` (`stage_in_file` / `export_file`) with zero LLM context bloat and upfront sync-blacklist (`sync_excluded_extensions`) guards.
4. **Zero-PowerShell Native Startup & `--read-only` Mode**: Direct `buaa-drive-mcp.exe --state-dir <path>` execution (plus generated `.cmd` and `.ps1` launchers) avoids PowerShell cold-start overhead and Windows `Restricted` ExecutionPolicy failures.

---

## 16 MCP Tools & CLI Commands

| MCP Tool | CLI Command | Mode | Description |
|---|---|---|---|
| `health_check` | `health` / `doctor` | Read-only | Single-call readiness check for guard policy, roots, staging, and `127.0.0.1:10081` reachability |
| `list_roots` | `roots` | Read-only | Discover `synced`/`cache_only` roots, `transfer_roots`, write/binary flags, sync exclusions, and byte caps |
| `list_directory` | `list` | Read-only | Paginated directory snapshot (`sort_by='name'\|'size'\|'mtime'`, `include_details`) |
| `directory_tree` | `tree` | Read-only | Bounded recursive JSON directory tree (`depth`, `exclude_patterns`) in one call |
| `search_files` | `find` | Read-only | Filename substring/glob search with `extensions` filter and bounded local `content_query` grep |
| `get_file_info` | `info` | Read-only | Detailed metadata & streaming SHA-256 for any file/folder (including `.zip`/`.pdf`/`.docx`) |
| `read_text` | `read` | Read-only | Read UTF-8/UTF-16 text (auto-hydrating placeholders), with optional line slicing + full-file `sha256` |
| `read_multiple_files` | `read-many` | Read-only | Batch-read up to 10 permitted text files with isolated per-file error reporting |
| `create_directory` | `mkdir` | Write | Create subdirectories inside writable roots (`parents=true`, `exist_ok=true`) |
| `write_text` | `write` | Protected Write | Create UTF-8 text or atomically replace with `expected_sha256`, `:docId` ADS retention, and backup |
| `edit_text` | `edit` | Protected Write | Surgical multi-hunk `old_text -> new_text` edits with `expected_sha256` and `dry_run` diff preview |
| `stage_in_file` | `stage-in` | Protected Write | Stream binary/text files from an authorized `transfer_root` into a writable drive root |
| `export_file` | `export` | Local Export | Hydrate (if placeholder) and stream-export drive files into a writable `transfer_root` |
| `sync_status` | `status` | Read-only | Observe AnyShare client state (`Latest`, etc.) and `:docId` + local/cache SHA-256 agreement |
| `wait_for_sync` | `wait` | Read-only | Bounded `1..60s` wait until client state reaches `Latest` (handling transient ADS snapshot races) |
| `refresh_file` | `refresh` | Cache Refresh | Request targeted cache refresh for one file while refusing unsynced local edit conflicts |

Also includes RFC 6570 MCP Resource template `buaa-drive://{root}/{+path}`, guided prompt `buaa_drive_zero_mouse_workflow`, and `--read-only` mode (which strips all mutating tools from `tools/list`).

---

## Quick Start

```powershell
git clone https://github.com/TH0RGOODMAN/buaa-drive-local-mcp.git
cd buaa-drive-local-mcp
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .

# Bootstrap an isolated synthetic test folder inside an existing sync mapping
.\.venv\Scripts\buaa-drive-setup.exe --storage-root 'E:\ExampleData\ToolState'
```

Verify locally without altering Windows PowerShell ExecutionPolicy:

```cmd
cd /d E:\ExampleData\ToolState
.\Start-CLI.cmd health
.\Run-Acceptance.cmd
```

### Recommended MCP Client Configuration

```json
{
  "mcpServers": {
    "buaa-drive-local": {
      "command": "E:\\Path\\To\\buaa-drive-local-mcp\\.venv\\Scripts\\buaa-drive-mcp.exe",
      "args": [
        "--state-dir",
        "E:\\ExampleData\\ToolState"
      ]
    }
  }
}
```

Pass `"--read-only"` in `args` to expose only the 10 read-only tools.

---

## Development & Verification

```powershell
.\.venv\Scripts\python.exe -m pip install ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m build
```

## License & Disclaimer

Released under the [MIT License](LICENSE). Independent, unofficial local integration tool; not affiliated with or endorsed by Beihang University (BUAA) or AISHU (AnyShare).
