-- Nutzerwunsch 13. November 2026: gespeicherte Belege übernommener Importe nachträglich im Hintergrund mit dem aktuellen
-- Parser auswerten. Ergänzt nur fehlende Werte (Steuerdetails, Jahresstand, umgebrochene Referenzen); nie neue Buchungen.
CREATE TABLE reparse_runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'interrupted')),
    parser_version TEXT,
    document_count INTEGER NOT NULL DEFAULT 0,
    processed INTEGER NOT NULL DEFAULT 0,
    counts_json TEXT NOT NULL DEFAULT '{}',
    message TEXT
) STRICT;
PRAGMA user_version = 45;
