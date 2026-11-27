"""Tests use only disposable fictional files, never a real sync namespace."""
from __future__ import annotations

import io
import hashlib
import json
import os
from pathlib import Path
from urllib.error import HTTPError

import pytest

from buaa_drive_local import core as drive_core
from buaa_drive_local.core import AccessError, DriveAccess, load_config


@pytest.fixture
def setup(tmp_path):
    local = tmp_path / "local"
    cache = tmp_path / "cache"
    local.mkdir()
    cache.mkdir()
    config = {"roots": {"test": {"local_root": str(local), "cache_root": str(cache),
                                "cache_rel_root": "fictional\\test", "docid": "gns://FICTIONAL/TEST"}},
              "client_url": drive_core.CLIENT_URL, "max_read_bytes": 128,
              "max_entries": 100, "max_depth": 3,
              "protection": {"allowed_base_paths": [str(tmp_path)]}}
    access = DriveAccess(config)
    return access, local, cache, config


def expect(code, call):
    with pytest.raises(AccessError) as caught:
        call()
    assert caught.value.code == code
    return caught.value


@pytest.mark.parametrize("path", ["../secret.md", "a/../../secret.md", "/secret.md", "C:/secret.md",
                                  "//server/share/a.md", "\\\\server\\share\\a.md", "a\\b.md",
                                  "a.md:docId", "gns://OTHER/FILE", "a/./b.md", "a//b.md",
                                  "CON.txt", "aux.md", "COM1.txt", "LPT².txt", "a. /b.md",
                                  "a\x00.md", "a?.md", "a.md/"])
def test_reject_unsafe_relative_paths(setup, path):
    access, _, _, _ = setup
    expect("invalid_path", lambda: access.read_text("test", path))


def test_unknown_root_never_falls_back(setup):
    access, _, _, _ = setup
    expect("unknown_root", lambda: access.list_directory("personal"))


def test_config_rejects_outside_base_and_wrong_client(setup, tmp_path):
    _, _, _, config = setup
    outside = tmp_path / "outside"
    outside.mkdir()
    config["protection"]["allowed_base_paths"] = [config["roots"]["test"]["local_root"],
                                                  config["roots"]["test"]["cache_root"]]
    config["roots"]["test"]["local_root"] = str(outside)
    expect("outside_allowed_base", lambda: DriveAccess(config))
    config["client_url"] = "http://127.0.0.1:10081/other"
    expect("invalid_config", lambda: DriveAccess(config))


def test_list_sorted_pages_and_unchanged_content(setup):
    access, local, _, _ = setup
    for name in ["c.md", "A.md", "b.txt"]:
        (local / name).write_text(name, encoding="utf-8")
    first = access.list_directory("test", limit=2)
    assert [item["name"] for item in first["items"]] == ["A.md", "b.txt"]
    assert first["next_cursor"] == 2 and first["truncated"]
    second = access.list_directory("test", offset=2, limit=2)
    assert [item["name"] for item in second["items"]] == ["c.md"]
    assert second["next_cursor"] is None and not second["truncated"]
    assert str(local) not in json.dumps(first)
    assert (local / "A.md").read_text() == "A.md"


def test_search_only_names_and_bounded_depth(setup, monkeypatch):
    access, local, _, config = setup
    (local / "target.md").write_text("fictional content", encoding="utf-8")
    (local / "other.md").write_text("target only in body", encoding="utf-8")
    (local / "nested").mkdir()
    (local / "nested" / "target.txt").write_text("nested", encoding="utf-8")
    config["max_depth"] = 0
    access = DriveAccess(config)
    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("no contents")))
    found = access.search_files("test", "TARGET")
    assert [item["path"] for item in found["items"]] == ["target.md"]
    assert found["truncated"] and found["search_kind"] == "filename"


