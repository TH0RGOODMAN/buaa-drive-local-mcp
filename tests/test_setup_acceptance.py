import json
import os
from pathlib import Path
from types import SimpleNamespace
import pytest
from buaa_drive_local import acceptance, setup
from buaa_drive_local.core import AccessError

class Reply:
    status=200
    def __init__(self,data):self.data=data
    def __enter__(self):return self
    def __exit__(self,*a):pass
    def read(self,*a):return self.data

def test_new_metadata_empty_is_pending(monkeypatch):
    monkeypatch.setattr(setup,'build_opener',lambda *a:SimpleNamespace(open=lambda *a,**k:Reply(b'{"cacheInfo":[]}')))
    assert setup.metadata('Example\\New')=={}

def test_refresh_is_only_the_exact_acceptance_subfolder(monkeypatch,tmp_path):
    local=tmp_path/'AI-Access-Test-example';local.mkdir()
    called=[]
    access=SimpleNamespace(_root=lambda a:SimpleNamespace(local=local,cache_rel='Example\\Test',docid='gns://EXAMPLE/TEST'),
        list_directory=lambda *a,**k:{'items':[{'name':'fixture.md','type':'file','size':40}], 'truncated':False,'skipped_entries':0},
        _native=lambda *a:{'cacheInfo':[{'isDir':True,'docid':'gns://EXAMPLE/TEST/FOLDER'}]})
    monkeypatch.setattr(acceptance,'require_protection',lambda:None)
    def send(req,**k):called.append(json.loads(req.data));return Reply(b'')
    monkeypatch.setattr(acceptance,'build_opener',lambda *a:SimpleNamespace(open=send))
    assert acceptance.refresh_synthetic_namespace(access,'workspace','acceptance-example')
    assert called==[{'relPath':'Example\\Test\\acceptance-example'}]
    access.list_directory=lambda *a,**k:{'items':[{'name':'unknown','type':'file','size':40}], 'truncated':False,'skipped_entries':0}
    with pytest.raises(AccessError):acceptance.refresh_synthetic_namespace(access,'workspace','acceptance-example')

def test_test_root_fallback_rejects_unexpected_content(monkeypatch,tmp_path):
    local=tmp_path/'AI-Access-Test-12345678';cache=tmp_path/'cache';local.mkdir();cache.mkdir()
    (local/'acceptance-12345678').mkdir();(local/'acceptance-12345678'/'fixture.md').write_bytes(b'personal material')
    root=SimpleNamespace(local=local,cache=cache,cache_rel='Example\\Test',docid='gns://EXAMPLE/TEST')
    access=SimpleNamespace(_root=lambda *_:root,
        list_directory=lambda *a,**k:{'items':[{'name':'fixture.md','type':'file','size':17}],'truncated':False,'skipped_entries':0},
        _native=lambda *a:{'cacheInfo':[]},
        _path=lambda r,parts,cache=False:(root.cache if cache else root.local).joinpath(*parts),
        _read_stable=lambda *a,**k:(b'personal material',17,False))
    monkeypatch.setenv('BUAA_DRIVE_CONFIG_DIR',str(tmp_path))
    monkeypatch.setattr(acceptance,'load_config',lambda *_:{'synthetic_only':True,'bootstrap_scope':{'local_root':str(local),'cache_root':str(cache),'docid':root.docid}})
    with pytest.raises(AccessError) as caught:acceptance.refresh_synthetic_namespace(access,'workspace','acceptance-12345678')
    assert caught.value.code=='refresh_denied'


@pytest.fixture
def setup_paths(tmp_path):
    local = tmp_path / 'sync'
    cache = tmp_path / 'cache'
    state = tmp_path / 'state'
    for path in (local, cache, state):
        path.mkdir()
    args = ['--storage-root', str(state), '--sync-root', str(local),
            '--cache-root', str(cache), '--cache-rel-root', 'Example\\Root']
    return local, cache, state, args


