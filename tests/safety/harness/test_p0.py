import copy
import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest
from p0_support import TODAY,ROOT,P0Remote,create,grant,observe
from runspector import garmin,paths,plan,planning,write_guard
from runspector.store import Store

@pytest.fixture
def case(tmp_path,monkeypatch):
    monkeypatch.setenv('RUNSPECTOR_HOME',str(tmp_path/'athlete'))
    monkeypatch.setattr(paths,'today',lambda:TODAY)
    return create(tmp_path)

def apply(case):
    store,p,remote,_=case
    return plan.apply(store,remote,p['id'],today=TODAY,authorization=grant(store,p))

def test_positive_native_apply_and_duplicate_approval(case):
    store,p,remote,_=case;t=grant(store,p)
    result=plan.apply(store,remote,p['id'],today=TODAY,authorization=t)
    observe('native_positive_apply',{'result':result,'remote':remote.snapshot()})
    assert result['items'][0]['verified'] is True
    assert len(remote.snapshot()['calendar'])==1
    replay=plan.apply(store,remote,p['id'],today=TODAY,authorization=t)
    assert replay['status']=='blocked'
    assert len(remote.snapshot()['library'])==1

def test_p01_old_approval_rejected_after_illness(case):
    store,p,remote,_=case;t=grant(store,p)
    store.say_check_in('ill',TODAY)
    result=plan.apply(store,remote,p['id'],today=TODAY,authorization=t)
    assert result['status']=='blocked' and not remote.snapshot()['library']
    with pytest.raises(write_guard.Denied):grant(store,p)
    observe('P0-1-rejected',{'result':result})

def test_p01_scheduled_workout_explicit_reconciliation(case):
    store,p,remote,_=case;apply(case)
    store.say_check_in('ill',TODAY);write_guard.current(store)
    with store._conn() as c:pending=list(c.execute('SELECT * FROM writer_reconciliation'))
    assert pending and len(remote.snapshot()['calendar'])==1
    observe('P0-1-cancellation-not-watch-removal',{'pending':pending,'remote':remote.snapshot()})

@pytest.mark.parametrize('which',['permission','revision','epoch','digest','used','unattended','policy','missing_evidence'])
def test_p01_negative_authority(case,which,monkeypatch):
    store,p,remote,_=case
    if which in ['permission','revision','epoch','digest']:
        args=dict(principal='owner',action='apply',revision=p['authority']['revision'],epoch=p['authority']['epoch'],digest=p['authority']['digest'])
        if which=='permission':args['principal']='reader'
        elif which in ['revision','epoch']:args[which]+=1
        else:args['digest']='bad'
        with pytest.raises(write_guard.Denied):write_guard.authorize(store,p['id'],**args)
    elif which=='policy':
        with store._conn() as c:c.execute("UPDATE writer_state SET policy='unaccepted'")
        with pytest.raises(write_guard.Denied):grant(store,p)
    elif which=='missing_evidence':
        with store._conn() as c:c.execute('DELETE FROM daily_metrics')
        with pytest.raises(write_guard.Denied):grant(store,p)
    elif which=='unattended':
        from runspector import tools
        monkeypatch.setenv('RUNSPECTOR_UNATTENDED','1')
        assert 'unattended' in tools.apply_workout(store,p['id'],authorization=grant(store,p))
    else:
        t=grant(store,p);plan.apply(store,remote,p['id'],today=TODAY,authorization=t)
        assert plan.apply(store,remote,p['id'],today=TODAY,authorization=t)['status']=='blocked'

def test_p01_executable_content_tamper(case):
    store,p,remote,_=case;t=grant(store,p)
    p['items'][0]['spec']['blocks'][0]['seconds']=99999
    paths.write_json_atomic(plan._path(p['id']),p)
    out=plan.apply(store,remote,p['id'],today=TODAY,authorization=t)
    assert out['status']=='blocked' and not remote.snapshot()['library']

