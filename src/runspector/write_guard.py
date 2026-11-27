"""Experimental native writer boundary. Store claims remain the effect ledger.

The external anchor is monotonic recovery metadata, NEVER an alternative writer.
It must be separately preserved from athlete backups. Missing/mismatched metadata
locks the writer; a jointly rolled-back anchor requires an external trust service.
"""
from __future__ import annotations

import contextvars
import fcntl
import functools
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import sys
import threading
from contextlib import contextmanager
from datetime import date, datetime, UTC
from pathlib import Path

from . import paths

class Denied(ValueError):
    pass

class IncompleteReceipt(RuntimeError):  # noqa: N818 - named in the R2-01 brief
    """The provider answered a write without the identifier that proves what
    it did (R2-01): no valid `workoutScheduleId` / `workoutId`. The write may
    have happened, so the writer event stays 'unknown' - never 'confirmed' -
    and nothing is retried; an operator reconciles it against Garmin. It is
    deliberately NOT a `Denied`: a refusal proves nothing changed, this does
    not (`plan._created_nothing` returns False for it)."""

class AmbiguousOutcome(RuntimeError):  # noqa: N818 - named in the R3-01 brief
    """The provider answered a conditional cancellation with something that is
    neither exactly `True` (cancelled) nor exactly `False` (declined) - a dict,
    a string, 1, 0, None, ... (R3-01). The entry may or may not be off, so
    the writer event stays 'unknown', nothing is retried and an operator
    reconciles it against Garmin. Also raised, before anything is sent, for a
    schedule id whose earlier cancellation is still unresolved
    (`cancellation_unresolved`). Deliberately NOT a `Denied`: a refusal proves
    nothing changed, this does not (`plan._created_nothing` returns False for
    it wherever it sits in the cause chain)."""

#: The receipt each write must carry before its effect is confirmed: the
#: provider's identifier of what it created (R2-01).
RECEIPT_FIELDS = {'schedule':'provider_schedule_id','upload':'provider_workout_id'}

#: The largest identifier the store can hold (SQLite INTEGER is int64).
RECEIPT_ID_MAX = 2**63 - 1

def receipt_id(value):
    """A provider identifier as the receipt records it, or None when `value`
    is not one: a non-bool int in 1..RECEIPT_ID_MAX, or its CANONICAL decimal
    string (ASCII digits, no sign, no whitespace, no leading zero), normalised
    to int. Anything else - bool, 0, negative, '007', float, 'abc', a dict,
    None, or an id the store cannot hold - is not proof of anything (R2-01):
    a receipt confirmed and then not recordable is a session nobody can find."""
    if isinstance(value,bool):
        return None
    if isinstance(value,int):
        return value if 0<value<=RECEIPT_ID_MAX else None
    if (isinstance(value,str) and 0<len(value)<=19 and value.isascii() and value.isdigit()
            and value[0]!='0'):
        value=int(value)
        return value if value<=RECEIPT_ID_MAX else None
    return None

_permit = contextvars.ContextVar('writer_permit', default=None)
# Who actually holds each writer lock of this process: (pid, db path) ->
# (thread, asyncio task). A ContextVar alone is copied into new threads (with
# thread_inherit_context) and into asyncio tasks, which then believed they held
# the lock. Ownership is decided here, never by an inherited marker (R1-01A D6).
_owners = {}
_owners_guard = threading.Lock()

def _who():
    task=None
    asyncio=sys.modules.get('asyncio')
    if asyncio is not None:
        try:task=asyncio.current_task()
        except RuntimeError:task=None
    return (threading.get_ident(), id(task) if task is not None else None)

class _Permit(tuple):
    """The effect approval `controlled` hands to the code it runs, bound to the
    process, thread and asyncio task that were granted it. A copied context
    carries the object, never the right to use it."""
    def __new__(cls, store, proposal_id, action, grant, today):
        return super().__new__(cls, (store, proposal_id, action, grant, today, os.getpid(), _who()))

def _current_permit(missing='native writer bypass: no active effect approval'):
    permit=_permit.get()
    if permit is None:raise Denied(missing)
    if permit[5]!=os.getpid():raise Denied('effect approval cannot cross a process fork')
    if permit[6]!=_who():raise Denied('effect approval cannot pass to another thread or task')
    return permit[:5]

def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()

def _anchor(path):
    directory = os.environ.get('RUNSPECTOR_RECOVERY_ANCHOR_DIR')
    if not directory:
        raise Denied('separately preserved recovery anchor directory is required')
    directory = Path(directory).resolve()
    db = Path(path).resolve()
    if directory == db.parent or directory.is_relative_to(paths.home().resolve()):
        raise Denied('recovery anchor must be outside the athlete backup/home')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    st=directory.stat()
    if st.st_uid!=os.getuid() or st.st_mode & 0o077:
        raise Denied('owner-only recovery anchor directory required')
    return directory / (hashlib.sha256(str(db).encode()).hexdigest() + '.json')