def mock_setup_client(monkeypatch, cache, *, pending_ads=0, wrong_ads=False):
    calls = {'child_metadata': 0, 'child_ads': 0, 'sleeps': 0}
    clock = {'value': 0}

    def metadata(rel):
        if rel == 'Example\\Root':
            return {'isDir': True, 'docid': 'gns://FICTIONAL/ROOT'}
        child = rel.rsplit('\\', 1)[1]
        (cache / child).mkdir(exist_ok=True)
        calls['child_metadata'] += 1
        return {'isDir': True, 'docid': 'gns://FICTIONAL/ROOT/' + child}

    def docid(path):
        if path == cache:
            return 'gns://FICTIONAL/ROOT'
        calls['child_ads'] += 1
        if calls['child_ads'] <= pending_ads:
            return None
        return 'gns://FICTIONAL/OTHER' if wrong_ads else 'gns://FICTIONAL/ROOT/' + path.name

    def sleep(seconds):
        calls['sleeps'] += 1
        clock['value'] += seconds

    monkeypatch.setattr(setup, 'metadata', metadata)
    monkeypatch.setattr(setup, 'sync_docid', docid)
    monkeypatch.setattr(setup.time, 'monotonic', lambda: clock['value'])
    monkeypatch.setattr(setup.time, 'sleep', sleep)
    return calls


@pytest.mark.parametrize('side', ['local', 'cache'])
def test_setup_rejects_overlapping_state_before_any_write(setup_paths, monkeypatch, capsys, side):
    local, cache, state, args = setup_paths
    overlap = (local if side == 'local' else cache) / 'state'
    overlap.mkdir()
    args[1] = str(overlap)
    monkeypatch.setattr(setup, 'metadata', lambda *_: pytest.fail('must not query client'))
    assert setup.main(args) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'storage_overlap'
    assert list(overlap.iterdir()) == []
    assert list(local.iterdir()) == ([overlap] if side == 'local' else [])
    assert list(cache.iterdir()) == ([overlap] if side == 'cache' else [])


def test_setup_waits_for_delayed_ads_and_completes(setup_paths, monkeypatch, capsys):
    local, cache, state, args = setup_paths
    calls = mock_setup_client(monkeypatch, cache, pending_ads=1)
    assert setup.main(args) == 0
    assert json.loads(capsys.readouterr().out)['ok'] is True
    assert calls['child_metadata'] == calls['child_ads'] == 2
    assert calls['sleeps'] == 1
    config = json.loads((state / 'config.json').read_text(encoding='utf-8'))
    guard = json.loads((state / 'guard.json').read_text(encoding='utf-8'))
    assert config['roots']['workspace']['local_root'] == guard['scope_roots']['local_root']
    assert config['roots']['workspace']['docid'] == guard['scope_roots']['docid']
    assert (state / 'Start-MCP.ps1').is_file()


def test_setup_rejects_actual_ads_mismatch_without_config(setup_paths, monkeypatch, capsys):
    local, cache, state, args = setup_paths
    calls = mock_setup_client(monkeypatch, cache, wrong_ads=True)
    assert setup.main(args) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'mapping_mismatch'
    assert calls['sleeps'] == 0
    assert not (state / 'config.json').exists()
    assert not (state / 'guard.json').exists()
    assert len(list(local.iterdir())) == 1