def test_traversal_budget_marks_incomplete_results(setup):
    _, local, _, config = setup
    for index in range(4):
        (local / f"{index}.txt").write_text("fiction", encoding="utf-8")
    config["max_entries"] = 2
    access = DriveAccess(config)
    listed = access.list_directory("test")
    assert len(listed["items"]) == 2 and listed["scan_truncated"]
    found = access.search_files("test", ".txt")
    assert len(found["items"]) == 2 and found["truncated"]
    assert found["scanned_entries"] == 2


def test_local_text_reads_without_native_access(setup, monkeypatch):
    access, local, _, _ = setup
    (local / "allow.md").write_bytes(b"fictional text\n")
    monkeypatch.setattr(access, "_native", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no native")))
    got = access.read_text("test", "allow.md")
    assert got["text"] == "fictional text\n" and got["source"] == "local"
    assert got["status"] == "read" and not got["truncated"]
    assert got["sha256"] == hashlib.sha256(b"fictional text\n").hexdigest()


def test_truncated_unicode_does_not_error_at_multibyte_boundary(setup):
    access, local, _, _ = setup
    (local / "allow.md").write_text("甲乙丙", encoding="utf-8")
    got = access.read_text("test", "allow.md", max_bytes=4)
    assert got["text"] == "甲" and got["bytes_read"] == 4 and got["truncated"]
    assert got["sha256"] is None


def test_binary_and_wrong_extension_denied(setup):
    access, local, _, _ = setup
    (local / "fake.md").write_bytes(b"text\0hidden")
    (local / "a.pdf").write_bytes(b"%PDF")
    expect("binary_denied", lambda: access.read_text("test", "fake.md"))
    expect("extension_denied", lambda: access.read_text("test", "a.pdf"))


def meta(name="allow.md", size=13, docid="gns://FICTIONAL/TEST/FILE"):
    return {"cacheInfo": [{"name": name, "size": size, "docid": docid, "isDir": False,
                           "state": 1, "type": "1"}]}


def test_unknown_empty_and_verified_empty_are_distinct(setup, monkeypatch):
    access, local, _, _ = setup
    (local / "allow.md").write_bytes(b"")
    monkeypatch.setattr(access, "_native", lambda *a, **k: {"cacheInfo": []})
    expect("empty_or_pending", lambda: access.read_text("test", "allow.md"))
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta(docid=""))
    expect("empty_or_pending", lambda: access.read_text("test", "allow.md"))
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta(size=0))
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    got = access.read_text("test", "allow.md")
    assert got["status"] == "verified_empty" and got["text"] == ""


@pytest.mark.parametrize("payload", [meta(docid="gns://OTHER/FILE"), meta(docid="gns://FICTIONAL/TEST-OTHER/FILE"),
                                     meta(name="other.md"), meta(size=-1), meta(size=True),
                                     {"cacheInfo": [dict(meta()["cacheInfo"][0], isDir=True)]}])
def test_cache_metadata_must_match_exact_target(setup, monkeypatch, payload):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"")
    (cache / "allow.md").write_bytes(b"fictional text")
    monkeypatch.setattr(access, "_native", lambda *a, **k: payload)
    expect("metadata_mismatch", lambda: access.read_text("test", "allow.md"))


def test_ads_identity_mismatch_blocks_cache_read(setup, monkeypatch):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"")
    (cache / "allow.md").write_bytes(b"fictionaltext")
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta())
    monkeypatch.setattr(access, "_read_docid", lambda *a: "gns://FICTIONAL/TEST/OTHER")
    expect("metadata_mismatch", lambda: access.read_text("test", "allow.md"))


def test_existing_matching_cache_is_used_without_download(setup, monkeypatch):
    access, local, cache, _ = setup
    body = b"fictionaltext"
    (local / "allow.md").write_bytes(b"")
    (cache / "allow.md").write_bytes(body)
    calls = []
    def native(method, relpath, **kwargs):
        calls.append((method, relpath))
        assert method == "GetInfoByPath"
        return meta(size=len(body))
    monkeypatch.setattr(access, "_native", native)
    monkeypatch.setattr(access, "_read_docid", lambda *a: "gns://FICTIONAL/TEST/FILE")
    got = access.read_text("test", "allow.md")
    assert got["source"] == "cache" and got["text"] == body.decode()
    assert all(rel == "fictional\\test\\allow.md" for _, rel in calls)
    assert str(cache) not in json.dumps(got)


