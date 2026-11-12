"""Private portable data snapshots; service credentials are never supported.

Cooperative native file/Store writers share the writer lock. This is not
tamper-proof against an arbitrary process with the same OS identity.
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path

from . import paths
from . import write_guard as guard

FORMAT='runspector-portable-data-v2'
ACCOUNT_KEYS={'units','locale','first_weekday','synced'}
PROFILE_KEYS={'max_hr','aerobic_ref_hr','goal','days_per_week','run_days','long_run_day',
              'off_days','sport_days','note','told'}
PROPOSAL=re.compile(r'p-[0-9]{8}-[0-9]{6}-[0-9a-f]{4}\.json\Z')

def _directory(path,*,private=False):
    path=Path(os.path.abspath(path))
    for component in [*reversed(path.parents),path]:
        if component.is_symlink():raise guard.Denied('symlink directory alias rejected')
    st=path.stat()
    if not stat.S_ISDIR(st.st_mode):raise guard.Denied('directory required')
    if private and (st.st_uid!=os.getuid() or st.st_mode & 0o077):
        raise guard.Denied('owner-only 0700 directory required')
    return path

def _read(path):
    path=Path(path)
    _directory(path.parent)
    before=path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_uid!=os.getuid():
        raise guard.Denied('non-regular, foreign or hardlinked backup file')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as stream:
        opened=os.fstat(stream.fileno())
        if (opened.st_dev,opened.st_ino)!=(before.st_dev,before.st_ino):raise guard.Denied('source changed before open')
        data=stream.read()
        after=os.fstat(stream.fileno())
    if (opened.st_size,opened.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise guard.Denied('source changed during read')
    return data

def _write(path,data):
    path=Path(path);path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())

def _native_home(store):
    home=_directory(paths.home(),private=True)
    if Path(store.path).absolute()!=paths.db_path().absolute():
        raise guard.Denied('portable contract supports the canonical athlete DB/home only')
    _read(store.path) # reject DB symlink/hardlink/foreign aliases before SQLite
    return home

def _safe_name(name):
    parts=Path(name).parts
    return name=='athlete.db' or name in ('athlete-files/profile.json','athlete-files/account.json') or (
        len(parts)==3 and parts[:2]==('athlete-files','proposals') and bool(PROPOSAL.fullmatch(parts[2])))

def _inventory(root):
    files={}
    for directory,dirs,names in os.walk(root,followlinks=False):
        for name in dirs:
            path=Path(directory)/name
            if path.is_symlink():raise guard.Denied('directory symlink in backup')
            rel=str(path.relative_to(root))
            if rel not in ('athlete-files','athlete-files/proposals'):raise guard.Denied('unexpected backup directory')
        for name in names:
            path=Path(directory)/name;rel=str(path.relative_to(root))
            if rel!='backup.json' and not _safe_name(rel):raise guard.Denied('unexpected backup file')
            files[rel]=_read(path)
    return files

def _account(data):
    value=json.loads(data)
    if not isinstance(value,dict) or set(value)-ACCOUNT_KEYS:
        raise guard.Denied('account configuration contains undeclared fields; credential backup unsupported')

def _profile(data):
    value=json.loads(data)
    if not isinstance(value,dict) or set(value)-PROFILE_KEYS:
        raise guard.Denied('undeclared profile configuration; explicit inventory review required')

def _source_files(home):
    result={}
    tokens=paths.garmin_dir().resolve()
    for contracted in (home/'profile.json',home/'account.json',home/'proposals'):
        if _overlap(tokens,contracted.resolve()):
            raise guard.Denied('configured service token directory overlaps portable athlete data')
    for name in ('profile.json','account.json'):
        path=home/name
        if path.exists() or path.is_symlink():
            data=_read(path)
            if name=='account.json':_account(data)
            if name=='profile.json':
                _profile(data)
            result['athlete-files/'+name]=data
    proposals=home/'proposals'
    if proposals.exists() or proposals.is_symlink():
        _directory(proposals)
        for path in proposals.iterdir():
            if not PROPOSAL.fullmatch(path.name):raise guard.Denied('unexpected native proposal file')
            result['athlete-files/proposals/'+path.name]=_read(path)
    return result

def _overlap(a,b):return a==b or a.is_relative_to(b) or b.is_relative_to(a)

def create_backup(store,destination):
    with guard.lock_for(store.path):
        row=guard.current(store);home=_native_home(store)
        destination=Path(os.path.abspath(destination))
        parent=_directory(destination.parent,private=True)
        anchor=guard._anchor(store.path).parent
        if _overlap(destination,home) or _overlap(destination,anchor) or _overlap(destination,paths.garmin_dir().resolve()):
            raise guard.Denied('backup destination overlaps athlete data, recovery anchor or credentials')
        if destination.exists() or destination.is_symlink():raise guard.Denied('backup destination already exists')
        stage=Path(tempfile.mkdtemp(prefix='.'+destination.name+'.pending-',dir=parent))
        try:
            _write(stage/'athlete.db',b'')
            with closing(sqlite3.connect(store.path)) as src,closing(sqlite3.connect(stage/'athlete.db')) as dst:src.backup(dst)
            for name,data in _source_files(home).items():_write(stage/name,data)
            files=_inventory(stage)
            manifest={'format':FORMAT,'backup_id':secrets.token_hex(16),'instance':row['instance'],
                'epoch':row['epoch'],'highwater':row['highwater'],'policy':row['policy'],
                'policy_sequence':row['policy_sequence'],
                'files':{name:hashlib.sha256(data).hexdigest() for name,data in files.items()},
                'excluded':['service_credentials','external_token_directories','recovery_anchor','jobs_cards_logs_caches','undeclared_home_files']}
            data=json.dumps(manifest,sort_keys=True).encode()
            _write(stage/'backup.json',data)
            if destination.exists() or destination.is_symlink():raise guard.Denied('destination changed')
            os.rename(stage,destination)
            fd=os.open(parent,os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
            return {**manifest,'manifest_sha256':hashlib.sha256(data).hexdigest()}
        finally:
            if stage.exists():shutil.rmtree(stage)

def _stage(source,stage,expected):
    source=_directory(source,private=True)
    files=_inventory(source)
    raw=files.pop('backup.json',None)
    if not isinstance(expected,str) or raw is None or hashlib.sha256(raw).hexdigest()!=expected:
        raise guard.Denied('trusted manifest digest required or mismatch')
    manifest=json.loads(raw)
    if manifest.get('format')!=FORMAT or not isinstance(manifest.get('files'),dict):raise guard.Denied('unsupported backup contract')
    if set(files)!=set(manifest['files']) or 'athlete.db' not in files:raise guard.Denied('missing, unlisted or unexpected backup file')
    for name,data in files.items():
        if not _safe_name(name) or hashlib.sha256(data).hexdigest()!=manifest['files'][name]:
            raise guard.Denied('backup content or path mismatch')
        if name.endswith('/account.json'):_account(data)
        if name.endswith('/profile.json'):_profile(data)
        _write(stage/name,data)
    with closing(sqlite3.connect(f'file:{stage / "athlete.db"}?mode=ro&immutable=1',uri=True)) as c:
        c.row_factory=sqlite3.Row
        if c.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise guard.Denied('invalid SQLite snapshot')
        row=c.execute('SELECT * FROM writer_state WHERE id=1').fetchone()
        if not row or any(row[k]!=manifest[k] for k in ['instance','epoch','highwater','policy','policy_sequence']):
            raise guard.Denied('backup DB identity disagrees with manifest')
    return manifest

def restore(store,source,*,principal,expected_manifest):
    with guard.lock_for(store.path):
        guard._local_owner(store,principal)
        home=_native_home(store);source=Path(os.path.abspath(source))
        if (_overlap(source,home) or _overlap(source,guard._anchor(store.path).parent)
            or _overlap(source,paths.garmin_dir().resolve())):
            raise guard.Denied('restore source overlaps active athlete data/anchor/credentials')
        # Immutable private staged bytes are the ONLY bytes consumed below.
        with tempfile.TemporaryDirectory(prefix='.restore-',dir=home.parent) as tmp:
            stage=Path(tmp);manifest=_stage(source,stage,expected_manifest)
            anchor_path=guard._anchor(store.path);external=guard._load_anchor(anchor_path)
            if manifest['instance']!=external['instance']:raise guard.Denied('foreign backup identity')
            # Validate existing contracted paths too, before destructive replacement.
            _source_files(home)
            external.update(epoch=external['epoch']+1,recovery=True,restored_backup=manifest['backup_id'])
            guard._save_anchor(anchor_path,external)
            with closing(sqlite3.connect(stage/'athlete.db')) as src,closing(sqlite3.connect(store.path)) as dst:src.backup(dst)
            for name in ('proposals','profile.json','account.json'):
                target=home/name
                if target.is_dir():shutil.rmtree(target)
                else:target.unlink(missing_ok=True)
            for name,data in _inventory(stage).items():
                if name.startswith('athlete-files/'):_write(home/name.removeprefix('athlete-files/'),data)
            with store._conn() as c:
                c.execute('UPDATE writer_state SET epoch=?,recovery=1,revision=revision+1 WHERE id=1',(external['epoch'],))
                c.execute("UPDATE writer_grants SET state='invalidated_by_restore'")
            return {'writer_enabled':False,'epoch':external['epoch'],'operator_required':True,
                    'restored_backup':manifest['backup_id']}
