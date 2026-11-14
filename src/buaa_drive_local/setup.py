"""Local configuration wizard; never reads authentication material."""
from __future__ import annotations
import argparse
import json
import os
import re
import stat
import sys
import time
import uuid
from pathlib import Path
from urllib.request import build_opener, ProxyHandler, Request
from .core import AccessError, DriveAccess, _absolute_path, _configured_root, _inspect_ancestors, _NoRedirect, _relative_parts, _snapshot, _is_reparse, _valid_docid
from .runtime import require_protection


def ask_path(label: str, supplied: str | None) -> Path:
    value = supplied or input(label + "（完整路径）：").strip().strip('"')
    return _configured_root(value)


def ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def synthetic_guard(storage: Path) -> dict:
    """Reuse only an intact marker from an unfinished setup; never overwrite it."""
    marker = storage / ".synthetic-workspace-marker"
    _inspect_ancestors(marker, allow_missing=True)
    try:
        before = marker.lstat()
    except FileNotFoundError:
        token = uuid.uuid4().hex
        with marker.open("xb") as stream:
            stream.write((token + "\n").encode("ascii"))
    else:
        if not stat.S_ISREG(before.st_mode):
            raise AccessError("setup_marker_conflict", "状态目录存在非标准测试标记，请保留原件并使用新的状态目录。")
        with marker.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            data = stream.read(34)
            after = os.fstat(stream.fileno())
        _inspect_ancestors(marker)
        if (_snapshot(before) != _snapshot(opened) or _snapshot(opened) != _snapshot(after)
                or _snapshot(after) != _snapshot(marker.lstat()) or _is_reparse(opened)
                or not re.fullmatch(rb"[0-9a-f]{32}\n", data)):
            raise AccessError("setup_marker_conflict", "状态目录的测试标记无效或已变化，请保留原件并使用新的状态目录。")
        token = data[:-1].decode("ascii")
    return {"mode": "synthetic_marker", "synthetic_only": True,
            "marker": str(marker), "expected": token}


def sync_docid(path: Path) -> str | None:
    """A missing new-directory ADS may be pending; invalid identity is an error."""
    _inspect_ancestors(path)
    try:
        with open(str(path) + ":docId", "rb") as stream:
            data = stream.read(4097)
    except FileNotFoundError:
        return None
    except OSError:
        raise AccessError("mapping_unavailable", "无法核验指定目录的同步标识。") from None
    _inspect_ancestors(path)
    try:
        value = data.decode("utf-16-le").strip("\ufeff\0\r\n ")
    except UnicodeError:
        raise AccessError("mapping_mismatch", "指定目录的同步标识格式无效。") from None
    if len(data) > 4096 or not _valid_docid(value):
        raise AccessError("mapping_mismatch", "指定目录的同步标识格式无效。")
    return value


