"""Runtime policy gate, CLI, and MCP server protocol tests."""
from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from buaa_drive_local import cli, runtime, server
from buaa_drive_local.core import AccessError, DriveAccess


def test_guard_is_required_before_config(monkeypatch):
    monkeypatch.delenv("BUAA_DRIVE_GUARD", raising=False)
    monkeypatch.setenv("BUAA_DRIVE_CONFIG_DIR", "never-read")
    monkeypatch.setattr(runtime, "load_config", lambda *_: pytest.fail("must not read"))
    assert runtime.run_action("read_text", "workspace", "a.md")["error"] == "protection_required"


@pytest.mark.parametrize(
    ("out", "code"),
    [
        ("[Unlocked] ok\n", 0),
        ("[UnlockedExtra] no\n", 0),
        ("[Unlocked] ok\nextra\n", 0),
        ("[Unlocked] ok\n", 1),
    ],
)
def test_command_exact_success(monkeypatch, out, code):
    monkeypatch.setattr(
        runtime.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=code, stdout=out),
    )
    env = {
        "BUAA_DRIVE_GUARD": json.dumps({
            "mode": "command",
            "argv": [sys.executable, "-V"],
            "expected_prefix": "[Unlocked]",
        })
    }
    if out == "[Unlocked] ok\n" and code == 0:
        assert runtime.require_protection(env)["verified"]
    else:
        with pytest.raises(AccessError):
            runtime.require_protection(env)


def test_synthetic_marker_never_proves_encryption(tmp_path):
    marker = tmp_path / "marker"
    marker.write_bytes(("a" * 32 + "\n").encode("ascii"))
    policy = {
        "mode": "synthetic_marker",
        "synthetic_only": True,
        "marker": str(marker),
        "expected": "a" * 32,
    }
    assert runtime.require_protection({"BUAA_DRIVE_GUARD": json.dumps(policy)})["encryption_verified"] is False
    policy["synthetic_only"] = False
    with pytest.raises(AccessError):
        runtime.require_protection({"BUAA_DRIVE_GUARD": json.dumps(policy)})


def test_arbitrary_action_denied():
    assert runtime.run_action("delete_file")["error"] == "action_denied"


def test_marker_scope_cannot_open_another_root(monkeypatch, tmp_path):
    local = tmp_path / "AI-Access-Test-demo"
    cache = tmp_path / "cache"
    state = tmp_path / "state"
    local.mkdir()
    cache.mkdir()
    state.mkdir()
    token = "a" * 32
    marker = state / "marker"
    marker.write_bytes((token + "\n").encode("ascii"))
    policy = {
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
    env = {"BUAA_DRIVE_GUARD": json.dumps(policy), "BUAA_DRIVE_CONFIG_DIR": str(state)}
    config = {"synthetic_only": True}
    monkeypatch.setattr(runtime, "load_config", lambda *_: config)
    binding = SimpleNamespace(local=local, cache=cache, docid="gns://FICTIONAL/TEST")
    access = SimpleNamespace(_roots={"workspace": binding}, _allowed_bases=(state,))
    monkeypatch.setattr(runtime, "DriveAccess", lambda *_: access)
    assert runtime.get_access(env) is access
    policy["scope_roots"]["docid"] = "gns://FICTIONAL/OTHER"
    env["BUAA_DRIVE_GUARD"] = json.dumps(policy)
    with pytest.raises(AccessError):
        runtime.get_access(env)


def test_cli_write_does_not_read_stdin_before_guard(monkeypatch):
    monkeypatch.delenv("BUAA_DRIVE_GUARD", raising=False)

    class NoRead:
        def read(self, *_):
            pytest.fail("stdin must not be read")

    monkeypatch.setattr(cli.sys, "stdin", NoRead())
    assert cli.main(["write", "fixture.md"]) == 1


def test_cli_utf8_stdin_buffer_and_roots_output(monkeypatch, tmp_path, capsys):
    local = tmp_path / "AI-Access-Test-12345678"
    cache = tmp_path / "cache"
    state = tmp_path / "state"
    staging = state / "staging"
    for p in (local, cache, state, staging):
        p.mkdir()
    token = "b" * 32
    marker = state / "marker"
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
                "cache_rel_root": "fictional\\test",
                "docid": "gns://FICTIONAL/TEST",
                "writable": True,
            }
        },
        "staging_root": str(staging),
    }
    (state / "config.json").write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("BUAA_DRIVE_GUARD", json.dumps(guard))
    monkeypatch.setenv("BUAA_DRIVE_CONFIG_DIR", str(state))

    payload_text = "# 中文标题\n内容无乱码\n"
    fake_stdin = io.TextIOWrapper(io.BytesIO(payload_text.encode("utf-8")), encoding="ascii")
    monkeypatch.setattr(cli.sys, "stdin", fake_stdin)
    assert cli.main(["write", "note.md"]) == 0
    written_out = json.loads(capsys.readouterr().out)
    assert written_out["ok"] is True and written_out["status"] == "created"
    assert (local / "note.md").read_text(encoding="utf-8") == payload_text

    assert cli.main(["roots"]) == 0
    roots_out = json.loads(capsys.readouterr().out)
    assert roots_out["ok"] is True
    assert roots_out["guard_mode"] == "synthetic_marker"
    assert roots_out["synthetic_only"] is True
    assert roots_out["roots"] == [{"alias": "workspace", "writable": True, "available": True}]
    assert str(local) not in json.dumps(roots_out, ensure_ascii=False)


def test_mcp_server_catalog_annotations_and_error_flag(monkeypatch):
    tools = asyncio.run(server.mcp.list_tools())
    by_name = {t.name: t for t in tools}
    assert set(by_name) == runtime.ACTION_NAMES
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.open_world_hint is False

    assert by_name["list_roots"].annotations.read_only_hint is True
    assert by_name["read_text"].annotations.read_only_hint is True
    assert by_name["write_text"].annotations.destructive_hint is True
    assert by_name["create_directory"].annotations.destructive_hint is False

    monkeypatch.delenv("BUAA_DRIVE_GUARD", raising=False)
    err = asyncio.run(server.mcp.call_tool("read_text", {"path": "a.md"}))
    assert err.is_error is True
    assert err.structured_content["ok"] is False
    assert err.structured_content["error"] == "protection_required"

    monkeypatch.setattr(
        server,
        "run_action",
        lambda action, *a, **k: {"ok": True, "action": action, "roots": [{"alias": "workspace", "writable": False, "available": True}]},
    )
    ok = asyncio.run(server.mcp.call_tool("list_roots", {"check_client": False}))
    assert ok.is_error is False
    assert ok.structured_content["ok"] is True
