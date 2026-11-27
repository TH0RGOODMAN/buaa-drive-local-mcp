# BUAA Drive Local MCP / CLI (`buaa-drive-local-mcp`)

[![Windows CI](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/TH0RGOODMAN/buaa-drive-local-mcp?include_prereleases&label=release)](https://github.com/TH0RGOODMAN/buaa-drive-local-mcp/releases)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)](pyproject.toml)
[![MCP SDK](https://img.shields.io/badge/MCP%20SDK-v2-6e56cf)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**[简体中文](README.md)** · English

**Scoped, safety-first local MCP server and CLI for BUAA Cloud Drive (AnyShare) Windows sync directories.**

`buaa-drive-local-mcp` bridges MCP-capable AI clients (Claude Desktop, Cursor, Codex, Antigravity, etc.) to explicitly authorized local sync directories managed by the official BUAA Cloud Drive (AnyShare) Windows desktop client — without reading user credentials, scraping browser sessions, or injecting mouse/keyboard input.

---

## Why This Exists

Pointing generic filesystem MCP servers directly at an AnyShare desktop sync folder runs into three practical hazards on Windows:

1. **Zero-byte cloud placeholders**: Unhydrated files appear locally as `0`-byte files, causing naive tools to misread them as empty or overwrite cloud documents with empty content.
2. **Lost NTFS `:docId` identity on `os.replace`**: AnyShare tracks object identity via NTFS Alternate Data Streams (`:docId`). Standard temp-file rename (`os.replace`) strips target ADS streams and breaks client sync tracking.
3. **Unbounded directory access & silent write races**: Exposing a full cloud drive root risks leaking unrelated personal files or clobbering concurrent remote edits.

`buaa-drive-local-mcp` solves all three:
- Hydrates small placeholder files on demand through the official desktop client's fixed loopback endpoints (`127.0.0.1:10081` `GetInfoByPath` & `RequestDownloadFile`, with proxy bypass and redirect blocking).
- Uses Win32 `ReplaceFileW` for atomic updates that **preserve NTFS `:docId` streams**, enforce full `expected_sha256` optimistic concurrency preconditions, and retain verified pre-update backups on the same volume.
- Enforces an owner-configured local protection gate (`BUAA_DRIVE_GUARD`) before reading config or touching any path, walks every ancestor via `lstat()` to block symlinks/junctions/reparse points, and never leaks host absolute paths or `gns://` object IDs to the model.

---

## MCP Tools & CLI Commands

| MCP Tool | CLI Command | Mode | Description |
|---|---|---|---|
| `list_roots` | `roots` | Read-only | Inspect configured root aliases, write permissions, extension/byte limits, and optional `127.0.0.1:10081` reachability |
| `list_directory` | `list` | Read-only | Paginated directory snapshot within an authorized sync root |
| `search_files` | `find` | Read-only | Bounded filename search without reading file bodies |
| `read_text` | `read` | Read-only | Read UTF-8 / UTF-16 text (default `.md` / `.txt`, up to 128 KiB), hydrating 0-byte placeholders when needed |
| `create_directory` | `mkdir` | Write | Create a single new subdirectory inside a root explicitly marked `writable: true` |
| `write_text` | `write` | Protected Write | Create a new UTF-8 file, or update an existing file with mandatory `expected_sha256` verification and backup retention |
| `sync_status` | `status` | Read-only | Observe client sync state (`Latest`, etc.) and verify `:docId` + local/cache SHA-256 agreement |
| `refresh_file` | `refresh` | Cache Refresh | Request targeted cache refresh for one small file while refusing unsynced local edit conflicts |
| — | `doctor` | Local Check | CLI diagnostic for local guard policy, root bindings, and optional loopback reachability |

All MCP tools include complete MCP v2 `ToolAnnotations` (`read_only_hint`, `destructive_hint`, `idempotent_hint`, `open_world_hint=False`) and set `CallToolResult.is_error = True` on policy, scope, or hash-conflict errors while returning structured JSON error codes.

---

## Quick Start

### Requirements
- **Windows 10/11** with **Python 3.11, 3.12, or 3.13**
- Official **BUAA Cloud Drive (AnyShare) Windows desktop client** signed in and running locally
- A dedicated non-synced **tool state directory** on the **same volume** as your local sync root

### Installation & Synthetic Sandbox Setup

```powershell
git clone https://github.com/TH0RGOODMAN/buaa-drive-local-mcp.git
cd buaa-drive-local-mcp
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .

# Bootstrap an isolated synthetic test folder inside an existing sync mapping
.\.venv\Scripts\buaa-drive-setup.exe --storage-root 'E:\ExampleData\ToolState'
```

Run local diagnostics and end-to-end synthetic acceptance:

```powershell
cd E:\ExampleData\ToolState
pwsh -NoProfile -File .\Start-CLI.ps1 doctor --check-client
pwsh -NoProfile -File .\Run-Acceptance.ps1
```

### MCP Client Configuration

```json
{
  "mcpServers": {
    "buaa-drive-local": {
      "command": "pwsh",
      "args": [
        "-NoProfile",
        "-File",
        "E:\\ExampleData\\ToolState\\Start-MCP.ps1"
      ]
    }
  }
}
```

> [!NOTE]
> The default `synthetic_marker` guard generated by `buaa-drive-setup` only authorizes the newly created `AI-Access-Test-*` folder and does **not** prove disk encryption. Real workspaces require an explicit owner-configured `command` guard policy — see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) and [docs/SECURITY.md](docs/SECURITY.md).

---

## Development & Verification

```powershell
.\.venv\Scripts\python.exe -m pip install ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m build
```

## License & Disclaimer

Released under the [MIT License](LICENSE). This is an independent, unofficial local integration tool and is not affiliated with or endorsed by Beihang University (BUAA) or AISHU (AnyShare). No vendor binaries, credentials, or personal documents are included in this repository.
