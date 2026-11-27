"""Bounded access to explicitly allowed AnyShare desktop sync directories.

This module uses the installed desktop client's two local endpoints. It does
not authenticate to the remote drive, inspect browser sessions, or enumerate
the client's full cache. The runtime must verify its configured protection
policy before each action; allowed bases are supplied by the local owner.
"""
from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import stat
import tempfile
import time
import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, OpenerDirector, ProxyHandler, Request, build_opener


CLIENT_URL = "http://127.0.0.1:10081"
HYDRATION_TIMEOUT_SECONDS = 15.0
POLL_INTERVAL_SECONDS = 0.2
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


def _normalize_extensions(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return DEFAULT_EXTENSIONS
    if not isinstance(raw, list) or not 1 <= len(raw) <= len(PERMITTED_TEXT_EXTENSIONS):
        _fail("invalid_config", "允许读取的文本扩展名列表无效。")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            _fail("invalid_config", "文本扩展名必须是字符串。")
        ext = item.strip().casefold()
        if ext not in PERMITTED_TEXT_EXTENSIONS:
            _fail("invalid_config", "包含未列入安全白名单的文件扩展名。")
        if ext not in seen:
            seen.add(ext)
            normalized.append(ext)
    return tuple(normalized)


@dataclass(frozen=True)
class _Root:
    local: Path
    cache: Path
    cache_rel: str
    docid: str
    local_identity: tuple[int, int]
    cache_identity: tuple[int, int]
    writable: bool = False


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
    """Perform a minimal non-mutating TCP/HTTP reachability probe on 127.0.0.1:10081."""
    import socket

    try:
        with socket.create_connection(("127.0.0.1", 10081), timeout=timeout):
            return True
    except OSError:
        return False


class DriveAccess:
    """Read named roots; optional explicit local text writes, no remote mutations."""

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
        self.max_entries = config.get("max_entries", 1000)
        self.max_depth = config.get("max_depth", 6)
        if (
            not _integer(self.max_read_bytes, 1, 1048576)
            or not _integer(self.max_entries, 1, 10000)
            or not _integer(self.max_depth, 0, 32)
        ):
            _fail("invalid_config", "读取、遍历及深度上限无效。")
        self.allowed_extensions = _normalize_extensions(config.get("allowed_extensions"))
        self._roots: dict[str, _Root] = {}
        for alias, item in roots.items():
            if (
                not isinstance(alias, str)
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", alias)
                or not isinstance(item, dict)
            ):
                _fail("invalid_config", "目录别名或目录配置无效。")
            local = _configured_root(item.get("local_root"), allowed_bases=self._allowed_bases)
            cache = _configured_root(item.get("cache_root"), allowed_bases=self._allowed_bases)
            rel = item.get("cache_rel_root")
            if not isinstance(rel, str) or len(rel) > 1024:
                _fail("invalid_config", "需要明确的客户端相对映射根。")
            cache_parts = _relative_parts(rel.replace("\\", "/"), allow_root=False)
            docid = item.get("docid")
            if not _valid_docid(docid):
                _fail("invalid_config", "客户端映射根标识无效。")
            writable = item.get("writable", False)
            if not isinstance(writable, bool):
                _fail("invalid_config", "目录写入授权必须是明确的布尔值。")
            self._roots[alias] = _Root(
                local,
                cache,
                "\\".join(cache_parts),
                docid.rstrip("/"),
                _identity(local.lstat()),
                _identity(cache.lstat()),
                writable,
            )
        self._staging: Path | None = None
        self._staging_identity: tuple[int, int] | None = None
        if config.get("staging_root") is not None:
            staging = _configured_root(config["staging_root"], allowed_bases=self._allowed_bases)
            for root in self._roots.values():
                for boundary in (root.local, root.cache):
                    if staging.is_relative_to(boundary) or boundary.is_relative_to(staging):
                        _fail("invalid_config", "内部暂存目录必须与同步和缓存访问根分离。")
            self._staging = staging
            self._staging_identity = _identity(staging.lstat())
        self._opener = make_loopback_opener()

    def _check_extension(self, filename: str, *, verb: str) -> None:
        if Path(filename).suffix.casefold() not in self.allowed_extensions:
            exts = "、".join(self.allowed_extensions)
            _fail("extension_denied", f"当前配置只允许{verb}以下扩展名的文本文件：{exts}。")

    def _root(self, alias: str) -> _Root:
        if not isinstance(alias, str) or alias not in self._roots:
            _fail("unknown_root", "该目录别名尚未获得访问授权。")
        root = self._roots[alias]
        for path, expected in ((root.local, root.local_identity), (root.cache, root.cache_identity)):
            _inspect_ancestors(path)
            try:
                info = path.lstat()
            except OSError:
                _fail("local_unavailable", "授权目录暂不可访问。")
            if not stat.S_ISDIR(info.st_mode) or _identity(info) != expected:
                _fail("boundary_changed", "授权目录已变化，需要重新核验映射。")
        return root

    def list_roots(self, *, check_client: bool = False) -> dict[str, Any]:
        """Return safe metadata about configured root aliases without exposing host paths."""
        if not isinstance(check_client, bool):
            _fail("invalid_argument", "客户端检查标志必须是布尔值。")
        entries: list[dict[str, Any]] = []
        for alias, root in self._roots.items():
            try:
                self._root(alias)
                available = True
            except AccessError:
                available = False
            entries.append({
                "alias": alias,
                "writable": root.writable,
                "available": available,
            })
        return {
            "ok": True,
            "roots": entries,
            "limits": {
                "max_read_bytes": self.max_read_bytes,
                "max_entries": self.max_entries,
                "max_depth": self.max_depth,
                "allowed_extensions": list(self.allowed_extensions),
                "overwrite_supported": self._staging is not None and os.name == "nt",
            },
            "client_reachable": probe_client_endpoint(timeout=2.0) if check_client else None,
            "cloud_version_verified": False,
            "note": "仅列出已配置目录别名、读写策略与体积上限；不返回本机绝对路径，未独立核验云端登录状态。",
        }

    def _path(
        self,
        root: _Root,
        parts: tuple[str, ...],
        *,
        cache: bool = False,
        allow_missing: bool = False,
    ) -> Path:
        base = root.cache if cache else root.local
        path = base.joinpath(*parts)
        _inspect_ancestors(path, allow_missing=allow_missing)
        try:
            resolved = path.resolve(strict=not allow_missing)
            if not resolved.is_relative_to(base):
                _fail("outside_root", "指定路径超出授权目录。")
        except OSError:
            _fail("local_unavailable", "指定本地路径暂不可访问。")
        return resolved

    def _scan(self, root: _Root, parts: tuple[str, ...], budget: int) -> tuple[list[dict[str, Any]], bool, int]:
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
                    items.append({
                        "name": name,
                        "path": "/".join((*parts, name)),
                        "type": "directory" if stat.S_ISDIR(info.st_mode) else "file",
                        "size": info.st_size if stat.S_ISREG(info.st_mode) else None,
                    })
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

    def list_directory(self, root: str, path: str = ".", offset: int = 0, limit: int = 50) -> dict[str, Any]:
        binding = self._root(root)
        parts = _relative_parts(path)
        if not _integer(offset, 0, self.max_entries) or not _integer(limit, 1, 10000):
            _fail("invalid_argument", "分页参数需要有效的非负偏移和正数上限。")
        items, exceeded, skipped = self._scan(binding, parts, self.max_entries)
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

    def search_files(self, root: str, query: str, path: str = ".", limit: int = 50) -> dict[str, Any]:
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
        pending = deque([(parts, 0)])
        results: list[dict[str, Any]] = []
        budget = self.max_entries
        truncated = False
        skipped = 0
        needle = query.casefold()
        while pending and budget > 0:
            current, depth = pending.popleft()
            items, exceeded, ignored = self._scan(binding, current, budget)
            budget -= len(items) + ignored
            skipped += ignored
            truncated |= exceeded
            for item in items:
                if item["type"] == "directory":
                    if depth < self.max_depth:
                        pending.append((tuple(item["path"].split("/")), depth + 1))
                    else:
                        truncated = True
                elif needle in item["name"].casefold():
                    if len(results) < min(limit, self.max_entries):
                        results.append(item)
                    else:
                        truncated = True
        truncated |= bool(pending)
        results.sort(key=lambda item: (item["path"].casefold(), item["path"]))
        return {
            "ok": True,
            "root": root,
            "path": "/".join(parts) or ".",
            "query": query,
            "items": results,
            "truncated": truncated,
            "skipped_entries": skipped,
            "search_kind": "filename",
            "scanned_entries": self.max_entries - budget,
        }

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
        local: Path,
        *,
        timeout: float = 3.0,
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
        if (
            not _valid_docid(docid)
            or not docid.startswith(root.docid + "/")
            or meta.get("name") != parts[-1]
            or meta.get("isDir") is not False
            or not _integer(meta.get("size"), 0, 2**63 - 1)
        ):
            _fail("metadata_mismatch", "客户端元数据与授权文件不匹配。")
        ads = self._read_docid(local)
        if ads is not None and ads != docid:
            _fail("metadata_mismatch", "本地文件和客户端的同步标识不一致。")
        self._path(root, parts)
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

    def read_text(self, root: str, path: str, max_bytes: int | None = None) -> dict[str, Any]:
        binding = self._root(root)
        parts = _relative_parts(path, allow_root=False)
        self._check_extension(parts[-1], verb="读取")
        if max_bytes is not None and not _integer(max_bytes, 1, 1048576):
            _fail("invalid_argument", "读取字节上限无效。")
        cap = min(max_bytes or self.max_read_bytes, self.max_read_bytes)
        local = self._path(binding, parts)
        try:
            local_info = local.lstat()
        except OSError:
            _fail("local_unavailable", "指定本地文件暂不可访问。")
        if not stat.S_ISREG(local_info.st_mode):
            _fail("not_file", "指定路径不是普通文件。")
        source, cached, expected_size, status = "local", False, None, "read"
        if local_info.st_size == 0:
            meta = self._metadata(binding, parts, local)
            if meta is None:
                _fail("empty_or_pending", "文件为空或尚未实体化，客户端元数据暂未追平。")
            expected_size = meta["size"]
            if expected_size == 0:
                status = "verified_empty"
            else:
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
                    if expected_size > self.max_read_bytes:
                        _fail("hydration_limit", "待下载文件超过自动实体化上限，请在客户端单独处理。")
                    deadline = time.monotonic() + HYDRATION_TIMEOUT_SECONDS
                    relpath = binding.cache_rel + "\\" + "\\".join(parts)
                    self._native("RequestDownloadFile", relpath, timeout=min(3.0, HYDRATION_TIMEOUT_SECONDS))
                    while True:
                        self._root(root)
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
                cached = True
                latest = self._metadata(binding, parts, local)
                if latest is None or latest.get("docid") != meta["docid"] or latest.get("size") != expected_size:
                    _fail("metadata_changed", "同步元数据在读取前发生变化，请重试。")
        data, size, truncated = self._read_stable(binding, parts, cap, cache=cached, expected_size=expected_size)
        text, encoding = self._decode_text(data, truncated)
        return {
            "ok": True,
            "root": root,
            "path": "/".join(parts),
            "status": status,
            "source": source,
            "text": text,
            "encoding": encoding,
            "size": size,
            "bytes_read": len(data),
            "truncated": truncated,
            "sha256": None if truncated else hashlib.sha256(data).hexdigest(),
            "cloud_version_verified": False,
            "note": "读取的是已校验的本机实体；未独立核验最新云端版本或同步任务完成状态。",
        }

    def _file_status(
        self,
        root: _Root,
        parts: tuple[str, ...],
        *,
        cache: bool = False,
        hash_content: bool = True,
    ) -> dict[str, Any]:
        path = self._path(root, parts, cache=cache, allow_missing=cache)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if cache:
                return {"exists": False, "size": None, "sha256": None}
            _fail("not_found", "指定的本地文件暂不存在。")
        except OSError:
            _fail("local_unavailable", "指定文件状态暂不可访问。")
        if not stat.S_ISREG(info.st_mode):
            _fail("not_file", "指定路径不是普通文件。")
        digest = None
        if hash_content and info.st_size <= self.max_read_bytes:
            data, size, truncated = self._read_stable(root, parts, self.max_read_bytes, cache=cache)
            if truncated or size != info.st_size:
                _fail("file_changed", "文件在状态核验期间变化，请重试。")
            digest = hashlib.sha256(data).hexdigest()
        else:
            current = self._path(root, parts, cache=cache).lstat()
            if _snapshot(current) != _snapshot(info):
                _fail("file_changed", "文件在状态核验期间变化，请重试。")
        return {"exists": True, "size": info.st_size, "sha256": digest}

    def sync_status(self, root: str, path: str) -> dict[str, Any]:
        """Targeted desktop-client observation, never independent cloud proof."""
        binding = self._root(root)
        parts = _relative_parts(path, allow_root=False)
        local_path = self._path(binding, parts)
        local = self._file_status(binding, parts)
        meta = self._metadata(binding, parts, local_path)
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

    def refresh_file(self, root: str, path: str) -> dict[str, Any]:
        """Ask the desktop client to download exactly one permitted small file."""
        binding = self._root(root)
        parts = _relative_parts(path, allow_root=False)
        self._check_extension(parts[-1], verb="刷新")
        local_path = self._path(binding, parts)
        local_status = self._file_status(binding, parts)
        meta = self._metadata(binding, parts, local_path)
        if meta is None:
            _fail("metadata_pending", "客户端尚未提供对应文件元数据，未请求下载。")
        if meta["size"] > self.max_read_bytes:
            _fail("hydration_limit", "文件超过定向刷新上限，请在客户端单独处理。")
        cache_status = self._file_status(binding, parts, cache=True)
        state = meta.get("state")
        if local_status["size"] != 0:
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
            current_meta = self._metadata(binding, parts, self._path(binding, parts), timeout=min(3.0, remaining))
            if current_meta is not None:
                if current_meta["docid"] != expected_id:
                    _fail("metadata_changed", "定向下载期间文件标识变化，需要重新核验。")
                if current_meta["size"] > self.max_read_bytes:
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

    def create_directory(self, root: str, path: str) -> dict[str, Any]:
        binding, parts, target, parent_identity = self._write_target(root, path)
        self._check_write_parent(root, binding, parts, parent_identity)
        target = self._path(binding, parts, allow_missing=True)
        try:
            target.mkdir(exist_ok=False)
        except FileExistsError:
            _fail("already_exists", "指定路径已存在，未覆盖或改动。")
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
            "status": "created",
            "local_verified": True,
            "cloud_version_verified": False,
            "note": "已核验本地目录；云端同步结果尚未独立核验。",
        }

    def _staging_directory(self) -> Path:
        if self._staging is None or self._staging_identity is None:
            _fail("staging_required", "覆盖写入需要显式配置受保护的内部暂存目录。")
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
    ) -> tuple[int, int, int, int]:
        target = self._path(root, parts)
        try:
            before = target.lstat()
        except OSError:
            _fail("local_unavailable", "待覆盖本地文件暂不可访问。")
        if not stat.S_ISREG(before.st_mode):
            _fail("not_file", "覆盖目标必须是普通文本文件。")
        if before.st_size > self.max_read_bytes:
            _fail("write_limit", "待覆盖文件超过允许核验大小。")
        if before.st_size == 0:
            meta = self._metadata(root, parts, target)
            if meta is None:
                _fail("empty_or_pending", "空文件状态尚未核验，未进行覆盖。")
            if meta["size"] != 0:
                _fail("placeholder_write_denied", "目标尚未实体化，禁止按空文件覆盖。")
        data, _, truncated = self._read_stable(root, parts, self.max_read_bytes, cache=False)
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
        self._check_extension(parts[-1], verb="写入")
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
        current, size, truncated = self._read_stable(binding, parts, self.max_read_bytes, cache=False)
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
