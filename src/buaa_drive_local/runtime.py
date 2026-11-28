"""Local-owner policy gate, state-dir bootstrap, and read-only enforcement."""
from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from typing import Any

from .core import (
    AccessError,
    DriveAccess,
    _absolute_path,
    _configured_root,
    _inspect_ancestors,
    _is_reparse,
    _snapshot,
    load_config,
)

READ_ONLY_ACTIONS: frozenset[str] = frozenset({
    "health_check",
    "list_roots",
    "list_directory",
    "directory_tree",
    "search_files",
    "get_file_info",
    "read_text",
    "read_multiple_files",
    "sync_status",
    "wait_for_sync",
})

WRITE_ACTIONS: frozenset[str] = frozenset({
    "create_directory",
    "write_text",
    "edit_text",
    "stage_in_file",
    "export_file",
    "refresh_file",
})

ACTION_NAMES: frozenset[str] = READ_ONLY_ACTIONS | WRITE_ACTIONS

_ERROR_HINTS: dict[str, str] = {
    "unknown_root": "请先调用 list_roots 或 health_check 查询当前已授权的目录别名，切勿猜测路径或改用鼠标。",
    "unknown_transfer_root": "请先调用 list_roots 查看已授权的 transfer_roots 别名。",
    "hash_conflict": "目标文件已变化；请重新调用 read_text 或 get_file_info 获取最新 sha256 后重试，切勿盲目覆盖。",
    "already_exists": "若需更新已有文件，请先获取当前 sha256 并传入 expected_sha256（或优先使用 edit_text）。",
    "extension_denied": "若是二进制压缩包或 Office/PDF 文档，请使用 get_file_info、stage_in_file 或 export_file，并确认目标根已开启 allow_binary。",
    "sync_filter_excluded": "该目录被桌面端同步后缀黑名单过滤；请调用 list_roots 选择开启 allow_binary 且未过滤该后缀的云缓存目录。",
    "cache_exists_unmirrored": "客户端缓存中已存在同名云端文件，仅本地同步目录尚未生成占位；请先用 read_text / get_file_info 读取，避免按新文件创建产生冲突副本。",
    "client_unavailable": "请确认官方北航云盘 Windows 客户端已登录并保持运行（127.0.0.1:10081）；已落地本地文件仍可直接读取。",
}


