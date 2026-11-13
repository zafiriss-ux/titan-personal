import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from p0_support import ROOT,TODAY,create,grant,EVIDENCE
from runspector import paths,write_guard as guard,plan

def run(root,mode,wait=True):
    proc=subprocess.Popen([sys.executable,str(ROOT/'harness/operation_worker.py'),str(root),mode],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    if not wait:return proc
    out,err=proc.communicate(timeout=20)
    EVIDENCE.mkdir(parents=True,exist_ok=True)
    with (EVIDENCE/'operation-processes.jsonl').open('a') as f:f.write(json.dumps({'mode':mode,'root':str(root),'exit':proc.returncode,'stdout':out,'stderr':err})+'\n')
    return proc.returncode,out,err

@pytest.fixture
def case(tmp_path,monkeypatch):
    monkeypatch.setenv('RUNSPECTOR_HOME',str(tmp_path/'athlete'));monkeypatch.setattr(paths,'today',lambda:TODAY)
    return tmp_path,create(tmp_path)

def metadata(root,**values):
    p=root/'case.json';data=json.loads(p.read_text());data.update(values);p.write_text(json.dumps(data))

def test_policy_real_process_crash_anchor_ahead_never_unlocks(case,monkeypatch):
    root,(store,p,remote,_)=case;old=guard.current(store)
    new=hashlib.sha256(b'actual upgrade transition fault fixture').hexdigest()
    metadata(root,old_policy=old['policy'],old_sequence=old['policy_sequence'],new_policy=new)
    assert run(root,'policy-crash')[0]==87
    monkeypatch.setattr(guard,'policy_digest',lambda:new)
    with pytest.raises(guard.Denied):guard.current(store)
    assert run(root,'policy-accept')[0]==0
    assert not json.loads(run(root,'policy-accept')[1])['accepted']
    assert guard._row(store)['policy']==old['policy']

def test_two_process_policy_acceptance_only_one_succeeds(case):
    root,(store,_,_,_)=case;old=guard.current(store)
    metadata(root,old_policy=old['policy'],old_sequence=old['policy_sequence'],new_policy=hashlib.sha256(b'new software').hexdigest())
    workers=[run(root,'policy-accept',False) for _ in range(2)];outcomes=[]
    for worker in workers:
        out,err=worker.communicate(timeout=20);assert worker.returncode==0,err
        outcomes.append(json.loads(out)['accepted'])
    assert sorted(outcomes)==[False,True]

def test_upgrade_history_B_C_A_rollback_rejected(case,monkeypatch):
    _,(store,_,_,_)=case;a=guard.current(store)['policy']
    for name in [b'B',b'C']:
        row=guard.current(store);digest=hashlib.sha256(name).hexdigest();monkeypatch.setattr(guard,'policy_digest',lambda d=digest:d)
        guard.accept_policy(store,principal='owner',expected_policy=row['policy'],expected_sequence=row['policy_sequence'],accepted_policy=digest)
    row=guard.current(store);monkeypatch.setattr(guard,'policy_digest',lambda:a)
    with pytest.raises(guard.Denied):guard.accept_policy(store,principal='owner',expected_policy=row['policy'],expected_sequence=row['policy_sequence'],accepted_policy=a)

def test_backup_crash_never_publishes_complete_snapshot(case):
    root,(store,_,_,_)=case
    assert run(root,'backup-crash')[0]==88
    assert not (root/'portable').exists()
    assert all(p.stat().st_mode & 0o077==0 for p in root.glob('.portable.pending-*'))
    assert guard.current(store)

def test_backup_blocks_cooperative_file_DB_change_for_coherent_cut(case):
    root,(store,_,_,_)=case
    paths.write_json_atomic(paths.profile_path(),{'goal':'old coherent state'})
    before=store.get_day(TODAY)['steps']
    backup=run(root,'backup-pause',False)
    end=time.monotonic()+10
    while not (root/'backup-entered').exists() and time.monotonic()<end:time.sleep(.01)
    assert (root/'backup-entered').exists()
    start=time.monotonic();update=run(root,'compound-file-update',False)
    out,err=backup.communicate(timeout=20);assert backup.returncode==0,err
    out2,err2=update.communicate(timeout=20);assert update.returncode==0,err2
    elapsed=time.monotonic()-start
    with sqlite3.connect(root/'portable/athlete.db') as c:steps=c.execute('SELECT steps FROM daily_metrics WHERE day=?',(str(TODAY),)).fetchone()[0]
    profile=json.loads((root/'portable/athlete-files/profile.json').read_text())
    assert steps==before and profile['goal']=='old coherent state'
    assert store.get_day(TODAY)['steps']==999 and json.loads(paths.profile_path().read_text())['goal']=='new coherent state'
    EVIDENCE.mkdir(parents=True,exist_ok=True)
    with (EVIDENCE/'backup-consistency.jsonl').open('a') as f:f.write(json.dumps({'concurrent_update_seconds':elapsed,'snapshot_steps':steps,'snapshot_profile':profile,'live_steps':999})+'\n')

def test_restore_crash_anchor_disabled_before_any_reactivation(case):
    root,(store,p,remote,_)=case
    manifest=guard.backup(store,root/'portable');metadata(root,manifest_sha256=manifest['manifest_sha256'])
    assert run(root,'restore-crash')[0]==89
    with pytest.raises(guard.Denied):guard.current(store)
    assert guard._load_anchor(guard._anchor(store.path))['recovery'] is True

@pytest.mark.parametrize('scope',['anchor_directory','anchor_file','lock_file'])
def test_unsafe_anchor_permissions_fail_closed(case,scope):
    _,(store,_,_,_)=case;anchor=guard._anchor(store.path)
    if scope=='anchor_directory':target=anchor.parent;mode=0o777
    elif scope=='anchor_file':target=anchor;mode=0o644
    else:target=guard._lock_path(store.path);mode=0o666
    target.chmod(mode)
    try:
        with pytest.raises(guard.Denied):guard.current(store)
    finally:target.chmod(0o700 if scope=='anchor_directory' else 0o600)

def test_external_credential_destination_and_restore_source_rejected(case,monkeypatch):
    root,(store,_,_,_)=case
    tokens=root/'external-tokens';tokens.mkdir(mode=0o700);monkeypatch.setenv('RUNSPECTOR_GARMIN_TOKENS',str(tokens))
    with pytest.raises(guard.Denied):guard.backup(store,tokens/'portable')
    with pytest.raises(guard.Denied):guard.restore_backup(store,tokens,principal='owner',expected_manifest='0'*64)

def test_local_only_custom_Store_unchanged_without_anchor(tmp_path,monkeypatch):
    from runspector.store import Store
    monkeypatch.delenv('RUNSPECTOR_RECOVERY_ANCHOR_DIR')
    parent=tmp_path/'public';parent.mkdir();parent.chmod(0o755)
    store=Store(parent/'data.db')
    assert store.schema_version()==8
    with pytest.raises(guard.Denied):guard.initialize(store,principal='owner',accepted_policy=guard.policy_digest())

def test_missing_anchor_process_cannot_acknowledge_checkin_during_writer_lock(case):
    root,(store,_,_,_)=case
    env={**os.environ};env.pop('RUNSPECTOR_RECOVERY_ANCHOR_DIR')
    code='from runspector.store import Store;from runspector.write_guard import Denied;from datetime import date;\ntry:s=Store();s.say_check_in("ill",date(2026,11,11))\nexcept Denied:print("EXPLICIT_CONFIGURATION_REJECTION")\nelse:raise AssertionError("unconfigured check-in bypassed writer lock")'
    with guard.lock_for(store.path):
        worker=subprocess.Popen([sys.executable,'-c',code],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        time.sleep(.4);assert worker.poll() is None
    out,err=worker.communicate(timeout=10)
    result=subprocess.CompletedProcess(worker.args,worker.returncode,out,err)
    assert result.returncode==0 and 'EXPLICIT_CONFIGURATION_REJECTION' in result.stdout,result.stderr
    with store._conn() as c:assert c.execute('SELECT COUNT(*) n FROM check_ins').fetchone()['n']==0


def test_different_anchor_directories_share_DB_lock_and_stale_approval_rejected(case):
    root,(store,p,remote,_)=case;authorization=grant(store,p)
    alternate=root/'alternate-anchor';alternate.mkdir(mode=0o700)
    env={**os.environ,'RUNSPECTOR_RECOVERY_ANCHOR_DIR':str(alternate)}
    code='from runspector.store import Store;from datetime import date;s=Store();s.say_check_in("ill",date(2026,11,11));print("ACK")'
    with guard.lock_for(store.path):
        worker=subprocess.Popen([sys.executable,'-c',code],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        time.sleep(.4);assert worker.poll() is None
        with store._conn() as c:assert c.execute('SELECT COUNT(*) n FROM check_ins').fetchone()['n']==0
    out,err=worker.communicate(timeout=10)
    assert worker.returncode==0 and 'ACK' in out,err
    assert plan.apply(store,remote,p['id'],today=TODAY,authorization=authorization)['status']=='blocked'
    assert not remote.snapshot()['library']

def test_database_hardlink_alias_rejected(case):
    root,(store,_,_,_)=case;alias=root/'alias.db';os.link(store.path,alias)
    try:
        with pytest.raises(guard.Denied):
            with guard.lock_for(alias):pass
    finally:alias.unlink()


def test_native_CLI_policy_acceptance_and_stale_retry(case,monkeypatch,capsys):
    from runspector import cli
    root,(store,_,_,_)=case;row=guard.current(store)
    new=hashlib.sha256(b'CLI-upgrade-independent-policy-identity').hexdigest()
    monkeypatch.setattr(guard,'policy_digest',lambda:new)
    args=['writer','accept-policy','--expected-policy',row['policy'],'--expected-sequence',str(row['policy_sequence']),'--policy',new]
    assert cli.main(args)==0
    response=json.loads(capsys.readouterr().out);assert response['policy']==new
    assert cli.main(args)==2
    response=json.loads(capsys.readouterr().out);assert response['writer_enabled'] is False
