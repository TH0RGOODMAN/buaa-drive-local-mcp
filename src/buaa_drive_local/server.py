"""MCP transport; business permissions and protection checks remain in core/runtime."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from . import __version__
from .runtime import WRITE_ACTIONS, bootstrap_state_dir, is_read_only_mode, require_protection, run_action

SERVER_INSTRUCTIONS = (
    "Scoped, zero-mouse local access to explicitly configured BUAA Cloud Drive (AnyShare) directories "
    "(both paired local sync folders and direct cloud-cache folders). "
    "NEVER fall back to GUI/mouse automation for tasks covered by these tools:\n"
    "1. Discovery: Call health_check or list_roots first to inspect configured roots (synced vs cache_only, "
    "writable, allow_binary, sync_excluded_extensions) and transfer_roots.\n"
    "2. Browsing & Search: Use directory_tree for multi-level structure, list_directory for single-folder pages, "
    "search_files for filename/glob or bounded in-file content search, and get_file_info for metadata/SHA-256 of any file (including .zip/.pdf/.docx).\n"
    "3. Reading & Surgical Edits: Use read_text (supports head_lines/tail_lines/start_line/end_line and auto-hydrates 0-byte cloud placeholders) "
    "or read_multiple_files. Prefer edit_text (with expected_sha256 and optional dry_run=true) over rewriting whole files via write_text.\n"
    "4. Binary & Archive Files (.zip, .pdf, .docx, .xlsx, .pptx, .png): Do NOT pass binary data as text; use stage_in_file "
    "to publish from an authorized transfer_root into an allow_binary root, and export_file to hydrate & export back to a transfer_root.\n"
    "5. Sync Verification: Call wait_for_sync or sync_status to confirm desktop client state=='Latest' and SHA-256 agreement "
    "(note: Latest reflects desktop client cache synchronization, cloud_version_verified=false)."
)


def _tool_response(result: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False, indent=2))],
        structured_content=result,
        is_error=result.get("ok") is False,
    )


def create_server(*, read_only: bool = False) -> MCPServer:
    srv = MCPServer(
        "buaa-drive-local",
        version=__version__,
        title="BUAA Drive Local MCP",
        website_url="https://github.com/TH0RGOODMAN/buaa-drive-local-mcp",
        instructions=SERVER_INSTRUCTIONS,
    )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Health & Readiness Check",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def health_check(check_client: bool = True) -> CallToolResult:
        """Check local protection gate, root/transfer-root availability, staging readiness, and AnyShare 127.0.0.1:10081 reachability in one call."""
        return _tool_response(run_action("health_check", check_client=check_client))

    @srv.tool(
        annotations=ToolAnnotations(
            title="List Configured Roots",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def list_roots(check_client: bool = False) -> CallToolResult:
        """List configured sync/cache root aliases, transfer_roots, write/binary permissions, sync filter exclusions, and byte limits without exposing host paths."""
        return _tool_response(run_action("list_roots", check_client=check_client))

    @srv.tool(
        annotations=ToolAnnotations(
            title="List Directory",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def list_directory(
        root: str = "workspace",
        path: str = ".",
        offset: int = 0,
        limit: int = 50,
        sort_by: str = "name",
        include_details: bool = False,
    ) -> CallToolResult:
        """List one directory snapshot inside a configured root (supports sort_by='name'|'size'|'mtime' and include_details=true). For recursive overview, use directory_tree."""
        return _tool_response(
            run_action(
                "list_directory",
                root,
                path,
                offset=offset,
                limit=limit,
                sort_by=sort_by,
                include_details=include_details,
            )
        )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Directory Tree",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def directory_tree(
        root: str = "workspace",
        path: str = ".",
        depth: int = 3,
        exclude_patterns: list[str] | None = None,
    ) -> CallToolResult:
        """Return a bounded recursive JSON directory tree. Use this first when exploring an unfamiliar root layout instead of chained list_directory calls."""
        return _tool_response(
            run_action("directory_tree", root, path=path, depth=depth, exclude_patterns=exclude_patterns)
        )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Search Files",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def search_files(
        query: str,
        root: str = "workspace",
        path: str = ".",
        limit: int = 50,
        extensions: list[str] | None = None,
        exclude_patterns: list[str] | None = None,
        content_query: str | None = None,
    ) -> CallToolResult:
        """Search files inside a configured root by filename substring or glob (e.g. '*.md'), with optional extensions filter and bounded content_query grep across local text files."""
        return _tool_response(
            run_action(
                "search_files",
                root,
                query,
                path=path,
                limit=limit,
                extensions=extensions,
                exclude_patterns=exclude_patterns,
                content_query=content_query,
            )
        )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Get File or Directory Info",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def get_file_info(
        path: str,
        root: str = "workspace",
        compute_sha256: bool = True,
        query_client: bool = True,
    ) -> CallToolResult:
        """Inspect metadata of any file or directory (including .zip/.pdf/.docx binaries): size, mtime, SHA-256, :docId ADS presence, placeholder status, and client sync state."""
        return _tool_response(
            run_action(
                "get_file_info",
                root,
                path,
                compute_sha256=compute_sha256,
                query_client=query_client,
            )
        )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Read Text File",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def read_text(
        path: str,
        root: str = "workspace",
        max_bytes: int | None = None,
        start_line: int | None = None,
        end_line: int | None = None,
        head_lines: int | None = None,
        tail_lines: int | None = None,
    ) -> CallToolResult:
        """Read UTF-8/UTF-16 text (hydrating 0-byte cloud placeholders via the official client when needed). Supports optional line slicing while still returning full-file sha256."""
        return _tool_response(
            run_action(
                "read_text",
                root,
                path,
                max_bytes=max_bytes,
                start_line=start_line,
                end_line=end_line,
                head_lines=head_lines,
                tail_lines=tail_lines,
            )
        )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Read Multiple Text Files",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def read_multiple_files(
        paths: list[str],
        root: str = "workspace",
        max_bytes_per_file: int | None = None,
    ) -> CallToolResult:
        """Batch-read 1 to 10 permitted text files in one turn instead of making sequential read_text calls; per-file errors are isolated."""
        return _tool_response(
            run_action("read_multiple_files", root, paths, max_bytes_per_file=max_bytes_per_file)
        )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Create Directory",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=False,
        )
    )
    def create_directory(
        path: str,
        root: str = "workspace",
        parents: bool = False,
        exist_ok: bool = False,
    ) -> CallToolResult:
        """Create a new subdirectory inside a writable root (set parents=true for nested paths, exist_ok=true for idempotent ensure)."""
        return _tool_response(
            run_action("create_directory", root, path, parents=parents, exist_ok=exist_ok)
        )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Write or Update Text File",
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def write_text(
        path: str,
        text: str,
        root: str = "workspace",
        expected_sha256: str | None = None,
    ) -> CallToolResult:
        """Create a new UTF-8 text file, or atomically replace an existing file with mandatory expected_sha256 verification, :docId ADS preservation, and backup."""
        return _tool_response(run_action("write_text", root, path, text, expected_sha256=expected_sha256))

    @srv.tool(
        annotations=ToolAnnotations(
            title="Edit Text File Surgically",
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=False,
        )
    )
    def edit_text(
        path: str,
        edits: list[dict[str, Any]],
        root: str = "workspace",
        expected_sha256: str | None = None,
        dry_run: bool = False,
    ) -> CallToolResult:
        """Apply targeted old_text -> new_text edits to an existing UTF-8 file (preserving CRLF/LF and :docId ADS with verified backup). Prefer this over write_text for modifying existing files."""
        return _tool_response(
            run_action(
                "edit_text",
                root,
                path,
                edits,
                expected_sha256=expected_sha256,
                dry_run=dry_run,
            )
        )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Stage Local File into Drive Root",
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def stage_in_file(
        transfer_root: str,
        source_path: str,
        dest_path: str,
        root: str = "workspace",
        expected_sha256: str | None = None,
    ) -> CallToolResult:
        """Publish a binary (.zip, .pdf, .docx, .xlsx, .pptx, .png) or text file from an authorized transfer_root into a writable drive root without sending bytes through LLM context."""
        return _tool_response(
            run_action(
                "stage_in_file",
                root,
                transfer_root,
                source_path,
                dest_path,
                expected_sha256=expected_sha256,
            )
        )

    @srv.tool(
        annotations=ToolAnnotations(
            title="Export Drive File to Local Transfer Root",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def export_file(
        path: str,
        transfer_root: str,
        dest_path: str,
        root: str = "workspace",
    ) -> CallToolResult:
        """Hydrate (if 0-byte cloud placeholder) and export a binary or text file from a drive root to a writable transfer_root with streaming SHA-256 verification."""
        return _tool_response(run_action("export_file", root, path, transfer_root, dest_path))

    @srv.tool(
        annotations=ToolAnnotations(
            title="Inspect Sync Status",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def sync_status(path: str, root: str = "workspace") -> CallToolResult:
        """Check targeted desktop-client sync state (Latest, DownloadDeferred, Unsynchronized) and local/cache SHA-256 agreement (not independent remote server proof)."""
        return _tool_response(run_action("sync_status", root, path))

    @srv.tool(
        annotations=ToolAnnotations(
            title="Wait for Client Sync",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def wait_for_sync(
        path: str,
        root: str = "workspace",
        timeout_seconds: int = 20,
    ) -> CallToolResult:
        """Wait up to timeout_seconds (1..60) for the official AnyShare client to sync a file to Latest with matching local/cache SHA-256, automatically handling transient ADS snapshot races."""
        return _tool_response(run_action("wait_for_sync", root, path, timeout_seconds=timeout_seconds))

    @srv.tool(
        annotations=ToolAnnotations(
            title="Refresh File Cache",
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        )
    )
    def refresh_file(path: str, root: str = "workspace") -> CallToolResult:
        """Ask the official client to refresh one permitted file into cache, rejecting unsynced local content conflicts."""
        return _tool_response(run_action("refresh_file", root, path))

    @srv.resource(
        "buaa-drive://{root}/{+path}",
        name="buaa_drive_text_file",
        title="Scoped BUAA Drive Text File",
        description="Read a permitted UTF-8/UTF-16 text file inside an authorized BUAA Cloud Drive root.",
        mime_type="text/plain",
    )
    def read_drive_resource(root: str, path: str) -> str:
        res = run_action("read_text", root, path)
        if res.get("ok") is False:
            raise ValueError(f"{res.get('error')}: {res.get('message')}")
        return str(res["text"])

    @srv.prompt(
        name="buaa_drive_zero_mouse_workflow",
        title="BUAA Cloud Drive Zero-Mouse Workflow",
        description="Step-by-step workflow for reading, editing, staging binaries, and verifying sync without GUI/mouse automation.",
    )
    def zero_mouse_prompt(task: str = "操作北航云盘文件") -> str:
        return (
            f"当前任务：{task}\n"
            "请严格通过 buaa-drive-local MCP 工具完成，禁止启动桌面鼠标点击自动化：\n"
            "1. 先调用 health_check 或 list_roots 确认可用目录别名（区分 synced 与 cache_only、allow_binary 及 sync_excluded_extensions）。\n"
            "2. 查找与阅读：优先使用 directory_tree、search_files、get_file_info、read_text 或 read_multiple_files。\n"
            "3. 修改已有文本：先取完整 sha256，优先调用 edit_text（可先 dry_run=true 预览 diff）保留 :docId 同步流与旧版备份。\n"
            "4. 二进制包/Office/PDF 传输：通过 stage_in_file 从授权 transfer_root 转入开启 allow_binary 的目录，或通过 export_file 实体化导出，再用 wait_for_sync 观测客户端 Latest 状态。"
        )

    if read_only:
        for tool_name in WRITE_ACTIONS:
            srv.remove_tool(tool_name)

    return srv


mcp = create_server(read_only=False)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="buaa-drive-mcp",
        description="BUAA Cloud Drive (AnyShare) Scoped Local stdio MCP Server",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--state-dir", default=None, help="本机受保护工具状态目录（含 guard.json 与 config.json）")
    parser.add_argument("--read-only", action="store_true", help="只读模式：隐藏并禁用全部写入与刷新工具")
    args = parser.parse_args(argv)

    bootstrap_state_dir(args.state_dir, read_only=args.read_only)
    require_protection()
    active_server = create_server(read_only=True) if is_read_only_mode() else mcp
    active_server.run(transport="stdio")


if __name__ == "__main__":
    main()