def is_read_only_mode(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return env.get("BUAA_DRIVE_READ_ONLY", "").strip().lower() in {"1", "true", "yes"}


def _read_guard_file(guard_file: Path) -> str:
    _inspect_ancestors(guard_file)
    try:
        before = guard_file.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise AccessError("invalid_guard", "保护策略文件必须是普通文件。")
        with guard_file.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if _snapshot(before) != _snapshot(opened) or _is_reparse(opened):
                raise AccessError("invalid_guard", "保护策略文件在读取期间变化。")
            data = stream.read(8193)
            after = os.fstat(stream.fileno())
        _inspect_ancestors(guard_file)
        current = guard_file.lstat()
        if _snapshot(before) != _snapshot(after) or _snapshot(after) != _snapshot(current):
            raise AccessError("invalid_guard", "保护策略文件在读取期间变化。")
        if not data or len(data) > 8192:
            raise AccessError("invalid_guard", "保护策略文件大小超出允许范围。")
        decoded = data.decode("utf-8-sig")
        parsed = json.loads(decoded)
        if not isinstance(parsed, dict):
            raise AccessError("invalid_guard", "保护策略文件内容格式无效。")
        return json.dumps(parsed, ensure_ascii=False)
    except AccessError:
        raise
    except (OSError, ValueError, UnicodeError):
        raise AccessError("invalid_guard", "无法读取本机状态目录中的保护策略文件。") from None


def bootstrap_state_dir(state_dir: str | None = None, *, read_only: bool = False) -> None:
    """Configure BUAA_DRIVE_CONFIG_DIR, TEMP/TMP, and BUAA_DRIVE_GUARD from a trusted host --state-dir."""
    if read_only:
        os.environ["BUAA_DRIVE_READ_ONLY"] = "1"
    chosen = state_dir or os.environ.get("BUAA_DRIVE_STATE_DIR")
    if not chosen:
        return
    resolved = _configured_root(chosen)
    os.environ["BUAA_DRIVE_CONFIG_DIR"] = str(resolved)
    temp_dir = resolved / "temp"
    if temp_dir.exists():
        _inspect_ancestors(temp_dir)
        t_info = temp_dir.lstat()
        if stat.S_ISDIR(t_info.st_mode) and not _is_reparse(t_info):
            os.environ["TEMP"] = str(temp_dir)
            os.environ["TMP"] = str(temp_dir)
    if not os.environ.get("BUAA_DRIVE_GUARD"):
        os.environ["BUAA_DRIVE_GUARD"] = _read_guard_file(resolved / "guard.json")


def require_protection(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    raw = env.get("BUAA_DRIVE_GUARD", "")
    if not raw or len(raw) > 8192:
        raise AccessError("protection_required", "未配置本机保护核验，停止访问。")
    try:
        policy = json.loads(raw)
    except ValueError:
        raise AccessError("invalid_guard", "本机保护配置无效。") from None
    if not isinstance(policy, dict):
        raise AccessError("invalid_guard", "本机保护配置无效。")
    mode = policy.get("mode")
    if mode == "command":
        argv = policy.get("argv")
        prefix = policy.get("expected_prefix")
        if (
            not isinstance(argv, list)
            or not 1 <= len(argv) <= 32
            or not all(isinstance(v, str) and v and len(v) <= 2048 for v in argv)
            or not isinstance(prefix, str)
            or not prefix
            or len(prefix) > 128
            or not Path(argv[0]).is_absolute()
        ):
            raise AccessError("invalid_guard", "保护命令必须使用明确的可执行文件和预期状态。")
        try:
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise AccessError("protection_unavailable", "保护核验不能运行，停止访问。") from None
        lines = [v.strip() for v in result.stdout.splitlines() if v.strip()]
        if result.returncode != 0 or len(lines) != 1 or not re.match(r"^" + re.escape(prefix) + r"(?:\s|$)", lines[0]):
            raise AccessError("protection_failed", "保护核验未返回唯一明确成功状态，停止访问。")
        return {"mode": "command", "verified": True, "encryption_verified": "由用户配置的核验命令界定"}
    if mode == "synthetic_marker":
        # This mode proves only a synthetic test directory's identity, never encryption.
        expected = policy.get("expected")
        if (
            policy.get("synthetic_only") is not True
            or not isinstance(expected, str)
            or not re.fullmatch(r"[0-9a-f]{32}", expected)
        ):
            raise AccessError("invalid_guard", "标记模式仅允许明确的虚构资料测试。")
        marker = _absolute_path(policy.get("marker"))
        _inspect_ancestors(marker)
        try:
            before = marker.lstat()
            with marker.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                data = stream.read(513)
                after = os.fstat(stream.fileno())
            _inspect_ancestors(marker)
            current = marker.lstat()
            if (
                _snapshot(before) != _snapshot(opened)
                or _snapshot(opened) != _snapshot(after)
                or _snapshot(after) != _snapshot(current)
                or _is_reparse(opened)
                or data != (expected + "\n").encode("ascii")
            ):
                raise AccessError("protection_failed", "虚构测试目录身份核验失败。")
        except OSError:
            raise AccessError("protection_failed", "虚构测试标记不可访问。") from None
        return {"mode": "synthetic_marker", "verified": True, "synthetic_only": True, "encryption_verified": False}
    raise AccessError("invalid_guard", "需要保护命令或明确的虚构测试标记。")


def get_access(environ: Mapping[str, str] | None = None) -> DriveAccess:
    env = os.environ if environ is None else environ
    guard = require_protection(env)
    directory = _configured_root(env.get("BUAA_DRIVE_CONFIG_DIR"))
    config = load_config(directory / "config.json")
    if guard["mode"] == "synthetic_marker" and config.get("synthetic_only") is not True:
        raise AccessError("synthetic_only", "测试标记模式不能开启真实资料配置。")
    access = DriveAccess(config)
    if guard["mode"] == "synthetic_marker":
        policy = json.loads(env["BUAA_DRIVE_GUARD"])
        scope = policy.get("scope_roots", {})
        if not isinstance(scope, dict) or len(access._roots) != 1 or getattr(access, "_transfer_roots", None):
            raise AccessError("synthetic_scope", "测试标记模式仅允许向导创建的单一测试根。")
        root = next(iter(access._roots.values()))
        if (
            root.local is None
            or not root.local.name.startswith("AI-Access-Test-")
            or str(root.local) != scope.get("local_root")
            or str(root.cache) != scope.get("cache_root")
            or root.docid != scope.get("docid")
        ):
            raise AccessError("synthetic_scope", "配置超出已绑定的虚构测试目录。")
    if not any(directory.is_relative_to(base) for base in access._allowed_bases):
        raise AccessError("invalid_config", "配置目录不在明确允许的基础工作目录内。")
    return access


def run_action(action: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    if action not in ACTION_NAMES:
        return {"ok": False, "error": "action_denied", "message": "未开放该操作。"}
    if is_read_only_mode() and action not in READ_ONLY_ACTIONS:
        return {
            "ok": False,
            "error": "read_only_mode",
            "message": "当前服务运行在只读模式 (--read-only)，所有写入与缓存刷新操作已禁用。",
        }
    try:
        guard = require_protection()
        access = get_access()
        result = getattr(access, action)(*args, **kwargs)
        if action in {"list_roots", "health_check"}:
            result["guard_mode"] = guard["mode"]
            result["synthetic_only"] = bool(guard.get("synthetic_only", False))
            result["read_only_mode"] = is_read_only_mode()
        return result
    except AccessError as exc:
        payload: dict[str, Any] = {"ok": False, "error": exc.code, "message": exc.message}
        hint = _ERROR_HINTS.get(exc.code)
        if hint:
            payload["hint"] = hint
        return payload
    except Exception:
        return {"ok": False, "error": "local_error", "message": "本机接入错误，未返回原始响应或敏感信息。"}
