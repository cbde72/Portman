CREATE TABLE depot_report_snapshots (
    report_id TEXT PRIMARY KEY,
    parser_snapshot_id TEXT NOT NULL,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE RESTRICT,
    depot_account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    depot_number TEXT,
    as_of TEXT NOT NULL CHECK (length(as_of) = 10),
    complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
    UNIQUE(document_id, parser_snapshot_id)
) STRICT;
CREATE INDEX depot_report_snapshots_latest ON depot_report_snapshots(depot_account_id, as_of DESC, report_id);

CREATE TABLE depot_report_snapshot_sources (
    report_id TEXT NOT NULL REFERENCES depot_report_snapshots(report_id) ON DELETE CASCADE,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    PRIMARY KEY(report_id, import_id)
) STRICT;
CREATE INDEX depot_report_snapshot_sources_import ON depot_report_snapshot_sources(import_id, report_id);

CREATE TABLE depot_report_positions (
    report_id TEXT NOT NULL REFERENCES depot_report_snapshots(report_id) ON DELETE CASCADE,
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    source_position_id TEXT NOT NULL,
    security_id TEXT,
    security_name TEXT,
    quantity_decimal TEXT COLLATE PORTMAN_DECIMAL NOT NULL CHECK (portman_is_decimal(quantity_decimal) = 1 AND substr(quantity_decimal, 1, 1) <> '-'),
    evidence_ids_json TEXT NOT NULL CHECK (json_valid(evidence_ids_json)),
    PRIMARY KEY(report_id, source_position_id)
) STRICT;
CREATE INDEX depot_report_positions_instrument ON depot_report_positions(instrument_id, report_id);
PRAGMA user_version = 20;