def test_accepted_download_requires_entity_and_rechecks_metadata(setup, monkeypatch):
    access, local, cache, _ = setup
    body = b"fictionaltext"
    (local / "allow.md").write_bytes(b"")
    (cache / "allow.md").write_bytes(b"")
    calls = []
    def native(method, relpath, **kwargs):
        calls.append(method)
        if method == "RequestDownloadFile":
            (cache / "allow.md").write_bytes(body)
            return None
        return meta(size=len(body))
    monkeypatch.setattr(access, "_native", native)
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    got = access.read_text("test", "allow.md")
    assert got["source"] == "hydrated_cache" and got["text"] == body.decode()
    assert calls == ["GetInfoByPath", "RequestDownloadFile", "GetInfoByPath"]


def test_http200_without_entity_is_pending(setup, monkeypatch):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"")
    (cache / "allow.md").write_bytes(b"")
    monkeypatch.setattr(access, "_native", lambda method, *a, **k: meta() if method == "GetInfoByPath" else None)
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    monkeypatch.setattr(drive_core, "HYDRATION_TIMEOUT_SECONDS", 0.01)
    expect("hydration_pending", lambda: access.read_text("test", "allow.md"))


def test_large_placeholder_not_automatically_downloaded(setup, monkeypatch):
    access, local, _, _ = setup
    (local / "allow.md").write_bytes(b"")
    def native(method, *args, **kwargs):
        assert method == "GetInfoByPath"
        return meta(size=129)
    monkeypatch.setattr(access, "_native", native)
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    expect("hydration_limit", lambda: access.read_text("test", "allow.md"))


def test_wrong_cache_entity_size_not_read(setup, monkeypatch):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"")
    (cache / "allow.md").write_bytes(b"wrong")
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta(size=13))
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    expect("size_mismatch", lambda: access.read_text("test", "allow.md"))


def test_metadata_changed_before_cache_read_is_rejected(setup, monkeypatch):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"")
    (cache / "allow.md").write_bytes(b"fictionaltext")
    replies = iter([meta(), meta(docid="gns://FICTIONAL/TEST/CHANGED")])
    monkeypatch.setattr(access, "_native", lambda *a, **k: next(replies))
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    expect("metadata_changed", lambda: access.read_text("test", "allow.md"))


def test_cache_reparse_file_is_denied(setup, monkeypatch):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"")
    target = cache / "allow.md"
    target.write_bytes(b"fictionaltext")
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta())
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    original = drive_core._is_reparse
    inode = target.lstat().st_ino
    monkeypatch.setattr(drive_core, "_is_reparse", lambda info: original(info) or info.st_ino == inode)
    expect("reparse_denied", lambda: access.read_text("test", "allow.md"))


def test_native_routes_payload_and_errors_are_fixed(setup):
    access, _, _, _ = setup
    captured = []
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit): return b'{"cacheInfo": []}'
    class Opener:
        def open(self, request, **kwargs):
            captured.append(request)
            return Response()
    access._opener = Opener()
    assert access._native("GetInfoByPath", "fictional\\test\\allow.md") == {"cacheInfo": []}
    assert captured[0].full_url == drive_core.CLIENT_URL + "/cache?method=GetInfoByPath"
    assert json.loads(captured[0].data) == {"relPath": ["fictional\\test\\allow.md"]}
    expect("method_denied", lambda: access._native("RequestDownloadDir", "fictional"))
    class ErrorOpener:
        def open(self, *args, **kwargs):
            raise HTTPError("http://fictional", 400, "PRIVATE RESPONSE", {}, io.BytesIO(b"PRIVATE BODY"))
    access._opener = ErrorOpener()
    error = expect("client_http_error", lambda: access._native("GetInfoByPath", "fictional"))
    assert "PRIVATE" not in str(error)
    class RedirectOpener:
        def open(self, *args, **kwargs):
            raise HTTPError("http://fictional", 307, "PRIVATE LOCATION", {}, io.BytesIO(b"PRIVATE BODY"))
    access._opener = RedirectOpener()
    expect("client_redirect_denied", lambda: access._native("GetInfoByPath", "fictional"))


