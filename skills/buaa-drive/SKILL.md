---
name: buaa-drive
description: Operate BUAA Cloud Drive (AnyShare / 北航云盘 / bhpan) directories, Markdown documents, and binary archives (.zip, .pdf, .docx, .xlsx, .pptx, .png) without GUI or mouse automation via the buaa-drive-local MCP server or CLI. Use whenever a task mentions 北航云盘, bhpan, AnyShare, cloud drive sync verification, cloud placeholder hydration, or staging/exporting backup packages and attachments.
---

# BUAA Cloud Drive Zero-Mouse Workflow (`buaa-drive`)

Whenever a task involves **北航云盘 (`bhpan.buaa.edu.cn` / AnyShare)**, **always prefer `buaa-drive-local` MCP tools (or the `buaa-drive` CLI fallback) over `computer-use` mouse/window clicking or browser UI scraping**.

## 1. Golden Rule: Never Reach for Mouse Automation First

1. **Check MCP tools first**: Look for `buaa-drive-local` tools (`health_check`, `list_roots`, `directory_tree`, `search_files`, `get_file_info`, `read_text`, `read_multiple_files`, `create_directory`, `write_text`, `edit_text`, `stage_in_file`, `export_file`, `sync_status`, `wait_for_sync`, `refresh_file`).
2. **Legacy thread CLI fallback**: If an existing chat session has not hot-reloaded MCP tools yet, invoke the local `buaa-drive` CLI (`Start-CLI.cmd` or `buaa-drive.exe --state-dir <state_dir>`) via shell command instead of launching desktop mouse automation.
3. **Only stop for human interaction when genuinely required**: Initial desktop client sign-in, school SSO/CAPTCHA verification, encrypted volume unlock, or accessing an unconfigured directory outside the owner's allowlist.

## 2. Standard 4-Step Workflow

### Step 1: Discover Roots & Capabilities
Call `health_check` or `list_roots` once at the start of the cloud-drive task:
- Distinguish root `mode`:
  - `synced`: Paired local sync directory + desktop client cache directory. Check `sync_excluded_extensions` (for example, Markdown-only sync roots intentionally exclude `.zip`, `.pdf`, `.docx`).
  - `cache_only`: Direct cloud-cache directory inside AnyShare's `ShareCache` (no `localsyncpath` twin required; often used for binary archives/backups when `allow_binary: true`).
- Check `transfer_roots`: Named local staging/output directories used by `stage_in_file` and `export_file`.

### Step 2: Explore & Read Safely (Hydrating 0-Byte Placeholders Automatically)
- **Map unfamiliar folders**: Call `directory_tree(root=..., depth=3, exclude_patterns=[".codex-tmp"])` instead of chaining many `list_directory` calls.
- **Find files or snippets**: Call `search_files(query="*.md", root=..., content_query="...")`.
- **Inspect any file (including `.zip` / `.pdf` / `.docx`)**: Call `get_file_info(path=..., root=...)` to get size, UTC mtime, `:docId` ADS presence, AnyShare `client_state_name`, placeholder status, and streaming `sha256`.
- **Read text**: Call `read_text` (supports `head_lines`, `tail_lines`, `start_line`/`end_line` while still returning full-file `sha256`) or `read_multiple_files` for batches up to 10 files. Zero-byte cloud placeholders are hydrated automatically via `127.0.0.1:10081`.

### Step 3: Mutate with Optimistic Locking & `:docId` ADS Preservation
Never overwrite AnyShare files with raw shell redirection or `os.replace` (which strips NTFS `:docId` streams and risks truncating 0-byte placeholders):
- **Modify existing Markdown/text**: Prefer `edit_text(path=..., edits=[{"old_text": "...", "new_text": "..."}], expected_sha256=...)` (use `dry_run=True` to preview unified diff if needed).
- **Create or replace full text**: Use `write_text(path=..., text=..., expected_sha256=...)` (`expected_sha256` omitted only for brand-new files).
- **Upload binary archives / Office / PDF files**: Place the artifact in an authorized `transfer_root`, then call `stage_in_file(root=..., transfer_root=..., source_path=..., dest_path=..., expected_sha256=...)` targeting a root with `allow_binary: true`.
- **Download / verify binary or text files**: Call `export_file(root=..., path=..., transfer_root=..., dest_path=...)` to hydrate (if placeholder) and stream-verify SHA-256 into `transfer_root`.

### Step 4: Verify Desktop Client Sync Honestly
- Call `wait_for_sync(path=..., root=..., timeout_seconds=20)` (or `sync_status`) after writes/staging to confirm `client_state_name == "Latest"` and `cache_content_matches_local == True`.
- **Truth boundary**: Report `Latest` + cache SHA-256 match accurately as **desktop-client sync verification** (`cloud_version_verified: false`), distinct from an independent remote account download on a second machine.
