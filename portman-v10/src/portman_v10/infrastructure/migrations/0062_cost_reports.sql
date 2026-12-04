-- Parserauftrag 4.68 / V10-181: Ex-post-Kostenausweis (MiFID II) je Depot, Jahr und Wertpapier. Reine Information:
-- die Kosten stecken bereits in Kursen, Abrechnungen und Entgelten und werden nie gebucht oder zu Buchungen addiert.
-- Ein Eintrag gehört zu genau einem Import; Rücknahme des Imports entfernt ihn (Abfragen sehen nur übernommene
-- Importe; ON DELETE CASCADE beim Löschen). Beträge als exakte Dezimaltexte in den JSON-Zeilen (Kostenart, Betrag).
CREATE TABLE cost_reports (
    record_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    document_id TEXT,
    report_id TEXT NOT NULL,
    bank TEXT NOT NULL,
    period_start TEXT NOT NULL CHECK (length(period_start) = 10),
    period_end TEXT NOT NULL CHECK (length(period_end) = 10 AND period_end >= period_start),
    depot_account_id TEXT REFERENCES accounts(account_id) ON DELETE SET NULL,
    depot_reference TEXT,
    depot_match TEXT CHECK (depot_match IS NULL OR depot_match IN ('depot_number', 'customer_number')),
    currency TEXT NOT NULL,
    average_invested_decimal TEXT CHECK (average_invested_decimal IS NULL OR portman_is_decimal(average_invested_decimal) = 1),
    totals_json TEXT NOT NULL,
    evidence_ids_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(import_id, report_id)
) STRICT;
CREATE INDEX cost_reports_depot ON cost_reports(depot_account_id, period_end);
CREATE TABLE cost_report_positions (
    record_id TEXT NOT NULL REFERENCES cost_reports(record_id) ON DELETE CASCADE,
    position_id TEXT NOT NULL,
    sort_index INTEGER NOT NULL,
    instrument_id TEXT REFERENCES instruments(instrument_id) ON DELETE SET NULL,
    instrument_match TEXT CHECK (instrument_match IS NULL OR instrument_match IN ('isin', 'wkn', 'name')),
    security_name TEXT,
    security_wkn TEXT,
    security_isin TEXT,
    asset_class TEXT,
    lines_json TEXT NOT NULL,
    PRIMARY KEY (record_id, position_id)
) STRICT;
CREATE INDEX cost_report_positions_instrument ON cost_report_positions(instrument_id);
PRAGMA user_version = 62;