def test_read_utf16_bom_and_utf16_ads(setup, monkeypatch):
    access, local, _, _ = setup
    file = local / "allow.md"
    file.write_bytes("虚构文本".encode("utf-16"))
    assert access.read_text("test", "allow.md")["text"] == "虚构文本"
    file.write_bytes(b"")
    if os.name == "nt":
        with open(str(file) + ":docId", "wb") as stream:
            stream.write("gns://FICTIONAL/TEST/FILE".encode("utf-16-le"))
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta(size=0))
    assert access.read_text("test", "allow.md")["status"] == "verified_empty"


def test_cache_config_namespace_cannot_escape_root(setup):
    _, _, _, config = setup
    config["roots"]["test"]["cache_rel_root"] = "fictional\\..\\other"
    expect("invalid_path", lambda: DriveAccess(config))
    config["roots"]["test"]["cache_rel_root"] = "fictional\\test"
    config["roots"]["test"]["docid"] = "gns://FICTIONAL/TEST\n"
    expect("invalid_config", lambda: DriveAccess(config))


def test_config_load_only_explicit_protected_file(setup, tmp_path):
    _, _, _, config = setup
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    assert load_config(path)["max_read_bytes"] == 128
    expect("invalid_config", lambda: load_config("relative/config.json"))


def test_reparse_targets_are_rejected_and_not_search_traversed(setup, monkeypatch):
    access, local, _, _ = setup
    (local / "linked").mkdir()
    (local / "linked" / "allow.md").write_text("fictional", encoding="utf-8")
    original = drive_core._is_reparse
    linked_inode = (local / "linked").lstat().st_ino
    monkeypatch.setattr(drive_core, "_is_reparse", lambda info: original(info) or info.st_ino == linked_inode)
    expect("reparse_denied", lambda: access.read_text("test", "linked/allow.md"))
    found = access.search_files("test", "allow")
    assert found["items"] == [] and found["skipped_entries"] == 1


def test_root_replacement_is_detected(setup):
    access, local, _, _ = setup
    local.rename(local.with_name("old_local"))
    local.mkdir()
    expect("boundary_changed", lambda: access.list_directory("test"))


