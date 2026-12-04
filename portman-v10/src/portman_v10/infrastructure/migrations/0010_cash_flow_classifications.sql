CREATE TABLE cash_flow_classifications (
    classification_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE RESTRICT,
    classification TEXT NOT NULL CHECK (classification IN ('external_inflow', 'external_outflow', 'internal_transfer', 'income', 'expense', 'unknown')),
    linked_event_id TEXT REFERENCES events(event_id) ON DELETE RESTRICT,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('manual', 'import')),
    import_id TEXT REFERENCES imports(import_id) ON DELETE RESTRICT,
    document_id TEXT REFERENCES documents(document_id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    CHECK (event_id <> linked_event_id),
    CHECK ((classification = 'internal_transfer') OR linked_event_id IS NULL),
    CHECK ((source_kind='manual' AND import_id IS NULL) OR (source_kind='import' AND import_id IS NOT NULL))
) STRICT;
CREATE UNIQUE INDEX cash_flow_manual_current ON cash_flow_classifications(event_id) WHERE source_kind='manual';
CREATE INDEX cash_flow_classifications_event ON cash_flow_classifications(event_id, source_kind, revision DESC);
CREATE INDEX cash_flow_classifications_link ON cash_flow_classifications(linked_event_id);
CREATE INDEX cash_flow_classifications_import ON cash_flow_classifications(import_id);

PRAGMA user_version = 10;
