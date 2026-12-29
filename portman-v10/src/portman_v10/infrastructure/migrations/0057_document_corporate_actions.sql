-- Parserauftrag 4.54 (Nutzerentscheidung 23. November 2026): belegte Kapitalmaßnahmen (zunächst Aktiensplit) aus
-- übernommenen Importen. Nach der Übernahme wird daraus eine Kapitalmaßnahme über den bekannten Bestand am Stichtag
-- gebucht, wenn Bestand, Verhältnis und eingebuchte Stückzahl exakt zusammenpassen; sonst bleibt der Beleg mit Grund
-- offen. Die Einträge verschwinden mit der Rücknahme ihres Imports; eine daraus gebuchte Maßnahme wird mit entfernt.
CREATE TABLE document_corporate_actions (
    record_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    document_id TEXT,
    bank TEXT NOT NULL,
    action_type TEXT NOT NULL CHECK (action_type IN ('STOCK_SPLIT', 'SPIN_OFF')),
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
    created_at TEXT NOT NULL
) STRICT;
CREATE INDEX document_corporate_actions_open ON document_corporate_actions(effective_date) WHERE event_id IS NULL;
CREATE UNIQUE INDEX document_corporate_actions_event ON document_corporate_actions(event_id) WHERE event_id IS NOT NULL;
PRAGMA user_version = 57;
