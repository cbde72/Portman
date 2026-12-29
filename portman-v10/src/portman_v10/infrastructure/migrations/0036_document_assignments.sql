-- V10-117: Offene Belege (Wertpapierabrechnungen, Ertrags-/Dividendengutschriften, Steuermitteilungen),
-- die beim Import keinen sicheren Treffer hatten und nach dem Import zugeordnet werden.
CREATE TABLE document_assignments (
    assignment_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE RESTRICT,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE RESTRICT,
    candidate_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'assigned', 'dismissed')),
    candidate_json TEXT NOT NULL,
    assigned_event_id TEXT REFERENCES events(event_id) ON DELETE RESTRICT,
    match_account_id TEXT,
    match_currency TEXT,
    match_amount TEXT,
    match_date TEXT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(import_id, candidate_id)
) STRICT;

CREATE INDEX document_assignments_by_status ON document_assignments(status, created_at);
CREATE INDEX document_assignments_by_match ON document_assignments(status, match_account_id, match_date);

PRAGMA user_version = 36;
