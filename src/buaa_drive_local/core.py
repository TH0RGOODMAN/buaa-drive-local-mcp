"""Bounded access to explicitly allowed AnyShare desktop sync and cloud-cache directories.

This module uses the installed desktop client's two fixed local endpoints
(GetInfoByPath and RequestDownloadFile). It does not authenticate to the remote
drive, inspect browser sessions, extract client credentials, or enumerate the
client's full cache. The runtime must verify its configured protection policy
before each action; allowed bases are supplied by the local owner.
"""
from __future__ import annotations

import codecs
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import difflib
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from typing import Any, NoReturn
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, OpenerDirector, ProxyHandler, Request, build_opener
import uuid


CLIENT_URL = "http://127.0.0.1:10081"
HYDRATION_TIMEOUT_SECONDS = 15.0
POLL_INTERVAL_SECONDS = 0.2
STREAM_CHUNK_BYTES = 262_144
DEFAULT_MAX_BINARY_BYTES = 52_428_800  # 50 MiB
MAX_PERMITTED_BINARY_BYTES = 536_870_912  # 512 MiB
DEFAULT_EXTENSIONS: tuple[str, ...] = (".md", ".txt")
PERMITTED_TEXT_EXTENSIONS: frozenset[str] = frozenset({
    ".md",
    ".markdown",
    ".txt",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".csv",
    ".tsv",
    ".rst",
    ".tex",
    ".ini",
    ".cfg",
    ".conf",
    ".log",
    ".xml",
    ".html",
    ".css",
    ".sql",
    ".py",
    ".js",
    ".ts",
    ".sh",
})
DEFAULT_BINARY_EXTENSIONS: tuple[str, ...] = (
    ".zip",
    ".pbackup",
    ".pmanifest",
    ".pdf",
    ".docx",
    ".xlsx",
    ".pptx",
    ".png",
    ".jpg",
    ".jpeg",
)
PERMITTED_BINARY_EXTENSIONS: frozenset[str] = frozenset({
    ".zip",
    ".7z",
    ".tar",
    ".gz",
    ".tgz",
    ".bz2",
    ".xz",
    ".pbackup",
    ".pmanifest",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".odt",
    ".ods",
    ".odp",
    ".epub",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".bmp",
    ".ico",
    ".tif",
    ".tiff",
    ".mp3",
    ".wav",
    ".mp4",
})
_CLIENT_STATES: dict[int | None, str | None] = {
    0: None,
    1: "DownloadDeferred",
    2: "Expired",
    3: "Latest",
    4: "Unsynchronized",
}
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_INVALID_CHARS = set('<>:"\\|?*')
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
_RESERVED.update(
    f"{prefix}{suffix}"
    for prefix in ("COM", "LPT")
    for suffix in "123456789¹²³"
)


