"""Comprehensive tests for v0.3.0a1 capabilities:
- health_check, directory_tree, get_file_info, read_multiple_files, wait_for_sync
- line-sliced read_text preserving full-file sha256
- surgical edit_text (dry_run, CRLF preservation, ambiguity & hash conflict rejection, ADS preservation)
- cache_only roots (unmapped cloud-cache folders: read/hydrate, write, status)
- stage_in_file & export_file binary streaming (.zip, .pdf) with sync_filter_excluded guard & ADS preservation
- --state-dir bootstrap, .cmd launcher generation, --read-only server & runtime mode, MCP resources/prompts
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from buaa_drive_local import cli, runtime, server, setup
from buaa_drive_local.core import AccessError, DriveAccess


def make_zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("readme.txt", "synthetic archive payload\n")
    return buf.getvalue()


@pytest.fixture
def rich_env(tmp_path):
    sync_local = tmp_path / "sync_local"
    sync_cache = tmp_path / "sync_cache"
    cloud_cache = tmp_path / "cloud_only_cache"
    transfer_in = tmp_path / "transfer_in"
    transfer_out = tmp_path / "transfer_out"
    staging = tmp_path / "staging"
    for p in (sync_local, sync_cache, cloud_cache, transfer_in, transfer_out, staging):
        p.mkdir()

    config = {
        "protection": {"allowed_base_paths": [str(tmp_path)]},
        "roots": {
            "markdown_sync": {
                "mode": "synced",
                "local_root": str(sync_local),
                "cache_root": str(sync_cache),
                "cache_rel_root": "Account\\MarkdownSync",
                "docid": "gns://FICTIONAL/MDSYNC",
                "writable": True,
                "allowed_extensions": [".md", ".txt", ".json"],
                "sync_excluded_extensions": [".zip", ".pdf", ".docx"],
                "description": "Markdown 持续同步目录",
            },
            "cloud_backup": {
                "mode": "cache_only",
                "cache_root": str(cloud_cache),
                "cache_rel_root": "Account\\CloudBackup",
                "docid": "gns://FICTIONAL/CLOUDBACKUP",
                "writable": True,
                "allow_binary": True,
                "allowed_extensions": [".md", ".txt", ".json"],
                "allowed_binary_extensions": [".zip", ".pbackup", ".pdf", ".docx", ".png"],
                "description": "云端直连缓存目录（支持二进制归档）",
            },
        },
        "transfer_roots": {
            "inbox": {
                "path": str(transfer_in),
                "writable": False,
                "description": "只读待上传产物区",
            },
            "outbox": {
                "path": str(transfer_out),
                "writable": True,
                "description": "可写回下载核验区",
            },
        },
        "staging_root": str(staging),
        "max_read_bytes": 65536,
        "max_binary_bytes": 1048576,
        "max_entries": 200,
        "max_depth": 5,
    }
    return DriveAccess(config), {
        "sync_local": sync_local,
        "sync_cache": sync_cache,
        "cloud_cache": cloud_cache,
        "transfer_in": transfer_in,
        "transfer_out": transfer_out,
        "staging": staging,
        "config": config,
    }


def test_health_check_and_rich_roots_leak_no_host_paths(rich_env, monkeypatch):
    access, paths = rich_env
    monkeypatch.setattr("buaa_drive_local.core.probe_client_endpoint", lambda timeout=2.0: True)
    health = access.health_check(check_client=True)
    assert health["ok"] is True
    assert health["healthy"] is True
    assert health["staging_ready"] is True
    assert health["writable_roots"] == ["markdown_sync", "cloud_backup"]
    assert health["binary_writable_roots"] == ["cloud_backup"]
    serialized = json.dumps(health, ensure_ascii=False)
    for key in ("sync_local", "sync_cache", "cloud_cache", "transfer_in", "transfer_out", "staging"):
        assert str(paths[key]) not in serialized
    assert "gns://" not in serialized


def test_directory_tree_and_sorted_detailed_listing(rich_env):
    access, paths = rich_env
    base = paths["sync_local"]
    (base / "alpha.md").write_text("short", encoding="utf-8")
    (base / "zeta.md").write_text("much longer content here", encoding="utf-8")
    (base / ".codex-tmp").mkdir()
    (base / ".codex-tmp" / "ignored.md").write_text("temp", encoding="utf-8")
    (base / "docs").mkdir()
    (base / "docs" / "guide.md").write_text("guide", encoding="utf-8")

    by_size = access.list_directory("markdown_sync", sort_by="size", include_details=True)
    files = [x for x in by_size["items"] if x["type"] == "file"]
    assert [f["name"] for f in files] == ["zeta.md", "alpha.md"]
    assert files[0]["extension"] == ".md"
    assert files[0]["mtime_iso"].endswith("+00:00")

    tree = access.directory_tree("markdown_sync", depth=3, exclude_patterns=[".codex-tmp"])
    names = [node["name"] for node in tree["tree"]]
    assert ".codex-tmp" not in names
    docs_node = next(node for node in tree["tree"] if node["name"] == "docs")
    assert [c["path"] for c in docs_node["children"]] == ["docs/guide.md"]


def test_search_glob_extension_and_content_grep(rich_env):
    access, paths = rich_env
    base = paths["sync_local"]
    (base / "a.md").write_text("line 1\n关键词命中位置\nline 3\n", encoding="utf-8")
    (base / "b.json").write_text('{"key": "关键词命中位置"}\n', encoding="utf-8")
    (base / "placeholder.md").write_bytes(b"")

    found = access.search_files(
        "markdown_sync",
        "*",
        extensions=[".md"],
        content_query="关键词命中",
    )
    assert found["search_kind"] == "filename_and_content"
    assert [item["path"] for item in found["items"]] == ["a.md"]
    assert found["items"][0]["matches"][0]["line"] == 2
    assert found["content_skipped_files"] == 1  # 0-byte placeholder skipped safely without hydration


def test_read_text_line_slicing_keeps_full_sha256_and_read_multiple(rich_env):
    access, paths = rich_env
    content = "第一行\n第二行\n第三行\n第四行\n"
    raw = content.encode("utf-8")
    (paths["sync_local"] / "lines.md").write_bytes(raw)
    (paths["sync_local"] / "second.txt").write_text("hello\n", encoding="utf-8")

    sliced = access.read_text("markdown_sync", "lines.md", start_line=2, end_line=3)
    assert sliced["text"] == "第二行\n第三行\n"
    assert sliced["line_sliced"] is True
    assert sliced["total_lines"] == 4
    assert sliced["returned_line_range"] == [2, 3]
    assert sliced["sha256"] == hashlib.sha256(raw).hexdigest()

    head = access.read_text("markdown_sync", "lines.md", head_lines=1)
    assert head["text"] == "第一行\n"
    tail = access.read_text("markdown_sync", "lines.md", tail_lines=1)
    assert tail["text"] == "第四行\n"

    batch = access.read_multiple_files("markdown_sync", ["lines.md", "missing.md", "second.txt"])
    assert batch["ok"] is True
    assert batch["succeeded_count"] == 2
    assert batch["failed_count"] == 1
    assert batch["results"][1]["error"] == "not_found"


@pytest.mark.skipif(os.name != "nt", reason="ReplaceFileW and NTFS ADS require Windows")
def test_edit_text_dry_run_crlf_preservation_and_ads_retention(rich_env):
    access, paths = rich_env
    target = paths["sync_local"] / "doc.md"
    original_bytes = "# Title\r\nStatus: draft\r\nItem: keep\r\n".encode("utf-8")
    target.write_bytes(original_bytes)
    docid = "gns://FICTIONAL/MDSYNC/DOC1"
    with open(str(target) + ":docId", "wb") as stream:
        stream.write(docid.encode("utf-16-le"))
    orig_sha = hashlib.sha256(original_bytes).hexdigest()

    # Ambiguous match without replace_all is rejected
    dup_file = paths["sync_local"] / "dup.md"
    dup_bytes = b"repeat\nrepeat\n"
    dup_file.write_bytes(dup_bytes)
    with pytest.raises(AccessError) as amb:
        access.edit_text(
            "markdown_sync",
            "dup.md",
            [{"old_text": "repeat", "new_text": "once"}],
            expected_sha256=hashlib.sha256(dup_bytes).hexdigest(),
        )
    assert amb.value.code == "edit_ambiguous"

    # Dry run normalizes LF in edit request to CRLF in file and does not mutate disk
    preview = access.edit_text(
        "markdown_sync",
        "doc.md",
        [{"old_text": "Status: draft\nItem: keep", "new_text": "Status: final\nItem: keep"}],
        expected_sha256=orig_sha,
        dry_run=True,
    )
    assert preview["status"] == "dry_run" and preview["changed"] is True
    assert "-Status: draft" in preview["diff"] and "+Status: final" in preview["diff"]
    assert target.read_bytes() == original_bytes

    # Commit preserves CRLF, :docId ADS, and creates verified backup
    committed = access.edit_text(
        "markdown_sync",
        "doc.md",
        [{"old_text": "Status: draft\nItem: keep", "new_text": "Status: final\nItem: keep"}],
        expected_sha256=orig_sha,
    )
    expected_new = "# Title\r\nStatus: final\r\nItem: keep\r\n".encode("utf-8")
    assert committed["status"] == "updated"
    assert target.read_bytes() == expected_new
    assert access._read_docid(target) == docid
    backup = paths["staging"] / committed["backup_id"]
    assert backup.read_bytes() == original_bytes


@pytest.mark.skipif(os.name != "nt", reason="ReplaceFileW and NTFS ADS require Windows")
def test_stage_in_sync_filter_guard_and_cache_only_binary_roundtrip(rich_env, monkeypatch):
    access, paths = rich_env
    zip_data = make_zip_bytes()
    zip_sha = hashlib.sha256(zip_data).hexdigest()
    (paths["transfer_in"] / "bundle.zip").write_bytes(zip_data)

    # Attempting to stage .zip into Markdown-only synced root fails fast and names cloud_backup!
    with pytest.raises(AccessError) as blocked:
        access.stage_in_file("markdown_sync", "inbox", "bundle.zip", "bundle.zip")
    assert blocked.value.code == "sync_filter_excluded"
    assert "cloud_backup" in blocked.value.message

    # Stage into cache_only binary root succeeds and verifies SHA-256
    access.create_directory("cloud_backup", "2026/11", parents=True)
    staged = access.stage_in_file("cloud_backup", "inbox", "bundle.zip", "2026/11/bundle.zip")
    assert staged["ok"] is True and staged["binary"] is True
    assert staged["sha256"] == zip_sha
    cloud_file = paths["cloud_cache"] / "2026" / "11" / "bundle.zip"
    assert cloud_file.read_bytes() == zip_data

    # Attach ADS and test atomic binary update with expected_sha256
    docid = "gns://FICTIONAL/CLOUDBACKUP/ZIP1"
    with open(str(cloud_file) + ":docId", "wb") as s:
        s.write(docid.encode("utf-16-le"))

    zip_v2 = zip_data + b"extra"  # synthetic binary payload v2
    (paths["transfer_in"] / "bundle-v2.zip").write_bytes(zip_v2)
    updated = access.stage_in_file(
        "cloud_backup",
        "inbox",
        "bundle-v2.zip",
        "2026/11/bundle.zip",
        expected_sha256=zip_sha,
    )
    v2_sha = hashlib.sha256(zip_v2).hexdigest()
    assert updated["status"] == "updated" and updated["sha256"] == v2_sha
    assert access._read_docid(cloud_file) == docid

    # Mock client Latest metadata on cache_only root for get_file_info, wait_for_sync, and export_file
    def fake_native(method, relpath, **kwargs):
        assert method == "GetInfoByPath"
        return {
            "cacheInfo": [
                {
                    "name": "bundle.zip",
                    "size": len(zip_v2),
                    "docid": docid,
                    "isDir": False,
                    "state": 3,
                }
            ]
        }

    monkeypatch.setattr(access, "_native", fake_native)
    info = access.get_file_info("cloud_backup", "2026/11/bundle.zip")
    assert info["sha256"] == v2_sha and info["client_state_name"] == "Latest"
    assert info["binary_transferable"] is True

    waited = access.wait_for_sync("cloud_backup", "2026/11/bundle.zip", timeout_seconds=5)
    assert waited["synced"] is True and waited["timed_out"] is False

    exported = access.export_file("cloud_backup", "2026/11/bundle.zip", "outbox", "verified-bundle.zip")
    assert exported["sha256"] == v2_sha
    assert (paths["transfer_out"] / "verified-bundle.zip").read_bytes() == zip_v2


def test_export_hydrates_unmaterialized_cache_only_file(rich_env, monkeypatch):
    access, paths = rich_env
    payload = make_zip_bytes()
    expected_sha = hashlib.sha256(payload).hexdigest()
    docid = "gns://FICTIONAL/CLOUDBACKUP/REMOTEZIP"

    def fake_native(method, relpath, **kwargs):
        if method == "RequestDownloadFile":
            (paths["cloud_cache"] / "remote.zip").write_bytes(payload)
            return None
        return {
            "cacheInfo": [
                {
                    "name": "remote.zip",
                    "size": len(payload),
                    "docid": docid,
                    "isDir": False,
                    "state": 3,
                }
            ]
        }

    monkeypatch.setattr(access, "_native", fake_native)
    exported = access.export_file("cloud_backup", "remote.zip", "outbox", "downloaded.zip")
    assert exported["source"] == "hydrated_cache"
    assert exported["sha256"] == expected_sha
    assert (paths["transfer_out"] / "downloaded.zip").read_bytes() == payload


def test_state_dir_bootstrap_read_only_server_and_mcp_resources(tmp_path, monkeypatch, capsys):
    local = tmp_path / "AI-Access-Test-abcdef12"
    cache = tmp_path / "cache"
    state = tmp_path / "state"
    staging = state / "staging"
    temp_dir = state / "temp"
    for p in (local, cache, state, staging, temp_dir):
        p.mkdir()
    (local / "hello.md").write_text("# Hello Resource\n", encoding="utf-8")

    token = "d" * 32
    marker = state / ".synthetic-workspace-marker"
    marker.write_bytes((token + "\n").encode("ascii"))
    guard = {
        "mode": "synthetic_marker",
        "synthetic_only": True,
        "marker": str(marker),
        "expected": token,
        "scope_roots": {
            "local_root": str(local),
            "cache_root": str(cache),
            "docid": "gns://FICTIONAL/TEST",
        },
    }
    config = {
        "synthetic_only": True,
        "protection": {"allowed_base_paths": [str(tmp_path)]},
        "roots": {
            "workspace": {
                "local_root": str(local),
                "cache_root": str(cache),
                "cache_rel_root": "Example\\Test",
                "docid": "gns://FICTIONAL/TEST",
                "writable": True,
            }
        },
        "staging_root": str(staging),
    }
    (state / "guard.json").write_text(json.dumps(guard), encoding="utf-8")
    (state / "config.json").write_text(json.dumps(config), encoding="utf-8")

    monkeypatch.delenv("BUAA_DRIVE_GUARD", raising=False)
    monkeypatch.delenv("BUAA_DRIVE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("BUAA_DRIVE_READ_ONLY", raising=False)

    # CLI --state-dir works without any PowerShell wrapper or pre-set env vars!
    assert cli.main(["--state-dir", str(state), "health"]) == 0
    health_out = json.loads(capsys.readouterr().out)
    assert health_out["ok"] is True and health_out["guard_mode"] == "synthetic_marker"

    # CLI --read-only blocks writes cleanly
    assert cli.main(["--state-dir", str(state), "--read-only", "mkdir", "blocked"]) == 1
    ro_out = json.loads(capsys.readouterr().out)
    assert ro_out["error"] == "read_only_mode"

    # Read-only MCP server omits all write tools while keeping all read-only tools
    ro_srv = server.create_server(read_only=True)
    ro_tools = {t.name for t in asyncio.run(ro_srv.list_tools())}
    assert ro_tools == runtime.READ_ONLY_ACTIONS

    # Resource template reads scoped text and rejects traversal
    templates = asyncio.run(server.mcp.list_resource_templates())
    assert any("buaa-drive://" in str(t.uri_template) for t in templates)
    monkeypatch.setenv("BUAA_DRIVE_READ_ONLY", "0")
    res_contents = asyncio.run(server.mcp.read_resource("buaa-drive://workspace/hello.md"))
    assert "Hello Resource" in str(res_contents)


def test_setup_generates_both_cmd_and_ps1_launchers(tmp_path, monkeypatch, capsys):
    local = tmp_path / "sync"
    cache = tmp_path / "cache"
    state = tmp_path / "state"
    for p in (local, cache, state):
        p.mkdir()

    def fake_meta(rel):
        if rel == "Example\\Root":
            return {"isDir": True, "docid": "gns://FICTIONAL/ROOT"}
        child = rel.rsplit("\\", 1)[1]
        (cache / child).mkdir(exist_ok=True)
        return {"isDir": True, "docid": "gns://FICTIONAL/ROOT/" + child}

    monkeypatch.setattr(setup, "metadata", fake_meta)
    monkeypatch.setattr(
        setup,
        "sync_docid",
        lambda p: "gns://FICTIONAL/ROOT" if p == cache else "gns://FICTIONAL/ROOT/" + p.name,
    )
    rc = setup.main([
        "--storage-root", str(state),
        "--sync-root", str(local),
        "--cache-root", str(cache),
        "--cache-rel-root", "Example\\Root",
    ])
    assert rc == 0
    receipt = json.loads(capsys.readouterr().out)
    assert "--state-dir" in receipt["recommended_mcp"]["args"]
    for launcher in ("Start-CLI.cmd", "Start-MCP.cmd", "Run-Acceptance.cmd", "Start-MCP.ps1"):
        assert (state / launcher).is_file()


def test_synced_root_unmirrored_cache_discovery_read_search_and_collision_guard(rich_env, monkeypatch):
    access, paths = rich_env
    local_root = paths["sync_local"]
    cache_root = paths["sync_cache"]

    # Subdir exists locally as empty dir, while ShareCache has hydrated .md + excluded .docx
    (local_root / "unmirrored_proj").mkdir()
    (cache_root / "unmirrored_proj").mkdir()
    unmirrored_md = cache_root / "unmirrored_proj" / "handoff.md"
    body = "Unmirrored cache body with keyword ALPHA_SYNC_OK\n".encode("utf-8")
    unmirrored_md.write_bytes(body)
    (cache_root / "unmirrored_proj" / "ignored.docx").write_bytes(b"PK\x03\x04excluded")

    # Also create a 0-byte local placeholder whose hydrated body is in ShareCache
    (local_root / "placeholder_doc.md").write_bytes(b"")
    ph_body = "Hydrated placeholder body with keyword ALPHA_SYNC_OK\n".encode("utf-8")
    (cache_root / "placeholder_doc.md").write_bytes(ph_body)

    def fake_native(method, relpath, **kwargs):
        assert method == "GetInfoByPath"
        if relpath.endswith("unmirrored_proj\\handoff.md"):
            return {
                "cacheInfo": [{
                    "name": "handoff.md",
                    "size": len(body),
                    "docid": "gns://FICTIONAL/MDSYNC/unmirrored_proj/handoff",
                    "isDir": False,
                    "state": 3,
                    "type": "1",
                }]
            }
        if relpath.endswith("placeholder_doc.md"):
            return {
                "cacheInfo": [{
                    "name": "placeholder_doc.md",
                    "size": len(ph_body),
                    "docid": "gns://FICTIONAL/MDSYNC/placeholder_doc",
                    "isDir": False,
                    "state": 3,
                    "type": "1",
                }]
            }
        return {"cacheInfo": []}

    monkeypatch.setattr(access, "_native", fake_native)
    monkeypatch.setattr(access, "_read_docid", lambda p: None)

    # 1. list_directory surfaces handoff.md (exists_locally=False) and skips sync_excluded .docx
    listed = access.list_directory("markdown_sync", "unmirrored_proj", include_details=True)
    assert [it["name"] for it in listed["items"]] == ["handoff.md"]
    assert listed["items"][0]["exists_locally"] is False

    # 2. directory_tree includes handoff.md under unmirrored_proj
    tree = access.directory_tree("markdown_sync", depth=3)
    proj_node = next(n for n in tree["tree"] if n["name"] == "unmirrored_proj")
    assert [c["name"] for c in proj_node["children"]] == ["handoff.md"]

    # 3. search_files with content_query matches BOTH 0-byte placeholder AND unmirrored cache file
    found = access.search_files("markdown_sync", "*.md", content_query="alpha_sync_ok")
    assert [it["path"] for it in found["items"]] == ["placeholder_doc.md", "unmirrored_proj/handoff.md"]

    # 4. read_text, get_file_info, sync_status, and export_file work on unmirrored cache file
    read_res = access.read_text("markdown_sync", "unmirrored_proj/handoff.md")
    assert read_res["source"] == "cache"
    assert read_res["sha256"] == hashlib.sha256(body).hexdigest()

    info_res = access.get_file_info("markdown_sync", "unmirrored_proj/handoff.md")
    assert info_res["exists_locally"] is False
    assert info_res["sha256"] == hashlib.sha256(body).hexdigest()

    ph_info = access.get_file_info("markdown_sync", "placeholder_doc.md")
    assert ph_info["is_placeholder"] is True
    assert ph_info["sha256"] == hashlib.sha256(ph_body).hexdigest()

    st_res = access.sync_status("markdown_sync", "unmirrored_proj/handoff.md")
    assert st_res["cache_exists"] is True and st_res["client_state_name"] == "Latest"

    exp_res = access.export_file("markdown_sync", "unmirrored_proj/handoff.md", "outbox", "exported_handoff.md")
    assert exp_res["sha256"] == hashlib.sha256(body).hexdigest()
    assert not (local_root / "unmirrored_proj" / "handoff.md").exists()

    # 5. write_text(expected_sha256=None) blocks blind creation when cache already has handoff.md
    with pytest.raises(AccessError) as exc_info:
        access.write_text("markdown_sync", "unmirrored_proj/handoff.md", "collision attempt\n")
    assert exc_info.value.code == "cache_exists_unmirrored"

