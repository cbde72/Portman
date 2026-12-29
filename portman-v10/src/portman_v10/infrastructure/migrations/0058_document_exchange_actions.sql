-- Parserauftrag 4.59 (Nutzerentscheidung 24. November 2026 „Automatisch buchen“): Umtausch aus zwei Belegen. Der Ausgang
-- (altes Wertpapier, Ziel-WKN) und der Eingang (neues Wertpapier, Quell-WKN) werden gepaart; gebucht wird eine
-- Kapitalmaßnahme „Umtausch“ am Eingang (event_id), der Ausgang verweist über paired_record_id darauf.
CREATE TABLE document_corporate_actions_new (
    record_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    document_id TEXT,
    bank TEXT NOT NULL,
    action_type TEXT NOT NULL CHECK (action_type IN ('STOCK_SPLIT', 'SPIN_OFF', 'EXCHANGE_IN', 'EXCHANGE_OUT')),
    isin TEXT NOT NULL,
    quantity_decimal TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    record_date TEXT,
    ratio_held TEXT,
    ratio_received TEXT,
    source_wkn TEXT,
    depot_number TEXT NOT NULL,
    reference TEXT,
    event_id TEXT,
    status_note TEXT,
    created_at TEXT NOT NULL,
    security_wkn TEXT,
    target_wkn TEXT,
    paired_record_id TEXT
) STRICT;
INSERT INTO document_corporate_actions_new(record_id,import_id,document_id,bank,action_type,isin,quantity_decimal,effective_date,
    record_date,ratio_held,ratio_received,source_wkn,depot_number,reference,event_id,status_note,created_at)
SELECT record_id,import_id,document_id,bank,action_type,isin,quantity_decimal,effective_date,record_date,ratio_held,ratio_received,
    source_wkn,depot_number,reference,event_id,status_note,created_at FROM document_corporate_actions;
DROP TABLE document_corporate_actions;
ALTER TABLE document_corporate_actions_new RENAME TO document_corporate_actions;
CREATE INDEX document_corporate_actions_open ON document_corporate_actions(effective_date) WHERE event_id IS NULL;
CREATE UNIQUE INDEX document_corporate_actions_event ON document_corporate_actions(event_id) WHERE event_id IS NOT NULL;
PRAGMA user_version = 58;
