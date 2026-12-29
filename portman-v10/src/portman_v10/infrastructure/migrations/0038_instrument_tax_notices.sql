-- V10-123 (Nutzerentscheidung 12. November 2026): Vorabpauschale ohne Geldbewegung als Steuerinformation
-- je Instrument und Depot speichern. Keine Buchung, keine Position, kein Saldo; Belegherkunft bleibt erhalten.
CREATE TABLE instrument_tax_notices (
    notice_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE RESTRICT,
    notice_kind TEXT NOT NULL CHECK (notice_kind IN ('ADVANCE_TAX')),
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    depot_account_id TEXT REFERENCES accounts(account_id) ON DELETE RESTRICT,
    tax_year INTEGER,
    accrual_date TEXT NOT NULL,
    components_json TEXT NOT NULL CHECK (json_valid(components_json)),
    created_at TEXT NOT NULL,
    UNIQUE(import_id, candidate_id)
) STRICT;
CREATE INDEX instrument_tax_notices_by_instrument
    ON instrument_tax_notices(instrument_id, depot_account_id, accrual_date);
PRAGMA user_version = 38;