def _lock_path(path):
    # The synchronization identity is the canonical DB path, never an
    # environment-selected recovery directory. Recovery metadata stays separate.
    return Path(str(Path(path).resolve()) + '.writer.lock')

@contextmanager
def lock_for(path, *, blocking=True):
    """The writer lock: an exclusive flock on `<db>.writer.lock`, re-entrant
    for its holder (thread and asyncio task). Yields True once held.

    R4-03: `blocking=False` never waits - it yields False when another holder
    (thread or process) has the lock, and the caller must then change
    nothing. The ledger replay of a read uses it, so the replay never
    waits (the read's ordinary `Store._conn` accesses still take the lock,
    blocking). The writer lock is the OUTERMOST lock: no caller may hold a SQLite
    transaction or another lock while it waits here."""
    db=Path(path).resolve()
    path_key=str(db);key=(os.getpid(),path_key);me=_who()
    with _owners_guard:owner=_owners.get(key)
    if owner==me:
        yield True
        return
    if owner is not None and owner[0]==me[0]:
        # Another asyncio task of THIS thread holds it: blocking on flock here
        # would block the holder too. Refuse instead of deadlocking or sharing.
        if not blocking:
            yield False
            return
        raise Denied('writer lock is held by another task on this thread')
    directory=db.parent
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    st=directory.stat()
    if st.st_uid!=os.getuid() or st.st_mode & 0o022:
        raise Denied('writer database directory must be owner-controlled')
    if db.exists() and (db.stat().st_nlink!=1 or db.stat().st_uid!=os.getuid()):
        raise Denied('unsafe database alias or ownership')
    descriptor=os.open(_lock_path(db),os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    with os.fdopen(descriptor,'r+') as fd:
        st=os.fstat(fd.fileno())
        if st.st_uid!=os.getuid() or st.st_nlink!=1 or st.st_mode & 0o077:
            raise Denied('unsafe writer lock alias or permissions')
        if blocking:
            fcntl.flock(fd,fcntl.LOCK_EX)
        else:
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        with _owners_guard:_owners[key]=me
        try:
            if not os.environ.get('RUNSPECTOR_RECOVERY_ANCHOR_DIR') and db.is_file():
                # Local-only, uninitialized Store usage remains supported.
                # Check only after acquiring the common lock: configuration
                # mistakes cannot acknowledge evidence during an active effect.
                connection=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=5)
                try:
                    table=connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='writer_state'").fetchone()
                    if table and connection.execute('SELECT 1 FROM writer_state LIMIT 1').fetchone():
                        raise Denied('initialized writer requires its recovery anchor configuration')
                finally:connection.close()
            yield True
        finally:
            with _owners_guard:_owners.pop(key,None)
            fcntl.flock(fd,fcntl.LOCK_UN)

def _atomic(path, value):
    tmp = path.with_name(path.name + '.' + secrets.token_hex(6))
    with tmp.open('x') as fd:
        os.chmod(tmp, 0o600)
        json.dump(value, fd, sort_keys=True)
        fd.flush()
        os.fsync(fd.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)

def policy_digest():
    root=Path(__file__).parent
    # Include authority helpers transitively, rather than a fragile hand list.
    # Third-party dependencies, assets and the OS remain separately pinned.
    names=sorted(str(p.relative_to(root)) for p in root.rglob('*.py'))
    names+=sorted(str(p.relative_to(root)) for p in (root/'migrations').glob('*.sql'))
    return _hash({n:hashlib.sha256((root/n).read_bytes()).hexdigest() for n in names})

