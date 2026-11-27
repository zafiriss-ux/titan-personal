import copy
import hashlib
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from p0_support import create,grant,TODAY
from runspector import paths,plan,write_guard as guard

@pytest.fixture
def case(tmp_path,monkeypatch):
    monkeypatch.setenv('RUNSPECTOR_HOME',str(tmp_path/'athlete'))
    monkeypatch.setattr(paths,'today',lambda:TODAY)
    return create(tmp_path)

def upgrade_args(store):
    row=guard.current(store)
    return dict(principal='owner',expected_policy=row['policy'],expected_sequence=row['policy_sequence'])

def test_policy_explicit_upgrade_preserves_history_and_resumes(case,monkeypatch):
    store,p,remote,_=case
    old=guard.current(store);token=grant(store,p)
    plan.apply(store,remote,p['id'],today=TODAY,authorization=token)
    with store._conn() as c:before={t:list(c.execute('SELECT * FROM '+t)) for t in ['proposal_items','runcoach_workouts','writer_events']}
    old=guard.current(store);args=upgrade_args(store)
    new=hashlib.sha256(b'legitimate software version 2').hexdigest()
    monkeypatch.setattr(guard,'policy_digest',lambda:new)
    with pytest.raises(guard.Denied):guard.current(store)
    accepted=guard.accept_policy(store,accepted_policy=new,**args)
    assert accepted['policy']==new and accepted['policy_sequence']==old['policy_sequence']+1
    assert (accepted['epoch'],accepted['highwater'],accepted['instance'])==(old['epoch'],old['highwater'],old['instance'])
    with store._conn() as c:
        assert all(list(c.execute('SELECT * FROM '+t))==values for t,values in before.items())
        assert c.execute('SELECT COUNT(*) n FROM writer_policy_history').fetchone()['n']==2
    assert plan.apply(store,remote,p['id'],authorization=token)['status']=='blocked'
    # New preview + new consent can resume the new policy without reinitializing.
    newp=plan._file(copy.deepcopy([{'day':p['items'][0]['day'],'spec':p['items'][0]['spec'],
        'preview':p['items'][0]['preview'],'workout_id':None,'schedule_id':None,'pushed':None,'verified':None}]),
        replaces=[],assumptions=[],zones={},store=store)
    out=plan.apply(store,remote,newp['id'],today=TODAY,authorization=grant(store,newp))
    assert out['items'][0]['verified'] and len(remote.snapshot()['library'])==2

@pytest.mark.parametrize('mode',['unauthorized','stale_policy','stale_sequence','wrong_digest','same','recovery','uncertain'])
def test_policy_rejects_unsafe_acceptance(case,monkeypatch,mode):
    store,p,_,_=case;args=upgrade_args(store);old=args['expected_policy']
    new=hashlib.sha256(b'new v2').hexdigest();monkeypatch.setattr(guard,'policy_digest',lambda digest=new:digest)
    if mode=='unauthorized':args['principal']='reader'
    elif mode=='stale_policy':args['expected_policy']='not current'
    elif mode=='stale_sequence':args['expected_sequence']-=1
    elif mode=='wrong_digest':new='not running executable'
    elif mode=='same':new=old;monkeypatch.setattr(guard,'policy_digest',lambda:old)
    elif mode=='recovery':
        with store._conn() as c:c.execute('UPDATE writer_state SET recovery=1')
    elif mode=='uncertain':store.claim_proposal_item(p['id'],0);store.mark_proposal_item_unknown(p['id'],0)
    with pytest.raises(guard.Denied):guard.accept_policy(store,accepted_policy=new,**args)

def test_policy_downgrade_and_old_database_rejected(case,monkeypatch,tmp_path):
    store,_,_,_=case;args=upgrade_args(store);old=args['expected_policy']
    dbcopy=tmp_path/'before.db'
    with sqlite3.connect(store.path) as a,sqlite3.connect(dbcopy) as b:a.backup(b)
    new=hashlib.sha256(b'upgrade').hexdigest();monkeypatch.setattr(guard,'policy_digest',lambda:new)
    upgraded=guard.accept_policy(store,accepted_policy=new,**args)
    monkeypatch.setattr(guard,'policy_digest',lambda:old)
    with pytest.raises(guard.Denied):guard.accept_policy(store,principal='owner',expected_policy=new,
        expected_sequence=upgraded['policy_sequence'],accepted_policy=old)
    with sqlite3.connect(dbcopy) as a,sqlite3.connect(store.path) as b:a.backup(b)
    with pytest.raises(guard.Denied):guard.current(store)
    raw=json.loads(guard._anchor(store.path).read_text())
    # Old P0 required these exact keys and therefore cannot treat v2 as legacy.
    assert raw.get('epoch') is None and raw.get('highwater') is None