class AccessError(Exception):
    """An expected failure with a safe, fixed explanation, never a raw response."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _fail(code: str, message: str) -> NoReturn:
    raise AccessError(code, message)


def _integer(value: Any, minimum: int, maximum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum


def _valid_component(value: str) -> bool:
    return (
        bool(value)
        and value not in {".", ".."}
        and value[-1] not in {".", " "}
        and not any(ord(c) < 32 or c in _INVALID_CHARS for c in value)
        and value.split(".", 1)[0].upper() not in _RESERVED
    )


def _relative_parts(value: str, *, allow_root: bool = True) -> tuple[str, ...]:
    if not isinstance(value, str) or len(value) > 2048:
        _fail("invalid_path", "需要有效的目录内相对路径。")
    if allow_root and value in {"", "."}:
        return ()
    if value.startswith("/") or "\\" in value or ":" in value:
        _fail("invalid_path", "只接受以斜杠分隔的目录内相对路径。")
    parts = tuple(value.split("/"))
    if not parts or not all(_valid_component(part) for part in parts):
        _fail("invalid_path", "路径包含不允许的名称或路径跳转。")
    return parts


def _safe_description(value: Any) -> str | None:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) > 256
        or any(ord(c) < 32 for c in value)
        or re.search(r"[A-Za-z]:[\\/]|\\\\|gns://", value)
    ):
        _fail("invalid_config", "目录说明文本过长或包含不允许的本机路径/对象标识。")
    cleaned = value.strip()
    return cleaned or None


def _effective_extension(filename: str) -> str:
    lower = filename.casefold()
    for compound in (".tar.gz", ".tar.bz2", ".tar.xz"):
        if lower.endswith(compound):
            return Path(compound).suffix
    return Path(filename).suffix.casefold()


def _mtime_iso(mtime_ns: int) -> str:
    return datetime.fromtimestamp(mtime_ns / 1_000_000_000, tz=timezone.utc).isoformat()


def _is_reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool((getattr(info, "st_file_attributes", 0) or 0) & _REPARSE_POINT)


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _snapshot(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _inspect_ancestors(path: Path, *, allow_missing: bool = False) -> None:
    """Check before resolve(): resolve alone would follow a junction first."""
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            if allow_missing:
                continue
            _fail("not_found", "指定的本地文件或目录暂不存在。")
        except OSError:
            _fail("local_unavailable", "无法核验指定本地路径。")
        if _is_reparse(info):
            _fail("reparse_denied", "不允许访问符号链接、联接或重解析路径。")


def _absolute_path(value: Any) -> Path:
    if not isinstance(value, str):
        _fail("invalid_config", "配置必须使用明确的本机绝对路径。")
    path = Path(value)
    if (
        not path.is_absolute()
        or value.startswith(("\\\\", "//"))
        or not all(_valid_component(part) for part in path.parts[1:])
    ):
        _fail("invalid_config", "不允许相对、网络、设备或包含路径跳转的配置路径。")
    return path


def _configured_root(value: Any, *, allowed_bases: tuple[Path, ...] | None = None) -> Path:
    path = _absolute_path(value)
    if allowed_bases is not None and not any(path.is_relative_to(base) for base in allowed_bases):
        _fail("outside_allowed_base", "配置目录超出本机明确允许的基础路径。")
    _inspect_ancestors(path)
    try:
        resolved = path.resolve(strict=True)
        info = resolved.lstat()
    except OSError:
        _fail("invalid_config", "配置目录无法访问。")
    if not stat.S_ISDIR(info.st_mode) or _is_reparse(info):
        _fail("invalid_config", "配置的根必须是普通目录。")
    if allowed_bases is not None and not any(resolved.is_relative_to(base) for base in allowed_bases):
        _fail("outside_allowed_base", "配置目录超出本机明确允许的基础路径。")
    return resolved


def _allowed_base(value: Any) -> Path:
    base = _configured_root(value)
    user_container = len(base.parts) > 1 and base.parts[1].casefold() in {"users", "home"}
    if (
        len(base.parts) < 3
        or base == Path.home()
        or (user_container and len(base.parts) <= 3)
    ):
        _fail("invalid_config", "请明确指定具体工作目录，不能授权盘根、系统根或整个用户主目录。")
    forbidden = [
        Path(path)
        for path in (
            os.environ.get("SystemRoot"),
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)"),
        )
        if path
    ]
    if os.name != "nt":
        forbidden += [
            Path(path)
            for path in (
                "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64",
                "/proc", "/run", "/sbin", "/sys", "/usr", "/var",
            )
        ]
    if any(base == item or base.is_relative_to(item) for item in forbidden):
        _fail("invalid_config", "不能将系统程序或操作系统目录授权为文件工作区。")
    return base


def _valid_docid(value: Any) -> bool:
    if not isinstance(value, str) or len(value) > 2048 or "\\" in value or any(ord(c) < 33 for c in value):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return (
        parsed.scheme == "gns"
        and bool(parsed.netloc)
        and not parsed.query
        and not parsed.fragment
        and "@" not in parsed.netloc
        and ":" not in parsed.netloc
        and all(part not in {".", ".."} for part in parsed.path.split("/") if part)
    )


def _normalize_extensions(
    raw: Any,
    *,
    default: tuple[str, ...],
    permitted: frozenset[str],
    allow_empty: bool = False,
) -> tuple[str, ...]:
    if raw is None:
        return default
    if not isinstance(raw, list):
        _fail("invalid_config", "扩展名列表配置必须是数组。")
    if allow_empty and len(raw) == 0:
        return ()
    if not 1 <= len(raw) <= len(permitted):
        _fail("invalid_config", "允许的文件扩展名列表无效。")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            _fail("invalid_config", "扩展名必须是字符串。")
        ext = item.strip().casefold()
        if ext not in permitted:
            _fail("invalid_config", "包含未列入安全白名单的文件扩展名。")
        if ext not in seen:
            seen.add(ext)
            normalized.append(ext)
    return tuple(normalized)


def _normalize_exclusion_extensions(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > 128:
        _fail("invalid_config", "同步排除扩展名列表无效。")
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            _fail("invalid_config", "同步排除扩展名必须是字符串。")
        ext = item.strip().casefold()
        if not re.fullmatch(r"\.[a-z0-9][a-z0-9_.-]{0,30}", ext):
            _fail("invalid_config", "同步排除扩展名格式无效。")
        if ext not in seen:
            seen.add(ext)
            result.append(ext)
    return tuple(result)


def _normalize_patterns(raw: list[str] | None) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > 64:
        _fail("invalid_argument", "过滤模式列表需要不超过 64 项的字符串数组。")
    cleaned: list[str] = []
    for item in raw:
        if (
            not isinstance(item, str)
            or not item.strip()
            or len(item) > 128
            or "\\" in item
            or ":" in item
            or any(ord(c) < 32 for c in item)
        ):
            _fail("invalid_argument", "过滤模式包含无效字符。")
        cleaned.append(item.strip().casefold())
    return tuple(cleaned)


def _matches_exclude(name: str, rel_path: str, patterns: tuple[str, ...]) -> bool:
    if not patterns:
        return False
    name_cf = name.casefold()
    rel_cf = rel_path.casefold()
    for pat in patterns:
        trimmed = pat[:-3] if pat.endswith("/**") else pat
        if "/" not in trimmed and "*" not in trimmed and "?" not in trimmed:
            if name_cf == trimmed:
                return True
        elif fnmatchcase(rel_cf, trimmed) or fnmatchcase(name_cf, trimmed):
            return True
        if pat.endswith("/**") and (rel_cf == trimmed or rel_cf.startswith(trimmed + "/")):
            return True
    return False


@dataclass(frozen=True)
class _Root:
    mode: str  # "synced" | "cache_only"
    local: Path | None
    cache: Path
    cache_rel: str
    docid: str
    local_identity: tuple[int, int] | None
    cache_identity: tuple[int, int]
    writable: bool = False
    allow_binary: bool = False
    text_extensions: tuple[str, ...] = DEFAULT_EXTENSIONS
    binary_extensions: tuple[str, ...] = DEFAULT_BINARY_EXTENSIONS
    sync_excluded_extensions: tuple[str, ...] = ()
    description: str | None = None

    @property
    def primary(self) -> Path:
        return self.local if self.local is not None else self.cache


@dataclass(frozen=True)
class _TransferRoot:
    path: Path
    identity: tuple[int, int]
    writable: bool = False
    description: str | None = None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def make_loopback_opener() -> OpenerDirector:
    """Create a loopback HTTP opener that ignores environment proxies and redirects."""
    return build_opener(ProxyHandler({}), _NoRedirect())


def query_client_path_info(relpath: str, *, timeout: float = 3.0) -> dict[str, Any]:
    """Query GetInfoByPath on the fixed loopback AnyShare endpoint for a single path."""
    request = Request(
        CLIENT_URL + "/cache?method=GetInfoByPath",
        data=json.dumps({"relPath": [relpath]}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with make_loopback_opener().open(request, timeout=timeout) as response:
            if response.status != 200:
                raise ValueError("unexpected status")
            data = response.read(65537)
            if len(data) > 65536:
                raise ValueError("payload too large")
        payload = json.loads(data.decode("utf-8"))
        items = payload["cacheInfo"]
        if items == []:
            return {}
        if len(items) != 1 or not isinstance(items[0], dict):
            raise ValueError("ambiguous cacheInfo")
        return items[0]
    except Exception:
        raise AccessError(
            "client_unavailable",
            "无法取得指定测试目录的客户端元数据。请确认客户端已登录运行。",
        ) from None


def probe_client_endpoint(*, timeout: float = 2.0) -> bool:
    """Perform a minimal non-mutating TCP reachability probe on 127.0.0.1:10081."""
    import socket

    try:
        with socket.create_connection(("127.0.0.1", 10081), timeout=timeout):
            return True
    except OSError:
        return False


class DriveAccess:
    """Scoped local sync & cloud-cache operations with strict path, ADS, and hash guards."""

    def __init__(self, config: dict[str, Any]) -> None:
        if not isinstance(config, dict) or config.get("client_url", CLIENT_URL) != CLIENT_URL:
            _fail("invalid_config", "只允许已核验的本机客户端地址。")
        roots = config.get("roots")
        if not isinstance(roots, dict) or not roots or len(roots) > 16:
            _fail("invalid_config", "需要明确配置允许访问的目录别名。")
        protection = config.get("protection")
        if not isinstance(protection, dict):
            _fail("invalid_config", "需要明确的本机保护配置。")
        bases = protection.get("allowed_base_paths")
        if not isinstance(bases, list) or not 1 <= len(bases) <= 16:
            _fail("invalid_config", "需要明确配置一到十六个允许的基础工作目录。")
        self._allowed_bases = tuple(_allowed_base(value) for value in bases)
        self.max_read_bytes = config.get("max_read_bytes", 131072)
        self.max_binary_bytes = config.get("max_binary_bytes", DEFAULT_MAX_BINARY_BYTES)
        self.max_entries = config.get("max_entries", 1000)
        self.max_depth = config.get("max_depth", 6)
        if (
            not _integer(self.max_read_bytes, 1, 1048576)
            or not _integer(self.max_binary_bytes, 1, MAX_PERMITTED_BINARY_BYTES)
            or not _integer(self.max_entries, 1, 10000)
            or not _integer(self.max_depth, 0, 32)
        ):
            _fail("invalid_config", "读取、二进制传输、遍历及深度上限无效。")
        self.allowed_extensions = _normalize_extensions(
            config.get("allowed_extensions"),
            default=DEFAULT_EXTENSIONS,
            permitted=PERMITTED_TEXT_EXTENSIONS,
        )
        self._roots: dict[str, _Root] = {}
        for alias, item in roots.items():
            if (
                not isinstance(alias, str)
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", alias)
                or not isinstance(item, dict)
            ):
                _fail("invalid_config", "目录别名或目录配置无效。")
            mode = item.get("mode", "synced")
            if mode not in {"synced", "cache_only"}:
                _fail("invalid_config", "目录模式必须是 synced 或 cache_only。")
            if mode == "synced":
                local: Path | None = _configured_root(item.get("local_root"), allowed_bases=self._allowed_bases)
                local_identity: tuple[int, int] | None = _identity(local.lstat())
            else:
                if item.get("local_root") is not None:
                    _fail("invalid_config", "cache_only 模式不应配置 local_root。")
                local = None
                local_identity = None
            cache = _configured_root(item.get("cache_root"), allowed_bases=self._allowed_bases)
            rel = item.get("cache_rel_root")
            if not isinstance(rel, str) or len(rel) > 1024:
                _fail("invalid_config", "需要明确的客户端相对映射根。")
            cache_parts = _relative_parts(rel.replace("\\", "/"), allow_root=False)
            docid = item.get("docid")
            if not _valid_docid(docid):
                _fail("invalid_config", "客户端映射根标识无效。")
            writable = item.get("writable", False)
            allow_binary = item.get("allow_binary", False)
            if not isinstance(writable, bool) or not isinstance(allow_binary, bool):
                _fail("invalid_config", "目录写入与二进制授权必须是明确的布尔值。")
            root_text_exts = _normalize_extensions(
                item.get("allowed_extensions"),
                default=self.allowed_extensions,
                permitted=PERMITTED_TEXT_EXTENSIONS,
            )
            root_bin_exts = _normalize_extensions(
                item.get("allowed_binary_extensions"),
                default=DEFAULT_BINARY_EXTENSIONS,
                permitted=PERMITTED_BINARY_EXTENSIONS,
            )
            sync_excluded = _normalize_exclusion_extensions(item.get("sync_excluded_extensions"))
            description = _safe_description(item.get("description"))
            self._roots[alias] = _Root(
                mode=mode,
                local=local,
                cache=cache,
                cache_rel="\\".join(cache_parts),
                docid=docid.rstrip("/"),
                local_identity=local_identity,
                cache_identity=_identity(cache.lstat()),
                writable=writable,
                allow_binary=allow_binary,
                text_extensions=root_text_exts,
                binary_extensions=root_bin_exts,
                sync_excluded_extensions=sync_excluded,
                description=description,
            )

        self._transfer_roots: dict[str, _TransferRoot] = {}
        raw_transfers = config.get("transfer_roots")
        if raw_transfers is not None:
            if not isinstance(raw_transfers, dict) or len(raw_transfers) > 16:
                _fail("invalid_config", "本地中转目录配置无效。")
            for t_alias, t_item in raw_transfers.items():
                if (
                    not isinstance(t_alias, str)
                    or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", t_alias)
                    or not isinstance(t_item, dict)
                ):
                    _fail("invalid_config", "本地中转目录别名或配置无效。")
                t_path = _configured_root(t_item.get("path"), allowed_bases=self._allowed_bases)
                t_writable = t_item.get("writable", False)
                if not isinstance(t_writable, bool):
                    _fail("invalid_config", "本地中转目录写入标志必须是布尔值。")
                t_desc = _safe_description(t_item.get("description"))
                for root in self._roots.values():
                    boundaries = (root.cache,) if root.local is None else (root.local, root.cache)
                    for boundary in boundaries:
                        if t_path.is_relative_to(boundary) or boundary.is_relative_to(t_path):
                            _fail("invalid_config", "本地中转目录必须与云盘同步及缓存访问根分离。")
                self._transfer_roots[t_alias] = _TransferRoot(
                    path=t_path,
                    identity=_identity(t_path.lstat()),
                    writable=t_writable,
                    description=t_desc,
                )

        self._staging: Path | None = None
        self._staging_identity: tuple[int, int] | None = None
        if config.get("staging_root") is not None:
            staging = _configured_root(config["staging_root"], allowed_bases=self._allowed_bases)
            for root in self._roots.values():
                boundaries = (root.cache,) if root.local is None else (root.local, root.cache)
                for boundary in boundaries:
                    if staging.is_relative_to(boundary) or boundary.is_relative_to(staging):
                        _fail("invalid_config", "内部暂存目录必须与同步和缓存访问根分离。")
            for t_root in self._transfer_roots.values():
                if staging.is_relative_to(t_root.path) or t_root.path.is_relative_to(staging):
                    _fail("invalid_config", "内部暂存目录必须与本地中转目录分离。")
            self._staging = staging
            self._staging_identity = _identity(staging.lstat())
        self._opener = make_loopback_opener()

    def _binary_capable_aliases(self, ext: str) -> list[str]:
        return [
            alias
            for alias, r in self._roots.items()
            if r.writable
            and r.allow_binary
            and ext in r.binary_extensions
            and ext not in r.sync_excluded_extensions
        ]

    def _check_sync_exclusion(self, root: _Root, filename: str) -> None:
        ext = _effective_extension(filename)
        if ext and ext in root.sync_excluded_extensions:
            alternatives = self._binary_capable_aliases(ext)
            hint = (
                f"可改用支持该类型的已授权目录：{', '.join(alternatives)}。"
                if alternatives
                else "请调用 list_roots 查看支持二进制/附件传输的目录别名。"
            )
            _fail(
                "sync_filter_excluded",
                f"该目录在客户端同步策略中排除了 {ext} 文件，写入后不会上云。{hint}",
            )

    def _check_extension(self, root: _Root, filename: str, *, verb: str) -> None:
        ext = _effective_extension(filename)
        if ext not in root.text_extensions:
            exts = "、".join(root.text_extensions)
            _fail("extension_denied", f"当前目录只允许{verb}以下扩展名的文本文件：{exts}。")

    def _check_transfer_extension(self, root: _Root, filename: str, *, for_write: bool) -> bool:
        """Validate extension for stage_in_file / export_file / refresh_file; return True if binary."""
        if for_write:
            self._check_sync_exclusion(root, filename)
        ext = _effective_extension(filename)
        if ext in root.text_extensions:
            return False
        if root.allow_binary and ext in root.binary_extensions:
            return True
        if not for_write and ext in PERMITTED_BINARY_EXTENSIONS:
            return True
        allowed = list(root.text_extensions) + (list(root.binary_extensions) if root.allow_binary else [])
        _fail("extension_denied", f"该目录未开放 {ext or '无扩展名'} 文件传输；当前允许：{'、'.join(allowed)}。")

    def _root(self, alias: str) -> _Root:
        if not isinstance(alias, str) or alias not in self._roots:
            _fail("unknown_root", "该目录别名尚未获得访问授权。")
        root = self._roots[alias]
        checks: list[tuple[Path, tuple[int, int]]] = [(root.cache, root.cache_identity)]
        if root.local is not None and root.local_identity is not None:
            checks.insert(0, (root.local, root.local_identity))
        for path, expected in checks:
            _inspect_ancestors(path)
            try:
                info = path.lstat()
            except OSError:
                _fail("local_unavailable", "授权目录暂不可访问。")
            if not stat.S_ISDIR(info.st_mode) or _identity(info) != expected:
                _fail("boundary_changed", "授权目录已变化，需要重新核验映射。")
        return root

    def _transfer_root(self, alias: str, *, require_writable: bool = False) -> _TransferRoot:
        if not isinstance(alias, str) or alias not in self._transfer_roots:
            _fail("unknown_transfer_root", "该本地中转目录别名尚未配置授权。请调用 list_roots 查看 transfer_roots。")
        t_root = self._transfer_roots[alias]
        _inspect_ancestors(t_root.path)
        try:
            info = t_root.path.lstat()
        except OSError:
            _fail("local_unavailable", "本地中转目录暂不可访问。")
        if not stat.S_ISDIR(info.st_mode) or _identity(info) != t_root.identity:
            _fail("boundary_changed", "本地中转目录已变化，需要重新核验。")
        if require_writable and not t_root.writable:
            _fail("write_denied", "该本地中转目录未开启写入授权。")
        return t_root

    def _transfer_path(self, t_root: _TransferRoot, parts: tuple[str, ...], *, allow_missing: bool = False) -> Path:
        path = t_root.path.joinpath(*parts)
        _inspect_ancestors(path, allow_missing=allow_missing)
        try:
            resolved = path.resolve(strict=not allow_missing)
            if not resolved.is_relative_to(t_root.path):
                _fail("outside_root", "指定路径超出授权中转目录。")
        except OSError:
            _fail("local_unavailable", "指定本地中转路径暂不可访问。")
        return resolved

    def list_roots(self, *, check_client: bool = False) -> dict[str, Any]:
        """Return safe metadata about configured root aliases without exposing host paths."""
        if not isinstance(check_client, bool):
            _fail("invalid_argument", "客户端检查标志必须是布尔值。")
        entries: list[dict[str, Any]] = []
        details: list[dict[str, Any]] = []
        for alias, root in self._roots.items():
            try:
                self._root(alias)
                available = True
            except AccessError:
                available = False
            brief: dict[str, Any] = {
                "alias": alias,
                "writable": root.writable,
                "available": available,
            }
            if root.mode != "synced":
                brief["mode"] = root.mode
            if root.allow_binary:
                brief["allow_binary"] = True
            entries.append(brief)
            detail: dict[str, Any] = {
                "alias": alias,
                "mode": root.mode,
                "writable": root.writable,
                "allow_binary": root.allow_binary,
                "available": available,
                "allowed_extensions": list(root.text_extensions),
                "allowed_binary_extensions": list(root.binary_extensions) if root.allow_binary else [],
                "sync_excluded_extensions": list(root.sync_excluded_extensions),
                "description": root.description,
            }
            details.append(detail)

        transfers: list[dict[str, Any]] = []
        for t_alias, t_root in self._transfer_roots.items():
            try:
                self._transfer_root(t_alias)
                t_available = True
            except AccessError:
                t_available = False
            transfers.append({
                "alias": t_alias,
                "writable": t_root.writable,
                "available": t_available,
                "description": t_root.description,
            })

        return {
            "ok": True,
            "roots": entries,
            "root_details": details,
            "transfer_roots": transfers,
            "limits": {
                "max_read_bytes": self.max_read_bytes,
                "max_binary_bytes": self.max_binary_bytes,
                "max_entries": self.max_entries,
                "max_depth": self.max_depth,
                "allowed_extensions": list(self.allowed_extensions),
                "overwrite_supported": self._staging is not None and os.name == "nt",
            },
            "client_reachable": probe_client_endpoint(timeout=2.0) if check_client else None,
            "cloud_version_verified": False,
            "note": "仅列出已配置目录别名、模式、读写/二进制策略与体积上限；不返回本机绝对路径，未独立核验云端登录状态。",
        }

    def health_check(self, *, check_client: bool = True) -> dict[str, Any]:
        """Single-call agent readiness check across roots, staging, and local AnyShare client."""
        if not isinstance(check_client, bool):
            _fail("invalid_argument", "客户端检查标志必须是布尔值。")
        roots_info = self.list_roots(check_client=check_client)
        staging_ready = False
        if self._staging is not None:
            try:
                self._staging_directory()
                staging_ready = True
            except AccessError:
                staging_ready = False
        reachable = roots_info["client_reachable"]
        guidance: list[str] = []
        if reachable is False:
            guidance.append(
                "本机 127.0.0.1:10081 客户端接口暂不可达：已实体化的本地文件仍可正常读写，但 0 字节云端占位实体化与同步状态查询需先正常打开并登录官方北航云盘桌面客户端；请勿改用鼠标点击未授权窗口。"
            )
        else:
            guidance.append(
                "优先通过本 MCP 工具执行查找、读取、局部修订 (edit_text)、二进制中转 (stage_in_file / export_file) 与同步等待 (wait_for_sync)，无需操控鼠标。"
            )
        writable_aliases = [r["alias"] for r in roots_info["root_details"] if r["writable"] and r["available"]]
        binary_aliases = [r["alias"] for r in roots_info["root_details"] if r["writable"] and r["allow_binary"] and r["available"]]
        return {
            "ok": True,
            "healthy": all(r["available"] for r in roots_info["root_details"]) and (reachable is not False),
            "client_reachable": reachable,
            "staging_ready": staging_ready,
            "overwrite_supported": staging_ready and os.name == "nt",
            "writable_roots": writable_aliases,
            "binary_writable_roots": binary_aliases,
            "roots": roots_info["root_details"],
            "transfer_roots": roots_info["transfer_roots"],
            "limits": roots_info["limits"],
            "cloud_version_verified": False,
            "guidance": guidance,
        }

    def _path(
        self,
        root: _Root,
        parts: tuple[str, ...],
        *,
        cache: bool = False,
        allow_missing: bool = False,
    ) -> Path:
        base = root.cache if (cache or root.local is None) else root.local
        path = base.joinpath(*parts)
        _inspect_ancestors(path, allow_missing=allow_missing)
        try:
            resolved = path.resolve(strict=not allow_missing)
            if not resolved.is_relative_to(base):
                _fail("outside_root", "指定路径超出授权目录。")
        except OSError:
            _fail("local_unavailable", "指定本地路径暂不可访问。")
        return resolved

    def _scan(
        self,
        root: _Root,
        parts: tuple[str, ...],
        budget: int,
        *,
        include_details: bool = False,
    ) -> tuple[list[dict[str, Any]], bool, int]:
        if root.local is None:
            path = self._path(root, parts)
            try:
                if not path.is_dir():
                    _fail("not_directory", "指定路径不是目录。")
                before = _snapshot(path.lstat())
                names: list[str] = []
                exceeded = False
                with os.scandir(path) as entries:
                    for entry in entries:
                        if len(names) >= budget:
                            exceeded = True
                            break
                        names.append(entry.name)
                items: list[dict[str, Any]] = []
                skipped = 0
                for name in sorted(names, key=lambda value: (value.casefold(), value)):
                    if not _valid_component(name):
                        skipped += 1
                        continue
                    try:
                        child = self._path(root, (*parts, name))
                        info = child.lstat()
                        if not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode):
                            skipped += 1
                            continue
                        is_dir = stat.S_ISDIR(info.st_mode)
                        entry_dict: dict[str, Any] = {
                            "name": name,
                            "path": "/".join((*parts, name)),
                            "type": "directory" if is_dir else "file",
                            "size": None if is_dir else info.st_size,
                        }
                        if include_details:
                            entry_dict["mtime_iso"] = _mtime_iso(info.st_mtime_ns)
                            entry_dict["_mtime_ns"] = info.st_mtime_ns
                            entry_dict["extension"] = None if is_dir else _effective_extension(name)
                            entry_dict["possibly_placeholder"] = (not is_dir and info.st_size == 0)
                            entry_dict["exists_locally"] = True
                        items.append(entry_dict)
                    except AccessError as exc:
                        if exc.code in {"reparse_denied", "not_found", "local_unavailable"}:
                            skipped += 1
                        else:
                            raise
                current = self._path(root, parts)
                if _snapshot(current.lstat()) != before:
                    _fail("file_changed", "目录在读取期间发生变化，请重新查询。")
                return items, exceeded, skipped
            except OSError:
                _fail("local_unavailable", "无法读取指定的授权目录。")

        local_dir = self._path(root, parts, allow_missing=True)
        cache_dir = self._path(root, parts, cache=True, allow_missing=True)
        try:
            local_exists = local_dir.exists()
            cache_exists = cache_dir.exists()
            if not local_exists and not cache_exists:
                _fail("not_found", "指定的本地目录暂不存在。")
            local_before: tuple[int, int, int, int] | None = None
            cache_before: tuple[int, int, int, int] | None = None
            if local_exists:
                l_stat = local_dir.lstat()
                if not stat.S_ISDIR(l_stat.st_mode):
                    _fail("not_directory", "指定路径不是目录。")
                local_before = _snapshot(l_stat)
            if cache_exists:
                c_stat = cache_dir.lstat()
                if not local_exists and not stat.S_ISDIR(c_stat.st_mode):
                    _fail("not_directory", "指定路径不是目录。")
                if stat.S_ISDIR(c_stat.st_mode):
                    cache_before = _snapshot(c_stat)
                else:
                    cache_exists = False

            name_sources: dict[str, bool] = {}  # name -> from_cache_only
            exceeded = False
            if local_exists:
                with os.scandir(local_dir) as entries:
                    for entry in entries:
                        if len(name_sources) >= budget:
                            exceeded = True
                            break
                        name_sources[entry.name] = False
            if cache_exists and not exceeded:
                with os.scandir(cache_dir) as c_entries:
                    for c_entry in c_entries:
                        if c_entry.name in name_sources:
                            continue
                        try:
                            c_is_dir = c_entry.is_dir(follow_symlinks=False)
                        except OSError:
                            c_is_dir = False
                        if not c_is_dir and _effective_extension(c_entry.name) in root.sync_excluded_extensions:
                            continue
                        if len(name_sources) >= budget:
                            exceeded = True
                            break
                        name_sources[c_entry.name] = True

            items = []
            skipped = 0
            for name in sorted(name_sources, key=lambda value: (value.casefold(), value)):
                if not _valid_component(name):
                    skipped += 1
                    continue
                from_cache = name_sources[name]
                try:
                    child = self._path(root, (*parts, name), cache=from_cache)
                    info = child.lstat()
                    if not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode):
                        skipped += 1
                        continue
                    is_dir = stat.S_ISDIR(info.st_mode)
                    entry_dict = {
                        "name": name,
                        "path": "/".join((*parts, name)),
                        "type": "directory" if is_dir else "file",
                        "size": None if is_dir else info.st_size,
                        "_from_cache": from_cache,
                    }
                    if include_details:
                        entry_dict["mtime_iso"] = _mtime_iso(info.st_mtime_ns)
                        entry_dict["_mtime_ns"] = info.st_mtime_ns
                        entry_dict["extension"] = None if is_dir else _effective_extension(name)
                        entry_dict["possibly_placeholder"] = (not is_dir and info.st_size == 0)
                        entry_dict["exists_locally"] = not from_cache
                    items.append(entry_dict)
                except AccessError as exc:
                    if exc.code in {"reparse_denied", "not_found", "local_unavailable"}:
                        skipped += 1
                    else:
                        raise
            if local_before is not None:
                cur_local = self._path(root, parts)
                if _snapshot(cur_local.lstat()) != local_before:
                    _fail("file_changed", "目录在读取期间发生变化，请重新查询。")
            if cache_before is not None:
                cur_cache = self._path(root, parts, cache=True)
                if _snapshot(cur_cache.lstat()) != cache_before:
                    _fail("file_changed", "目录在读取期间发生变化，请重新查询。")
            return items, exceeded, skipped
        except OSError:
            _fail("local_unavailable", "无法读取指定的授权目录。")

    def list_directory(
        self,
        root: str,
        path: str = ".",
        offset: int = 0,
        limit: int = 50,
        *,
        sort_by: str = "name",
        include_details: bool = False,
    ) -> dict[str, Any]:
        binding = self._root(root)
        parts = _relative_parts(path)
        if not _integer(offset, 0, self.max_entries) or not _integer(limit, 1, 10000):
            _fail("invalid_argument", "分页参数需要有效的非负偏移和正数上限。")
        if sort_by not in {"name", "size", "mtime"} or not isinstance(include_details, bool):
            _fail("invalid_argument", "排序方式必须是 name、size 或 mtime，详情标志必须是布尔值。")
        need_meta = include_details or sort_by in {"size", "mtime"}
        items, exceeded, skipped = self._scan(binding, parts, self.max_entries, include_details=need_meta)
        if sort_by == "size":
            items.sort(
                key=lambda x: (
                    0 if x["type"] == "file" else 1,
                    -(x["size"] or 0),
                    x["name"].casefold(),
                    x["name"],
                )
            )
        elif sort_by == "mtime":
            items.sort(key=lambda x: (-int(x.get("_mtime_ns", 0)), x["name"].casefold(), x["name"]))
        for item in items:
            item.pop("_mtime_ns", None)
            item.pop("_from_cache", None)
            if not include_details:
                for extra_key in ("mtime_iso", "extension", "possibly_placeholder", "exists_locally"):
                    item.pop(extra_key, None)
        count = min(limit, self.max_entries)
        page = items[offset:offset + count]
        next_cursor = offset + len(page) if offset + len(page) < len(items) else None
        return {
            "ok": True,
            "root": root,
            "path": "/".join(parts) or ".",
            "items": page,
            "next_cursor": next_cursor,
            "truncated": exceeded or next_cursor is not None,
            "scan_truncated": exceeded,
            "skipped_entries": skipped,
            "note": "分页基于当前目录快照；目录变化后应从头查询。",
        }

    def directory_tree(
        self,
        root: str,
        path: str = ".",
        depth: int = 3,
        exclude_patterns: list[str] | None = None,
    ) -> dict[str, Any]:
        """Return a bounded recursive JSON tree structure of an authorized root/subpath."""
        binding = self._root(root)
        base_parts = _relative_parts(path)
        max_allowed_depth = max(1, self.max_depth) if self.max_depth > 0 else 1
        if not _integer(depth, 1, 32):
            _fail("invalid_argument", "目录树深度需要 1 到 32 之间的正整数。")
        effective_depth = min(depth, max_allowed_depth)
        excludes = _normalize_patterns(exclude_patterns)
        budget = self.max_entries
        truncated = depth > effective_depth
        skipped = 0

        def walk(current_parts: tuple[str, ...], level: int) -> list[dict[str, Any]]:
            nonlocal budget, truncated, skipped
            if budget <= 0:
                truncated = True
                return []
            items, exceeded, ignored = self._scan(binding, current_parts, budget)
            budget -= len(items) + ignored
            skipped += ignored
            truncated |= exceeded
            nodes: list[dict[str, Any]] = []
            for item in items:
                rel_from_start = (
                    "/".join(item["path"].split("/")[len(base_parts):])
                    if base_parts
                    else item["path"]
                )
                if _matches_exclude(item["name"], rel_from_start, excludes):
                    continue
                node: dict[str, Any] = {
                    "name": item["name"],
                    "path": item["path"],
                    "type": item["type"],
                }
                if item["type"] == "file":
                    node["size"] = item["size"]
                else:
                    if level < effective_depth:
                        if budget > 0:
                            node["children"] = walk(tuple(item["path"].split("/")), level + 1)
                        else:
                            truncated = True
                    else:
                        truncated = True
                nodes.append(node)
            return nodes

        tree = walk(base_parts, 1)
        return {
            "ok": True,
            "root": root,
            "path": "/".join(base_parts) or ".",
            "depth": effective_depth,
            "tree": tree,
            "truncated": truncated,
            "skipped_entries": skipped,
            "scanned_entries": self.max_entries - budget,
        }

    def search_files(
        self,
        root: str,
        query: str,
        path: str = ".",
        limit: int = 50,
        *,
        extensions: list[str] | None = None,
        exclude_patterns: list[str] | None = None,
        content_query: str | None = None,
    ) -> dict[str, Any]:
        binding = self._root(root)
        parts = _relative_parts(path)
        if (
            not isinstance(query, str)
            or not query.strip()
            or len(query) > 256
            or any(ord(c) < 32 for c in query)
            or not _integer(limit, 1, 10000)
        ):
            _fail("invalid_argument", "文件名查询及结果上限无效。")
        if content_query is not None and (
            not isinstance(content_query, str)
            or not content_query.strip()
            or len(content_query) > 256
            or any(ord(c) < 32 and c not in "\t" for c in content_query)
        ):
            _fail("invalid_argument", "正文检索词必须是有效的非空短字符串。")
        ext_filter: set[str] | None = None
        if extensions is not None:
            if not isinstance(extensions, list) or not 1 <= len(extensions) <= 64:
                _fail("invalid_argument", "扩展名过滤列表无效。")
            ext_filter = set()
            for ext_item in extensions:
                if not isinstance(ext_item, str) or not ext_item.startswith("."):
                    _fail("invalid_argument", "过滤扩展名须以点号开头（如 .md）。")
                ext_filter.add(ext_item.strip().casefold())
        excludes = _normalize_patterns(exclude_patterns)

        pending = deque([(parts, 0)])
        results: list[dict[str, Any]] = []
        budget = self.max_entries
        truncated = False
        skipped = 0
        content_skipped = 0
        needle = query.strip().casefold()
        is_glob = "*" in needle or "?" in needle
        content_needle = content_query.casefold() if content_query is not None else None

        while pending and budget > 0:
            current, depth = pending.popleft()
            items, exceeded, ignored = self._scan(binding, current, budget)
            budget -= len(items) + ignored
            skipped += ignored
            truncated |= exceeded
            for item in items:
                rel_from_start = (
                    "/".join(item["path"].split("/")[len(parts):])
                    if parts
                    else item["path"]
                )
                if _matches_exclude(item["name"], rel_from_start, excludes):
                    continue
                if item["type"] == "directory":
                    if depth < self.max_depth:
                        pending.append((tuple(item["path"].split("/")), depth + 1))
                    else:
                        truncated = True
                    continue

                name_cf = item["name"].casefold()
                name_matched = (
                    (fnmatchcase(name_cf, needle) or fnmatchcase(rel_from_start.casefold(), needle))
                    if is_glob
                    else (needle in name_cf)
                )
                if not name_matched:
                    continue
                if ext_filter is not None and _effective_extension(item["name"]) not in ext_filter:
                    continue

                matched_entry = dict(item)
                from_cache = bool(matched_entry.pop("_from_cache", False))
                matched_entry.pop("_mtime_ns", None)
                if content_needle is not None:
                    ext = _effective_extension(item["name"])
                    size = item["size"] or 0
                    file_parts = tuple(item["path"].split("/"))
                    read_from_cache = binding.local is None or from_cache
                    if not read_from_cache and size == 0:
                        try:
                            c_cand = self._path(binding, file_parts, cache=True, allow_missing=True)
                            if c_cand.exists():
                                c_info = c_cand.lstat()
                                if stat.S_ISREG(c_info.st_mode) and c_info.st_size > 0:
                                    size = c_info.st_size
                                    read_from_cache = True
                        except (OSError, AccessError):
                            pass
                    if ext not in binding.text_extensions or size == 0 or size > self.max_read_bytes:
                        content_skipped += 1
                        continue
                    try:
                        raw, _, raw_trunc = self._read_stable(
                            binding,
                            file_parts,
                            self.max_read_bytes,
                            cache=read_from_cache,
                        )
                        text_body, _ = self._decode_text(raw, raw_trunc)
                    except AccessError:
                        content_skipped += 1
                        continue
                    snippets: list[dict[str, Any]] = []
                    for line_no, line_str in enumerate(text_body.splitlines(), 1):
                        if content_needle in line_str.casefold():
                            snippets.append({
                                "line": line_no,
                                "snippet": line_str[:160],
                            })
                            if len(snippets) >= 3:
                                break
                    if not snippets:
                        continue
                    matched_entry["matches"] = snippets

                if len(results) < min(limit, self.max_entries):
                    results.append(matched_entry)
                else:
                    truncated = True

        truncated |= bool(pending)
        results.sort(key=lambda item: (item["path"].casefold(), item["path"]))
        response: dict[str, Any] = {
            "ok": True,
            "root": root,
            "path": "/".join(parts) or ".",
            "query": query,
            "items": results,
            "truncated": truncated,
            "skipped_entries": skipped,
            "search_kind": "filename_and_content" if content_needle is not None else "filename",
            "scanned_entries": self.max_entries - budget,
        }
        if content_needle is not None:
            response["content_query"] = content_query
            response["content_skipped_files"] = content_skipped
        return response

    def _native(self, method: str, relpath: str, *, timeout: float = 3.0) -> Any:
        if method == "GetInfoByPath":
            route, payload = "/cache?method=GetInfoByPath", {"relPath": [relpath]}
        elif method == "RequestDownloadFile":
            route, payload = "/sync?method=RequestDownloadFile", {"relPath": relpath}
        else:
            _fail("method_denied", "不允许调用其他客户端方法。")
        request = Request(
            CLIENT_URL + route,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as response:
                if response.status != 200:
                    _fail("client_response", "本机客户端未接受指定请求。")
                data = response.read(65537)
                if len(data) > 65536:
                    _fail("client_response", "本机客户端元数据超过允许大小。")
                if method == "RequestDownloadFile":
                    return None
                return json.loads(data.decode("utf-8"))
        except HTTPError as exc:
            if 300 <= exc.code < 400:
                _fail("client_redirect_denied", "本机客户端跳转被拒绝。")
            _fail("client_http_error", "本机客户端返回请求错误。")
        except (URLError, TimeoutError, OSError):
            _fail("client_unavailable", "本机客户端暂不可访问。")
        except (ValueError, UnicodeError):
            _fail("client_response", "本机客户端返回了无效元数据。")

    def _read_docid(self, local: Path) -> str | None:
        """Read only the targeted file's known ADS, never a credential stream."""
        if os.name != "nt":
            return None
        try:
            with open(str(local) + ":docId", "rb") as stream:
                data = stream.read(4097)
        except FileNotFoundError:
            return None
        except OSError:
            _fail("metadata_mismatch", "无法核验指定文件的同步标识。")
        if len(data) > 4096:
            _fail("metadata_mismatch", "文件同步标识无效。")
        try:
            docid = data.decode("utf-16-le").lstrip("\ufeff").strip("\0\r\n ")
        except UnicodeError:
            _fail("metadata_mismatch", "文件同步标识无效。")
        if not _valid_docid(docid):
            _fail("metadata_mismatch", "文件同步标识无效。")
        return docid

    def _metadata(
        self,
        root: _Root,
        parts: tuple[str, ...],
        anchor: Path | None,
        *,
        timeout: float = 3.0,
        allow_dir: bool = False,
    ) -> dict[str, Any] | None:
        relpath = root.cache_rel + "\\" + "\\".join(parts)
        payload = self._native("GetInfoByPath", relpath, timeout=timeout)
        if not isinstance(payload, dict) or not isinstance(payload.get("cacheInfo"), list):
            _fail("client_response", "本机客户端元数据格式无效。")
        entries = payload["cacheInfo"]
        if not entries:
            return None
        if len(entries) != 1 or not isinstance(entries[0], dict):
            _fail("metadata_mismatch", "客户端没有返回唯一的对应文件。")
        meta = entries[0]
        docid = meta.get("docid")
        if docid is None or docid == "":
            return None
        is_dir = meta.get("isDir")
        valid_type = (isinstance(is_dir, bool) if allow_dir else (is_dir is False))
        valid_size = (
            _integer(meta.get("size"), -1, 2**63 - 1)
            if is_dir is True
            else _integer(meta.get("size"), 0, 2**63 - 1)
        )
        if (
            not _valid_docid(docid)
            or not docid.startswith(root.docid + "/")
            or meta.get("name") != parts[-1]
            or not valid_type
            or not valid_size
        ):
            _fail("metadata_mismatch", "客户端元数据与授权文件不匹配。")
        if anchor is not None and anchor.exists():
            ads = self._read_docid(anchor)
            if ads is not None and ads != docid:
                _fail("metadata_mismatch", "本地文件和客户端的同步标识不一致。")
        self._path(root, parts, allow_missing=True)
        return meta

    def _read_stable(
        self,
        root: _Root,
        parts: tuple[str, ...],
        max_bytes: int,
        *,
        cache: bool,
        expected_size: int | None = None,
    ) -> tuple[bytes, int, bool]:
        path = self._path(root, parts, cache=cache)
        try:
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode):
                _fail("not_file", "指定路径不是普通文件。")
            if expected_size is not None and before.st_size != expected_size:
                _fail("size_mismatch", "同步实体大小尚未与客户端元数据一致。")
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if _snapshot(opened) != _snapshot(before) or _is_reparse(opened):
                    _fail("file_changed", "文件在读取期间发生变化，请重试。")
                data = stream.read(max_bytes)
                after = os.fstat(stream.fileno())
            current = self._path(root, parts, cache=cache).lstat()
            if _snapshot(before) != _snapshot(after) or _snapshot(after) != _snapshot(current):
                _fail("file_changed", "文件在读取期间发生变化，请重试。")
            return data, before.st_size, len(data) < before.st_size
        except OSError:
            _fail("local_unavailable", "文件实体暂不可读取。")

    def _stream_hash_path(self, path: Path, parent_check: Any, max_bytes: int) -> tuple[int, str]:
        """Compute SHA-256 of an arbitrary file in fixed chunks while verifying snapshot stability."""
        try:
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode):
                _fail("not_file", "指定路径不是普通文件。")
            if before.st_size > max_bytes:
                _fail("size_limit", "文件大小超过允许校验上限。")
            digest = hashlib.sha256()
            total = 0
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if _snapshot(opened) != _snapshot(before) or _is_reparse(opened):
                    _fail("file_changed", "文件在摘要核验期间变化，请重试。")
                while True:
                    chunk = stream.read(STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    digest.update(chunk)
                    total += len(chunk)
                    if total > max_bytes:
                        _fail("size_limit", "文件大小超过允许校验上限。")
                after = os.fstat(stream.fileno())
            rechecked = parent_check()
            current = rechecked.lstat()
            if (
                total != before.st_size
                or _snapshot(before) != _snapshot(after)
                or _snapshot(after) != _snapshot(current)
            ):
                _fail("file_changed", "文件在摘要核验期间变化，请重试。")
            return total, digest.hexdigest()
        except OSError:
            _fail("local_unavailable", "无法稳定读取指定文件实体。")

    @staticmethod
    def _decode_text(data: bytes, truncated: bool) -> tuple[str, str]:
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        try:
            decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
            text = decoder.decode(data, final=not truncated)
        except UnicodeError:
            _fail("unsupported_encoding", "文件不是有效的 UTF-8 或带 BOM 的 UTF-16 文本。")
        if any(ord(char) < 32 and char not in "\t\r\n" for char in text):
            _fail("binary_denied", "指定文件包含二进制或不允许的控制字符。")
        return text, "utf-16" if encoding == "utf-16" else "utf-8"

    def _hydrate_to_cache(
        self,
        root_alias: str,
        binding: _Root,
        parts: tuple[str, ...],
        anchor: Path | None,
        *,
        size_cap: int,
    ) -> tuple[str, int]:
        """Ensure a 0-byte placeholder or unmaterialized cache_only file is hydrated in cache."""
        meta = self._metadata(binding, parts, anchor)
        if meta is None:
            if anchor is None or not anchor.exists():
                _fail("not_found", "指定的本地或客户端缓存文件暂不存在。")
            _fail("empty_or_pending", "文件为空或尚未实体化，客户端元数据暂未追平。")
        expected_size = meta["size"]
        if expected_size == 0:
            return "verified_empty", 0
        cache = self._path(binding, parts, cache=True, allow_missing=True)
        try:
            cache_size = cache.lstat().st_size if cache.exists() else 0
        except OSError:
            _fail("local_unavailable", "指定同步实体暂不可访问。")
        if cache_size not in {0, expected_size}:
            _fail("size_mismatch", "已有同步实体大小与客户端元数据不一致。")
        if cache_size == expected_size:
            source = "cache"
        else:
            if expected_size > size_cap:
                _fail("hydration_limit", "待下载文件超过自动实体化上限，请在客户端单独处理。")
            deadline = time.monotonic() + HYDRATION_TIMEOUT_SECONDS
            relpath = binding.cache_rel + "\\" + "\\".join(parts)
            self._native("RequestDownloadFile", relpath, timeout=min(3.0, HYDRATION_TIMEOUT_SECONDS))
            while True:
                self._root(root_alias)
                cache = self._path(binding, parts, cache=True, allow_missing=True)
                try:
                    info = cache.lstat()
                except FileNotFoundError:
                    info = None
                except OSError:
                    _fail("local_unavailable", "同步实体暂不可访问。")
                if info is not None and info.st_size == expected_size:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _fail("hydration_pending", "下载请求已受理，但文件实体尚未完成。")
                time.sleep(min(POLL_INTERVAL_SECONDS, remaining))
            source = "hydrated_cache"
        latest = self._metadata(binding, parts, anchor)
        if latest is None or latest.get("docid") != meta["docid"] or latest.get("size") != expected_size:
            _fail("metadata_changed", "同步元数据在读取前发生变化，请重试。")
        return source, expected_size

    @staticmethod
    def _slice_lines(
        text: str,
        *,
        start_line: int | None,
        end_line: int | None,
        head_lines: int | None,
        tail_lines: int | None,
    ) -> tuple[str, dict[str, Any] | None]:
        modes = sum((
            start_line is not None or end_line is not None,
            head_lines is not None,
            tail_lines is not None,
        ))
        if modes == 0:
            return text, None
        if modes > 1:
            _fail("invalid_argument", "行范围 (start_line/end_line)、head_lines 与 tail_lines 不能同时指定。")
        lines = text.splitlines(keepends=True)
        total = len(lines)
        if head_lines is not None:
            if not _integer(head_lines, 0, 100000):
                _fail("invalid_argument", "head_lines 需要非负整数。")
            picked = lines[:head_lines]
            line_range = [1, len(picked)] if picked else [0, 0]
        elif tail_lines is not None:
            if not _integer(tail_lines, 0, 100000):
                _fail("invalid_argument", "tail_lines 需要非负整数。")
            picked = lines[total - tail_lines:] if tail_lines > 0 else []
            start_idx = (total - len(picked) + 1) if picked else 0
            line_range = [start_idx, total] if picked else [0, 0]
        else:
            s_line = 1 if start_line is None else start_line
            e_line = total if end_line is None else end_line
            if not _integer(s_line, 1, 1000000) or not _integer(e_line, 0, 1000000) or (end_line is not None and e_line < s_line):
                _fail("invalid_argument", "start_line 与 end_line 行号范围无效。")
            picked = lines[s_line - 1:e_line]
            line_range = [s_line, s_line + len(picked) - 1] if picked else [0, 0]
        return "".join(picked), {
            "line_sliced": True,
            "total_lines": total,
            "returned_line_range": line_range,
        }

    def read_text(
        self,
        root: str,
        path: str,
        max_bytes: int | None = None,
        *,
        start_line: int | None = None,
        end_line: int | None = None,
        head_lines: int | None = None,
        tail_lines: int | None = None,
    ) -> dict[str, Any]:
        binding = self._root(root)
        parts = _relative_parts(path, allow_root=False)
        self._check_extension(binding, parts[-1], verb="读取")
        if max_bytes is not None and not _integer(max_bytes, 1, 1048576):
            _fail("invalid_argument", "读取字节上限无效。")
        # Validate line slicing arguments upfront before touching files or network.
        self._slice_lines("", start_line=start_line, end_line=end_line, head_lines=head_lines, tail_lines=tail_lines)
        cap = min(max_bytes or self.max_read_bytes, self.max_read_bytes)

        primary = self._path(binding, parts, allow_missing=True)
        local_info: os.stat_result | None = None
        anchor_for_meta: Path | None = None
        if primary.exists():
            try:
                local_info = primary.lstat()
            except OSError:
                _fail("local_unavailable", "指定本地文件暂不可访问。")
            if not stat.S_ISREG(local_info.st_mode):
                _fail("not_file", "指定路径不是普通文件。")
            anchor_for_meta = primary
        elif binding.local is not None:
            cache_cand = self._path(binding, parts, cache=True, allow_missing=True)
            if not cache_cand.exists():
                _fail("not_found", "指定的本地文件或目录暂不存在。")
            try:
                c_stat = cache_cand.lstat()
            except OSError:
                _fail("local_unavailable", "指定缓存文件暂不可访问。")
            if not stat.S_ISREG(c_stat.st_mode):
                _fail("not_file", "指定路径不是普通文件。")
            anchor_for_meta = cache_cand

        source = "cache" if binding.local is None else "local"
        cached = binding.local is None
        expected_size: int | None = None
        status = "read"

        if local_info is None or local_info.st_size == 0:
            hydrated_source, expected_size = self._hydrate_to_cache(
                root,
                binding,
                parts,
                anchor_for_meta,
                size_cap=self.max_read_bytes,
            )
            if hydrated_source == "verified_empty":
                status = "verified_empty"
                if local_info is None:
                    return {
                        "ok": True,
                        "root": root,
                        "path": "/".join(parts),
                        "status": "verified_empty",
                        "source": "cache",
                        "text": "",
                        "encoding": "utf-8",
                        "size": 0,
                        "bytes_read": 0,
                        "truncated": False,
                        "sha256": hashlib.sha256(b"").hexdigest(),
                        "cloud_version_verified": False,
                        "note": "客户端元数据确认该云端文件为 0 字节空文件。",
                    }
            else:
                source = hydrated_source
                cached = True

        data, size, byte_truncated = self._read_stable(
            binding, parts, cap, cache=cached, expected_size=expected_size
        )
        full_text, encoding = self._decode_text(data, byte_truncated)
        full_sha256 = None if byte_truncated else hashlib.sha256(data).hexdigest()
        sliced_text, slice_meta = self._slice_lines(
            full_text,
            start_line=start_line,
            end_line=end_line,
            head_lines=head_lines,
            tail_lines=tail_lines,
        )
        result: dict[str, Any] = {
            "ok": True,
            "root": root,
            "path": "/".join(parts),
            "status": status,
            "source": source,
            "text": sliced_text,
            "encoding": encoding,
            "size": size,
            "bytes_read": len(data),
            "truncated": byte_truncated,
            "sha256": full_sha256,
            "cloud_version_verified": False,
            "note": "读取的是已校验的本机实体；未独立核验最新云端版本或同步任务完成状态。",
        }
        if slice_meta is not None:
            result.update(slice_meta)
        return result

    def read_multiple_files(
        self,
        root: str,
        paths: list[str],
        max_bytes_per_file: int | None = None,
    ) -> dict[str, Any]:
        """Batch-read up to 10 permitted text files in one call with per-file error isolation."""
        self._root(root)
        if not isinstance(paths, list) or not 1 <= len(paths) <= 10:
            _fail("invalid_argument", "批量读取每次需要 1 到 10 个文件路径。")
        if max_bytes_per_file is not None and not _integer(max_bytes_per_file, 1, 1048576):
            _fail("invalid_argument", "单文件读取字节上限无效。")
        results: list[dict[str, Any]] = []
        succeeded = 0
        for item_path in paths:
            if not isinstance(item_path, str):
                results.append({"path": str(item_path), "ok": False, "error": "invalid_path", "message": "路径必须是字符串。"})
                continue
            try:
                got = self.read_text(root, item_path, max_bytes=max_bytes_per_file)
                results.append(got)
                succeeded += 1
            except AccessError as exc:
                results.append({
                    "ok": False,
                    "root": root,
                    "path": item_path,
                    "error": exc.code,
                    "message": exc.message,
                })
        return {
            "ok": True,
            "root": root,
            "results": results,
            "succeeded_count": succeeded,
            "failed_count": len(results) - succeeded,
        }

    def get_file_info(
        self,
        root: str,
        path: str,
        *,
        compute_sha256: bool = True,
        query_client: bool = True,
    ) -> dict[str, Any]:
        """Inspect detailed metadata of any file or directory (including binary files) without reading contents into prompt."""
        binding = self._root(root)
        parts = _relative_parts(path, allow_root=True)
        if not isinstance(compute_sha256, bool) or not isinstance(query_client, bool):
            _fail("invalid_argument", "compute_sha256 与 query_client 必须是布尔值。")
        if not parts:
            info = binding.primary.lstat()
            return {
                "ok": True,
                "root": root,
                "path": ".",
                "name": alias_or_root_name(root),
                "type": "directory",
                "root_mode": binding.mode,
                "writable": binding.writable,
                "allow_binary": binding.allow_binary,
                "mtime_iso": _mtime_iso(info.st_mtime_ns),
            }

        target = self._path(binding, parts, allow_missing=True)
        exists_locally = target.exists()
        info_stat: os.stat_result | None = None
        cache_target: Path | None = None
        cache_stat: os.stat_result | None = None
        if exists_locally:
            try:
                info_stat = target.lstat()
            except OSError:
                _fail("local_unavailable", "无法读取目标文件属性。")
            if not stat.S_ISREG(info_stat.st_mode) and not stat.S_ISDIR(info_stat.st_mode):
                _fail("not_file", "目标不是普通文件或目录。")
        if binding.local is not None:
            cache_target = self._path(binding, parts, cache=True, allow_missing=True)
            if cache_target.exists():
                try:
                    cache_stat = cache_target.lstat()
                except OSError:
                    cache_stat = None

        meta: dict[str, Any] | None = None
        client_queried = False
        anchor = target if exists_locally else (cache_target if cache_stat is not None else None)
        if query_client:
            try:
                meta = self._metadata(binding, parts, anchor, allow_dir=True)
                client_queried = True
            except AccessError as exc:
                if exc.code not in {"client_unavailable", "client_http_error", "client_response"}:
                    raise

        if not exists_locally and cache_stat is None and meta is None:
            _fail("not_found", "指定的本地或客户端缓存条目暂不存在。")

        ref_stat = info_stat if info_stat is not None else cache_stat
        is_dir = (stat.S_ISDIR(ref_stat.st_mode) if ref_stat is not None else bool(meta and meta.get("isDir")))
        ext = None if is_dir else _effective_extension(parts[-1])
        local_size = (None if is_dir else info_stat.st_size) if info_stat is not None else None
        remote_size = (None if is_dir else meta.get("size")) if meta is not None else None
        state = meta.get("state") if meta is not None and _integer(meta.get("state"), 0, 4) else None
        is_placeholder = bool(not is_dir and (local_size in {0, None}) and isinstance(remote_size, int) and remote_size > 0)
        has_ads = bool(
            not is_dir
            and anchor is not None
            and self._read_docid(anchor) is not None
        )

        sha256: str | None = None
        hash_cap = self.max_binary_bytes if binding.allow_binary else self.max_read_bytes
        if compute_sha256 and not is_dir:
            if info_stat is not None and not is_placeholder and info_stat.st_size <= hash_cap:
                _, sha256 = self._stream_hash_path(
                    target,
                    lambda: self._path(binding, parts),
                    hash_cap,
                )
            elif (
                cache_target is not None
                and cache_stat is not None
                and stat.S_ISREG(cache_stat.st_mode)
                and meta is not None
                and cache_stat.st_size == remote_size
                and cache_stat.st_size <= hash_cap
            ):
                _, sha256 = self._stream_hash_path(
                    cache_target,
                    lambda: self._path(binding, parts, cache=True),
                    hash_cap,
                )

        mtime_ref = info_stat if info_stat is not None else cache_stat
        return {
            "ok": True,
            "root": root,
            "root_mode": binding.mode,
            "path": "/".join(parts),
            "name": parts[-1],
            "type": "directory" if is_dir else "file",
            "exists_locally": exists_locally,
            "extension": ext,
            "size": local_size if local_size is not None else (None if is_dir or cache_stat is None else cache_stat.st_size),
            "mtime_iso": _mtime_iso(mtime_ref.st_mtime_ns) if mtime_ref is not None else None,
            "sha256": sha256,
            "has_docid_ads": has_ads,
            "text_readable": bool(ext in binding.text_extensions) if ext is not None else False,
            "binary_transferable": bool(binding.allow_binary and ext in binding.binary_extensions) if ext is not None else False,
            "sync_excluded": bool(ext in binding.sync_excluded_extensions) if ext is not None else False,
            "client_queried": client_queried,
            "metadata_available": meta is not None,
            "remote_size": remote_size,
            "client_state": state,
            "client_state_name": _CLIENT_STATES.get(state),
            "is_placeholder": is_placeholder,
            "cloud_version_verified": False,
        }

    def _file_status(
        self,
        root: _Root,
        parts: tuple[str, ...],
        *,
        cache: bool = False,
        hash_content: bool = True,
    ) -> dict[str, Any]:
        allow_missing = cache or root.local is None
        path = self._path(root, parts, cache=cache, allow_missing=allow_missing)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if allow_missing:
                return {"exists": False, "size": None, "sha256": None}
            _fail("not_found", "指定的本地文件暂不存在。")
        except OSError:
            _fail("local_unavailable", "指定文件状态暂不可访问。")
        if not stat.S_ISREG(info.st_mode):
            _fail("not_file", "指定路径不是普通文件。")
        digest = None
        hash_cap = self.max_binary_bytes if root.allow_binary else self.max_read_bytes
        if hash_content and info.st_size <= hash_cap:
            if info.st_size <= self.max_read_bytes:
                data, size, truncated = self._read_stable(root, parts, self.max_read_bytes, cache=cache)
                if truncated or size != info.st_size:
                    _fail("file_changed", "文件在状态核验期间变化，请重试。")
                digest = hashlib.sha256(data).hexdigest()
            else:
                _, digest = self._stream_hash_path(
                    path,
                    lambda: self._path(root, parts, cache=cache),
                    hash_cap,
                )
        else:
            current = self._path(root, parts, cache=cache).lstat()
            if _snapshot(current) != _snapshot(info):
                _fail("file_changed", "文件在状态核验期间变化，请重试。")
        return {"exists": True, "size": info.st_size, "sha256": digest}

    def sync_status(self, root: str, path: str) -> dict[str, Any]:
        """Targeted desktop-client observation, never independent cloud proof."""
        binding = self._root(root)
        parts = _relative_parts(path, allow_root=False)
        if binding.local is None:
            cache_path = self._path(binding, parts, cache=True, allow_missing=True)
            meta = self._metadata(binding, parts, cache_path if cache_path.exists() else None)
            cache = self._file_status(binding, parts, cache=True, hash_content=meta is not None)
            if not cache["exists"] and meta is None:
                _fail("not_found", "指定的缓存文件暂不存在。")
            state = meta.get("state") if meta else None
            if not _integer(state, 0, 4):
                state = None
            match = None
            if meta is not None and cache["exists"] and cache["sha256"] is not None:
                match = cache["size"] == meta["size"]
            return {
                "ok": True,
                "root": root,
                "mode": "cache_only",
                "path": "/".join(parts),
                "status": "client_observed" if meta is not None else "metadata_pending",
                "local_size": cache["size"],
                "local_sha256": cache["sha256"] if meta is not None else None,
                "metadata_available": meta is not None,
                "docid_validated": meta is not None,
                "remote_size": meta["size"] if meta is not None else None,
                "client_state": state,
                "client_state_name": _CLIENT_STATES.get(state),
                "cache_exists": cache["exists"],
                "cache_size": cache["size"],
                "cache_sha256": cache["sha256"] if meta is not None else None,
                "cache_content_matches_local": match,
                "cloud_version_verified": False,
                "note": "cache_only 目录直接核验客户端缓存实体与客户端元数据；未独立登录远端服务端核验。",
            }

        local_path = self._path(binding, parts, allow_missing=True)
        if local_path.exists():
            local = self._file_status(binding, parts)
            anchor: Path | None = local_path
        else:
            cache_probe = self._path(binding, parts, cache=True, allow_missing=True)
            if not cache_probe.exists():
                _fail("not_found", "指定的本地文件暂不存在。")
            local = {"exists": False, "size": None, "sha256": None}
            anchor = cache_probe
        meta = self._metadata(binding, parts, anchor)
        cache = self._file_status(binding, parts, cache=True, hash_content=meta is not None)
        state = meta.get("state") if meta else None
        if not _integer(state, 0, 4):
            state = None
        match = None
        if meta is not None and local["sha256"] is not None and cache["sha256"] is not None:
            match = local["size"] == cache["size"] and local["sha256"] == cache["sha256"]
        return {
            "ok": True,
            "root": root,
            "path": "/".join(parts),
            "status": "client_observed" if meta is not None else "metadata_pending",
            "local_size": local["size"],
            "local_sha256": local["sha256"],
            "metadata_available": meta is not None,
            "docid_validated": meta is not None,
            "remote_size": meta["size"] if meta is not None else None,
            "client_state": state,
            "client_state_name": _CLIENT_STATES.get(state),
            "cache_exists": cache["exists"],
            "cache_size": cache["size"],
            "cache_sha256": cache["sha256"] if meta is not None else None,
            "cache_content_matches_local": match,
            "cloud_version_verified": False,
            "note": "状态和远端大小来自本机客户端缓存；摘要只验证本机实体，未独立核验云端版本。",
        }

    def wait_for_sync(self, root: str, path: str, timeout_seconds: int = 20) -> dict[str, Any]:
        """Bounded wait for desktop client sync to reach Latest + matching local/cache SHA-256."""
        binding = self._root(root)
        parts = _relative_parts(path, allow_root=False)
        if not _integer(timeout_seconds, 1, 60):
            _fail("invalid_argument", "等待同步超时时间必须在 1 到 60 秒之间。")
        ext = _effective_extension(parts[-1])
        if ext in binding.sync_excluded_extensions:
            self._check_sync_exclusion(binding, parts[-1])
        deadline = time.monotonic() + timeout_seconds
        transient_retries = 0
        last_status: dict[str, Any] = {}
        while True:
            self._root(root)
            try:
                last_status = self.sync_status(root, path)
                if last_status.get("client_state") == 3 and last_status.get("cache_content_matches_local") is True:
                    result = dict(last_status)
                    result.update({
                        "synced": True,
                        "timed_out": False,
                        "transient_retries": transient_retries,
                    })
                    return result
            except AccessError as exc:
                if exc.code != "file_changed":
                    raise
                transient_retries += 1
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.5, remaining))

        result = dict(last_status) if last_status else {
            "ok": True,
            "root": root,
            "path": "/".join(parts),
            "status": "snapshot_busy",
            "cloud_version_verified": False,
        }
        result.update({
            "synced": False,
            "timed_out": True,
            "transient_retries": transient_retries,
            "note": "在设定等待窗口内尚未观测到客户端 Latest 且缓存一致；本地文件保留未动，可稍后重试 sync_status。",
        })
        return result

    def refresh_file(self, root: str, path: str) -> dict[str, Any]:
        """Ask the desktop client to download/refresh one permitted file into cache."""
        binding = self._root(root)
        parts = _relative_parts(path, allow_root=False)
        is_binary = self._check_transfer_extension(binding, parts[-1], for_write=False)
        cap = self.max_binary_bytes if (is_binary and binding.allow_binary) else self.max_read_bytes
        if is_binary and not binding.allow_binary:
            self._check_extension(binding, parts[-1], verb="刷新")

        primary = self._path(binding, parts, allow_missing=(binding.local is None))
        local_status = self._file_status(binding, parts)
        meta = self._metadata(binding, parts, primary if primary.exists() else None)
        if meta is None:
            _fail("metadata_pending", "客户端尚未提供对应文件元数据，未请求下载。")
        if meta["size"] > cap:
            _fail("hydration_limit", "文件超过定向刷新上限，请在客户端单独处理。")
        cache_status = self._file_status(binding, parts, cache=True)
        state = meta.get("state")
        if local_status["exists"] and local_status["size"] not in {None, 0}:
            if (
                state == 4
                or meta["size"] != local_status["size"]
                or (
                    cache_status["size"] not in {None, 0}
                    and (
                        cache_status["size"] != local_status["size"]
                        or cache_status["sha256"] != local_status["sha256"]
                    )
                )
            ):
                _fail("sync_conflict", "本地实体与客户端或缓存版本存在差异，未请求下载以保全本地修改。")
            if not _integer(state, 1, 3):
                _fail("sync_conflict", "本地实体的同步状态尚不明确，未请求下载。")
            if (
                state == 3
                and local_status["sha256"] is not None
                and cache_status["sha256"] == local_status["sha256"]
            ):
                result = self.sync_status(root, path)
                if result["client_state"] == 3 and result["cache_content_matches_local"] is True:
                    result.update({
                        "status": "already_current",
                        "request_accepted": False,
                        "note": "客户端 Latest 状态及本地与缓存一致已核验，无需下载；未独立核验云端版本。",
                    })
                    return result
        expected_id = meta["docid"]
        relpath = binding.cache_rel + "\\" + "\\".join(parts)
        deadline = time.monotonic() + HYDRATION_TIMEOUT_SECONDS
        self._native("RequestDownloadFile", relpath, timeout=min(3.0, HYDRATION_TIMEOUT_SECONDS))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _fail("refresh_pending", "定向下载请求已受理，客户端最新状态或实体尚未完成。")
            self._root(root)
            anchor = self._path(binding, parts, allow_missing=(binding.local is None))
            current_meta = self._metadata(
                binding, parts, anchor if anchor.exists() else None, timeout=min(3.0, remaining)
            )
            if current_meta is not None:
                if current_meta["docid"] != expected_id:
                    _fail("metadata_changed", "定向下载期间文件标识变化，需要重新核验。")
                if current_meta["size"] > cap:
                    _fail("hydration_limit", "文件的新版本超过定向刷新上限。")
                cache = self._file_status(binding, parts, cache=True)
                if (
                    current_meta.get("state") == 3
                    and cache["exists"]
                    and cache["size"] == current_meta["size"]
                    and cache["sha256"] is not None
                ):
                    result = self.sync_status(root, path)
                    if (
                        result["metadata_available"]
                        and result["client_state"] == 3
                        and result["remote_size"] == result["cache_size"]
                        and result["cache_sha256"] is not None
                    ):
                        result.update({
                            "status": "cache_refreshed",
                            "request_accepted": True,
                            "note": "指定缓存实体和客户端 Latest 状态已核验；本地与缓存是否一致单独报告，未独立核验云端版本。",
                        })
                        return result
            time.sleep(min(POLL_INTERVAL_SECONDS, max(0.0, deadline - time.monotonic())))

    def _write_target(self, alias: str, path: str) -> tuple[_Root, tuple[str, ...], Path, tuple[int, int]]:
        root = self._root(alias)
        if not root.writable:
            _fail("write_denied", "该目录尚未开启写入授权。")
        parts = _relative_parts(path, allow_root=False)
        parent = self._path(root, parts[:-1])
        try:
            info = parent.lstat()
        except OSError:
            _fail("local_unavailable", "写入父目录暂不可访问。")
        if not stat.S_ISDIR(info.st_mode):
            _fail("not_directory", "写入父路径不是普通目录。")
        target = self._path(root, parts, allow_missing=True)
        return root, parts, target, _identity(info)

    def _check_write_parent(
        self,
        alias: str,
        root: _Root,
        parts: tuple[str, ...],
        parent_identity: tuple[int, int],
    ) -> None:
        self._root(alias)
        parent = self._path(root, parts[:-1])
        try:
            info = parent.lstat()
        except OSError:
            _fail("local_unavailable", "写入父目录暂不可访问。")
        if not stat.S_ISDIR(info.st_mode) or _identity(info) != parent_identity:
            _fail("boundary_changed", "写入父目录已变化，需要重新核验。")

    def create_directory(
        self,
        root: str,
        path: str,
        *,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(parents, bool) or not isinstance(exist_ok, bool):
            _fail("invalid_argument", "parents 与 exist_ok 必须是布尔值。")
        if not parents:
            binding, parts, target, parent_identity = self._write_target(root, path)
            self._check_write_parent(root, binding, parts, parent_identity)
            target = self._path(binding, parts, allow_missing=True)
            try:
                target.mkdir(exist_ok=False)
                status = "created"
            except FileExistsError:
                if not exist_ok:
                    _fail("already_exists", "指定路径已存在，未覆盖或改动。")
                existing = self._path(binding, parts).lstat()
                if not stat.S_ISDIR(existing.st_mode):
                    _fail("already_exists", "指定同名路径已是文件，不能作为目录使用。")
                status = "already_exists"
            except OSError:
                _fail("write_failed", "创建目录失败，未确认任何新建结果。")
            self._check_write_parent(root, binding, parts, parent_identity)
            created = self._path(binding, parts).lstat()
            if not stat.S_ISDIR(created.st_mode):
                _fail("write_unverified", "新建目录发生变化，结果需要复核。")
            return {
                "ok": True,
                "root": root,
                "path": "/".join(parts),
                "status": status,
                "local_verified": True,
                "cloud_version_verified": False,
                "note": "已核验本地目录；云端同步结果尚未独立核验。",
            }

        binding = self._root(root)
        if not binding.writable:
            _fail("write_denied", "该目录尚未开启写入授权。")
        parts = _relative_parts(path, allow_root=False)
        if len(parts) > self.max_depth + 2:
            _fail("invalid_argument", "多级目录深度超过配置上限。")
        created_any = False
        for idx in range(1, len(parts) + 1):
            prefix = parts[:idx]
            parent = self._path(binding, prefix[:-1])
            p_id = _identity(parent.lstat())
            cur = self._path(binding, prefix, allow_missing=True)
            if cur.exists():
                info = cur.lstat()
                if not stat.S_ISDIR(info.st_mode):
                    _fail("not_directory", "父路径中的某一级已是文件，无法创建子目录。")
                if idx == len(parts) and not exist_ok and not created_any:
                    _fail("already_exists", "指定路径已存在，未覆盖或改动。")
                continue
            self._check_write_parent(root, binding, prefix, p_id)
            try:
                cur.mkdir(exist_ok=False)
                created_any = True
            except FileExistsError:
                if idx == len(parts) and not exist_ok:
                    _fail("already_exists", "指定路径已存在，未覆盖或改动。")
            except OSError:
                _fail("write_failed", "创建目录失败，未确认任何新建结果。")
            self._check_write_parent(root, binding, prefix, p_id)
        final_info = self._path(binding, parts).lstat()
        if not stat.S_ISDIR(final_info.st_mode):
            _fail("write_unverified", "新建目录发生变化，结果需要复核。")
        return {
            "ok": True,
            "root": root,
            "path": "/".join(parts),
            "status": "created" if created_any else "already_exists",
            "local_verified": True,
            "cloud_version_verified": False,
            "note": "已逐级核验并创建本地目录；云端同步结果尚未独立核验。",
        }

    def _staging_directory(self) -> Path:
        if self._staging is None or self._staging_identity is None:
            _fail("staging_required", "覆盖写入或二进制中转需要显式配置受保护的内部暂存目录。")
        _inspect_ancestors(self._staging)
        try:
            info = self._staging.lstat()
        except OSError:
            _fail("local_unavailable", "内部暂存目录暂不可访问。")
        if not stat.S_ISDIR(info.st_mode) or _identity(info) != self._staging_identity:
            _fail("boundary_changed", "内部暂存目录已变化，需要重新核验。")
        return self._staging

    def _replacement_precondition(
        self,
        root: _Root,
        parts: tuple[str, ...],
        expected_sha256: str,
        *,
        binary: bool = False,
    ) -> tuple[int, int, int, int]:
        target = self._path(root, parts)
        try:
            before = target.lstat()
        except OSError:
            _fail("local_unavailable", "待覆盖本地文件暂不可访问。")
        if not stat.S_ISREG(before.st_mode):
            _fail("not_file", "覆盖目标必须是普通文件。")
        cap = self.max_binary_bytes if binary else self.max_read_bytes
        if before.st_size > cap:
            _fail("write_limit", "待覆盖文件超过允许核验大小。")
        if before.st_size == 0:
            meta = self._metadata(root, parts, target)
            if meta is None:
                _fail("empty_or_pending", "空文件状态尚未核验，未进行覆盖。")
            if meta["size"] != 0:
                _fail("placeholder_write_denied", "目标尚未实体化，禁止按空文件覆盖。")
        if binary:
            _, actual_hash = self._stream_hash_path(target, lambda: self._path(root, parts), cap)
            if actual_hash != expected_sha256:
                _fail("hash_conflict", "本地内容与预期版本不一致，未进行覆盖。")
        else:
            data, _, truncated = self._read_stable(
                root, parts, self.max_read_bytes, cache=(root.local is None)
            )
            if truncated or hashlib.sha256(data).hexdigest() != expected_sha256:
                _fail("hash_conflict", "本地内容与预期版本不一致，未进行覆盖。")
            self._decode_text(data, False)
        try:
            current = self._path(root, parts).lstat()
        except OSError:
            _fail("local_unavailable", "待覆盖文件在核验后不可访问。")
        if _snapshot(current) != _snapshot(before):
            _fail("file_changed", "待覆盖文件在核验期间变化，未进行覆盖。")
        return _snapshot(current)

    @staticmethod
    def _replace_preserving_metadata(target: Path, staged: Path, backup: Path) -> None:
        if os.name != "nt":
            _fail("atomic_replace_unavailable", "当前平台没有已核验的同步文件原子替换方式。")
        # ReplaceFileW merges the replaced file's named streams/attributes. An
        # ordinary os.replace would discard the desktop client's ADS identity.
        import ctypes
        from ctypes import wintypes

        replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
        replace.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.LPVOID,
        ]
        replace.restype = wintypes.BOOL
        if not replace(str(target), str(staged), str(backup), 0, None, None):
            _fail("replace_failed", "原子替换未确认成功，需复核本地原文件；未降级直接覆盖。")

    def write_text(
        self,
        root: str,
        path: str,
        text: str,
        expected_sha256: str | None = None,
    ) -> dict[str, Any]:
        binding, parts, target, parent_identity = self._write_target(root, path)
        self._check_sync_exclusion(binding, parts[-1])
        self._check_extension(binding, parts[-1], verb="写入")
        if not isinstance(text, str) or any(ord(char) < 32 and char not in "\t\r\n" for char in text):
            _fail("invalid_text", "需要有效的文本内容，不能包含二进制控制字符。")
        try:
            data = text.encode("utf-8")
        except UnicodeError:
            _fail("invalid_text", "文本不能编码为 UTF-8。")
        if len(data) > self.max_read_bytes:
            _fail("write_limit", "文本超过允许写入大小。")
        if expected_sha256 is not None and (
            not isinstance(expected_sha256, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256)
        ):
            _fail("invalid_argument", "预期 SHA-256 必须是完整的十六进制摘要。")
        digest = hashlib.sha256(data).hexdigest()
        backup_id: str | None = None
        if expected_sha256 is None:
            self._check_write_parent(root, binding, parts, parent_identity)
            target = self._path(binding, parts, allow_missing=True)
            if binding.local is not None and not target.exists():
                cache_existing = self._path(binding, parts, cache=True, allow_missing=True)
                if cache_existing.exists():
                    _fail(
                        "cache_exists_unmirrored",
                        "客户端缓存中已存在同名云端文件但本地同步目录尚未生成占位，禁止按新文件直接创建以免产生冲突副本。",
                    )
            try:
                with target.open("xb") as stream:
                    created = os.fstat(stream.fileno())
                    if not stat.S_ISREG(created.st_mode) or _is_reparse(created):
                        _fail("write_unverified", "新建文件不是预期的普通文件。")
                    written = stream.write(data)
                    if written != len(data):
                        _fail("write_incomplete", "新建文件可能只有部分内容，需要复核。")
                    stream.flush()
                    os.fsync(stream.fileno())
            except FileExistsError:
                _fail("already_exists", "指定文件已存在，需要预期摘要才能覆盖。")
            except OSError:
                _fail("write_incomplete", "新建写入失败，可能留下部分文件，需要复核。")
            status = "created"
        else:
            expected_sha256 = expected_sha256.lower()
            before = self._replacement_precondition(binding, parts, expected_sha256)
            ads = self._read_docid(target)
            staging = self._staging_directory()
            if staging.stat().st_dev != target.stat().st_dev:
                _fail("invalid_config", "内部暂存和覆盖目标必须位于同一加密卷。")
            staged: Path | None = None
            staged_identity: tuple[int, int] | None = None
            backup = staging / ("previous-" + uuid.uuid4().hex + ".backup")
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    prefix="write-",
                    suffix=".pending",
                    dir=staging,
                    delete=False,
                ) as stream:
                    staged = Path(stream.name)
                    staged_identity = _identity(os.fstat(stream.fileno()))
                    written = stream.write(data)
                    if written != len(data):
                        _fail("write_incomplete", "内部暂存写入未完成，未进行覆盖。")
                    stream.flush()
                    os.fsync(stream.fileno())
                self._staging_directory()
                _inspect_ancestors(staged)
                if _identity(staged.lstat()) != staged_identity:
                    _fail("file_changed", "内部暂存文件发生变化，未进行覆盖。")
                self._check_write_parent(root, binding, parts, parent_identity)
                latest = self._replacement_precondition(binding, parts, expected_sha256)
                if latest != before:
                    _fail("file_changed", "目标版本在暂存期间变化，未进行覆盖。")
                target = self._path(binding, parts)
                if _snapshot(target.lstat()) != before:
                    _fail("file_changed", "目标版本在替换前变化，未进行覆盖。")
                _inspect_ancestors(backup, allow_missing=True)
                if backup.exists():
                    _fail("backup_conflict", "旧版本备份位置已被占用，未进行覆盖。")
                self._replace_preserving_metadata(target, staged, backup)
                self._staging_directory()
                _inspect_ancestors(backup)
                with backup.open("rb") as stream:
                    prior = os.fstat(stream.fileno())
                    old_data = stream.read(self.max_read_bytes + 1)
                    after = os.fstat(stream.fileno())
                _inspect_ancestors(backup)
                if (
                    not stat.S_ISREG(prior.st_mode)
                    or _snapshot(prior) != _snapshot(after)
                    or _snapshot(after) != _snapshot(backup.lstat())
                    or len(old_data) != before[2]
                    or hashlib.sha256(old_data).hexdigest() != expected_sha256
                ):
                    _fail("backup_unverified", "旧版本备份未通过核验，需保留并复核本地文件和备份。")
                backup_id = backup.name
                if ads is not None and self._read_docid(target) != ads:
                    _fail("write_unverified", "替换后同步标识未通过核验，需要检查客户端状态。")
            except OSError:
                _fail("write_failed", "内部暂存或替换失败，未确认写入结果。")
            finally:
                if staged is not None:
                    try:
                        self._staging_directory()
                        _inspect_ancestors(staged, allow_missing=True)
                        if staged.exists() and _identity(staged.lstat()) == staged_identity:
                            staged.unlink()
                    except (OSError, AccessError):
                        pass
            status = "updated"
        self._check_write_parent(root, binding, parts, parent_identity)
        current, size, truncated = self._read_stable(
            binding, parts, self.max_read_bytes, cache=(binding.local is None)
        )
        if truncated or size != len(data) or hashlib.sha256(current).hexdigest() != digest:
            _fail("write_unverified", "写入后内容未通过核验，需要复核本地文件。")
        return {
            "ok": True,
            "root": root,
            "path": "/".join(parts),
            "status": status,
            "size": len(data),
            "sha256": digest,
            "backup_id": backup_id,
            "local_verified": True,
            "cloud_version_verified": False,
            "note": "已核验本地文本；官方客户端是否已同步至云端尚未独立核验。",
        }

    def edit_text(
        self,
        root: str,
        path: str,
        edits: list[dict[str, Any]],
        expected_sha256: str | None = None,
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Apply surgical old_text -> new_text replacements with optimistic hash lock, CRLF/LF preservation, and ADS-safe atomic commit."""
        if not isinstance(dry_run, bool):
            _fail("invalid_argument", "dry_run 必须是布尔值。")
        binding = self._root(root)
        if not dry_run and not binding.writable:
            _fail("write_denied", "该目录尚未开启写入授权。")
        parts = _relative_parts(path, allow_root=False)
        if not dry_run:
            self._check_sync_exclusion(binding, parts[-1])
        self._check_extension(binding, parts[-1], verb="编辑")
        if not isinstance(edits, list) or not 1 <= len(edits) <= 50:
            _fail("invalid_argument", "edits 需要包含 1 到 50 项替换操作的列表。")
        if expected_sha256 is None and not dry_run:
            _fail("invalid_argument", "实际执行 edit_text 必须提供原文件完整的 expected_sha256。")
        if expected_sha256 is not None and (
            not isinstance(expected_sha256, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256)
        ):
            _fail("invalid_argument", "预期 SHA-256 必须是完整的十六进制摘要。")

        read_res = self.read_text(root, path)
        if read_res["truncated"] or read_res["sha256"] is None:
            _fail("write_limit", "目标文件超过允许完整读取核验的大小，无法执行受控编辑。")
        if read_res["encoding"] != "utf-8":
            _fail("unsupported_encoding", "edit_text 当前仅支持 UTF-8 文本；UTF-16 文件请核验后处理。")
        current_sha = read_res["sha256"]
        if expected_sha256 is not None and current_sha != expected_sha256.lower():
            _fail("hash_conflict", "本地内容与预期版本不一致，未执行编辑。")

        original = read_res["text"]
        dominant_eol = "\r\n" if original.count("\r\n") > (original.count("\n") - original.count("\r\n")) else "\n"
        working = original

        for idx, op in enumerate(edits, 1):
            if not isinstance(op, dict):
                _fail("invalid_argument", f"第 {idx} 项编辑必须是包含 old_text 和 new_text 的对象。")
            old_t = op.get("old_text")
            new_t = op.get("new_text")
            replace_all = op.get("replace_all", False)
            if (
                not isinstance(old_t, str)
                or not old_t
                or not isinstance(new_t, str)
                or not isinstance(replace_all, bool)
            ):
                _fail("invalid_argument", f"第 {idx} 项编辑缺少有效的非空 old_text 或字符串 new_text。")
            if any(ord(c) < 32 and c not in "\t\r\n" for c in new_t):
                _fail("invalid_text", f"第 {idx} 项编辑包含不允许的二进制控制字符。")

            candidate_old = old_t
            candidate_new = new_t
            if candidate_old not in working:
                alt_old = old_t.replace("\r\n", "\n").replace("\n", dominant_eol)
                if alt_old in working:
                    candidate_old = alt_old
                    candidate_new = new_t.replace("\r\n", "\n").replace("\n", dominant_eol)
                else:
                    _fail("edit_not_found", f"第 {idx} 项编辑的 old_text 在目标文件中未找到精确匹配。")
            occurrences = working.count(candidate_old)
            if occurrences > 1 and not replace_all:
                _fail(
                    "edit_ambiguous",
                    f"第 {idx} 项编辑的 old_text 出现了 {occurrences} 次；请补充上下文唯一定位或显式设置 replace_all=true。",
                )
            working = (
                working.replace(candidate_old, candidate_new)
                if replace_all
                else working.replace(candidate_old, candidate_new, 1)
            )

        encoded_new = working.encode("utf-8")
        if len(encoded_new) > self.max_read_bytes:
            _fail("write_limit", "编辑后的文本超过允许写入大小。")
        proposed_sha = hashlib.sha256(encoded_new).hexdigest()
        diff_lines = list(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                working.splitlines(keepends=True),
                fromfile=f"a/{'/'.join(parts)}",
                tofile=f"b/{'/'.join(parts)}",
                n=3,
            )
        )
        diff_truncated = len(diff_lines) > 200
        diff_text = "".join(diff_lines[:200])

        if dry_run:
            return {
                "ok": True,
                "root": root,
                "path": "/".join(parts),
                "status": "dry_run",
                "changed": working != original,
                "current_sha256": current_sha,
                "proposed_sha256": proposed_sha,
                "proposed_size": len(encoded_new),
                "edits_applied": len(edits),
                "diff": diff_text,
                "diff_truncated": diff_truncated,
                "cloud_version_verified": False,
            }

        committed = self.write_text(root, path, working, expected_sha256=current_sha)
        committed.update({
            "previous_sha256": current_sha,
            "edits_applied": len(edits),
            "diff": diff_text,
            "diff_truncated": diff_truncated,
        })
        return committed

    def stage_in_file(
        self,
        root: str,
        transfer_root: str,
        source_path: str,
        dest_path: str,
        expected_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Stream a file from an authorized transfer_root into a writable drive root without context bloat."""
        binding, dest_parts, target, parent_identity = self._write_target(root, dest_path)
        is_binary = self._check_transfer_extension(binding, dest_parts[-1], for_write=True)
        t_root = self._transfer_root(transfer_root, require_writable=False)
        src_parts = _relative_parts(source_path, allow_root=False)
        if expected_sha256 is not None and (
            not isinstance(expected_sha256, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256)
        ):
            _fail("invalid_argument", "预期 SHA-256 必须是完整的十六进制摘要。")

        src = self._transfer_path(t_root, src_parts)
        size_cap = self.max_binary_bytes if is_binary else self.max_read_bytes
        staging = self._staging_directory()
        if staging.stat().st_dev != binding.primary.stat().st_dev:
            _fail("invalid_config", "内部暂存和目标目录必须位于同一加密卷。")

        if expected_sha256 is None and target.exists():
            _fail("already_exists", "目标文件已存在，需要 expected_sha256 才能原子替换。")

        staged: Path | None = None
        staged_identity: tuple[int, int] | None = None
        backup_id: str | None = None
        try:
            src_before = src.lstat()
            if not stat.S_ISREG(src_before.st_mode):
                _fail("not_file", "源路径不是普通文件。")
            if src_before.st_size > size_cap:
                _fail("write_limit", "待转入文件超过当前允许写入大小上限。")

            digest = hashlib.sha256()
            total = 0
            text_buffer = bytearray() if not is_binary else None
            with (
                src.open("rb") as src_stream,
                tempfile.NamedTemporaryFile(
                    mode="wb",
                    prefix="stagein-",
                    suffix=".pending",
                    dir=staging,
                    delete=False,
                ) as dst_stream,
            ):
                staged = Path(dst_stream.name)
                staged_identity = _identity(os.fstat(dst_stream.fileno()))
                src_opened = os.fstat(src_stream.fileno())
                if _snapshot(src_opened) != _snapshot(src_before) or _is_reparse(src_opened):
                    _fail("file_changed", "源文件在读取期间变化，请重试。")
                while True:
                    chunk = src_stream.read(STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > size_cap:
                        _fail("write_limit", "待转入文件超过当前允许写入大小上限。")
                    digest.update(chunk)
                    if text_buffer is not None:
                        text_buffer.extend(chunk)
                    written = dst_stream.write(chunk)
                    if written != len(chunk):
                        _fail("write_incomplete", "暂存写入未完整落盘，已中止。")
                src_after = os.fstat(src_stream.fileno())
                dst_stream.flush()
                os.fsync(dst_stream.fileno())

            src_current = self._transfer_path(t_root, src_parts).lstat()
            if (
                total != src_before.st_size
                or _snapshot(src_before) != _snapshot(src_after)
                or _snapshot(src_after) != _snapshot(src_current)
            ):
                _fail("file_changed", "源文件在读取期间变化，未执行转入。")

            if text_buffer is not None:
                self._decode_text(bytes(text_buffer), False)

            source_hash = digest.hexdigest()
            self._staging_directory()
            _inspect_ancestors(staged)
            if _identity(staged.lstat()) != staged_identity:
                _fail("file_changed", "内部暂存文件变化，未执行转入。")

            if expected_sha256 is None:
                self._check_write_parent(root, binding, dest_parts, parent_identity)
                target = self._path(binding, dest_parts, allow_missing=True)
                if binding.local is not None and not target.exists():
                    cache_existing = self._path(binding, dest_parts, cache=True, allow_missing=True)
                    if cache_existing.exists():
                        _fail(
                            "cache_exists_unmirrored",
                            "客户端缓存中已存在同名云端文件但本地同步目录尚未生成占位，禁止按新文件转入以免产生冲突副本。",
                        )
                try:
                    with staged.open("rb") as s_in, target.open("xb") as t_out:
                        created = os.fstat(t_out.fileno())
                        if not stat.S_ISREG(created.st_mode) or _is_reparse(created):
                            _fail("write_unverified", "新建目标不是普通文件。")
                        copied = 0
                        while True:
                            buf = s_in.read(STREAM_CHUNK_BYTES)
                            if not buf:
                                break
                            w = t_out.write(buf)
                            if w != len(buf):
                                _fail("write_incomplete", "目标文件可能未写完整，请复核。")
                            copied += w
                        if copied != total:
                            _fail("write_incomplete", "目标文件字节数不完整，请复核。")
                        t_out.flush()
                        os.fsync(t_out.fileno())
                except FileExistsError:
                    _fail("already_exists", "目标文件已存在，需要 expected_sha256 才能原子替换。")
                status = "created"
            else:
                expected_norm = expected_sha256.lower()
                before = self._replacement_precondition(binding, dest_parts, expected_norm, binary=is_binary)
                ads = self._read_docid(target)
                self._check_write_parent(root, binding, dest_parts, parent_identity)
                target = self._path(binding, dest_parts)
                if _snapshot(target.lstat()) != before:
                    _fail("file_changed", "目标文件在替换前变化，未执行覆盖。")
                backup = staging / ("previous-" + uuid.uuid4().hex + ".backup")
                _inspect_ancestors(backup, allow_missing=True)
                if backup.exists():
                    _fail("backup_conflict", "旧版备份位置冲突，未执行覆盖。")
                self._replace_preserving_metadata(target, staged, backup)
                _, backup_hash = self._stream_hash_path(
                    backup,
                    lambda: (self._staging_directory() / backup.name),
                    size_cap,
                )
                if backup_hash != expected_norm:
                    _fail("backup_unverified", "旧版备份哈希未通过核验，需保留并复核。")
                backup_id = backup.name
                if ads is not None and self._read_docid(target) != ads:
                    _fail("write_unverified", "替换后同步标识 (:docId) 未通过核验。")
                status = "updated"
        except OSError:
            _fail("write_failed", "文件中转写入失败，未确认写入结果。")
        finally:
            if staged is not None:
                try:
                    self._staging_directory()
                    _inspect_ancestors(staged, allow_missing=True)
                    if staged.exists() and _identity(staged.lstat()) == staged_identity:
                        staged.unlink()
                except (OSError, AccessError):
                    pass

        self._check_write_parent(root, binding, dest_parts, parent_identity)
        verified_size, verified_hash = self._stream_hash_path(
            self._path(binding, dest_parts),
            lambda: self._path(binding, dest_parts),
            size_cap,
        )
        if verified_size != total or verified_hash != source_hash:
            _fail("write_unverified", "转入后目标文件哈希核验不一致，请复核。")

        return {
            "ok": True,
            "root": root,
            "root_mode": binding.mode,
            "transfer_root": transfer_root,
            "source_path": "/".join(src_parts),
            "path": "/".join(dest_parts),
            "status": status,
            "binary": is_binary,
            "size": verified_size,
            "sha256": verified_hash,
            "backup_id": backup_id,
            "local_verified": True,
            "cloud_version_verified": False,
            "note": "文件已安全转入并通过流式 SHA-256 核验；可调用 wait_for_sync 观测桌面客户端同步状态。",
        }

    def export_file(
        self,
        root: str,
        path: str,
        transfer_root: str,
        dest_path: str,
    ) -> dict[str, Any]:
        """Hydrate (when placeholder) and export a permitted file from a drive root to a writable transfer_root."""
        binding = self._root(root)
        parts = _relative_parts(path, allow_root=False)
        is_binary = self._check_transfer_extension(binding, parts[-1], for_write=False)
        t_root = self._transfer_root(transfer_root, require_writable=True)
        dest_parts = _relative_parts(dest_path, allow_root=False)
        dest_parent = self._transfer_path(t_root, dest_parts[:-1])
        try:
            dest_parent_info = dest_parent.lstat()
        except OSError:
            _fail("local_unavailable", "导出目标父目录暂不可访问。")
        if not stat.S_ISDIR(dest_parent_info.st_mode):
            _fail("not_directory", "导出目标父路径不是普通目录。")
        dest_parent_id = _identity(dest_parent_info)
        dest_file = self._transfer_path(t_root, dest_parts, allow_missing=True)
        if dest_file.exists():
            _fail("already_exists", "导出目标文件已存在；为保全既有文件，请指定新的目标相对路径。")

        size_cap = self.max_binary_bytes if is_binary else self.max_read_bytes
        primary = self._path(binding, parts, allow_missing=True)
        local_info: os.stat_result | None = None
        anchor_for_export: Path | None = None
        if primary.exists():
            try:
                local_info = primary.lstat()
            except OSError:
                _fail("local_unavailable", "源云盘文件暂不可访问。")
            if not stat.S_ISREG(local_info.st_mode):
                _fail("not_file", "源路径不是普通文件。")
            anchor_for_export = primary
        elif binding.local is not None:
            cache_cand = self._path(binding, parts, cache=True, allow_missing=True)
            if not cache_cand.exists():
                _fail("not_found", "指定的源云盘文件暂不存在。")
            try:
                c_stat = cache_cand.lstat()
            except OSError:
                _fail("local_unavailable", "源缓存文件暂不可访问。")
            if not stat.S_ISREG(c_stat.st_mode):
                _fail("not_file", "源路径不是普通文件。")
            anchor_for_export = cache_cand

        source = "cache" if binding.local is None else "local"
        cached = binding.local is None
        expected_size: int | None = None

        if local_info is None or local_info.st_size == 0:
            hydrated_source, expected_size = self._hydrate_to_cache(
                root,
                binding,
                parts,
                anchor_for_export,
                size_cap=size_cap,
            )
            if hydrated_source == "verified_empty":
                source = "verified_empty"
                expected_size = 0
            else:
                source = hydrated_source
                cached = True

        staging = self._staging_directory()
        staged: Path | None = None
        staged_identity: tuple[int, int] | None = None
        try:
            if expected_size == 0 and source == "verified_empty":
                source_hash = hashlib.sha256(b"").hexdigest()
                total = 0
                with tempfile.NamedTemporaryFile(
                    mode="wb", prefix="export-", suffix=".pending", dir=staging, delete=False
                ) as tmp_out:
                    staged = Path(tmp_out.name)
                    staged_identity = _identity(os.fstat(tmp_out.fileno()))
                    tmp_out.flush()
                    os.fsync(tmp_out.fileno())
            else:
                src_path = self._path(binding, parts, cache=cached)
                src_before = src_path.lstat()
                if not stat.S_ISREG(src_before.st_mode):
                    _fail("not_file", "源实体不是普通文件。")
                if expected_size is not None and src_before.st_size != expected_size:
                    _fail("size_mismatch", "同步实体大小与客户端元数据不一致。")
                if src_before.st_size > size_cap:
                    _fail("size_limit", "待导出文件超过允许上限。")
                digest = hashlib.sha256()
                total = 0
                with (
                    src_path.open("rb") as s_in,
                    tempfile.NamedTemporaryFile(
                        mode="wb", prefix="export-", suffix=".pending", dir=staging, delete=False
                    ) as tmp_out,
                ):
                    staged = Path(tmp_out.name)
                    staged_identity = _identity(os.fstat(tmp_out.fileno()))
                    opened = os.fstat(s_in.fileno())
                    if _snapshot(opened) != _snapshot(src_before) or _is_reparse(opened):
                        _fail("file_changed", "源文件在导出期间变化，请重试。")
                    while True:
                        chunk = s_in.read(STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > size_cap:
                            _fail("size_limit", "待导出文件超过允许上限。")
                        digest.update(chunk)
                        w = tmp_out.write(chunk)
                        if w != len(chunk):
                            _fail("write_incomplete", "导出暂存写入未完成。")
                    src_after = os.fstat(s_in.fileno())
                    tmp_out.flush()
                    os.fsync(tmp_out.fileno())
                src_current = self._path(binding, parts, cache=cached).lstat()
                if (
                    total != src_before.st_size
                    or _snapshot(src_before) != _snapshot(src_after)
                    or _snapshot(src_after) != _snapshot(src_current)
                ):
                    _fail("file_changed", "源文件在导出期间变化，未生成导出文件。")
                source_hash = digest.hexdigest()

            self._transfer_root(transfer_root, require_writable=True)
            re_parent = self._transfer_path(t_root, dest_parts[:-1])
            if _identity(re_parent.lstat()) != dest_parent_id:
                _fail("boundary_changed", "导出目标父目录已变化，已中止。")
            dest_file = self._transfer_path(t_root, dest_parts, allow_missing=True)
            try:
                with staged.open("rb") as s_in, dest_file.open("xb") as d_out:
                    created = os.fstat(d_out.fileno())
                    if not stat.S_ISREG(created.st_mode) or _is_reparse(created):
                        _fail("write_unverified", "导出目标不是普通文件。")
                    copied = 0
                    while True:
                        buf = s_in.read(STREAM_CHUNK_BYTES)
                        if not buf:
                            break
                        w = d_out.write(buf)
                        if w != len(buf):
                            _fail("write_incomplete", "导出文件可能未写完整。")
                        copied += w
                    if copied != total:
                        _fail("write_incomplete", "导出文件字节数不完整。")
                    d_out.flush()
                    os.fsync(d_out.fileno())
            except FileExistsError:
                _fail("already_exists", "导出目标文件已存在；未覆盖既有文件。")
        except OSError:
            _fail("write_failed", "导出文件写入失败。")
        finally:
            if staged is not None:
                try:
                    self._staging_directory()
                    _inspect_ancestors(staged, allow_missing=True)
                    if staged.exists() and _identity(staged.lstat()) == staged_identity:
                        staged.unlink()
                except (OSError, AccessError):
                    pass

        out_size, out_hash = self._stream_hash_path(
            self._transfer_path(t_root, dest_parts),
            lambda: self._transfer_path(t_root, dest_parts),
            size_cap,
        )
        if out_size != total or out_hash != source_hash:
            _fail("write_unverified", "导出文件回读哈希不一致，请复核。")

        return {
            "ok": True,
            "root": root,
            "path": "/".join(parts),
            "transfer_root": transfer_root,
            "dest_path": "/".join(dest_parts),
            "source": source,
            "binary": is_binary,
            "size": out_size,
            "sha256": out_hash,
            "local_verified": True,
            "cloud_version_verified": False,
            "note": "已从受控目录/客户端缓存实体化导出并通过流式 SHA-256 核验；未绕过桌面客户端直接请求远端服务器。",
        }


def alias_or_root_name(alias: str) -> str:
    return alias


def load_config(path: str | Path) -> dict[str, Any]:
    """Read an explicit ordinary config; the runtime enforces its read boundary."""
    value = _absolute_path(str(path))
    parent = _configured_root(str(value.parent))
    if not _valid_component(value.name):
        _fail("invalid_config", "配置文件名无效。")
    target = parent / value.name
    _inspect_ancestors(target)
    try:
        before = target.lstat()
        if not stat.S_ISREG(before.st_mode):
            _fail("invalid_config", "配置必须是普通文件。")
        with target.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if _snapshot(before) != _snapshot(opened) or _is_reparse(opened):
                _fail("invalid_config", "配置文件在读取期间变化。")
            data = stream.read(65537)
            after = os.fstat(stream.fileno())
        _inspect_ancestors(target)
        current = target.lstat()
        if _snapshot(before) != _snapshot(after) or _snapshot(after) != _snapshot(current):
            _fail("invalid_config", "配置文件在读取期间变化。")
        if len(data) > 65536:
            _fail("invalid_config", "配置文件超过允许大小。")
        config = json.loads(data.decode("utf-8-sig"))
    except (OSError, ValueError, UnicodeError):
        _fail("invalid_config", "配置文件无法读取或格式无效。")
    DriveAccess(config)
    return config