def test_setup_retry_after_ads_timeout_keeps_old_marker_and_directory(setup_paths, monkeypatch, capsys):
    local, cache, state, args = setup_paths
    mock_setup_client(monkeypatch, cache, pending_ads=100)
    assert setup.main(args) == 2
    assert json.loads(capsys.readouterr().out)['error'] == 'metadata_pending'
    marker = state / '.synthetic-workspace-marker'
    before_marker = marker.read_bytes()
    old_directory = next(local.iterdir())
    assert not (state / 'config.json').exists()
    mock_setup_client(monkeypatch, cache)
    assert setup.main(args) == 0
    assert json.loads(capsys.readouterr().out)['ok'] is True
    assert marker.read_bytes() == before_marker
    assert old_directory.is_dir()
    assert len(list(local.iterdir())) == 2
    config = json.loads((state / 'config.json').read_text(encoding='utf-8'))
    assert config['roots']['workspace']['local_root'] != str(old_directory)
    guard = json.loads((state / 'guard.json').read_text(encoding='utf-8'))
    assert guard['expected'] == before_marker[:-1].decode('ascii')


@pytest.mark.parametrize('body', [b'x', b'A' * 32 + b'\n', b'a' * 32 + b'\r\n', b'a' * 32 + b'\nextra'])
def test_setup_retry_preserves_invalid_marker_and_stops(setup_paths, monkeypatch, capsys, body):
    local, cache, state, args = setup_paths
    marker = state / '.synthetic-workspace-marker'
    marker.write_bytes(body)
    monkeypatch.setattr(setup, 'metadata', lambda *_: pytest.fail('must not query client'))
    assert setup.main(args) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'setup_marker_conflict'
    assert marker.read_bytes() == body
    assert list(local.iterdir()) == []


@pytest.mark.parametrize('existing', ['config.json', 'guard.json', 'Start-MCP.ps1'])
def test_setup_never_overwrites_completed_or_partial_configuration(setup_paths, monkeypatch, capsys, existing):
    local, cache, state, args = setup_paths
    saved = state / existing
    saved.write_bytes(b'preserve existing owner configuration')
    monkeypatch.setattr(setup, 'metadata', lambda *_: pytest.fail('must not query client'))
    assert setup.main(args) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'already_configured'
    assert saved.read_bytes() == b'preserve existing owner configuration'
    assert list(state.iterdir()) == [saved]
    assert list(local.iterdir()) == []


@pytest.mark.skipif(os.name != 'nt', reason='Directory ADS identity requires Windows')
def test_sync_docid_distinguishes_missing_valid_and_invalid_ads(tmp_path):
    directory = tmp_path / 'directory'
    directory.mkdir()
    assert setup.sync_docid(directory) is None
    with open(str(directory) + ':docId', 'wb') as stream:
        stream.write('gns://FICTIONAL/ROOT'.encode('utf-16-le'))
    assert setup.sync_docid(directory) == 'gns://FICTIONAL/ROOT'
    with open(str(directory) + ':docId', 'wb') as stream:
        stream.write(b'not valid directory identity')
    with pytest.raises(AccessError) as caught:
        setup.sync_docid(directory)
    assert caught.value.code == 'mapping_mismatch'


def test_sync_docid_does_not_treat_access_denial_as_pending(tmp_path, monkeypatch):
    directory = tmp_path / 'directory'
    directory.mkdir()

    def denied(*args, **kwargs):
        raise PermissionError('synthetic access denial')

    monkeypatch.setattr('builtins.open', denied)
    with pytest.raises(AccessError) as caught:
        setup.sync_docid(directory)
    assert caught.value.code == 'mapping_unavailable'


@pytest.fixture
def acceptance_clock(monkeypatch):
    clock = {'value': 0, 'sleeps': [], 'guard_checks': 0}

    def sleep(seconds):
        clock['sleeps'].append(seconds)
        clock['value'] += seconds

    def protection():
        clock['guard_checks'] += 1

    monkeypatch.setattr(acceptance.time, 'monotonic', lambda: clock['value'])
    monkeypatch.setattr(acceptance.time, 'sleep', sleep)
    monkeypatch.setattr(acceptance, 'require_protection', protection)
    monkeypatch.setattr(acceptance, 'refresh_synthetic_namespace',
                        lambda *args: pytest.fail('snapshot retry must not request a refresh'))
    return clock