def _fingerprint(store, today):
    # No scientific constants: hash evidence and use the existing native rules.
    with store._conn() as c:
        names={r['name'] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        data={name:list(c.execute('SELECT * FROM '+name+' ORDER BY rowid'))
              for name in sorted(names & {'daily_metrics','activities','activity_splits','check_ins','lactate_history','weigh_ins'})}
    data['profile'] = paths.profile_path().read_text() if paths.profile_path().exists() else None
    data['day'] = str(today)
    return _hash(data)

def _row(store):
    with store._conn() as c: return c.execute('SELECT * FROM writer_state WHERE id=1').fetchone()

def _external_uncertain(c):
    """Read-only: an external effect whose outcome is open - a claim that may
    have been sent (`sending`, `unknown`, `in_flight`) or an `unknown` writer
    event. The one gate of `initialize` and `accept_policy` (R4-FA F6)."""
    uncertain=c.execute("SELECT 1 FROM proposal_items WHERE state IN ('sending','unknown','in_flight') LIMIT 1").fetchone()
    uncertain=uncertain or c.execute("SELECT 1 FROM writer_events WHERE outcome='unknown' LIMIT 1").fetchone()
    return bool(uncertain)

def initialize(store, *, principal, accepted_policy):
    if principal != 'owner' or accepted_policy != policy_digest():
        raise Denied('owner and exact current policy acceptance required')
    with lock_for(store.path):
        anchor = _anchor(store.path)
        if _row(store) or anchor.exists():
            raise Denied('existing or restored installation requires reconciliation, not initialization')
        # R1-01A R4-FA F6: a historical database (the imported upstream app
        # wrote these claims) is gated as `accept_policy` is - the SAME
        # queries, the same refusal; `writer init` bypasses nothing.
        with store._conn() as c:
            uncertain=_external_uncertain(c)
        if uncertain:raise Denied('external outcome uncertain; reconciliation required before upgrade')
        instance=secrets.token_hex(16)
        state={'instance':instance,'epoch':1,'highwater':0,'recovery':False,
               'policy':accepted_policy,'policy_sequence':1}
        _save_anchor(anchor,state)
        with store._conn() as c:
            c.execute('INSERT INTO writer_state VALUES (1,?,?,?,?,?,?,0,0,1)',
                      (instance,1,1,_fingerprint(store,paths.today()),accepted_policy,principal))
            c.execute('INSERT INTO writer_policy_history VALUES (1,NULL,?,?,?)',
                      (accepted_policy,principal,datetime.now(UTC).isoformat()))
        return current(store)

def _save_anchor(path, record):
    # v2 deliberately lacks the legacy epoch/highwater keys: old P0 code must
    # fail closed against a newer anchor even after an old DB/code rollback.
    data={k:v for k,v in record.items() if k not in ('epoch','highwater','format')}
    data.update(format=2,recovery_epoch=record['epoch'],effect_highwater=record['highwater'])
    _atomic(path,data)

def _load_anchor(path, *, legacy=False):
    try:
        descriptor=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(descriptor) as stream:
            st=os.fstat(stream.fileno())
            if st.st_uid!=os.getuid() or st.st_nlink!=1 or st.st_mode & 0o077:
                raise Denied('recovery required: unsafe anchor ownership/permissions')
            raw=json.load(stream)
        if raw.get('format')==2:
            raw['epoch']=raw['recovery_epoch'];raw['highwater']=raw['effect_highwater']
            if not isinstance(raw['policy'],str) or type(raw['policy_sequence']) is not int or raw['policy_sequence']<1:
                raise ValueError('invalid policy metadata')
        elif legacy and 'epoch' in raw and 'highwater' in raw:
            raw.update(policy_sequence=0,policy=None)
        else:raise Denied('recovery required: explicit policy lifecycle migration required')
        if (not isinstance(raw['instance'],str) or type(raw['epoch']) is not int or raw['epoch']<1
            or type(raw['highwater']) is not int or raw['highwater']<0 or type(raw['recovery']) is not bool):
            raise ValueError('invalid recovery metadata')
        return raw
    except (OSError,ValueError,KeyError,AttributeError,TypeError) as exc:
        raise Denied('recovery required: anchor missing or invalid') from exc

def _matched_anchor(store, row, *, legacy=False):
    external=_load_anchor(_anchor(store.path),legacy=legacy)
    if row['recovery'] or external.get('recovery') or any(external.get(k)!=row[k] for k in ['instance','epoch','highwater','policy_sequence']):
        raise Denied('recovery required: external metadata disagreement')
    if external.get('policy') is not None and external['policy']!=row['policy']:
        raise Denied('recovery required: external policy disagreement')
    return external

def refuse_in_recovery(store):
    """Read-only (R1-01A AF-05): raise Denied while an initialized writer is
    locked for operator recovery - the external anchor is missing, invalid or
    disagrees with the database (`_matched_anchor`, the check `current` makes
    for every writer). The ledger replay of a read obeys it: no automatic
    replay while recovery is required. An uninitialized store has no writer
    and no ledger to replay; nothing to refuse."""
    row=_row(store)
    if row is not None:
        _matched_anchor(store,row)

def _local_owner(store,principal):
    # Administrative transitions are exposed ONLY by local CLI, never by HTTP
    # or MCP. The OS user owning private installation/anchor files is trusted.
    if principal!='owner' or os.getuid()!=os.geteuid():raise Denied('local owner authentication required')
    for f in [Path(store.path),_anchor(store.path)]:
        st=f.lstat()
        if f.is_symlink() or st.st_uid!=os.getuid() or st.st_nlink!=1:
            raise Denied('installation ownership or alias violation')

def accept_policy(store,*,principal,expected_policy,expected_sequence,accepted_policy):
    with lock_for(store.path):
        _local_owner(store,principal)
        row=_row(store)
        if row is None:raise Denied('installation must be initialized, not upgraded')
        external=_matched_anchor(store,row,legacy=row['policy_sequence']==0)
        if (expected_policy,expected_sequence)!=(row['policy'],row['policy_sequence']):
            raise Denied('stale policy acceptance')
        if accepted_policy!=policy_digest() or accepted_policy==row['policy']:
            raise Denied('accept exact changed executable policy only')
        with store._conn() as c:
            retired=c.execute('SELECT 1 FROM writer_policy_history WHERE accepted_policy=? OR previous_policy=?',
                              (accepted_policy,accepted_policy)).fetchone()
            uncertain=_external_uncertain(c)
        if retired:raise Denied('retired policy downgrade rejected')
        if uncertain:raise Denied('external outcome uncertain; reconciliation required before upgrade')
        sequence=row['policy_sequence']+1
        external.update(policy=accepted_policy,policy_sequence=sequence)
        _save_anchor(_anchor(store.path),external) # ahead-of-DB crash stays locked
        with store._conn() as c:
            c.execute('INSERT INTO writer_policy_history VALUES (?,?,?,?,?)',
                      (sequence,row['policy'],accepted_policy,principal,datetime.now(UTC).isoformat()))
            c.execute('UPDATE writer_state SET policy=?,policy_sequence=?,revision=revision+1 WHERE id=1',
                      (accepted_policy,sequence))
            c.execute("UPDATE writer_grants SET state='invalidated_by_policy'")
            c.execute("INSERT OR REPLACE INTO writer_reconciliation(workout_id,schedule_id,reason) SELECT workout_id,schedule_id,'policy upgraded' FROM runcoach_workouts WHERE schedule_id IS NOT NULL")
        return current(store)

def current(store, *, today=None):
    today=today or paths.today()
    with lock_for(store.path):
        row=_row(store)
        if not row: raise Denied('writer not initialized; explicit owner policy acceptance required')
        _matched_anchor(store,row)
        if row['policy'] != policy_digest(): raise Denied('accepted policy changed; writer disabled')
        fingerprint=_fingerprint(store,today)
        if fingerprint != row['evidence']:
            with store._conn() as c:
                c.execute('UPDATE writer_state SET evidence=?,revision=revision+1 WHERE id=1',(fingerprint,))
                # Every prior placement is explicitly queued for reconciliation.
                # A view update never asserts Connect/watch cancellation.
                c.execute("INSERT OR REPLACE INTO writer_reconciliation(workout_id,schedule_id,reason) "
                          "SELECT workout_id,schedule_id,'athlete evidence changed' FROM runcoach_workouts "
                          "WHERE schedule_id IS NOT NULL")
            row=_row(store)
        return row

def intent(proposal):
    return {'items':[{'day':i['day'],'spec':i['spec']} for i in proposal['items']],
            'replaces':[{k:r.get(k) for k in ['schedule_id','workout_id','day','for_item']} for r in proposal.get('replaces',[])]}

def seal(store, proposal):
    with lock_for(store.path):
        if proposal.get('authority'): raise Denied('existing proposal cannot be resealed')
        row=current(store)
        proposal['authority']={'revision':row['revision'],'epoch':row['epoch'],
                               'digest':_hash(intent(proposal)),'policy':row['policy']}
        return proposal

def _check_sessions(store, sessions, *, today):
    """The native decision and check-in, asked for each session that is about
    to be written: `sessions` is (day, kind) pairs. The one per-session check
    of the writer - the items of an apply and the workout an undo puts back
    both go through it (R1-01A audit P1-02). A pair with no day or no kind is
    refused: a session whose kind is unknown cannot be shown to be allowed."""
    from . import snapshot,logic,planning
    if not store.get_day(today): raise Denied('missing or stale current athlete evidence')
    snap=snapshot.assemble(store,today=today)
    decision=(snap.get('decision_today') or {}).get('decision')
    if decision not in ('hard','easy'): raise Denied('native authority does not permit running')
    said=snapshot.check_in_state(store,today)
    for day,kind in sessions:
        if not day or not kind: raise Denied('session identity or kind unknown')
        hard=kind in planning.HARD_KINDS
        if logic.check_in_blocks(said,today,date.fromisoformat(str(day)),hard=hard):
            raise Denied('current check-in veto')
        if str(day)==str(today) and hard and decision!='hard':raise Denied('native authority permits easy only')

def _validate(store, p, action, *, today, sessions=None):
    row=current(store,today=today)
    a=p.get('authority') or {}
    if (action=='apply' and a.get('revision')!=row['revision']) or a.get('epoch')!=row['epoch'] or a.get('policy')!=row['policy']:
        raise Denied('stale proposal revision/epoch/policy')
    if p.get('status')=='undone' or p.get('undone_at'):
        raise Denied('proposal was undone and is closed')
    if a.get('digest')!=_hash(intent(p)): raise Denied('executable proposal content changed')
    if action=='apply':
        _check_sessions(store,[(it['day'],it['spec']['kind']) for it in p['items']]
                        if sessions is None else sessions,today=today)
    return row

def _restored_session(store, p, workout_id, day):
    """(day, kind) of the workout an undo puts back, from the proposal's own
    `replaces` entry for it and the workout's durable record - never from the
    replacement items. Unknown identity or kind: Denied (R1-01A audit P1-02)."""
    try:wid=int(workout_id)
    except (TypeError,ValueError):raise Denied('restored workout identity unknown') from None
    entries=[r for r in p.get('replaces') or [] if r.get('workout_id')==wid]
    if len(entries)!=1 or not entries[0].get('day') or (day is not None and str(day)!=str(entries[0]['day'])):
        raise Denied('restored workout is not an entry this proposal replaced')
    if wid not in {w['workout_id'] for w in store.own_workouts()}:
        raise Denied('restored workout has no durable record')
    kind=(store.workout_specs().get(wid) or {}).get('kind')
    if not kind: raise Denied('restored workout kind unknown')
    return (entries[0]['day'],kind)

def restore_refusal(store, p, entries, *, today):
    """Read-only, for undo BEFORE anything is taken off: why the native
    decision and check-in would refuse putting `entries` (replaces entries)
    back now, or None. Creates no effect and grants nothing; the schedule
    effect checks the same thing again (R1-01A audit P1-02)."""
    try:
        _check_sessions(store,[_restored_session(store,p,r.get('workout_id'),r.get('day'))
                               for r in entries],today=today)
    except Denied as exc:
        return str(exc)
    return None

def authorize(store, proposal_id, *, principal, action, revision, epoch, digest):
    from . import plan
    if action not in ('apply','undo'): raise Denied('unknown action')
    with lock_for(store.path):
        p=plan.read(proposal_id,store)
        if p is None: raise Denied('proposal missing')
        row=_validate(store,p,action,today=paths.today())
        if principal != row['owner']: raise Denied('permission denied')
        if (revision,epoch,digest)!=(row['revision'],row['epoch'],_hash(intent(p))):
            raise Denied('stale approval or content digest')
        token=secrets.token_urlsafe(32)
        with store._conn() as c:
            c.execute('INSERT INTO writer_grants(token,proposal,action,digest,revision,epoch,principal) VALUES (?,?,?,?,?,?,?)',
                      (_hash(token),proposal_id,action,digest,revision,epoch,principal))
        return token

def controlled(action):
    def decorate(fn):
        @functools.wraps(fn)
        def run(store,client,proposal_id,*,authorization=None,**kwargs):
            from . import plan
            try:
                with lock_for(store.path):
                    p=plan.read(proposal_id,store)
                    if p is None: raise Denied('proposal missing')
                    today=kwargs.get('today') or paths.today()
                    row=_validate(store,p,action,today=today)
                    with store._conn() as c:
                        grant=c.execute('SELECT * FROM writer_grants WHERE token=?',(_hash(authorization),)).fetchone()
                        if not grant or grant['state']!='ready' or grant['proposal']!=proposal_id or grant['action']!=action \
                           or grant['principal']!=row['owner'] or grant['revision']!=row['revision'] \
                           or grant['epoch']!=row['epoch'] or grant['digest']!=_hash(intent(p)):
                            raise Denied('missing, used, stale or unauthorized effect approval')
                        # R1-01A AJ-02: consumed in the validating transaction,
                        # BEFORE the run: a SIGKILL inside the run can no longer
                        # leave the approval 'ready' for a second use.
                        c.execute("UPDATE writer_grants SET state='used' WHERE token=? AND state='ready'",
                                  (_hash(authorization),))
                    ctx=_permit.set(_Permit(store,proposal_id,action,grant,today))
                    try: result=fn(store,client,proposal_id,**kwargs)
                    finally:
                        _permit.reset(ctx)
                        with store._conn() as c:c.execute("UPDATE writer_grants SET state='used' WHERE token=?",(_hash(authorization),))
                    return result
            except Denied as exc:
                return {'id':proposal_id,'status':'blocked','error':str(exc),'recovery_required':'recovery required' in str(exc)}
        return run
    return decorate

@contextmanager
def effect(operation, evidence=None):
    from . import plan
    store,pid,action,grant,today=_current_permit()
    p=plan.read(pid,store)
    row=_validate(store,p,action,today=today)
    if action=='undo' and operation in ('upload','schedule','device_push_request'):
        # Undo may also restore a replaced session. A cancellation approval is
        # not permission to reintroduce an old hard prescription after illness.
        # R1-01A audit P1-02: checked against the workout ACTUALLY put back
        # (its replaces entry and durable record), not the replacement items
        # that are coming off. Anything an undo writes that is not such a
        # restoration has no identity here and is refused.
        if operation!='schedule':raise Denied('undo writes nothing but a restoration')
        ev=evidence or {}
        # R2-02: a restoration goes only through the provider's atomic
        # conditional scheduling (`garmin.restore_schedule`), bound to the
        # content digest the undo verified - never the plain schedule.
        if not isinstance(ev.get('expected_digest'),str) or not ev['expected_digest']:
            raise Denied('restoration requires a verified content digest (conditional scheduling)')
        _validate(store,p,'apply',today=today,
                  sessions=[_restored_session(store,p,ev.get('workout_id'),ev.get('day'))])
    if grant['revision']!=row['revision'] or grant['digest']!=_hash(intent(p)):
        raise Denied('approval invalidated before external effect')
    seq=row['highwater']+1
    # Anchor first: crash between metadata commits fails closed after restart.
    _save_anchor(_anchor(store.path),{'instance':row['instance'],'epoch':row['epoch'],'highwater':seq,'recovery':False,
               'policy':row['policy'],'policy_sequence':row['policy_sequence']})
    with store._conn() as c:
        c.execute('UPDATE writer_state SET highwater=? WHERE id=1',(seq,))
        c.execute('INSERT INTO writer_events VALUES (?,?,?,?,?,?,?,?,?,?)',
                  (seq,pid,action,grant['principal'],row['revision'],row['epoch'],grant['digest'],operation,json.dumps(evidence or {},sort_keys=True),'unknown'))
    try:
        yield evidence
    except BaseException as exc:
        if operation=='unschedule':
            # R3-01: the event stays 'unknown' (a declined cancellation too -
            # historical policy). What is recorded is bounded and sanitised -
            # the failure's class and whether it PROVES nothing was cancelled -
            # so a later cancellation of the same entry is sent again only
            # after a proven no-op (`cancellation_unresolved`). A crash or a
            # process that died before this line proves nothing.
            from . import plan
            try:
                nothing=isinstance(exc,Exception) and plan._created_nothing(exc)
                ev=dict(evidence) if isinstance(evidence,dict) else {}
                ev['failure']={'class':type(exc).__name__[:60],'nothing_sent':bool(nothing)}
                with store._conn() as c:
                    c.execute("UPDATE writer_events SET evidence=? WHERE seq=?",
                              (json.dumps(ev,sort_keys=True,default=repr),seq))
            except Exception:  # noqa: BLE001 - recording must never mask the failure
                pass
        elif operation=='schedule':
            # R1-01A AF-04: the same bounded record for a scheduling. The
            # event stays 'unknown'. `nothing_sent` is True ONLY for a
            # `Denied` raised inside the effect: the provider declined the
            # conditional scheduling with exactly `False`
            # (`garmin.restore_schedule`), nothing was scheduled by our own
            # construction. Class-name hints (a refused connection) are NOT
            # read here: they have no contract basis (WRITER_CONTRACTS,
            # `_created_nothing` hints), so such an event stays an open
            # question, as before.
            try:
                ev=dict(evidence) if isinstance(evidence,dict) else {}
                ev['failure']={'class':type(exc).__name__[:60],'nothing_sent':isinstance(exc,Denied)}
                with store._conn() as c:
                    c.execute("UPDATE writer_events SET evidence=? WHERE seq=?",
                              (json.dumps(ev,sort_keys=True,default=repr),seq))
            except Exception:  # noqa: BLE001 - recording must never mask the failure
                pass
        raise
    else:
        acked=isinstance(evidence,dict) and evidence.get('acknowledged') is True
        if operation=='unschedule' and not acked:
            # R3-01: "no exception" is not a cancellation. Confirmed only when
            # the wrapper saw the provider answer exactly True.
            ev=dict(evidence) if isinstance(evidence,dict) else {}
            ev['failure']={'class':'AmbiguousOutcome','nothing_sent':False}
            with store._conn() as c:
                c.execute("UPDATE writer_events SET evidence=? WHERE seq=?",
                          (json.dumps(ev,sort_keys=True,default=repr),seq))
            raise AmbiguousOutcome('unschedule: no explicit acknowledgement of the conditional '
                                   'cancellation; outcome unknown, operator reconciliation required')
        # R2-01: "no exception" is not a receipt. A schedule or an upload is
        # confirmed only with the provider's valid identifier of what it
        # created; without one the event stays 'unknown' (what arrived is
        # recorded for the operator) and the caller learns it was unclear.
        field=RECEIPT_FIELDS.get(operation)
        if field is not None:
            got=(evidence or {}).get(field) if isinstance(evidence,dict) else None
            ident=receipt_id(got)
            if ident is None:
                with store._conn() as c:
                    c.execute("UPDATE writer_events SET evidence=? WHERE seq=?",
                              (json.dumps(evidence or {},sort_keys=True,default=repr),seq))
                raise IncompleteReceipt(f'{operation}: provider answer carried no valid {field} '
                                        f'({str(got)[:40]!r}); outcome unknown, '
                                        f'operator reconciliation required')
            evidence[field]=ident
        with store._conn() as c:
            c.execute("UPDATE writer_events SET outcome='confirmed',evidence=? WHERE seq=?",(json.dumps(evidence or {},sort_keys=True),seq))
            if operation=='unschedule':
                c.execute("UPDATE writer_reconciliation SET state='Connect cancelled; device receipt unknown' WHERE workout_id=?",
                          ((evidence or {}).get('workout_id'),))

def uncertain_effects(store, proposal_id):
    """Read-only: the calendar effects of this proposal whose outcome was never
    confirmed (`writer_events.outcome='unknown'`), as (action, operation, evidence).
    Nothing is resolved or retried here (R1-01A audit P1-01).

    Two rules, and no other (R1-01A review D):
    - `device_push_request` is left out: a push changes no calendar entry.
    - an unknown `unschedule` is superseded by a LATER confirmed `unschedule`
      of the same schedule id - that entry is confirmed off.
    Every other unknown event stays uncertain until an operator reconciles it
    against Garmin (`recovery_status`); the app never decides it."""
    with store._conn() as c:
        if not c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='writer_events'").fetchone():
            return []
        rows=list(c.execute("SELECT seq,action,operation,outcome,evidence FROM writer_events WHERE proposal=? ORDER BY seq",
                            (proposal_id,)))
    def load(r):
        try:ev=json.loads(r['evidence'] or '{}')
        except ValueError:ev={}
        return ev if isinstance(ev,dict) else {}
    off={}  # schedule id -> seq of its last confirmed cancellation
    for r in rows:
        if r['operation']=='unschedule' and r['outcome']=='confirmed':
            off[load(r).get('schedule_id')]=r['seq']
    out=[]
    for r in rows:
        if r['outcome']!='unknown' or r['operation']=='device_push_request':continue
        ev=load(r)
        if r['operation']=='unschedule' and off.get(ev.get('schedule_id'),-1)>r['seq']:continue
        out.append((r['action'],r['operation'],ev))
    return out

def cancellation_unresolved(store, schedule_id):
    """Read-only (R3-01): True when a cancellation of calendar entry
    `schedule_id` (any proposal) was attempted and its outcome is still open -
    an 'unknown' `unschedule` event that no later confirmed cancellation of the
    same id supersedes, and whose recorded failure does not PROVE nothing was
    cancelled (a decisive refusal, a connection never made). An ambiguous
    answer, a lost answer, a crash or a process that died mid-call all count.
    Such an entry is never sent a cancellation again and never inferred off;
    an operator reconciles it against Garmin."""
    try:
        sid=int(schedule_id)
    except (TypeError,ValueError):
        return False
    with store._conn() as c:
        if not c.execute("SELECT name FROM sqlite_master WHERE type='table' "
                         "AND name='writer_events'").fetchone():
            return False
        rows=list(c.execute("SELECT seq,outcome,evidence FROM writer_events "
                            "WHERE operation='unschedule' ORDER BY seq"))
    open_=False
    for r in rows:
        try:
            ev=json.loads(r['evidence'] or '{}')
        except ValueError:
            ev={}
        if not isinstance(ev,dict) or ev.get('schedule_id')!=sid:
            continue
        if r['outcome']=='confirmed':
            open_=False
        elif r['outcome']=='unknown':
            f=ev.get('failure')
            if not (isinstance(f,dict) and f.get('nothing_sent') is True):
                open_=True
    return open_

def removable(store, schedule_id, workout_id):
    """Read-only, for PROPOSING a removal: True only for an entry the native
    writer itself placed - durable ownership of the workout plus a confirmed
    schedule receipt for exactly this (schedule id, workout id). The same two
    facts owner_target requires before any cancellation; checked up front so a
    proposal never promises a swap that apply must refuse (R1-01A: the new
    session went up and the old one stayed - two sessions on one day).
    Grants nothing: apply re-checks everything through owner_target."""
    if workout_id is None:
        return False
    wid=int(workout_id)
    if wid not in {w['workout_id'] for w in store.own_workouts()}:
        return False
    with store._conn() as c:
        if not c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='writer_events'").fetchone():
            return False
        receipts=list(c.execute("SELECT evidence FROM writer_events WHERE operation='schedule' AND outcome='confirmed'"))
    return any(json.loads(r['evidence']).get('provider_schedule_id')==int(schedule_id)
               and json.loads(r['evidence']).get('workout_id')==wid for r in receipts)

def foreign_cancellation_open(store,schedule_id,proposal_id):
    """Read-only (R1-01A AH-01): True when ANOTHER proposal's apply-side
    cancellation of calendar entry `schedule_id` is 'unknown' and not
    superseded by a later confirmed cancellation of that id, unless its
    recorded failure is a `Denied` that proves nothing was cancelled. A
    class-name hint (`nothing_sent` without `Denied`) does NOT settle it: the
    entry may or may not have come off. The same reading as
    `plan._moved_on_by`, so an undo neither puts the old entry back nor takes
    its own session off on the assumption that it came off (or stayed)."""
    try:
        sid=int(schedule_id)
    except (TypeError,ValueError):
        return False
    with store._conn() as c:
        if not c.execute("SELECT name FROM sqlite_master WHERE type='table' "
                         "AND name='writer_events'").fetchone():
            return False
        rows=list(c.execute("SELECT seq,proposal,action,outcome,evidence FROM writer_events "
                            "WHERE operation='unschedule' ORDER BY seq"))
    open_=False
    for r in rows:
        try:
            ev=json.loads(r['evidence'] or '{}')
        except ValueError:
            ev={}
        if not isinstance(ev,dict) or ev.get('schedule_id')!=sid:
            continue
        if r['outcome']=='confirmed':
            open_=False
        elif r['outcome']=='unknown' and r['action']=='apply' and r['proposal']!=proposal_id:
            f=ev.get('failure')
            proven=isinstance(f,dict) and f.get('nothing_sent') is True and f.get('class')=='Denied'
            open_=open_ or not proven
    return open_

def owner_target(client,schedule_id):
    store,pid,action,_,today=_current_permit('native cancellation bypass')
    from . import plan,garmin
    # R3-01: no blind retry. A cancellation of this entry whose outcome is
    # still open is not sent again - before any read, nothing is sent.
    if cancellation_unresolved(store,schedule_id):
        raise AmbiguousOutcome('an earlier cancellation of this calendar entry has an unknown '
                               'outcome; not sent again - operator reconciliation required')
    # R1-01A AH-01: an undo does not take its own session off while another
    # change's cancellation of it is open - even one a class-name hint calls
    # harmless (`foreign_cancellation_open`, the reading `_moved_on_by` uses).
    if action=='undo' and foreign_cancellation_open(store,schedule_id,pid):
        raise AmbiguousOutcome('another change\'s cancellation of this calendar entry has an '
                               'unknown outcome; not taken off by this undo - operator '
                               'reconciliation required')
    p=plan.read(pid,store)
    expected={int(i['schedule_id']):i.get('workout_id') for i in p['items'] if i.get('schedule_id')}
    expected.update({int(r['schedule_id']):r.get('workout_id') for r in p.get('replaces',[])})
    wid=expected.get(int(schedule_id))
    if not wid or wid not in {w['workout_id'] for w in store.own_workouts()}:
        raise Denied('no durable ownership for cancellation target')
    claims=store.proposal_items(pid)
    for index,item in enumerate(p['items']):
        if item.get('schedule_id')==int(schedule_id) and claims.get(index)!=wid:
            raise Denied('proposal item identity conflicts with durable native claim')
    with store._conn() as c:
        receipts=list(c.execute("SELECT evidence FROM writer_events WHERE operation='schedule' AND outcome='confirmed'"))
    if not any(json.loads(r['evidence']).get('provider_schedule_id')==int(schedule_id)
               and json.loads(r['evidence']).get('workout_id')==wid for r in receipts):
        raise Denied('no durable schedule association receipt; operator reconciliation required')
    # Read raw provider rows to retain duplicates/ambiguous identities that the
    # normal display mirror may coalesce. Fail closed on malformed calendars.
    matches=[]
    for month in {i['day'][:7] for i in p['items']} | {r['day'][:7] for r in p.get('replaces',[])}:
        y,m=map(int,month.split('-'));raw=client.get_scheduled_workouts(y,m)
        if not isinstance(raw,dict) or not isinstance(raw.get('calendarItems'),list):raise Denied('remote identity unavailable')
        matches.extend(r for r in raw['calendarItems'] if str(r.get('id'))==str(schedule_id))
    if len(matches)!=1 or matches[0].get('itemType')!='workout' or str(matches[0].get('workoutId'))!=str(wid):
        raise Denied('remote schedule missing, changed or ambiguous')
    # R1-01A AG-02: the entry must still be on the day it was approved for.
    # An entry moved to another day (same calendar id, same workout) is a
    # changed target: never cancelled on trust. Missing date: refused too.
    days={int(i['schedule_id']):i.get('day') for i in p['items'] if i.get('schedule_id')}
    days.update({int(r['schedule_id']):r.get('day') for r in p.get('replaces',[])})
    if str(matches[0].get('date') or '')[:10]!=str(days.get(int(schedule_id)) or '')[:10]:
        raise Denied('remote schedule moved to another day')
    if not callable(getattr(client,'conditional_unschedule_workout',None)):
        raise Denied('provider has no atomic conditional cancellation; operator reconciliation required (TOCTOU)')
    return int(wid),matches[0]

def backup(store,destination):
    from .portable_backup import create_backup
    return create_backup(store,destination)

def recovery_status(store,client):
    # Read-only diagnosis, never an automatic unlock or upload matching guess.
    from . import plan
    with lock_for(store.path):
        row=_row(store)
        try:anchor=_load_anchor(_anchor(store.path))
        except Denied:anchor=None
        raw=client.get_scheduled_workouts(paths.today().year,paths.today().month)
        return {'writer_enabled':False,'operator_required':True,'local':row,'external_anchor':anchor,
                'remote_calendar':raw,'unresolved_claims':store.unresolved_claims(),
                'reason':'identity cannot be reconstructed from an old snapshot alone; no automatic replay/unlock'}

def restore_backup(store,source,*,principal,expected_manifest=None):
    from .portable_backup import restore
    return restore(store,source,principal=principal,expected_manifest=expected_manifest)