def test_read_detects_change_after_open(setup, monkeypatch):
    access, local, _, _ = setup
    file = local / "allow.md"
    file.write_bytes(b"fictional")
    original = os.fstat
    calls = 0
    def fstat(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            with file.open("ab") as stream:
                stream.write(b" changed")
        return original(fd)
    monkeypatch.setattr(os, "fstat", fstat)
    expect("file_changed", lambda: access.read_text("test", "allow.md"))


@pytest.fixture
def writable(setup, tmp_path):
    _, local, cache, config = setup
    staging = tmp_path / "private-staging"
    staging.mkdir()
    config["roots"]["test"]["writable"] = True
    config["staging_root"] = str(staging)
    return DriveAccess(config), local, cache, staging, config


def test_writes_default_denied_without_explicit_root_authorization(setup):
    access, local, _, _ = setup
    expect("write_denied", lambda: access.create_directory("test", "folder"))
    expect("write_denied", lambda: access.write_text("test", "new.md", "fiction"))
    assert list(local.iterdir()) == []


def test_writable_must_be_boolean_and_staging_outside_all_roots(setup):
    _, local, cache, config = setup
    config["roots"]["test"]["writable"] = "true"
    expect("invalid_config", lambda: DriveAccess(config))
    config["roots"]["test"]["writable"] = True
    config["staging_root"] = str(cache)
    expect("invalid_config", lambda: DriveAccess(config))
    config["staging_root"] = str(local.parent)
    expect("invalid_config", lambda: DriveAccess(config))


def test_create_single_directory_no_recursive_or_overwrite(writable):
    access, local, _, _, _ = writable
    result = access.create_directory("test", "folder")
    assert result["status"] == "created" and result["local_verified"]
    assert not result["cloud_version_verified"]
    assert (local / "folder").is_dir()
    expect("already_exists", lambda: access.create_directory("test", "folder"))
    expect("not_found", lambda: access.create_directory("test", "absent/nested"))
    expect("invalid_path", lambda: access.create_directory("test", "../outside"))


def test_new_text_x_mode_utf8_and_no_cloud_claim(writable, monkeypatch):
    access, local, _, staging, _ = writable
    monkeypatch.setattr(access, "_native", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no native")))
    text = "虚构内容\n"
    result = access.write_text("test", "new.md", text)
    assert (local / "new.md").read_bytes() == text.encode("utf-8")
    assert result["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert result["status"] == "created" and not result["cloud_version_verified"]
    assert list(staging.iterdir()) == []
    expect("already_exists", lambda: access.write_text("test", "new.md", "other"))
    assert (local / "new.md").read_bytes() == text.encode("utf-8")


@pytest.mark.parametrize("path,text,code", [("new.pdf", "fiction", "extension_denied"),
                                           ("new.md", "bad\0text", "invalid_text"),
                                           ("new.md", "a" * 129, "write_limit"),
                                           ("../new.md", "fiction", "invalid_path")])
def test_write_validation_happens_before_creation(writable, path, text, code):
    access, local, _, _, _ = writable
    expect(code, lambda: access.write_text("test", path, text))
    assert list(local.iterdir()) == []


def test_overwrite_requires_matching_hash_and_staging(writable):
    access, local, _, staging, config = writable
    target = local / "allow.md"
    target.write_bytes(b"fictional original")
    expect("invalid_argument", lambda: access.write_text("test", "allow.md", "changed", "invalid"))
    expect("hash_conflict", lambda: access.write_text("test", "allow.md", "changed", "0" * 64))
    assert target.read_bytes() == b"fictional original" and list(staging.iterdir()) == []
    config.pop("staging_root")
    access = DriveAccess(config)
    old_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    expect("staging_required", lambda: access.write_text("test", "allow.md", "changed", old_hash))
    assert target.read_bytes() == b"fictional original"


@pytest.mark.skipif(os.name != "nt", reason="Native ReplaceFileW and ADS require Windows")
def test_atomic_overwrite_preserves_sync_ads_on_windows(writable):
    access, local, _, staging, _ = writable
    target = local / "allow.md"
    target.write_bytes(b"fictional original")
    docid = "gns://FICTIONAL/TEST/FILE"
    with open(str(target) + ":docId", "wb") as stream:
        stream.write(docid.encode("utf-16-le"))
    old_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    result = access.write_text("test", "allow.md", "fictional replacement", old_hash)
    assert target.read_bytes() == b"fictional replacement"
    assert access._read_docid(target) == docid
    assert result["status"] == "updated" and result["local_verified"]
    backup = staging / result["backup_id"]
    assert backup.read_bytes() == b"fictional original"
    assert access._read_docid(backup) == docid
    assert list(staging.iterdir()) == [backup]
    assert str(staging) not in json.dumps(result)


def test_placeholder_must_not_be_overwritten_as_empty(writable, monkeypatch):
    access, local, _, _, _ = writable
    target = local / "allow.md"
    target.write_bytes(b"")
    empty_hash = hashlib.sha256(b"").hexdigest()
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta(size=13))
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    expect("placeholder_write_denied", lambda: access.write_text("test", "allow.md", "fiction", empty_hash))
    assert target.read_bytes() == b""
    monkeypatch.setattr(access, "_native", lambda *a, **k: {"cacheInfo": []})
    expect("empty_or_pending", lambda: access.write_text("test", "allow.md", "fiction", empty_hash))
    assert target.read_bytes() == b""


@pytest.mark.skipif(os.name != "nt", reason="Native atomic replacement requires Windows")
def test_verified_empty_can_be_overwritten(writable, monkeypatch):
    access, local, _, staging, _ = writable
    target = local / "allow.md"
    target.write_bytes(b"")
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta(size=0))
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    result = access.write_text("test", "allow.md", "fiction", hashlib.sha256(b"").hexdigest())
    assert result["status"] == "updated" and target.read_bytes() == b"fiction"
    backup = staging / result["backup_id"]
    assert backup.read_bytes() == b""
    assert list(staging.iterdir()) == [backup]


def test_overwrite_conflict_during_staging_preserves_new_version(writable, monkeypatch):
    access, local, _, staging, _ = writable
    target = local / "allow.md"
    target.write_bytes(b"fiction original")
    old_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    original = access._replacement_precondition
    calls = 0
    def precondition(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            target.write_bytes(b"user changed version")
        return original(*args)
    monkeypatch.setattr(access, "_replacement_precondition", precondition)
    expect("hash_conflict", lambda: access.write_text("test", "allow.md", "replacement", old_hash))
    assert target.read_bytes() == b"user changed version"
    assert list(staging.iterdir()) == []


def test_replace_failure_does_not_fall_back_to_truncate(writable, monkeypatch):
    access, local, _, staging, _ = writable
    target = local / "allow.md"
    target.write_bytes(b"fiction original")
    old_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    def fail(*args):
        raise AccessError("replace_failed", "fixed failure")
    monkeypatch.setattr(access, "_replace_preserving_metadata", fail)
    expect("replace_failed", lambda: access.write_text("test", "allow.md", "replacement", old_hash))
    assert target.read_bytes() == b"fiction original" and list(staging.iterdir()) == []


def test_write_reparse_target_and_parent_are_denied(writable, monkeypatch):
    access, local, _, _, _ = writable
    parent = local / "linked"
    parent.mkdir()
    target = local / "allow.md"
    target.write_bytes(b"fiction original")
    original = drive_core._is_reparse
    inodes = {parent.lstat().st_ino, target.lstat().st_ino}
    monkeypatch.setattr(drive_core, "_is_reparse", lambda info: original(info) or info.st_ino in inodes)
    expect("reparse_denied", lambda: access.write_text("test", "linked/new.md", "fiction"))
    expect("reparse_denied", lambda: access.create_directory("test", "linked/new"))
    expect("reparse_denied", lambda: access.write_text("test", "allow.md", "fiction", "0" * 64))
    assert target.read_bytes() == b"fiction original"


def test_sync_status_distinguishes_client_latest_and_cloud_proof(setup, monkeypatch):
    access, local, cache, _ = setup
    body = b"fictionaltext"
    (local / "allow.md").write_bytes(body)
    (cache / "allow.md").write_bytes(body)
    metadata = meta()
    metadata["cacheInfo"][0]["state"] = 3
    calls = []
    def native(method, *a, **k):
        calls.append(method)
        assert method == "GetInfoByPath"
        return metadata
    monkeypatch.setattr(access, "_native", native)
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    got = access.sync_status("test", "allow.md")
    assert got["client_state"] == 3 and got["client_state_name"] == "Latest"
    assert got["cache_content_matches_local"] is True and got["docid_validated"]
    assert got["local_sha256"] == hashlib.sha256(body).hexdigest()
    assert not got["cloud_version_verified"]
    assert "gns://" not in json.dumps(got) and str(cache) not in json.dumps(got)
    assert calls == ["GetInfoByPath"]


def test_sync_status_pending_does_not_read_unvalidated_cache(setup, monkeypatch):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"fiction local")
    (cache / "allow.md").write_bytes(b"unvalidated")
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta(docid=""))
    original = access._read_stable
    def read(*a, **k):
        assert k["cache"] is False
        return original(*a, **k)
    monkeypatch.setattr(access, "_read_stable", read)
    got = access.sync_status("test", "allow.md")
    assert got["status"] == "metadata_pending" and got["remote_size"] is None
    assert got["cache_sha256"] is None and got["cache_content_matches_local"] is None
    assert got["cache_exists"] and not got["docid_validated"]