def test_acceptance_sync_retries_changed_snapshot_then_succeeds(acceptance_clock):
    calls = []

    def sync_status(alias, path):
        calls.append((alias, path))
        if len(calls) == 1:
            raise AccessError('file_changed', 'Synthetic snapshot changed')
        return {'client_state': 3, 'cache_content_matches_local': True}

    receipt = {}
    final = acceptance.wait_for_client_sync(SimpleNamespace(sync_status=sync_status),
        'workspace', 'acceptance-example/fixture.md', 'acceptance-example', 5, receipt)
    assert final['cache_content_matches_local'] is True
    assert receipt['client_sync_transient_retries'] == 1
    assert receipt['client_sync_timed_out'] is False
    assert calls == [('workspace', 'acceptance-example/fixture.md')] * 2
    assert acceptance_clock['sleeps'] == [2]
    assert acceptance_clock['guard_checks'] == 2


def test_acceptance_sync_continuous_snapshot_race_stops_at_original_deadline(acceptance_clock):
    calls = []

    def changed(alias, path):
        calls.append(acceptance_clock['value'])
        raise AccessError('file_changed', 'Synthetic snapshot changed')

    receipt = {}
    final = acceptance.wait_for_client_sync(SimpleNamespace(sync_status=changed),
        'workspace', 'acceptance-example/fixture.md', 'acceptance-example', 5, receipt)
    assert final == {}
    assert calls == [0, 2, 4]
    assert acceptance_clock['value'] == 5
    assert acceptance_clock['sleeps'] == [2, 2, 1]
    assert receipt['client_sync_transient_retries'] == 3
    assert receipt['client_sync_timed_out'] is True


@pytest.mark.parametrize('code', ['mapping_mismatch', 'protection_failed', 'reparse_denied',
                                'sync_conflict', 'local_unavailable'])
def test_acceptance_sync_does_not_retry_nontransient_errors(acceptance_clock, code):
    original = AccessError(code, 'Synthetic nontransient error')

    def rejected(alias, path):
        raise original

    receipt = {}
    with pytest.raises(AccessError) as caught:
        acceptance.wait_for_client_sync(SimpleNamespace(sync_status=rejected),
            'workspace', 'acceptance-example/fixture.md', 'acceptance-example', 5, receipt)
    assert caught.value is original
    assert receipt['client_sync_transient_retries'] == 0
    assert acceptance_clock['sleeps'] == []


@pytest.mark.parametrize('always_changed', [False, True])
def test_acceptance_receipt_records_retry_and_truthful_completion(tmp_path, monkeypatch,
                                                               acceptance_clock, capsys, always_changed):
    calls = {'sync': 0, 'writes': 0, 'created': 0}
    first_hash, final_hash = '1' * 64, '2' * 64
    final_status = {'client_state': 3, 'client_state_name': 'Latest',
                    'cache_content_matches_local': True, 'status': 'client_observed',
                    'local_sha256': final_hash, 'cache_sha256': final_hash}

    class Access:
        def create_directory(self, alias, folder):
            calls['created'] += 1

        def write_text(self, alias, path, text, expected_sha256=None):
            calls['writes'] += 1
            if expected_sha256 == '0' * 64:
                raise AccessError('hash_conflict', 'Synthetic conflict rejected')
            return {'sha256': first_hash if expected_sha256 is None else final_hash,
                    'backup_id': None if expected_sha256 is None else 'synthetic.backup'}

        def read_text(self, alias, path):
            if path == '../outside.md':
                raise AccessError('invalid_path', 'Synthetic scope rejected')
            return {'text': '# Synthetic acceptance\nVersion: 1\n', 'sha256': first_hash}

        def search_files(self, alias, query, path):
            return {'items': [{'path': path + '/fixture.md'}]}

        def sync_status(self, alias, path):
            calls['sync'] += 1
            if always_changed or calls['sync'] == 1:
                raise AccessError('file_changed', 'Synthetic snapshot changed')
            return final_status

    async def mcp_probe(path, expected_hash):
        assert expected_hash == final_hash
        return {'passed': True, 'host_app_loaded': False}

    monkeypatch.setenv('BUAA_DRIVE_CONFIG_DIR', str(tmp_path))
    monkeypatch.setattr(acceptance, 'get_access', Access)
    monkeypatch.setattr(acceptance, 'mcp_probe', mcp_probe)
    output = tmp_path / 'acceptance-receipt.json'
    assert acceptance.main(['--output', str(output), '--wait-seconds', '5']) == (2 if always_changed else 0)
    receipt = json.loads(output.read_text(encoding='utf-8'))
    assert receipt == json.loads(capsys.readouterr().out)
    assert receipt['client_sync_transient_retries'] == (3 if always_changed else 1)
    assert receipt['client_sync_timed_out'] is always_changed
    assert receipt['passed'] is (not always_changed)
    assert receipt['client_sync_passed'] is (not always_changed)
    assert receipt['backup_preserved'] is True
    assert calls['created'] == 1 and calls['writes'] == 3
    if always_changed:
        assert receipt['error'] == 'client_sync_timeout'
    else:
        assert receipt['client_sync']['cache_sha256'] == final_hash


