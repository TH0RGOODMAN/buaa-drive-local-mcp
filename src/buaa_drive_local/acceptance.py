"""Explicit local-device acceptance using only newly generated synthetic files."""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import re
import sys
import time
from typing import Any
from urllib.request import ProxyHandler, Request, build_opener
import uuid

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .core import (
    CLIENT_URL,
    AccessError,
    _NoRedirect,
    _absolute_path,
    _inspect_ancestors,
    _valid_component,
    load_config,
)
from .runtime import ACTION_NAMES, bootstrap_state_dir, get_access, require_protection


async def mcp_probe(path: str, expected_sha256: str) -> dict[str, Any]:
    env = {k: os.environ[k] for k in ("BUAA_DRIVE_CONFIG_DIR", "BUAA_DRIVE_GUARD")}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    params = StdioServerParameters(command=sys.executable, args=["-m", "buaa_drive_local.server"], env=env)
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=60.0) as session:
            initialized = await session.initialize()
            names = [tool.name for tool in (await session.list_tools()).tools]
            if set(names) != ACTION_NAMES:
                raise AccessError("mcp_failed", "MCP 工具集合未通过核验。")

            health_call = await session.call_tool("health_check", {"check_client": False})
            health_value = health_call.structured_content or json.loads(
                next(b.text for b in health_call.content if b.type == "text")
            )
            if health_call.is_error or health_value.get("ok") is False:
                raise AccessError("mcp_failed", "MCP 健康自检未通过。")

            roots_call = await session.call_tool("list_roots", {})
            roots_value = roots_call.structured_content or json.loads(
                next(b.text for b in roots_call.content if b.type == "text")
            )
            if roots_call.is_error or not any(r.get("alias") == "workspace" for r in roots_value.get("roots", [])):
                raise AccessError("mcp_failed", "MCP 目录别名元数据核验失败。")

            info_call = await session.call_tool(
                "get_file_info",
                {"root": "workspace", "path": path, "query_client": False},
            )
            info_value = info_call.structured_content or json.loads(
                next(b.text for b in info_call.content if b.type == "text")
            )
            if info_call.is_error or info_value.get("sha256") != expected_sha256:
                raise AccessError("mcp_failed", "MCP 文件元数据摘要核验失败。")

            result = await session.call_tool("read_text", {"root": "workspace", "path": path})
            value = result.structured_content or json.loads(
                next(b.text for b in result.content if b.type == "text")
            )
            if result.is_error or value.get("ok") is False or "text" not in value:
                raise AccessError("mcp_failed", "MCP 读取未通过。")
            if value.get("sha256") != expected_sha256:
                raise AccessError("mcp_failed", "MCP 读取内容摘要与预期版本不一致。")

            dry_edit = await session.call_tool(
                "edit_text",
                {
                    "root": "workspace",
                    "path": path,
                    "edits": [{"old_text": "Version: 2", "new_text": "Version: 2-preview"}],
                    "expected_sha256": expected_sha256,
                    "dry_run": True,
                },
            )
            if dry_edit.is_error:
                raise AccessError("mcp_failed", "MCP 干跑局部编辑预览未通过。")

            rejected = await session.call_tool("read_text", {"root": "workspace", "path": "../outside.md"})
            if not rejected.is_error:
                raise AccessError("mcp_failed", "MCP 越界错误标志未正确返回。")

            return {
                "passed": True,
                "protocol": initialized.protocol_version,
                "tools": names,
                "read_sha256": value.get("sha256"),
                "error_semantics_verified": True,
                "host_app_loaded": False,
            }