def test_sync_status_large_file_reports_size_without_hash(setup, monkeypatch):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"a" * 129)
    (cache / "allow.md").write_bytes(b"a" * 129)
    monkeypatch.setattr(access, "_native", lambda *a, **k: meta(size=129))
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    monkeypatch.setattr(access, "_read_stable", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no hash")))
    got = access.sync_status("test", "allow.md")
    assert got["local_size"] == got["cache_size"] == 129
    assert got["local_sha256"] is None and got["cache_sha256"] is None


def test_refresh_placeholder_waits_for_latest_entity_without_overwriting_local(setup, monkeypatch):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"")
    (cache / "allow.md").write_bytes(b"older")
    calls = []
    state = 2
    body = b"fictionaltext"
    def native(method, relpath, **kwargs):
        nonlocal state
        calls.append((method, relpath))
        if method == "RequestDownloadFile":
            (cache / "allow.md").write_bytes(body)
            state = 3
            return None
        value = meta(size=len(body))
        value["cacheInfo"][0]["state"] = state
        return value
    monkeypatch.setattr(access, "_native", native)
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    got = access.refresh_file("test", "allow.md")
    assert got["status"] == "cache_refreshed" and got["request_accepted"]
    assert got["client_state_name"] == "Latest" and got["cache_size"] == len(body)
    assert got["cache_content_matches_local"] is False and not got["cloud_version_verified"]
    assert (local / "allow.md").read_bytes() == b""
    assert [method for method, _ in calls].count("RequestDownloadFile") == 1
    assert all(path == "fictional\\test\\allow.md" for _, path in calls)


