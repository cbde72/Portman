-- comdirect-Steuerabgleich (19.12.2026): Steuermitteilungen ohne eigene Ertragsbuchung als Steuerinformation je
-- Instrument und Depot: fiktiver Verkauf ohne Stundung, dessen Storno und Thesaurierung inländischer Fonds (altes
-- Investmentsteuerrecht). Keine Buchung, keine Position, kein Saldo; Belegherkunft bleibt erhalten.
ALTER TABLE instrument_tax_notices RENAME TO instrument_tax_notices_before_tax_only;
DROP INDEX instrument_tax_notices_by_instrument;

CREATE TABLE instrument_tax_notices (
    notice_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE RESTRICT,
    notice_kind TEXT NOT NULL CHECK (notice_kind IN ('ADVANCE_TAX','FICTIONAL_SALE','FICTIONAL_SALE_REVERSAL','ACCUMULATION')),
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    depot_account_id TEXT REFERENCES accounts(account_id) ON DELETE RESTRICT,
    tax_year INTEGER,
    accrual_date TEXT NOT NULL,
    components_json TEXT NOT NULL CHECK (json_valid(components_json)),
    created_at TEXT NOT NULL,
    UNIQUE(import_id, candidate_id)
) STRICT;

INSERT INTO instrument_tax_notices(notice_id,import_id,candidate_id,document_id,notice_kind,instrument_id,depot_account_id,
                                   tax_year,accrual_date,components_json,created_at)
SELECT notice_id,import_id,candidate_id,document_id,notice_kind,instrument_id,depot_account_id,tax_year,accrual_date,
       components_json,created_at
FROM instrument_tax_notices_before_tax_only;
DROP TABLE instrument_tax_notices_before_tax_only;

CREATE INDEX instrument_tax_notices_by_instrument
    ON instrument_tax_notices(instrument_id, depot_account_id, accrual_date);
PRAGMA user_version = 76;
