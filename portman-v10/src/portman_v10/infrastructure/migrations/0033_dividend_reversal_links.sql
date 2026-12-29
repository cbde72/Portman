CREATE TABLE dividend_reversal_links (
    link_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE RESTRICT,
    candidate_id TEXT NOT NULL,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE RESTRICT,
    original_event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE RESTRICT,
    cash_event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE RESTRICT,
    source_evidence_ids_json TEXT NOT NULL CHECK (json_valid(source_evidence_ids_json)),
    created_at TEXT NOT NULL,
    CHECK (original_event_id <> cash_event_id),
    UNIQUE(import_id, candidate_id),
    UNIQUE(cash_event_id)
) STRICT;
CREATE INDEX dividend_reversal_links_original ON dividend_reversal_links(original_event_id);
CREATE INDEX dividend_reversal_links_cash ON dividend_reversal_links(cash_event_id);
PRAGMA user_version = 33;
