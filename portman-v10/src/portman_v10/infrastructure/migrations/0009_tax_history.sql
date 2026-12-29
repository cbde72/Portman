ALTER TABLE tax_subjects
    ADD COLUMN revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1);

ALTER TABLE tax_consumption_statements
    ADD COLUMN source_event_key TEXT;

ALTER TABLE tax_consumption_sources RENAME TO tax_consumption_sources_old;

CREATE TABLE tax_consumption_sources (
    source_id TEXT PRIMARY KEY,
    statement_id TEXT NOT NULL REFERENCES tax_consumption_statements(statement_id) ON DELETE RESTRICT,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE RESTRICT,
    import_id TEXT REFERENCES imports(import_id) ON DELETE RESTRICT,
    source_role TEXT NOT NULL CHECK (source_role IN ('primary', 'confirmation', 'correction', 'other'))
) STRICT;

INSERT INTO tax_consumption_sources(source_id, statement_id, document_id, import_id, source_role)
SELECT statement_id || ':' || document_id || ':' || source_role, statement_id, document_id, import_id, source_role
FROM tax_consumption_sources_old;

DROP TABLE tax_consumption_sources_old;
CREATE UNIQUE INDEX tax_consumption_source_identity
    ON tax_consumption_sources(statement_id, document_id, COALESCE(import_id, ''), source_role);
CREATE INDEX tax_consumption_sources_import ON tax_consumption_sources(import_id);
CREATE INDEX tax_consumption_statement_event ON tax_consumption_statements(tax_subject_id, tax_year, source_event_key);

PRAGMA user_version = 9;
