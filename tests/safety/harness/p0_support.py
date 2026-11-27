import json
import os
from datetime import date
from pathlib import Path

from fake_remote import Remote

TODAY=date(2026,11,11)
# TITAN R1-01A D5: was the reviewer's lab root. ROOT/'harness' is this folder;
# observation logs go to a throw-away folder, never into the repository.
ROOT=Path(__file__).resolve().parents[1]
EVIDENCE=Path(os.environ.get('TMPDIR') or '/tmp')/'titan-safety-evidence'

class P0Remote(Remote):
    def __init__(self,root,fault=None,mutation=None):
        super().__init__(root,fault)
        self.mutation=mutation
        self.before_conditional=None

    def conditional_unschedule_workout(self,sid,wid):
        if self.before_conditional:self.before_conditional(sid,wid)
        with self.conn() as c:
            changed=c.execute('DELETE FROM calendar WHERE id=? AND wid=?',(sid,wid)).rowcount
            if changed:c.execute('INSERT INTO events(op,target) VALUES (?,?)',('unschedule',sid))
        return changed==1

    def get_workout_by_id(self,wid):
        dto=super().get_workout_by_id(wid)
        if self.mutation:self.mutation(dto)
        return dto

def create(root):
    from runspector import paths,plan,planning,write_guard
    from runspector.models import DailyMetrics
    from runspector.store import Store
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    os.environ['RUNSPECTOR_HOME']=str(root/'athlete')
    paths.today=lambda:TODAY
    store=Store()
    store.upsert_daily(DailyMetrics(day=TODAY,hrv_status='BALANCED',sleep_score=82,body_battery_high=90,resting_hr=50))
    write_guard.initialize(store,principal='owner',accepted_policy=write_guard.policy_digest())
    spec=planning.SessionSpec('vo2max','Synthetic mixed transport',[
        planning.Step('warmup',seconds=600),
        planning.Repeat(3,[planning.Step('interval',seconds=120,target=planning.pace(365,355)),
                           planning.Step('recovery',meters=200)]),
        planning.Step('cooldown',meters=300)],1500,4000)
    p=plan._file([plan._item(TODAY,spec)],replaces=[],assumptions=['fixed transport fixture, not physiology'],zones={},store=store)
    (root/'case.json').write_text(json.dumps({'home':str(root/'athlete'),'database':store.path,'proposal':p['id']}))
    return store,p,P0Remote(root),spec

def grant(store,p,action='apply'):
    from runspector import write_guard
    state=write_guard.current(store)
    return write_guard.authorize(store,p['id'],principal='owner',action=action,
        revision=state['revision'],epoch=state['epoch'],digest=write_guard._hash(write_guard.intent(p)))

def observe(name,value):
    EVIDENCE.mkdir(parents=True,exist_ok=True)
    with (EVIDENCE/'p0-observations.jsonl').open('a') as f:
        f.write(json.dumps({'case':name,**value},default=str)+'\n')