def test_policy_concurrent_acceptance_only_one_wins(case,monkeypatch):
    store,_,_,_=case;args=upgrade_args(store)
    new=hashlib.sha256(b'upgrade v2').hexdigest();monkeypatch.setattr(guard,'policy_digest',lambda:new)
    def accept(_):
        try:guard.accept_policy(store,accepted_policy=new,**args);return 'accepted'
        except guard.Denied:return 'rejected'
    with ThreadPoolExecutor(2) as pool:assert sorted(pool.map(accept,range(2)))==['accepted','rejected']

def test_backup_exact_private_secret_exclusion_and_symmetric_restore(case,tmp_path,monkeypatch):
    store,p,_,_=case;home=paths.home()
    (home/'garmin').mkdir();(home/'garmin/session').write_text('synthetic secret')
    external=tmp_path/'tokens';external.mkdir();(external/'session').write_text('external synthetic secret')
    monkeypatch.setenv('RUNSPECTOR_GARMIN_TOKENS',str(external))
    (home/'unknown-file').write_text('excluded')
    paths.write_json_atomic(home/'profile.json',{'goal':'synthetic goal'})
    paths.write_json_atomic(home/'account.json',{'units':'metric','synced':str(TODAY)})
    destination=tmp_path/'backup';manifest=guard.backup(store,destination)
    assert not any('garmin' in n or 'unknown' in n for n in manifest['files'])
    assert destination.stat().st_mode & 0o077==0
    assert all(f.stat().st_mode & 0o077==0 for f in destination.rglob('*'))
    profile=(home/'profile.json').read_bytes();account=(home/'account.json').read_bytes()
    paths.write_json_atomic(home/'profile.json',{'goal':'changed'})
    (home/'account.json').unlink()
    out=guard.restore_backup(store,destination,principal='owner',expected_manifest=manifest['manifest_sha256'])
    assert not out['writer_enabled'] and (home/'profile.json').read_bytes()==profile and (home/'account.json').read_bytes()==account
    assert (home/'garmin/session').read_text()=='synthetic secret'
    assert (external/'session').read_text()=='external synthetic secret'
    assert (home/'unknown-file').read_text()=='excluded'
    assert plan.read(p['id']) is not None
    with pytest.raises(guard.Denied):guard.current(store)

@pytest.mark.parametrize('mode',['symlink_file','hardlink_file','symlink_directory','inside_home','anchor_overlap','public_parent','account_secret'])
def test_backup_rejects_unsafe_sources_and_destinations(case,tmp_path,mode):
    store,_,_,_=case;home=paths.home();destination=tmp_path/'backup'
    if mode=='symlink_file':(home/'profile.json').symlink_to(tmp_path/'private-secret');(tmp_path/'private-secret').write_text('fake')
    elif mode=='hardlink_file':
        f=tmp_path/'private-secret';f.write_text('fake');os.link(f,home/'profile.json')
    elif mode=='symlink_directory':
        import shutil
        shutil.rmtree(home/'proposals');(home/'proposals').symlink_to(tmp_path,target_is_directory=True)
    elif mode=='inside_home':destination=home/'backups'
    elif mode=='anchor_overlap':destination=guard._anchor(store.path).parent/'backup'
    elif mode=='public_parent':
        d=tmp_path/'public';d.mkdir(mode=0o755);d.chmod(0o755);destination=d/'backup'
    elif mode=='account_secret':paths.write_json_atomic(home/'account.json',{'token':'not allowed'})
    with pytest.raises(guard.Denied):guard.backup(store,destination)

