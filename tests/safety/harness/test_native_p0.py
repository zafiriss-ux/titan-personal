import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from p0_support import TODAY,ROOT,P0Remote,create,grant,observe
from runspector import garmin,paths,plan,write_guard
from runspector.web import server

@pytest.fixture
def native(tmp_path,monkeypatch):
    monkeypatch.setenv('RUNSPECTOR_HOME',str(tmp_path/'athlete'))
    monkeypatch.setattr(paths,'today',lambda:TODAY)
    store,p,remote,spec=create(tmp_path)
    # The native stdio server caches one Store for its lifetime. Each test is
    # a separate synthetic athlete/home, so bind that cache to this fixture.
    from runspector import mcp_server
    monkeypatch.setattr(mcp_server, '_store', store)
    monkeypatch.setattr(garmin,'login',lambda **_:remote)
    app=server.App(demo=False,token='synthetic-owner-token')
    httpd=server.make_server('127.0.0.1',0,app)
    thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
    with httpx.Client(base_url=f'http://127.0.0.1:{httpd.server_address[1]}',trust_env=False,
         headers={'X-Runcoach-Token':'synthetic-owner-token'}) as client:
        yield store,p,remote,spec,client
    httpd.shutdown();httpd.server_close();thread.join(5)

def approve(client,p,action='apply'):
    return client.post('/api/plan/authorize',json={'proposal_id':p['id'],'action':action,
        **{k:p['authority'][k] for k in ['revision','epoch','digest']}})

def test_native_HTTP_positive_authorize_and_apply(native):
    store,p,remote,_,client=native
    approval=approve(client,p);assert approval.status_code==200,approval.text
    result=client.post('/api/plan/apply',json={'proposal_id':p['id'],**approval.json()})
    assert result.status_code==200 and result.json()['ok'],result.text
    assert len(remote.snapshot()['calendar'])==1
    observe('native-HTTP-positive',{'approval_status':200,'result':result.json(),'remote':remote.snapshot()})

def test_native_HTTP_REST_stale_apply_denied(native):
    store,p,remote,_,client=native
    approval=approve(client,p);assert approval.status_code==200
    assert client.post('/api/check-in',json={'kind':'ill'}).status_code==200
    state=client.get('/api/state').json()
    assert state['decision_today']['decision']=='rest'
    result=client.post('/api/plan/apply',json={'proposal_id':p['id'],**approval.json()})
    assert result.status_code==409 and not remote.snapshot()['library']
    assert approve(client,p).status_code==409
    assert client.post('/api/plan/authorize',headers={'X-Runcoach-Token':'wrong'},json={}).status_code==403
    observe('native-HTTP-P0-1',{'state_decision':state['decision_today'],'result':result.json()})

def test_native_HTTP_mutated_readback_never_schedules(native):
    _,p,remote,_,client=native
    def corrupt(dto):dto['workoutSegments'][0]['workoutSteps'][0]['endConditionValue']=99999
    remote.mutation=corrupt
    approval=approve(client,p);assert approval.status_code==200
    result=client.post('/api/plan/apply',json={'proposal_id':p['id'],**approval.json()})
    assert result.status_code==200 and not result.json()['ok']
    assert 'MISMATCH' in result.json()['result'] and not remote.snapshot()['calendar']
    observe('native-HTTP-P0-2',{'result':result.json()})

def test_native_MCP_requires_owner_approval(native):
    store,p,remote,_,_=native
    from runspector import mcp_server
    out=mcp_server.apply_workout(p['id'])
    assert not remote.snapshot()['library'] and 'approval' in out
    out=mcp_server.apply_workout(p['id'],authorization=grant(store,p))
    assert len(remote.snapshot()['calendar'])==1 and 'verified' in out
    observe('native-MCP',{'result':out})

def test_registered_MCP_dispatcher_validates_and_applies(native):
    import asyncio
    store,p,remote,_,_=native
    from runspector import mcp_server
    rejected=asyncio.run(mcp_server.mcp.call_tool('apply_workout',{'proposal_id':p['id']}))
    assert not remote.snapshot()['library']
    authorization=grant(store,p)
    result=asyncio.run(mcp_server.mcp.call_tool('apply_workout',
        {'proposal_id':p['id'],'authorization':authorization}))
    assert len(remote.snapshot()['calendar'])==1
    from runspector import evidence
    assert all(authorization not in f.read_text() for f in evidence.chats_dir().glob('*.jsonl'))
    observe('native-MCP-registered-dispatcher',{'rejected':str(rejected),'result':str(result)})

def test_native_HTTP_cancellation_audits_fresh_owned_identity(native):
    store,p,remote,_,client=native
    approval=approve(client,p)
    assert client.post('/api/plan/apply',json={'proposal_id':p['id'],**approval.json()}).json()['ok']
    approval=approve(client,p,'undo');assert approval.status_code==200
    result=client.post('/api/plan/undo',json={'proposal_id':p['id'],**approval.json()})
    assert result.status_code==200 and result.json()['ok']
    assert not remote.snapshot()['calendar'] and len(remote.snapshot()['library'])==1
    with store._conn() as c:
        row=c.execute("SELECT * FROM writer_events WHERE operation='unschedule'").fetchone()
    proof=json.loads(row['evidence'])
    assert proof['remote']['workoutId']==proof['workout_id']
    assert row['outcome']=='confirmed'
    observe('native-HTTP-P0-3',{'result':result.json(),'authorizing_evidence':row})