def test_refresh_http200_without_latest_state_is_pending(setup, monkeypatch):
    access, local, cache, _ = setup
    (local / "allow.md").write_bytes(b"fictionaltext")
    (cache / "allow.md").write_bytes(b"fictionaltext")
    monkeypatch.setattr(access, "_native", lambda method, *a, **k: meta() if method == "GetInfoByPath" else None)
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    monkeypatch.setattr(drive_core, "HYDRATION_TIMEOUT_SECONDS", 0.01)
    expect("refresh_pending", lambda: access.refresh_file("test", "allow.md"))


def test_refresh_large_or_unindexed_target_does_not_request_download(setup, monkeypatch):
    access, local, _, _ = setup
    (local / "allow.md").write_bytes(b"fiction")
    def native(method, *a, **k):
        assert method == "GetInfoByPath"
        return meta(size=129)
    monkeypatch.setattr(access, "_native", native)
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    expect("hydration_limit", lambda: access.refresh_file("test", "allow.md"))
    monkeypatch.setattr(access, "_native", lambda *a, **k: {"cacheInfo": []})
    expect("metadata_pending", lambda: access.refresh_file("test", "allow.md"))


@pytest.mark.parametrize("state,remote_size,cache_body", [(4, 13, b"fictionaltext"),
                                                        (2, 5, b"older"),
                                                        (2, 13, b"differenttext")])
def test_refresh_conflicting_local_versions_never_download(setup, monkeypatch, state, remote_size, cache_body):
    access, local, cache, _ = setup
    body = b"fictionaltext"
    (local / "allow.md").write_bytes(body)
    (cache / "allow.md").write_bytes(cache_body)
    def native(method, *a, **k):
        assert method == "GetInfoByPath"
        metadata = meta(size=remote_size)
        metadata["cacheInfo"][0]["state"] = state
        return metadata
    monkeypatch.setattr(access, "_native", native)
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    expect("sync_conflict", lambda: access.refresh_file("test", "allow.md"))
    assert (local / "allow.md").read_bytes() == body