def metadata(relpath: str) -> dict:
    request = Request("http://127.0.0.1:10081/cache?method=GetInfoByPath",
                      data=json.dumps({"relPath": [relpath]}, ensure_ascii=False).encode(),
                      headers={"Content-Type": "application/json"}, method="POST")
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=3) as response:
            data = response.read(65537)
            if len(data) > 65536: raise ValueError()
        item = json.loads(data)["cacheInfo"]
        if item == []: return {}
        if len(item) != 1 or not isinstance(item[0], dict): raise ValueError()
        return item[0]
    except Exception:
        raise AccessError("client_unavailable", "无法取得指定测试目录的客户端元数据。请确认客户端已登录运行。") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description="只配置新建的虚构测试目录，不访问原有文档")
    parser.add_argument("--storage-root", required=True, help="非同步目录中的本机状态目录，必须已存在")
    parser.add_argument("--sync-root", help="已有本地同步根")
    parser.add_argument("--cache-root", help="对应缓存中的准确同步根，不是整个账户缓存")
    parser.add_argument("--cache-rel-root", help="该缓存根相对客户端总缓存的路径")
    parser.add_argument("--guard-json", help="本机保护策略JSON；仅本地配置，不含密码")
    args = parser.parse_args(argv)
    try:
        if args.guard_json:
            require_protection({"BUAA_DRIVE_GUARD": args.guard_json})
        storage = _configured_root(args.storage_root)
        generated_files = ("config.json", "guard.json", "Start-CLI.ps1", "Start-MCP.ps1",
                           "Run-Acceptance.ps1", "setup-receipt.json")
        if any((storage / name).exists() for name in generated_files):
            raise AccessError("already_configured", "该状态目录已有配置，请保留原件并使用新的状态目录。")
        local_parent = ask_path("选择已有本地同步根（只在其中新建虚构子目录）", args.sync_root)
        cache_parent = ask_path("选择对应缓存中的同步根（不要选整个账户缓存）", args.cache_root)
        if (storage.is_relative_to(local_parent) or local_parent.is_relative_to(storage)
                or storage.is_relative_to(cache_parent) or cache_parent.is_relative_to(storage)):
            raise AccessError("storage_overlap", "工具状态目录不能与同步或缓存根重叠。")
        cache_rel_parent = args.cache_rel_root or input("对应缓存根相对客户端总缓存的路径（例如 账户\\目录）：").strip()
        _relative_parts(cache_rel_parent.replace("\\", "/"), allow_root=False)
        guard = json.loads(args.guard_json) if args.guard_json else synthetic_guard(storage)
        require_protection({"BUAA_DRIVE_GUARD": json.dumps(guard)})
        # Core performs strict relative-path validation; verify parent identity before creation.
        parent_meta = metadata(cache_rel_parent)
        if not parent_meta.get("docid") or parent_meta.get("isDir") is not True:
            raise AccessError("mapping_unavailable", "客户端尚未识别该缓存根，请核对路径，不扩大扫描范围。")
        if sync_docid(cache_parent) != parent_meta["docid"]:
            raise AccessError("mapping_mismatch", "选择的缓存目录与客户端相对路径不一致。")
        child = "AI-Access-Test-" + uuid.uuid4().hex[:8]
        require_protection({"BUAA_DRIVE_GUARD": json.dumps(guard)})
        _inspect_ancestors(local_parent)
        local = local_parent / child
        local.mkdir()
        rel = cache_rel_parent.rstrip("\\/") + "\\" + child
        cache = cache_parent / child
        deadline = time.monotonic() + 60
        item = {}
        while time.monotonic() < deadline:
            require_protection({"BUAA_DRIVE_GUARD": json.dumps(guard)})
            item = metadata(rel)
            if cache.is_dir() and item.get("isDir") is True and item.get("docid"):
                ads = sync_docid(local)
                if ads is not None and ads != item["docid"]:
                    raise AccessError("mapping_mismatch", "新目录本地和缓存身份不一致，配置没有完成。")
                if ads is not None:
                    break
            time.sleep(2)
        else:
            print(json.dumps({"ok": False, "error": "metadata_pending", "created_test_directory": str(local),
                              "message": "仅新建了虚构目录，客户端缓存或本地同步标识尚未追平；保留目录，核对同步后可在同一未完成的状态目录重试。"}, ensure_ascii=False))
            return 2
        staging = storage / "staging"
        require_protection({"BUAA_DRIVE_GUARD": json.dumps(guard)})
        staging.mkdir(exist_ok=True)
        config = {"synthetic_only": True, "protection": {"allowed_base_paths": [str(local_parent), str(cache_parent), str(storage)]},
                  "roots": {"workspace": {"local_root": str(local), "cache_root": str(cache), "cache_rel_root": rel,
                                            "docid": item["docid"], "writable": True}},
                  "client_url": "http://127.0.0.1:10081", "staging_root": str(staging),
                  "max_read_bytes": 131072, "max_entries": 1000, "max_depth": 6}
        config["bootstrap_scope"] = {"local_root": str(local), "cache_root": str(cache), "docid": item["docid"]}
        if guard["mode"] == "synthetic_marker":
            guard["scope_roots"] = {"local_root": str(local), "cache_root": str(cache), "docid": item["docid"]}
        DriveAccess(config)
        with (storage / "config.json").open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(config, ensure_ascii=False, indent=2))
        with (storage / "guard.json").open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(guard, ensure_ascii=False, indent=2))
        # No secret values, no global profile/environment mutation, no policy bypass.
        prefix = "$ErrorActionPreference = 'Stop'\n$env:PYTHONIOENCODING='utf-8'\n$env:PYTHONDONTWRITEBYTECODE='1'\n"
        prefix += "$env:BUAA_DRIVE_CONFIG_DIR=" + ps_quote(str(storage)) + "\n"
        prefix += "$env:BUAA_DRIVE_GUARD=" + ps_quote(json.dumps(guard, ensure_ascii=False)) + "\n"
        prefix += "$env:TEMP=" + ps_quote(str(storage / "temp")) + "\n$env:TMP=$env:TEMP\n"
        prefix += "& " + ps_quote(sys.executable) + " -c 'from buaa_drive_local.runtime import require_protection; require_protection()'\nif ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
        prefix += "New-Item -ItemType Directory -Path $env:TEMP -Force | Out-Null\n"
        def new_script(name, content):
            with (storage / name).open("x", encoding="utf-8-sig") as stream: stream.write(content)
        new_script("Start-CLI.ps1", prefix + "& " + ps_quote(sys.executable) + " -m buaa_drive_local.cli @args\nexit $LASTEXITCODE\n")
        new_script("Start-MCP.ps1", prefix + "& " + ps_quote(sys.executable) + " -m buaa_drive_local.server\nexit $LASTEXITCODE\n")
        new_script("Run-Acceptance.ps1", prefix + "& " + ps_quote(sys.executable) + " -m buaa_drive_local.acceptance --output (Join-Path $env:BUAA_DRIVE_CONFIG_DIR ('acceptance-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json'))\nexit $LASTEXITCODE\n")
        receipt = {"ok": True, "stage": "configured_only", "test_directory": str(local), "guard_mode": guard["mode"],
                   "synthetic_only": True, "device_acceptance_complete": False,
                   "next": "设置此状态目录的BUAA_DRIVE_CONFIG_DIR/BUAA_DRIVE_GUARD后运行buaa-drive-acceptance。"}
        with (storage / "setup-receipt.json").open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(receipt, ensure_ascii=False, indent=2))
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0
    except (AccessError, ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": getattr(exc, "code", "invalid_input"),
                          "message": getattr(exc, "message", "本机输入无效，未完成配置。")}, ensure_ascii=False))
        return 1

if __name__ == "__main__": raise SystemExit(main())