def test_native_CLI_status_and_approval(native):
    store,p,remote,_,_=native
    from runspector import cli
    # Invoke the actual parser/handler in a separate process with a declared
    # frozen fixture clock, not a second authorization implementation.
    code='from datetime import date; from runspector import paths,cli; import sys; paths.today=lambda:date(2026,11,11); sys.exit(cli.main(sys.argv[1:]))'
    args=['writer','authorize','--proposal',p['id'],'--effect','apply','--revision',str(p['authority']['revision']),
          '--epoch',str(p['authority']['epoch']),'--digest',p['authority']['digest']]
    run=subprocess.run([sys.executable,'-c',code,*args],capture_output=True,text=True,timeout=20)
    assert run.returncode==0,run.stderr+run.stdout
    authorization=json.loads(run.stdout)['authorization']
    result=plan.apply(store,remote,p['id'],today=TODAY,authorization=authorization)
    assert result['items'][0]['verified']
    observe('native-CLI',{'exit':run.returncode,'stdout':run.stdout,'result':result})

def worker(root,fault=None):
    cmd=[sys.executable,str(ROOT/'harness/p0_worker.py'),str(root)]
    if fault:cmd.append(fault)
    return subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)

def prepare_worker(root,p,t):
    f=root/'case.json';data=json.loads(f.read_text());data['authorization']=t;f.write_text(json.dumps(data))

@pytest.mark.parametrize('fault',['lost_upload','crash_upload','crash_schedule'])
def test_native_crash_restart_preserves_claims_and_unknown(native,tmp_path,fault):
    store,p,remote,_,_=native
    prepare_worker(tmp_path,p,grant(store,p))
    proc=worker(tmp_path,fault);out,err=proc.communicate(timeout=20)
    if fault.startswith('crash'):assert proc.returncode==86,(out,err)
    with store._conn() as c:c.execute("UPDATE proposal_items SET claimed_at='2000-01-01T00:00:00+00:00'")
    # A new approval may resume only the still-current original intention.
    prepare_worker(tmp_path,p,grant(store,p))
    restart=worker(tmp_path);after,err2=restart.communicate(timeout=20)
    assert restart.returncode==0,err2
    assert len(remote.snapshot()['library'])==1
    if 'upload' in fault:assert store.unresolved_claims()
    observe('native-process-'+fault,{'first_exit':proc.returncode,'first_stdout':out,'first_stderr':err,
        'restart_exit':restart.returncode,'restart_stdout':after,'restart_stderr':err2,'remote':remote.snapshot()})

def test_native_two_process_approval_single_use(native,tmp_path):
    store,p,remote,_,_=native
    prepare_worker(tmp_path,p,grant(store,p))
    workers=[worker(tmp_path,'slow_upload') for _ in range(2)]
    results=[]
    for proc in workers:
        out,err=proc.communicate(timeout=25);assert proc.returncode==0,err
        results.append(json.loads(out))
    assert len(remote.snapshot()['library'])==len(remote.snapshot()['calendar'])==1
    assert sum(r['status']=='blocked' for r in results)==1
    observe('native-multiprocess',{'results':results,'remote':remote.snapshot()})

def test_native_two_workers_after_restore_are_disabled(native,tmp_path):
    store,p,remote,_,_=native
    old=tmp_path/'old.db';token=grant(store,p)
    with sqlite3.connect(store.path) as a,sqlite3.connect(old) as b:a.backup(b)
    result=plan.apply(store,remote,p['id'],today=TODAY,authorization=token)
    with sqlite3.connect(old) as a,sqlite3.connect(store.path) as b:a.backup(b)
    prepare_worker(tmp_path,p,token)
    workers=[worker(tmp_path) for _ in range(2)]
    results=[]
    for proc in workers:
        out,err=proc.communicate(timeout=20);assert proc.returncode==0,err
        result=json.loads(out);assert result['recovery_required'];results.append(result)
    assert len(remote.snapshot()['library'])==1
    observe('native-restore-two-workers',{'results':results,'remote':remote.snapshot()})

def test_independent_expected_transport_numbers(native):
    _,p,_,spec,_=native
    dto=garmin.to_running_workout(spec).model_dump(mode='json',exclude_none=True)
    steps=dto['workoutSegments'][0]['workoutSteps'];group=steps[1]
    assert steps[0]['endConditionValue']==600 and steps[0]['endCondition']['conditionTypeId']==2
    assert group['numberOfIterations']==3
    work,recovery=group['workoutSteps']
    assert work['endConditionValue']==120
    assert recovery['endCondition']['conditionTypeId']==3 and recovery['endConditionValue']==200
    assert work['targetValueOne']==round(1000/365,3) and work['targetValueTwo']==round(1000/355,3)
    assert recovery['targetType']['workoutTargetTypeId']==1