def refresh_synthetic_namespace(access: Any, alias: str, folder: str) -> bool:
    """Only bootstrap the setup-created, bounded fictional acceptance root."""
    root = access._root(alias)
    if root.local is None or not root.local.name.startswith("AI-Access-Test-"):
        raise AccessError("refresh_denied", "只允许向导新建的虚构测试目录刷新。")
    if not folder.startswith("acceptance-") or not _valid_component(folder):
        raise AccessError("refresh_denied", "只允许本次新建的验收子目录。")
    listing = access.list_directory(alias, folder, limit=2)
    if (
        listing["truncated"]
        or listing["skipped_entries"]
        or len(listing["items"]) != 1
        or listing["items"][0]["name"] != "fixture.md"
        or listing["items"][0]["type"] != "file"
        or listing["items"][0]["size"] > 131072
    ):
        raise AccessError("refresh_denied", "测试目录内容超过自动验收刷新范围。")

    rel = root.cache_rel + "\\" + folder
    payload = access._native("GetInfoByPath", rel)
    entries = payload.get("cacheInfo", []) if isinstance(payload, dict) else []
    if entries == [] or (len(entries) == 1 and not entries[0].get("docid")):
        if not re.fullmatch(r"AI-Access-Test-[0-9a-f]{8}", root.local.name):
            return False
        config = load_config(Path(os.environ["BUAA_DRIVE_CONFIG_DIR"]) / "config.json")
        scope = config.get("bootstrap_scope", {})
        if (
            config.get("synthetic_only") is not True
            or scope.get("local_root") != str(root.local)
            or scope.get("cache_root") != str(root.cache)
            or scope.get("docid") != root.docid
        ):
            raise AccessError("refresh_denied", "试验刷新范围未明确绑定。")
        count = total = 0
        for cache_side in (False, True):
            base = root.cache if cache_side else root.local
            _inspect_ancestors(base)
            for child in base.iterdir():
                if not re.fullmatch(r"acceptance-[0-9a-f]{8}", child.name):
                    raise AccessError("refresh_denied", "试验根含非验收内容，拒绝根目录刷新。")
                checked = access._path(root, (child.name,), cache=cache_side)
                if not checked.is_dir():
                    raise AccessError("refresh_denied", "验收目录结构不符。")
                for file in checked.iterdir():
                    safe = access._path(root, (child.name, file.name), cache=cache_side)
                    if file.name != "fixture.md" or not safe.is_file() or safe.stat().st_size > 131072:
                        raise AccessError("refresh_denied", "验收目录含额外内容，拒绝根目录刷新。")
                    if safe.stat().st_size:
                        data, _, truncated = access._read_stable(root, (child.name, file.name), 131072, cache=cache_side)
                        if truncated or not re.fullmatch(
                            rb"# Synthetic acceptance\r?\nVersion: [12]\r?\nToken: [0-9a-f]{32}\r?\n",
                            data,
                        ):
                            raise AccessError("refresh_denied", "试验目录中存在非虚构验收格式内容。")
                    count += 1
                    total += safe.stat().st_size
        if count > 100 or total > 131072:
            raise AccessError("refresh_denied", "试验内容超过刷新上限。")
        rel = root.cache_rel
        payload = access._native("GetInfoByPath", rel)
        entries = payload.get("cacheInfo", []) if isinstance(payload, dict) else []
        if len(entries) != 1 or entries[0].get("docid") != root.docid:
            return False

    expected_identity = (
        (
            entries[0].get("docid") == root.docid
            if rel == root.cache_rel
            else str(entries[0].get("docid", "")).startswith(root.docid + "/")
        )
        if len(entries) == 1
        else False
    )
    if len(entries) != 1 or entries[0].get("isDir") is not True or not expected_identity:
        raise AccessError("refresh_denied", "虚构测试目录身份未通过核验。")
    require_protection()
    request = Request(
        CLIENT_URL + "/sync?method=RequestDownloadDir",
        data=json.dumps({"relPath": rel}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=10) as response:
            return response.status == 200
    except Exception:
        raise AccessError("client_refresh_failed", "测试目录刷新未受理，未改变其他目录。") from None


def wait_for_client_sync(
    access: Any,
    alias: str,
    path: str,
    folder: str,
    wait_seconds: int,
    receipt: dict[str, Any],
) -> dict[str, Any]:
    """Retry only concurrent snapshot changes, within the original sync deadline."""
    deadline = time.monotonic() + max(1, min(wait_seconds, 300))
    final: dict[str, Any] = {}
    receipt.update(
        client_sync_transient_retries=0,
        client_sync_timed_out=False,
        synthetic_directory_refresh_requested=False,
    )
    while time.monotonic() < deadline:
        require_protection()
        try:
            final = access.sync_status(alias, path)
            if time.monotonic() >= deadline:
                break
            if final.get("client_state") == 3 and final.get("cache_content_matches_local") is True:
                return final
            if final.get("status") == "metadata_pending" and not receipt["synthetic_directory_refresh_requested"]:
                receipt["synthetic_directory_refresh_requested"] = refresh_synthetic_namespace(access, alias, folder)
        except AccessError as exc:
            if exc.code != "file_changed":
                raise
            final = {}
            receipt["client_sync_transient_retries"] += 1
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(2, remaining))
    receipt["client_sync_timed_out"] = True
    return final


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在新建虚构子目录中验收本机 CLI/MCP 和客户端同步")
    parser.add_argument("--state-dir", default=None, help="本机受保护工具状态目录（可选，自动生成验收回执文件名）")
    parser.add_argument("--output", default=None, help="回执文件放工具状态目录，不放同步目录")
    parser.add_argument("--wait-seconds", type=int, default=90)
    args = parser.parse_args(argv)

    receipt: dict[str, Any] = {
        "schema": 1,
        "device_id": uuid.uuid4().hex[:12],
        "synthetic_only": True,
        "time": datetime.now(timezone.utc).isoformat(),
        "platform": platform.system(),
        "python": platform.python_version(),
        "mouse_used": False,
        "passed": False,
        "cloud_independently_verified": False,
    }
    output: Path | None = None
    try:
        bootstrap_state_dir(args.state_dir)
        require_protection()
        state = Path(os.environ["BUAA_DRIVE_CONFIG_DIR"]).resolve()
        if args.output is not None:
            output = _absolute_path(str(Path(args.output).absolute()))
        else:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            output = state / f"acceptance-{stamp}-{uuid.uuid4().hex[:6]}.json"
        if not _valid_component(output.name):
            raise AccessError("output_denied", "回执文件名无效。")
        _inspect_ancestors(output.parent)
        access = get_access()
        if output.parent.resolve() != state or output.exists():
            raise AccessError("output_denied", "回执需是工具状态目录内的新文件。")
        alias = "workspace"
        folder = "acceptance-" + uuid.uuid4().hex[:8]
        require_protection()
        access.create_directory(alias, folder)
        path = folder + "/fixture.md"
        token = uuid.uuid4().hex
        require_protection()
        first = access.write_text(alias, path, "# Synthetic acceptance\nVersion: 1\nToken: " + token + "\n")
        require_protection()
        read = access.read_text(alias, path)
        if first["sha256"] != read["sha256"]:
            raise AccessError("readback_failed", "新文件回读不一致。")
        try:
            require_protection()
            access.write_text(alias, path, "wrong", expected_sha256="0" * 64)
            raise AccessError("conflict_test_failed", "冲突写入未被拒绝。")
        except AccessError as exc:
            if exc.code != "hash_conflict":
                raise
        text2 = read["text"].replace("Version: 1", "Version: 2")
        require_protection()
        second = access.write_text(alias, path, text2, expected_sha256=first["sha256"])
        require_protection()
        found = access.search_files(alias, "fixture", path=folder)
        if not any(v["path"] == path for v in found["items"]):
            raise AccessError("search_failed", "查找未通过。")
        try:
            require_protection()
            access.read_text(alias, "../outside.md")
            raise AccessError("scope_test_failed", "越界没有被拒绝。")
        except AccessError as exc:
            if exc.code != "invalid_path":
                raise
        receipt.update(
            local_operations=True,
            conflict_rejected=True,
            scope_rejected=True,
            backup_preserved=bool(second["backup_id"]),
            fixture_relative_path=path,
            expected_sha256=second["sha256"],
        )
        final = wait_for_client_sync(access, alias, path, folder, args.wait_seconds, receipt)
        receipt["client_sync"] = {
            k: final.get(k)
            for k in ("status", "client_state_name", "local_sha256", "cache_sha256", "cache_content_matches_local")
        }
        receipt["client_sync_passed"] = (
            not receipt["client_sync_timed_out"]
            and final.get("client_state") == 3
            and final.get("cache_content_matches_local") is True
        )
        if receipt["client_sync_timed_out"]:
            receipt.update(
                error="client_sync_timeout",
                message="限定时间内未取得客户端 Latest 及本地/缓存一致的有效快照，请保留验收文件。",
            )
        receipt["mcp"] = asyncio.run(mcp_probe(path, second["sha256"]))
        receipt["passed"] = bool(
            receipt["client_sync_passed"] and receipt["mcp"]["passed"] and receipt["backup_preserved"]
        )
    except Exception as exc:
        receipt.update(
            error=getattr(exc, "code", "acceptance_error"),
            message=getattr(exc, "message", "验收未完成，请保留文件并核对本机配置。"),
        )
    if output is not None and "BUAA_DRIVE_CONFIG_DIR" in os.environ:
        try:
            require_protection()
            state = Path(os.environ["BUAA_DRIVE_CONFIG_DIR"]).resolve()
            if output.parent.resolve() == state and _valid_component(output.name) and not output.exists():
                _inspect_ancestors(output.parent)
                with output.open("x", encoding="utf-8") as stream:
                    stream.write(json.dumps(receipt, ensure_ascii=False, indent=2))
        except (AccessError, OSError):
            receipt["receipt_saved"] = False
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0 if receipt["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
