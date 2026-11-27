-- Adds an authorization/recovery boundary to the existing Store, not a new writer.
CREATE TABLE writer_state (
 id INTEGER PRIMARY KEY CHECK(id=1), instance TEXT NOT NULL, epoch INTEGER NOT NULL,
 revision INTEGER NOT NULL, evidence TEXT NOT NULL, policy TEXT NOT NULL,
 owner TEXT NOT NULL, highwater INTEGER NOT NULL DEFAULT 0, recovery INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE writer_grants (
 token TEXT PRIMARY KEY, proposal TEXT NOT NULL, action TEXT NOT NULL,
 digest TEXT NOT NULL, revision INTEGER NOT NULL, epoch INTEGER NOT NULL,
 principal TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ready'
);
CREATE TABLE writer_events (
 seq INTEGER PRIMARY KEY, proposal TEXT NOT NULL, action TEXT NOT NULL,
 principal TEXT NOT NULL, revision INTEGER NOT NULL, epoch INTEGER NOT NULL,
 digest TEXT NOT NULL, operation TEXT NOT NULL, evidence TEXT NOT NULL,
 outcome TEXT NOT NULL
);
CREATE TABLE writer_reconciliation (
 workout_id INTEGER PRIMARY KEY, schedule_id INTEGER, reason TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'operator_required'
);
