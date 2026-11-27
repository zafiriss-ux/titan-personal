"""Independent persistent fake. No Garmin SDK/client and no network calls.

The remote commits before injected uncertainty or process death. Its SQLite
database survives the writer process and is the independent effect oracle.
"""
import copy
import json
import os
import sqlite3
import time
from pathlib import Path

class Remote:
    def __init__(self, root, fault=None):
        self.root = Path(root)
        self.fault = fault
        with self.conn() as c:
            c.executescript('''
              CREATE TABLE IF NOT EXISTS library(id INTEGER PRIMARY KEY AUTOINCREMENT, dto TEXT, owner TEXT);
              CREATE TABLE IF NOT EXISTS calendar(id INTEGER PRIMARY KEY AUTOINCREMENT, wid INTEGER, day TEXT);
              CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, op TEXT, target INTEGER);
            ''')

    def conn(self):
        return sqlite3.connect(self.root/'remote.db', timeout=15)

    def upload_running_workout(self, workout):
        dto = workout.model_dump(mode='json', exclude_none=True)
        with self.conn() as c:
            wid = c.execute('INSERT INTO library(dto,owner) VALUES (?,?)', (json.dumps(dto),'experiment')).lastrowid
            c.execute('INSERT INTO events(op,target) VALUES (?,?)',('upload',wid))
        if self.fault == 'lost_upload':
            raise TimeoutError('synthetic upload committed, response lost')
        if self.fault == 'crash_upload':
            os._exit(86)
        if self.fault == 'slow_upload':
            # The first upload stays in flight until the second reaches the
            # remote boundary, or a correctly fenced second writer returns.
            # Worker imports/DB initialization finish before the parent gate.
            (self.root/f'upload-entered-{os.getpid()}').touch()
            until=time.monotonic()+2
            while len(list(self.root.glob('upload-entered-*')))<2 and time.monotonic()<until:
                time.sleep(.01)
        return {'workoutId': wid}

    def schedule_workout(self, wid, day):
        with self.conn() as c:
            sid = c.execute('INSERT INTO calendar(wid,day) VALUES (?,?)',(int(wid),day)).lastrowid
            c.execute('INSERT INTO events(op,target) VALUES (?,?)',('schedule',sid))
        if self.fault == 'lost_schedule':
            raise TimeoutError('synthetic schedule committed, response lost')
        if self.fault == 'crash_schedule':
            os._exit(86)
        return {'workoutScheduleId': sid}

    def delete_workout(self, wid):
        with self.conn() as c:
            c.execute('DELETE FROM library WHERE id=?',(wid,))
            c.execute('DELETE FROM calendar WHERE wid=?',(wid,))
            c.execute('INSERT INTO events(op,target) VALUES (?,?)',('delete',wid))

    def unschedule_workout(self, sid):
        with self.conn() as c:
            c.execute('DELETE FROM calendar WHERE id=?',(sid,))
            c.execute('INSERT INTO events(op,target) VALUES (?,?)',('unschedule',sid))

    def push_workout_to_device(self, wid):
        with self.conn() as c:
            c.execute('INSERT INTO events(op,target) VALUES (?,?)',('device_push_request',wid))

    def get_workout_by_id(self, wid):
        with self.conn() as c:
            row = c.execute('SELECT dto FROM library WHERE id=?',(wid,)).fetchone()
        dto = json.loads(row[0]) if row else {}
        if self.fault == 'wrong_duration':
            dto['workoutSegments'][0]['workoutSteps'][0]['endConditionValue'] = 99999
        return copy.deepcopy(dto)

    def get_scheduled_workouts(self, year, month):
        with self.conn() as c:
            rows = c.execute('SELECT id,wid,day FROM calendar WHERE day LIKE ?', (f'{year}-{month:02}%',)).fetchall()
        return {'calendarItems':[{'id':sid,'workoutId':wid,'date':day,'itemType':'workout',
                                  'title':'Synthetic session','sportTypeKey':'running'}
                                 for sid,wid,day in rows]}

    def snapshot(self):
        with self.conn() as c:
            return {name:c.execute('SELECT * FROM '+name).fetchall() for name in ['library','calendar','events']}