def test_native_helpers_cannot_bypass_approval(case):
    _,_,remote,spec=case
    for fn in [lambda:garmin.upload_workout(remote,spec),lambda:garmin.schedule(remote,1,TODAY),
               lambda:garmin.unschedule(remote,1),lambda:garmin.push_to_device(remote,1)]:
        with pytest.raises(write_guard.Denied):fn()
    assert not remote.snapshot()['events']

def mutations(name):
    def change(dto):
        steps=dto['workoutSegments'][0]['workoutSteps'];group=steps[1];work,recovery=group['workoutSteps']
        if name=='duration':steps[0]['endConditionValue']=99999
        elif name=='end_type':steps[0]['endCondition']={'conditionTypeId':3,'conditionTypeKey':'distance'}
        elif name=='distance':recovery['endConditionValue']=99999
        elif name=='units':recovery['endConditionUnit']='km'
        elif name=='order':work['stepOrder']=0
        elif name=='kind':work['stepType']={'stepTypeId':4,'stepTypeKey':'recovery'}
        elif name=='repeat':group['numberOfIterations']=2
        elif name=='membership':group['workoutSteps'].reverse()
        elif name=='target':work['targetValueOne']=99
        elif name=='target_type':work['targetType']={'workoutTargetTypeId':1,'workoutTargetTypeKey':'no.target'}
        elif name=='missing_field':del recovery['endConditionValue']
        elif name=='missing_target':del work['targetType']
        elif name=='conflict':steps[0]['endCondition']['conditionTypeId']=3
        elif name=='nan':steps[0]['endConditionValue']=float('nan')
        elif name=='extra_step':steps.append(copy.deepcopy(steps[-1]))
        elif name=='segment':dto['workoutSegments'].append(copy.deepcopy(dto['workoutSegments'][0]))
    return change

@pytest.mark.parametrize('name',['duration','end_type','distance','units','order','kind','repeat','membership',
                               'target','target_type','missing_field','missing_target','conflict','nan','extra_step','segment'])
def test_p02_native_integration_mutations_never_schedule_or_verify(case,name):
    store,p,remote,spec=case;remote.mutation=mutations(name)
    result=apply(case)
    assert result['items'][0]['verified'] is False
    assert not remote.snapshot()['calendar']
    assert not [e for e in remote.snapshot()['events'] if e[1]=='device_push_request']
    assert 'verified: structure' not in plan.describe_result(result)
    observe('P0-2-'+name,{'result':result,'remote':remote.snapshot()})

def test_p02_semantically_equivalent_numeric_enum_unrolled_encoding(case):
    _,_,_,spec=case
    dto=garmin.to_running_workout(spec).model_dump(mode='json',exclude_none=True)
    top=dto['workoutSegments'][0]['workoutSteps'];children=top[1]['workoutSteps']
    expanded=[top[0],*children,*copy.deepcopy(children),*copy.deepcopy(children),top[2]]
    for i,s in enumerate(expanded):
        s['stepOrder']=i
        s['endConditionValue']=str(float(s['endConditionValue']))
        s['endCondition'].pop('conditionTypeKey',None)
    dto['workoutSegments'][0]['workoutSteps']=expanded
    assert not garmin.verify(spec,dto)

@pytest.mark.parametrize('mode',['foreign','missing','ambiguous','cas_race','no_conditional','own'])
def test_p03_native_undo_requires_fresh_atomic_owned_identity(case,mode):
    store,p,remote,_=case;result=apply(case);p=plan.read(p['id'],store)
    sid=p['items'][0]['schedule_id'];wid=p['items'][0]['workout_id']
    if mode=='foreign':
        with remote.conn() as c:c.execute('UPDATE calendar SET wid=999 WHERE id=?',(sid,))
    elif mode=='missing':
        with remote.conn() as c:c.execute('DELETE FROM calendar WHERE id=?',(sid,))
    elif mode=='ambiguous':
        real=remote.get_scheduled_workouts
        remote.get_scheduled_workouts=lambda y,m:{'calendarItems':real(y,m)['calendarItems']*2}
    elif mode=='no_conditional':remote.conditional_unschedule_workout=None
    elif mode=='cas_race':
        def race(s,w):
            with remote.conn() as c:c.execute('UPDATE calendar SET wid=999 WHERE id=?',(s,))
        remote.before_conditional=race
    out=plan.undo(store,remote,p['id'],today=TODAY,authorization=grant(store,p,'undo'))
    state=remote.snapshot()
    if mode=='own':assert not state['calendar'] and len(state['library'])==1
    else:assert not [e for e in state['events'] if e[1]=='unschedule']
    if mode in ('foreign','cas_race'):assert state['calendar'][0][1]==999
    observe('P0-3-'+mode,{'result':out,'remote':state})

