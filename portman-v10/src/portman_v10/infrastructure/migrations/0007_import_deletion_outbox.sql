CREATE TABLE document_delete_outbox (
    document_id TEXT PRIMARY KEY,
    relative_path TEXT NOT NULL UNIQUE CHECK (length(trim(relative_path)) > 0),
    created_at TEXT NOT NULL
) STRICT;

PRAGMA user_version = 7;
