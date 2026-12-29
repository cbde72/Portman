ALTER TABLE accounts ADD COLUMN include_in_total INTEGER NOT NULL DEFAULT 1 CHECK (include_in_total IN (0, 1));
PRAGMA user_version = 73;
