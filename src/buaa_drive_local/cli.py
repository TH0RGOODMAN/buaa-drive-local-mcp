"""Public CLI shares the MCP's scope and policy checks."""
import argparse
import json
import sys
from .runtime import get_access, require_protection, run_action
from .core import AccessError

def main(argv=None):
    parser = argparse.ArgumentParser(description="北航云盘：明确范围内的文件操作")
    parser.add_argument("action", choices=["list", "find", "read", "mkdir", "write", "status", "refresh", "doctor"])
    parser.add_argument("value", nargs="?", default=".")
    parser.add_argument("--root", default="workspace")
    parser.add_argument("--path", default=".")
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--expected-sha256")
    args = parser.parse_args(argv)
    if args.action == "doctor":
        try:
            guard = require_protection()
            access = get_access()
            result = {"ok": True, "guard": guard, "roots": list(access._roots), "client": "fixed-loopback", "note": "未证明客户端已登录或远端传输成功。"}
        except AccessError as exc:
            result = {"ok": False, "error": exc.code, "message": exc.message}
    elif args.action == "list": result = run_action("list_directory", args.root, args.value, offset=args.offset, limit=args.limit)
    elif args.action == "find": result = run_action("search_files", args.root, args.value, path=args.path, limit=args.limit)
    elif args.action == "read": result = run_action("read_text", args.root, args.value)
    elif args.action == "mkdir": result = run_action("create_directory", args.root, args.value)
    elif args.action == "status": result = run_action("sync_status", args.root, args.value)
    elif args.action == "refresh": result = run_action("refresh_file", args.root, args.value)
    else:
        try:
            require_protection()
            text = sys.stdin.read(1048577)
            result = run_action("write_text", args.root, args.value, text, expected_sha256=args.expected_sha256)
        except AccessError as exc:
            result = {"ok": False, "error": exc.code, "message": exc.message}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result.get("ok") is False else 0

if __name__ == "__main__": raise SystemExit(main())
