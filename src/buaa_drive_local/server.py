"""MCP transport; business permissions and protection checks remain in core/runtime."""
from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from . import __version__
from .runtime import require_protection, run_action

mcp = MCPServer(
    "buaa-drive-local",
    version=__version__,
    title="BUAA Drive Local MCP",
    website_url="https://github.com/TH0RGOODMAN/buaa-drive-local-mcp",
    instructions=(
        "Scoped local access to explicitly configured BUAA Cloud Drive (AnyShare) sync directories. "
        "Call list_roots first if unsure which root aliases exist or whether a root is writable. "
        "Updating an existing file via write_text requires its exact current expected_sha256 from read_text or sync_status."
    ),
)


def _tool_response(result: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False, indent=2))],
        structured_content=result,
        is_error=result.get("ok") is False,
    )


@mcp.tool(
    annotations=ToolAnnotations(
        title="List Configured Roots",
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def list_roots(check_client: bool = False) -> CallToolResult:
    """List configured sync root aliases, write permissions, limits, and optional loopback client reachability without exposing host paths."""
    return _tool_response(run_action("list_roots", check_client=check_client))


@mcp.tool(
    annotations=ToolAnnotations(
        title="List Directory",
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def list_directory(root: str = "workspace", path: str = ".", offset: int = 0, limit: int = 50) -> CallToolResult:
    """List an explicitly configured sync directory; does not enumerate the entire remote drive."""
    return _tool_response(run_action("list_directory", root, path, offset=offset, limit=limit))


@mcp.tool(
    annotations=ToolAnnotations(
        title="Search Files by Name",
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def search_files(query: str, root: str = "workspace", path: str = ".", limit: int = 50) -> CallToolResult:
    """Search filenames inside the allowed local root without reading file contents."""
    return _tool_response(run_action("search_files", root, query, path=path, limit=limit))


@mcp.tool(
    annotations=ToolAnnotations(
        title="Read Text File",
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def read_text(path: str, root: str = "workspace", max_bytes: int | None = None) -> CallToolResult:
    """Read bounded text (default Markdown/TXT), hydrating a cloud placeholder via the official client when needed."""
    return _tool_response(run_action("read_text", root, path, max_bytes=max_bytes))


@mcp.tool(
    annotations=ToolAnnotations(
        title="Create Directory",
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    )
)
def create_directory(path: str, root: str = "workspace") -> CallToolResult:
    """Create a single new directory inside a root explicitly enabled for writes."""
    return _tool_response(run_action("create_directory", root, path))


@mcp.tool(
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
    """Create a new UTF-8 text file, or atomically update an existing file with expected_sha256 verification and preserved backup."""
    return _tool_response(run_action("write_text", root, path, text, expected_sha256=expected_sha256))


@mcp.tool(
    annotations=ToolAnnotations(
        title="Inspect Sync Status",
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def sync_status(path: str, root: str = "workspace") -> CallToolResult:
    """Check targeted desktop-client sync state and local/cache SHA-256 agreement (not independent remote server proof)."""
    return _tool_response(run_action("sync_status", root, path))


@mcp.tool(
    annotations=ToolAnnotations(
        title="Refresh File Cache",
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
)
def refresh_file(path: str, root: str = "workspace") -> CallToolResult:
    """Ask the official client to refresh one small file into cache, rejecting unsynced local content conflicts."""
    return _tool_response(run_action("refresh_file", root, path))


def main() -> None:
    require_protection()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
