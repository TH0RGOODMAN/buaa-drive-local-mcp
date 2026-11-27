"""Public CLI sharing the exact scope, policy gate, and safety rules as the MCP server."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys
from typing import Any

from . import __version__
from .core import AccessError, probe_client_endpoint
from .runtime import get_access, require_protection, run_action


def _read_write_payload(args: argparse.Namespace) -> str:
    sources = sum(bool(x is not None) for x in (args.text, args.input_file))
    if sources > 1:
        raise AccessError("invalid_argument", "不能同时指定 --text 和 --input-file。")
    if args.text is not None:
        return args.text
    if args.input_file is not None:
        try:
            raw = Path(args.input_file).read_bytes()
        except OSError:
            raise AccessError("local_unavailable", "无法读取指定的本地输入文件。") from None
        if len(raw) > 1048576:
            raise AccessError("write_limit", "输入文件超过允许写入大小。")
        try:
            return raw.decode("utf-8-sig")
        except UnicodeError:
            raise AccessError("invalid_text", "输入文件必须是有效的 UTF-8 文本。") from None
    buffer = getattr(sys.stdin, "buffer", None)
    if buffer is not None:
        raw = buffer.read(1048577)
        try:
            return raw.decode("utf-8-sig")
        except UnicodeError:
            raise AccessError("invalid_text", "标准输入必须是有效的 UTF-8 文本。") from None
    return sys.stdin.read(1048577)


def _emit_json(payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write((text + "\n").encode("utf-8"))
        buffer.flush()
    else:
        print(text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="buaa-drive",
        description="北航云盘（AnyShare）限定同步目录 CLI 控制端",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "action",
        choices=["roots", "list", "find", "read", "mkdir", "write", "status", "refresh", "doctor"],
        help="要执行的受控目录操作",
    )
    parser.add_argument("value", nargs="?", default=".", help="目标相对路径或文件名查询词")
    parser.add_argument("--root", default="workspace", help="授权目录别名（默认 workspace）")
    parser.add_argument("--path", default=".", help="find 搜索起始相对子目录")
    parser.add_argument("--limit", type=int, default=50, help="返回条目上限")
    parser.add_argument("--offset", type=int, default=0, help="list 分页起始偏移")
    parser.add_argument("--max-bytes", type=int, default=None, help="read 最大读取字节数")
    parser.add_argument("--expected-sha256", help="更新已有文件时必需的原文件完整 SHA-256")
    parser.add_argument("--text", default=None, help="write 直接写入的 UTF-8 文本（不指定则从标准输入读取）")
    parser.add_argument("--input-file", default=None, help="write 从指定 UTF-8 文件读取待写入正文")
    parser.add_argument("--check-client", action="store_true", help="doctor/roots 探测本机 127.0.0.1:10081 端口连通性")
    args = parser.parse_args(argv)

    if args.action == "doctor":
        try:
            guard = require_protection()
            access = get_access()
            result: dict[str, Any] = {
                "ok": True,
                "version": __version__,
                "guard": guard,
                "roots": list(access._roots),
                "writable_roots": [alias for alias, r in access._roots.items() if r.writable],
                "allowed_extensions": list(access.allowed_extensions),
                "client": "fixed-loopback",
                "client_reachable": probe_client_endpoint(timeout=2.0) if args.check_client else None,
                "note": "本机保护与配置边界核验通过；未证明客户端已登录或远端传输成功。",
            }
        except AccessError as exc:
            result = {"ok": False, "error": exc.code, "message": exc.message}
    elif args.action == "roots":
        result = run_action("list_roots", check_client=args.check_client)
    elif args.action == "list":
        result = run_action("list_directory", args.root, args.value, offset=args.offset, limit=args.limit)
    elif args.action == "find":
        result = run_action("search_files", args.root, args.value, path=args.path, limit=args.limit)
    elif args.action == "read":
        result = run_action("read_text", args.root, args.value, max_bytes=args.max_bytes)
    elif args.action == "mkdir":
        result = run_action("create_directory", args.root, args.value)
    elif args.action == "status":
        result = run_action("sync_status", args.root, args.value)
    elif args.action == "refresh":
        result = run_action("refresh_file", args.root, args.value)
    else:
        try:
            require_protection()
            text = _read_write_payload(args)
            result = run_action("write_text", args.root, args.value, text, expected_sha256=args.expected_sha256)
        except AccessError as exc:
            result = {"ok": False, "error": exc.code, "message": exc.message}

    _emit_json(result)
    return 1 if result.get("ok") is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
