import json
import os
import sys
import time
from pathlib import Path
from p0_support import TODAY,P0Remote
from runspector import paths,write_guard as guard,plan,portable_backup
from runspector.store import Store

root=Path(sys.argv[1]);data=json.loads((root/'case.json').read_text());mode=sys.argv[2]
os.environ['RUNSPECTOR_HOME']=data['home'];paths.today=lambda:TODAY
store=Store(data['database'])
if mode.startswith('policy'):
    guard.policy_digest=lambda:data['new_policy']
    if mode=='policy-crash':
        original=guard._save_anchor
        def save(*a):original(*a);os._exit(87)
        guard._save_anchor=save
    try:
        result=guard.accept_policy(store,principal='owner',expected_policy=data['old_policy'],
            expected_sequence=data['old_sequence'],accepted_policy=data['new_policy'])
        print(json.dumps({'accepted':True,'result':result}))
    except guard.Denied as exc:print(json.dumps({'accepted':False,'error':str(exc)}))
elif mode.startswith('backup'):
    original=portable_backup._source_files
    def copy_files(*a):
        (root/'backup-entered').touch()
        if mode=='backup-crash':os._exit(88)
        time.sleep(.8)
        return original(*a)
    portable_backup._source_files=copy_files
    print(json.dumps(guard.backup(store,root/'portable')))
elif mode=='restore-crash':
    original=guard._save_anchor
    def save(*a):original(*a);os._exit(89)
    guard._save_anchor=save
    guard.restore_backup(store,root/'portable',principal='owner',expected_manifest=data['manifest_sha256'])
elif mode=='compound-file-update':
    with guard.lock_for(store.path):
        store.upsert_daily(__import__('runspector.models',fromlist=['DailyMetrics']).DailyMetrics(day=TODAY,steps=999))
        paths.write_json_atomic(paths.profile_path(),{'goal':'new coherent state'})
    print('updated')