def test_setup_rejects_cross_volume_storage_before_creating_marker(setup_paths, monkeypatch, capsys):
    local, cache, state, args = setup_paths
    original_lstat = Path.lstat

    def fake_lstat(self):
        info = original_lstat(self)
        if self == state.resolve():
            values = list(info)
            values[2] = info.st_dev + 999
            return os.stat_result(values)
        return info

    monkeypatch.setattr(Path, 'lstat', fake_lstat)
    monkeypatch.setattr(setup, 'metadata', lambda *_: pytest.fail('must not query client'))
    assert setup.main(args) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'cross_volume_storage'
    assert list(state.iterdir()) == []
    assert list(local.iterdir()) == []


def test_mcp_probe_real_stdio_roundtrip(tmp_path, monkeypatch):
    import asyncio
    import hashlib

    local = tmp_path / 'AI-Access-Test-12345678'
    cache = tmp_path / 'cache'
    state = tmp_path / 'state'
    staging = state / 'staging'
    for folder in (local, cache, state, staging):
        folder.mkdir()

    body = b'# Synthetic acceptance\nVersion: 2\nToken: ' + (b'a' * 32) + b'\n'
    (local / 'fixture.md').write_bytes(body)
    expected_sha = hashlib.sha256(body).hexdigest()

    token = 'c' * 32
    marker = state / '.synthetic-workspace-marker'
    marker.write_bytes((token + '\n').encode('ascii'))
    guard = {
        'mode': 'synthetic_marker',
        'synthetic_only': True,
        'marker': str(marker),
        'expected': token,
        'scope_roots': {
            'local_root': str(local),
            'cache_root': str(cache),
            'docid': 'gns://FICTIONAL/TEST',
        },
    }
    config = {
        'synthetic_only': True,
        'protection': {'allowed_base_paths': [str(tmp_path)]},
        'roots': {
            'workspace': {
                'local_root': str(local),
                'cache_root': str(cache),
                'cache_rel_root': 'Example\\Test',
                'docid': 'gns://FICTIONAL/TEST',
                'writable': True,
            }
        },
        'staging_root': str(staging),
    }
    (state / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    monkeypatch.setenv('BUAA_DRIVE_CONFIG_DIR', str(state))
    monkeypatch.setenv('BUAA_DRIVE_GUARD', json.dumps(guard))

    result = asyncio.run(acceptance.mcp_probe('fixture.md', expected_sha))
    assert result['passed'] is True
    assert result['read_sha256'] == expected_sha
    assert result['error_semantics_verified'] is True
    assert isinstance(result['protocol'], str) and result['protocol']
    assert 'list_roots' in result['tools']