def test_refresh_latest_matching_content_skips_download(setup, monkeypatch):
    access, local, cache, _ = setup
    body = b"fictionaltext"
    (local / "allow.md").write_bytes(body)
    (cache / "allow.md").write_bytes(body)
    def native(method, *a, **k):
        assert method == "GetInfoByPath"
        metadata = meta(size=len(body))
        metadata["cacheInfo"][0]["state"] = 3
        return metadata
    monkeypatch.setattr(access, "_native", native)
    monkeypatch.setattr(access, "_read_docid", lambda *a: None)
    got = access.refresh_file("test", "allow.md")
    assert got["status"] == "already_current" and not got["request_accepted"]
    assert got["cache_content_matches_local"] is True and not got["cloud_version_verified"]


def test_explicit_base_policy_is_required_and_rejects_broad_roots(setup):
    _, _, _, config = setup
    config.pop("protection")
    expect("invalid_config", lambda: DriveAccess(config))
    config["protection"] = {"allowed_base_paths": [str(Path.cwd().anchor)]}
    expect("invalid_config", lambda: DriveAccess(config))
    config["protection"] = {"allowed_base_paths": [str(Path.home())]}
    with pytest.raises(AccessError):
        DriveAccess(config)


def test_cache_and_staging_need_independent_base_authorization(setup, tmp_path):
    _, local, _, config = setup
    config["protection"]["allowed_base_paths"] = [str(local)]
    expect("outside_allowed_base", lambda: DriveAccess(config))
    config["protection"]["allowed_base_paths"] = [str(tmp_path / "local"), str(tmp_path / "cache")]
    staging = tmp_path / "staging-outside-policy"
    staging.mkdir()
    config["staging_root"] = str(staging)
    expect("outside_allowed_base", lambda: DriveAccess(config))


def test_real_symlink_target_is_rejected(setup, tmp_path):
    access, local, _, _ = setup
    other = tmp_path / "other"
    other.mkdir()
    (other / "fixture.md").write_bytes(b"fictional")
    linked = local / "linked"
    try:
        linked.symlink_to(other, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("This platform/account cannot create symlinks")
    expect("reparse_denied", lambda: access.read_text("test", "linked/fixture.md"))
    assert access.search_files("test", "fixture")["items"] == []


@pytest.mark.skipif(os.name == "nt", reason="Capability rejection applies outside Windows")
def test_non_windows_overwrite_reports_capability_and_preserves_file(writable):
    access, local, _, staging, _ = writable
    target = local / "allow.md"
    target.write_bytes(b"fiction original")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    expect("atomic_replace_unavailable", lambda: access.write_text("test", "allow.md", "replacement", digest))
    assert target.read_bytes() == b"fiction original" and list(staging.iterdir()) == []


def test_list_roots_exposes_safe_metadata_without_host_paths(writable):
    access, local, cache, staging, _ = writable
    info = access.list_roots(check_client=False)
    assert info["ok"] is True
    assert info["roots"] == [{"alias": "test", "writable": True, "available": True}]
    assert info["limits"]["allowed_extensions"] == [".md", ".txt"]
    assert info["limits"]["overwrite_supported"] is (os.name == "nt")
    assert info["client_reachable"] is None
    serialized = json.dumps(info, ensure_ascii=False)
    assert str(local) not in serialized
    assert str(cache) not in serialized
    assert str(staging) not in serialized
    assert "gns://" not in serialized


def test_configurable_allowed_extensions_enforces_curated_allowlist(setup):
    _, local, _, config = setup
    (local / "meta.json").write_bytes(b'{"synthetic": true}\n')
    access_default = DriveAccess(config)
    expect("extension_denied", lambda: access_default.read_text("test", "meta.json"))

    config["allowed_extensions"] = [".md", ".txt", ".JSON", ".yaml"]
    access_custom = DriveAccess(config)
    got = access_custom.read_text("test", "meta.json")
    assert got["ok"] is True and got["text"] == '{"synthetic": true}\n'

    config["allowed_extensions"] = [".md", ".exe"]
    expect("invalid_config", lambda: DriveAccess(config))
    config["allowed_extensions"] = []
    expect("invalid_config", lambda: DriveAccess(config))