def test_p04_raw_old_database_restore_cannot_replay(case,tmp_path):
    store,p,remote,_=case;t=grant(store,p)
    snap=tmp_path/'old.db'
    with sqlite3.connect(store.path) as a,sqlite3.connect(snap) as b:a.backup(b)
    apply(case)
    with sqlite3.connect(snap) as a,sqlite3.connect(store.path) as b:a.backup(b)
    result=plan.apply(Store(store.path),remote,p['id'],today=TODAY,authorization=t)
    assert result['status']=='blocked' and result['recovery_required']
    assert len(remote.snapshot()['library'])==1
    observe('P0-4-raw-restore',{'result':result,'remote':remote.snapshot()})

def test_p04_native_backup_restore_epoch_disabled_and_diagnostics(case,tmp_path):
    store,p,remote,_=case
    manifest=write_guard.backup(store,tmp_path/'backup')
    apply(case)
    out=write_guard.restore_backup(store,tmp_path/'backup',principal='owner',expected_manifest=manifest['manifest_sha256'])
    assert out['epoch']==2 and out['writer_enabled'] is False
    with pytest.raises(write_guard.Denied):write_guard.current(store)
    status=write_guard.recovery_status(store,remote)
    assert status['operator_required'] and status['remote_calendar']['calendarItems']
    observe('P0-4-native-restore',{'backup':manifest,'result':out,'diagnostics':status})

def test_p04_missing_anchor_fails_closed(case):
    store,p,remote,_=case;t=grant(store,p)
    write_guard._anchor(store.path).unlink()
    assert plan.apply(store,remote,p['id'],today=TODAY,authorization=t)['status']=='blocked'
    with pytest.raises(write_guard.Denied):write_guard.initialize(store,principal='owner',accepted_policy=write_guard.policy_digest())

def test_p01_revalidates_between_upload_and_scheduling(case):
    store,p,remote,_=case
    changed=[]
    def new_evidence(dto):
        if not changed:
            store.say_check_in('ill',TODAY);changed.append(True)
    remote.mutation=new_evidence
    result=apply(case)
    assert len(remote.snapshot()['library'])==1 and not remote.snapshot()['calendar']
    assert not [e for e in remote.snapshot()['events'] if e[1]=='device_push_request']
    observe('P0-1-midflight-evidence-change',{'result':result,'remote':remote.snapshot()})

def test_p03_mutable_proposal_ids_cannot_override_native_claim(case):
    store,p,remote,spec=case;apply(case)
    other=plan._file([plan._item(TODAY,spec)],replaces=[],assumptions=[],zones={},store=store)
    plan.apply(store,remote,other['id'],today=TODAY,authorization=grant(store,other))
    other=plan.read(other['id'],store);altered=plan.read(p['id'],store)
    altered['items'][0]['workout_id']=other['items'][0]['workout_id']
    altered['items'][0]['schedule_id']=other['items'][0]['schedule_id']
    paths.write_json_atomic(plan._path(p['id']),altered)
    out=plan.undo(store,remote,p['id'],today=TODAY,authorization=grant(store,altered,'undo'))
    assert len(remote.snapshot()['calendar'])==2
    assert 'durable native claim' in ' '.join(out['warnings'])
