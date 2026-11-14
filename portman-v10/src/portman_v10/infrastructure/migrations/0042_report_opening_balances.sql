-- Nutzerentscheidung 13. November 2026: Der „Alte Saldo“ des frühesten übernommenen Finanzreports je Geldkonto
-- wird automatisch Eröffnungsbestand (zum Folgetag des Saldodatums, damit Buchungen dieses Tages nicht doppelt zählen).
-- Herkunft bleibt erhalten (source_kind='report', Import und Beleg); manuelle Eröffnungen haben Vorrang.
CREATE TABLE opening_entries_new (
    opening_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE REFERENCES events(event_id) ON DELETE RESTRICT,
    position_id TEXT NOT NULL UNIQUE REFERENCES positions(position_id) ON DELETE RESTRICT,
    opening_kind TEXT NOT NULL CHECK (opening_kind IN ('money', 'quantity')),
    effective_date TEXT NOT NULL CHECK (length(effective_date) = 10),
    cost_basis_status TEXT NOT NULL CHECK (cost_basis_status IN ('not_applicable', 'known', 'unknown')),
    lot_id TEXT REFERENCES acquisition_lots(lot_id) ON DELETE RESTRICT,
    note TEXT,
    source_kind TEXT NOT NULL DEFAULT 'manual' CHECK (source_kind IN ('manual', 'report')),
    history_scope TEXT NOT NULL DEFAULT 'starting_balance' CHECK (history_scope = 'starting_balance'),
    import_id TEXT REFERENCES imports(import_id) ON DELETE RESTRICT,
    document_id TEXT REFERENCES documents(document_id) ON DELETE RESTRICT,
    CHECK ((opening_kind = 'money' AND cost_basis_status = 'not_applicable' AND lot_id IS NULL) OR
           (opening_kind = 'quantity' AND cost_basis_status IN ('known', 'unknown') AND lot_id IS NOT NULL)),
    CHECK ((source_kind = 'manual' AND import_id IS NULL AND document_id IS NULL) OR
           (source_kind = 'report' AND opening_kind = 'money' AND import_id IS NOT NULL AND document_id IS NOT NULL))
) STRICT;
INSERT INTO opening_entries_new(opening_id, event_id, position_id, opening_kind, effective_date, cost_basis_status, lot_id, note,
                                source_kind, history_scope, import_id, document_id)
SELECT opening_id, event_id, position_id, opening_kind, effective_date, cost_basis_status, lot_id, note,
       source_kind, history_scope, NULL, NULL FROM opening_entries;
DROP TABLE opening_entries;
ALTER TABLE opening_entries_new RENAME TO opening_entries;
CREATE INDEX opening_entries_date ON opening_entries(effective_date, opening_id);
CREATE TRIGGER opening_entry_consistency_insert BEFORE INSERT ON opening_entries
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM events e JOIN positions p ON p.event_id = e.event_id
        WHERE e.event_id = NEW.event_id AND e.kind = 'opening_balance'
          AND p.position_id = NEW.position_id AND p.effective_date = NEW.effective_date
          AND ((NEW.opening_kind = 'money' AND p.currency IS NOT NULL AND p.amount_decimal IS NOT NULL AND p.instrument_id IS NULL)
            OR (NEW.opening_kind = 'quantity' AND p.currency IS NULL AND p.instrument_id IS NOT NULL AND p.quantity_decimal IS NOT NULL))
    ) THEN RAISE(ABORT, 'opening entry must reference its matching opening event position') END;
    SELECT CASE WHEN NEW.opening_kind = 'quantity' AND NOT EXISTS (
        SELECT 1 FROM acquisition_lots l JOIN positions p ON p.position_id = NEW.position_id
        WHERE l.lot_id = NEW.lot_id AND l.instrument_id = p.instrument_id AND l.account_id = p.account_id
    ) THEN RAISE(ABORT, 'opening lot must match position account and instrument') END;
    SELECT CASE WHEN NEW.opening_kind = 'quantity' AND NEW.cost_basis_status = 'known' AND
        (SELECT original_cost_decimal FROM acquisition_lots WHERE lot_id = NEW.lot_id) IS NULL
        THEN RAISE(ABORT, 'known cost basis requires a known lot cost') END;
    SELECT CASE WHEN NEW.opening_kind = 'quantity' AND NEW.cost_basis_status = 'unknown' AND
        (SELECT original_cost_decimal FROM acquisition_lots WHERE lot_id = NEW.lot_id) IS NOT NULL
        THEN RAISE(ABORT, 'unknown cost basis must not contain an imputed lot cost') END;
END;
-- Abschnittssalden übernommener Finanzreports je Konto und Währung (Quelle für den Eröffnungsbestand).
CREATE TABLE report_section_balances (
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
    currency TEXT NOT NULL,
    opening_date TEXT NOT NULL CHECK (length(opening_date) = 10),
    opening_balance_decimal TEXT NOT NULL,
    PRIMARY KEY (import_id, document_id, account_id, currency, opening_date)
) STRICT;
CREATE INDEX report_section_balances_account ON report_section_balances(account_id, currency, opening_date);
PRAGMA user_version = 42;
