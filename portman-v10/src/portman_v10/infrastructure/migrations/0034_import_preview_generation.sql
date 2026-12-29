ALTER TABLE import_previews
    ADD COLUMN generation_started_revision INTEGER NOT NULL DEFAULT 1 CHECK (generation_started_revision >= 1);

PRAGMA user_version = 34;
