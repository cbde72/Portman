-- Persistiert die Ablehnungen des automatischen Verzeichnisimports, unabhängig vom Importstatus.
CREATE TABLE import_rejections (
    rejection_id TEXT PRIMARY KEY,
    original_name TEXT NOT NULL CHECK (length(trim(original_name)) > 0),
    source_path TEXT,
    reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    parser_version TEXT,
    sha256 TEXT CHECK (sha256 IS NULL OR length(sha256) = 64),
    rejected_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_import_rejections_rejected_at ON import_rejections(rejected_at DESC, rejection_id);
