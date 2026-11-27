"""Local-owner policy gate. The model cannot change this policy."""
from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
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

ACTION_NAMES: frozenset[str] = frozenset({
    "list_roots",
    "list_directory",
    "search_files",
    "read_text",
    "create_directory",
    "write_text",
    "sync_status",
    "refresh_file",
})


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
        if not isinstance(scope, dict) or len(access._roots) != 1:
            raise AccessError("synthetic_scope", "测试标记模式仅允许向导创建的单一测试根。")
        root = next(iter(access._roots.values()))
        if (
            not root.local.name.startswith("AI-Access-Test-")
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
    try:
        guard = require_protection()
        access = get_access()
        result = getattr(access, action)(*args, **kwargs)
        if action == "list_roots":
            result["guard_mode"] = guard["mode"]
            result["synthetic_only"] = bool(guard.get("synthetic_only", False))
        return result
    except AccessError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    except Exception:
        return {"ok": False, "error": "local_error", "message": "本机接入错误，未返回原始响应或敏感信息。"}
