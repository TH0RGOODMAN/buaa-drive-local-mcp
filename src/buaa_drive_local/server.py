"""MCP transport; business permissions remain in core/runtime."""
from mcp.server.fastmcp import FastMCP
from .runtime import require_protection, run_action

mcp = FastMCP("buaa-drive-local")

@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def list_directory(root: str = "workspace", path: str = ".", offset: int = 0, limit: int = 50) -> dict:
    """List the explicitly configured sync directory; not the entire remote drive."""
    return run_action("list_directory", root, path, offset=offset, limit=limit)

@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def search_files(query: str, root: str = "workspace", path: str = ".", limit: int = 50) -> dict:
    """Search filenames inside the allowed local root, without reading contents."""
    return run_action("search_files", root, query, path=path, limit=limit)

@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def read_text(path: str, root: str = "workspace", max_bytes: int = 131072) -> dict:
    """Read bounded Markdown/TXT, optionally obtaining a placeholder via the official client."""
    return run_action("read_text", root, path, max_bytes=max_bytes)

@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False})
def create_directory(path: str, root: str = "workspace") -> dict:
    """Create one directory only in a root explicitly enabled for writes."""
    return run_action("create_directory", root, path)

@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True})
def write_text(path: str, text: str, root: str = "workspace", expected_sha256: str | None = None) -> dict:
    """Create text, or update with the exact current byte hash and a preserved backup."""
    return run_action("write_text", root, path, text, expected_sha256=expected_sha256)

@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def sync_status(path: str, root: str = "workspace") -> dict:
    """Check targeted client state and local/cache agreement, not independent cloud proof."""
    return run_action("sync_status", root, path)

@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def refresh_file(path: str, root: str = "workspace") -> dict:
    """Refresh one small file into cache; reject unsynced content conflicts."""
    return run_action("refresh_file", root, path)

def main():
    require_protection()
    mcp.run(transport="stdio")

if __name__ == "__main__":
    main()
