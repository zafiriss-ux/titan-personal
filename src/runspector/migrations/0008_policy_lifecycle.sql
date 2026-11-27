ALTER TABLE writer_state ADD COLUMN policy_sequence INTEGER NOT NULL DEFAULT 0;
CREATE TABLE writer_policy_history (
 sequence INTEGER PRIMARY KEY, previous_policy TEXT, accepted_policy TEXT NOT NULL UNIQUE,
 principal TEXT NOT NULL, accepted_at TEXT NOT NULL
);