@pytest.mark.parametrize('mode',['missing_db','missing_file','modified','unlisted','traversal','symlink','hardlink','wrong_manifest','foreign_db'])
def test_restore_rejects_inventory_corruption_before_anchor_change(case,tmp_path,mode):
    store,_,_,_=case;dest=tmp_path/'backup';manifest=guard.backup(store,dest)
    old_anchor=guard._anchor(store.path).read_bytes();expected=manifest['manifest_sha256']
    raw=json.loads((dest/'backup.json').read_text())
    pfile=next((dest/'athlete-files/proposals').iterdir())
    if mode=='missing_db':(dest/'athlete.db').unlink()
    elif mode=='missing_file':pfile.unlink()
    elif mode=='modified':pfile.write_text('changed')
    elif mode=='unlisted':(dest/'athlete-files/proposals/p-20260101-000000-abcd.json').write_text('{}')
    elif mode=='traversal':raw['files']['../outside']='0'*64
    elif mode=='symlink':pfile.unlink();pfile.symlink_to(dest/'athlete.db')
    elif mode=='hardlink':pfile.unlink();os.link(dest/'athlete.db',pfile)
    elif mode=='wrong_manifest':expected='0'*64
    elif mode=='foreign_db':
        with sqlite3.connect(dest/'athlete.db') as c:c.execute("UPDATE writer_state SET instance='foreign'")
        c.close()
        raw['files']['athlete.db']=hashlib.sha256((dest/'athlete.db').read_bytes()).hexdigest()
    if mode in ('traversal','foreign_db'):
        data=json.dumps(raw,sort_keys=True).encode();(dest/'backup.json').write_bytes(data);expected=hashlib.sha256(data).hexdigest()
    with pytest.raises((guard.Denied,OSError,ValueError)):
        guard.restore_backup(store,dest,principal='owner',expected_manifest=expected)
    assert guard._anchor(store.path).read_bytes()==old_anchor

def test_legacy_P0_installation_has_explicit_upgrade_path(tmp_path,monkeypatch):
    import subprocess,sys
    from p0_support import ROOT
    from baseline_source import baseline_p0_src
    from runspector.store import Store
    root=tmp_path/'legacy';root.mkdir()
    # TITAN R1-01A D5: the P0 generation is rebuilt from the repository's
    # pinned import commit plus tests/safety/data/runspector-p0.patch.
    env={**os.environ,'PYTHONPATH':f'{ROOT}/harness:{baseline_p0_src()}'}
    code='from pathlib import Path;from p0_support import create,grant,TODAY;from runspector import plan;import sys; s,p,r,_=create(Path(sys.argv[1]));o=plan.apply(s,r,p["id"],today=TODAY,authorization=grant(s,p));assert o["items"][0]["verified"]'
    run=subprocess.run([sys.executable,'-c',code,str(root)],env=env,capture_output=True,text=True,timeout=20)
    assert run.returncode==0,run.stderr
    data=json.loads((root/'case.json').read_text())
    legacy=root/'pre-upgrade.db'
    with sqlite3.connect(data['database']) as a,sqlite3.connect(legacy) as b:a.backup(b)
    monkeypatch.setenv('RUNSPECTOR_HOME',data['home']);monkeypatch.setattr(paths,'today',lambda:TODAY)
    store=Store(data['database']);row=guard._row(store)
    with pytest.raises(guard.Denied):guard.current(store)
    upgraded=guard.accept_policy(store,principal='owner',expected_policy=row['policy'],expected_sequence=0,accepted_policy=guard.policy_digest())
    assert upgraded['highwater']==row['highwater']>0 and upgraded['epoch']==row['epoch']
    assert len(store.own_workouts())==1
    with sqlite3.connect(legacy) as a,sqlite3.connect(data['database']) as b:a.backup(b)
    env['RUNSPECTOR_HOME']=data['home']
    oldcode='from runspector import write_guard as g;from runspector.store import Store; s=Store();\ntry:g.current(s)\nexcept g.Denied:print("OLD_BINARY_WRITER_BLOCKED")\nelse:raise AssertionError("old executable resumed")'
    run=subprocess.run([sys.executable,'-c',oldcode],env=env,capture_output=True,text=True,timeout=20)
    assert run.returncode==0 and 'OLD_BINARY_WRITER_BLOCKED' in run.stdout,run.stderr

def test_restore_uses_staged_bytes_after_verified_source_changes(case,tmp_path,monkeypatch):
    from runspector import portable_backup as portable
    store,_,_,_=case;dest=tmp_path/'backup';manifest=guard.backup(store,dest)
    original=portable._stage
    def stage(*args):
        result=original(*args)
        (dest/'athlete.db').write_bytes(b'changed after verification')
        return result
    monkeypatch.setattr(portable,'_stage',stage)
    assert not guard.restore_backup(store,dest,principal='owner',expected_manifest=manifest['manifest_sha256'])['writer_enabled']
    with store._conn() as c:assert c.execute('PRAGMA quick_check').fetchone()['quick_check']=='ok'
