import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest
from buaa_drive_local import runtime
from buaa_drive_local.core import AccessError

def test_guard_is_required_before_config(monkeypatch):
    monkeypatch.delenv("BUAA_DRIVE_GUARD", raising=False)
    monkeypatch.setenv("BUAA_DRIVE_CONFIG_DIR", "never-read")
    monkeypatch.setattr(runtime, "load_config", lambda *_: pytest.fail("must not read"))
    assert runtime.run_action("read_text", "workspace", "a.md")["error"] == "protection_required"

@pytest.mark.parametrize("out,code", [("[Unlocked] ok\n",0),("[UnlockedExtra] no\n",0),("[Unlocked] ok\nextra\n",0),("[Unlocked] ok\n",1)])
def test_command_exact_success(monkeypatch,out,code):
    monkeypatch.setattr(runtime.subprocess,"run",lambda *a,**k:SimpleNamespace(returncode=code,stdout=out))
    env={"BUAA_DRIVE_GUARD":json.dumps({"mode":"command","argv":[sys.executable,"-V"],"expected_prefix":"[Unlocked]"})}
    if out == "[Unlocked] ok\n" and code==0: assert runtime.require_protection(env)["verified"]
    else:
        with pytest.raises(AccessError): runtime.require_protection(env)

def test_synthetic_marker_never_proves_encryption(tmp_path):
    p=tmp_path/'marker';p.write_bytes(('a'*32+'\n').encode('ascii'))
    policy={"mode":"synthetic_marker","synthetic_only":True,"marker":str(p),"expected":"a"*32}
    assert runtime.require_protection({"BUAA_DRIVE_GUARD":json.dumps(policy)})["encryption_verified"] is False
    policy['synthetic_only']=False
    with pytest.raises(AccessError): runtime.require_protection({"BUAA_DRIVE_GUARD":json.dumps(policy)})

def test_arbitrary_action_denied():
    assert runtime.run_action("delete_file")["error"]=="action_denied"

def test_marker_scope_cannot_open_another_root(monkeypatch,tmp_path):
    from types import SimpleNamespace
    local=tmp_path/'AI-Access-Test-demo';cache=tmp_path/'cache';state=tmp_path/'state'
    local.mkdir();cache.mkdir();state.mkdir()
    token='a'*32;marker=state/'marker';marker.write_bytes((token+'\n').encode())
    policy={"mode":"synthetic_marker","synthetic_only":True,"marker":str(marker),"expected":token,
            "scope_roots":{"local_root":str(local),'cache_root':str(cache),'docid':'gns://FICTIONAL/TEST'}}
    env={"BUAA_DRIVE_GUARD":json.dumps(policy),'BUAA_DRIVE_CONFIG_DIR':str(state)}
    config={'synthetic_only':True}
    monkeypatch.setattr(runtime,'load_config',lambda *_:config)
    binding=SimpleNamespace(local=local,cache=cache,docid='gns://FICTIONAL/TEST')
    access=SimpleNamespace(_roots={'workspace':binding},_allowed_bases=(state,))
    monkeypatch.setattr(runtime,'DriveAccess',lambda *_:access)
    assert runtime.get_access(env) is access
    policy['scope_roots']['docid']='gns://FICTIONAL/OTHER'
    env['BUAA_DRIVE_GUARD']=json.dumps(policy)
    with pytest.raises(AccessError):runtime.get_access(env)

def test_cli_write_does_not_read_stdin_before_guard(monkeypatch):
    from buaa_drive_local import cli
    monkeypatch.delenv('BUAA_DRIVE_GUARD',raising=False)
    class NoRead:
        def read(self,*_):pytest.fail('stdin must not be read')
    monkeypatch.setattr(cli.sys,'stdin',NoRead())
    assert cli.main(['write','fixture.md'])==1
