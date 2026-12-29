-- Parserauftrag 4.55 (Nutzerentscheidung 25. November 2026 „Vollständig“, für alle Depots nach demselben Schema):
-- Verlustverrechnung bzw. Steuerausgleich und Jahresstände laut Bank – Topfstände und Steuern vor/nach einem Lauf,
-- Erstattung bzw. Nachbelastung. Kumulierte Bankwerte: nie summiert, nur angezeigt und als Kette geprüft. Ein Eintrag
-- gehört zu genau einem Import; Rücknahme des Imports entfernt ihn (Abfragen sehen nur übernommene Importe).
CREATE TABLE loss_offset_statements (
    record_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    document_id TEXT,
    statement_id TEXT NOT NULL,
    bank TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('LOSS_OFFSET', 'TAX_ADJUSTMENT', 'TAX_NOTICE_STATE')),
    tax_year INTEGER NOT NULL,
    as_of TEXT NOT NULL,
    value_date TEXT,
    reference TEXT,
    account_id TEXT REFERENCES accounts(account_id) ON DELETE SET NULL,
    depot_account_id TEXT REFERENCES accounts(account_id) ON DELETE SET NULL,
    account_reference TEXT,
    refund_total_decimal TEXT CHECK (refund_total_decimal IS NULL OR portman_is_decimal(refund_total_decimal) = 1),
    currency TEXT NOT NULL,
    pots_json TEXT NOT NULL,
    taxes_json TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(import_id, statement_id)
) STRICT;
CREATE INDEX loss_offset_statements_year ON loss_offset_statements(tax_year, bank, as_of);
PRAGMA user_version = 59;
