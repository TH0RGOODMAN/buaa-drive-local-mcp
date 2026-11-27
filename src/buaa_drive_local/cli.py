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
from .runtime import bootstrap_state_dir, get_access, is_read_only_mode, require_protection, run_action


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
        description="北航云盘（AnyShare）限定同步与云缓存目录 CLI 控制端",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--state-dir", default=None, help="本机受保护工具状态目录（自动加载 guard.json 与 config.json）")
    parser.add_argument("--read-only", action="store_true", help="强制以只读模式执行本次命令")
    parser.add_argument(
        "action",
        choices=[
            "health",
            "doctor",
            "roots",
            "list",
            "tree",
            "find",
            "info",
            "read",
            "read-many",
            "mkdir",
            "write",
            "edit",
            "stage-in",
            "export",
            "status",
            "wait",
            "refresh",
        ],
        help="要执行的受控目录操作",
    )
    parser.add_argument("value", nargs="?", default=".", help="目标相对路径或文件名查询词")
    parser.add_argument("extra", nargs="*", help="批量路径（供 read-many 使用）")
    parser.add_argument("--root", default="workspace", help="授权目录别名（默认 workspace）")
    parser.add_argument("--transfer-root", default=None, help="stage-in / export 使用的本地中转目录别名")
    parser.add_argument("--source-path", default=None, help="stage-in 源文件在中转目录内的相对路径")
    parser.add_argument("--dest-path", default=None, help="stage-in / export 目标相对路径")
    parser.add_argument("--path", default=".", help="find 搜索起始相对子目录")
    parser.add_argument("--depth", type=int, default=3, help="tree 最大递归深度")
    parser.add_argument("--limit", type=int, default=50, help="返回条目上限")
    parser.add_argument("--offset", type=int, default=0, help="list 分页起始偏移")
    parser.add_argument("--sort-by", choices=["name", "size", "mtime"], default="name", help="list 排序字段")
    parser.add_argument("--details", action="store_true", help="list 返回修改时间、扩展名与占位提示")
    parser.add_argument("--content-query", default=None, help="find 在本地已落地文本内附加检索关键词")
    parser.add_argument("--ext", action="append", default=None, help="find 过滤扩展名（可重复指定，如 --ext .md）")
    parser.add_argument("--exclude", action="append", default=None, help="tree/find 排除目录或通配模式")
    parser.add_argument("--max-bytes", type=int, default=None, help="read / read-many 最大读取字节数")
    parser.add_argument("--start-line", type=int, default=None, help="read 起始行号（从 1 开始）")
    parser.add_argument("--end-line", type=int, default=None, help="read 结束行号（含）")
    parser.add_argument("--head", type=int, default=None, help="read 仅返回前 N 行")
    parser.add_argument("--tail", type=int, default=None, help="read 仅返回末 N 行")
    parser.add_argument("--parents", action="store_true", help="mkdir 逐级创建缺失父目录")
    parser.add_argument("--exist-ok", action="store_true", help="mkdir 目标目录已存在时不报错")
    parser.add_argument("--expected-sha256", help="更新已有文件时必需的原文件完整 SHA-256")
    parser.add_argument("--text", default=None, help="write 直接写入的 UTF-8 文本（不指定则从标准输入读取）")
    parser.add_argument("--input-file", default=None, help="write 从指定 UTF-8 文件读取待写入正文")
    parser.add_argument("--old-text", default=None, help="edit 查找的原文本片段")
    parser.add_argument("--new-text", default=None, help="edit 替换后的新文本片段")
    parser.add_argument("--edits-json", default=None, help="edit 多处替换 JSON 数组字符串")
    parser.add_argument("--replace-all", action="store_true", help="edit 替换全部匹配项")
    parser.add_argument("--dry-run", action="store_true", help="edit 仅预览 unified diff，不落盘修改")
    parser.add_argument("--timeout", type=int, default=20, help="wait 轮询客户端同步超时时间（1..60 秒）")
    parser.add_argument("--no-hash", action="store_true", help="info 跳过流式 SHA-256 计算")
    parser.add_argument("--no-client", action="store_true", help="info 跳过 127.0.0.1:10081 元数据查询")
    parser.add_argument("--check-client", action="store_true", help="doctor/roots 探测本机 127.0.0.1:10081 端口连通性")
    args = parser.parse_args(argv)

    try:
        bootstrap_state_dir(args.state_dir, read_only=args.read_only)
    except AccessError as exc:
        _emit_json({"ok": False, "error": exc.code, "message": exc.message})
        return 1

    if args.action == "doctor":
        try:
            guard = require_protection()
            access = get_access()
            result: dict[str, Any] = {
                "ok": True,
                "version": __version__,
                "guard": guard,
                "read_only_mode": is_read_only_mode(),
                "roots": list(access._roots),
                "writable_roots": [alias for alias, r in access._roots.items() if r.writable],
                "binary_roots": [alias for alias, r in access._roots.items() if r.allow_binary],
                "transfer_roots": list(access._transfer_roots),
                "allowed_extensions": list(access.allowed_extensions),
                "client": "fixed-loopback",
                "client_reachable": probe_client_endpoint(timeout=2.0) if args.check_client else None,
                "note": "本机保护与配置边界核验通过；未证明客户端已登录或远端传输成功。",
            }
        except AccessError as exc:
            result = {"ok": False, "error": exc.code, "message": exc.message}
    elif args.action == "health":
        result = run_action("health_check", check_client=True)
    elif args.action == "roots":
        result = run_action("list_roots", check_client=args.check_client)
    elif args.action == "list":
        result = run_action(
            "list_directory",
            args.root,
            args.value,
            offset=args.offset,
            limit=args.limit,
            sort_by=args.sort_by,
            include_details=args.details,
        )
    elif args.action == "tree":
        result = run_action(
            "directory_tree",
            args.root,
            path=args.value,
            depth=args.depth,
            exclude_patterns=args.exclude,
        )
    elif args.action == "find":
        result = run_action(
            "search_files",
            args.root,
            args.value,
            path=args.path,
            limit=args.limit,
            extensions=args.ext,
            exclude_patterns=args.exclude,
            content_query=args.content_query,
        )
    elif args.action == "info":
        result = run_action(
            "get_file_info",
            args.root,
            args.value,
            compute_sha256=not args.no_hash,
            query_client=not args.no_client,
        )
    elif args.action == "read":
        result = run_action(
            "read_text",
            args.root,
            args.value,
            max_bytes=args.max_bytes,
            start_line=args.start_line,
            end_line=args.end_line,
            head_lines=args.head,
            tail_lines=args.tail,
        )
    elif args.action == "read-many":
        targets = ([] if args.value == "." and args.extra else [args.value]) + list(args.extra)
        result = run_action("read_multiple_files", args.root, targets, max_bytes_per_file=args.max_bytes)
    elif args.action == "mkdir":
        result = run_action(
            "create_directory",
            args.root,
            args.value,
            parents=args.parents,
            exist_ok=args.exist_ok,
        )
    elif args.action == "edit":
        try:
            require_protection()
            if args.edits_json is not None:
                try:
                    edits = json.loads(args.edits_json)
                except ValueError:
                    raise AccessError("invalid_argument", "--edits-json 不是有效的 JSON。") from None
            elif args.old_text is not None and args.new_text is not None:
                edits = [{"old_text": args.old_text, "new_text": args.new_text, "replace_all": args.replace_all}]
            else:
                raise AccessError("invalid_argument", "edit 需要提供 --edits-json，或同时提供 --old-text 与 --new-text。")
            result = run_action(
                "edit_text",
                args.root,
                args.value,
                edits,
                expected_sha256=args.expected_sha256,
                dry_run=args.dry_run,
            )
        except AccessError as exc:
            result = {"ok": False, "error": exc.code, "message": exc.message}
    elif args.action == "stage-in":
        dest = args.dest_path if args.dest_path is not None else args.value
        if not args.transfer_root or not args.source_path:
            result = {
                "ok": False,
                "error": "invalid_argument",
                "message": "stage-in 需要指定 --transfer-root、--source-path 及目标相对路径。",
            }
        else:
            result = run_action(
                "stage_in_file",
                args.root,
                args.transfer_root,
                args.source_path,
                dest,
                expected_sha256=args.expected_sha256,
            )
    elif args.action == "export":
        if not args.transfer_root or not args.dest_path:
            result = {
                "ok": False,
                "error": "invalid_argument",
                "message": "export 需要指定源相对路径、--transfer-root 与 --dest-path。",
            }
        else:
            result = run_action("export_file", args.root, args.value, args.transfer_root, args.dest_path)
    elif args.action == "status":
        result = run_action("sync_status", args.root, args.value)
    elif args.action == "wait":
        result = run_action("wait_for_sync", args.root, args.value, timeout_seconds=args.timeout)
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
