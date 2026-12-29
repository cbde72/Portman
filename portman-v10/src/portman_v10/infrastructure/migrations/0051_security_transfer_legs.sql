-- Parserauftrag 4.42 (Nutzerentscheidung 19. November 2026): Belegte Übertragsseiten (Ausgang bzw. Eingang) aus
-- übernommenen Importen. Zwei Gegenseiten mit gleicher ISIN und Stückzahl in nahem Zeitraum werden zu einem
-- Depotübertrag (V10-209) verbunden; ohne Gegenstück bleibt die Seite zur Prüfung offen. Die Seiten verschwinden mit
-- der Rücknahme ihres Imports; ein daraus erzeugter Übertrag wird dabei mit zurückgenommen.
CREATE TABLE security_transfer_legs (
    leg_id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    document_id TEXT,
    bank TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    isin TEXT NOT NULL,
    quantity_decimal TEXT NOT NULL,
    transfer_date TEXT NOT NULL,
    depot_number TEXT NOT NULL,
    counterpart_depot TEXT,
    reference TEXT,
    delivery_id TEXT,
    status_note TEXT,
    created_at TEXT NOT NULL
) STRICT;
CREATE INDEX security_transfer_legs_open ON security_transfer_legs(isin, direction) WHERE delivery_id IS NULL;
CREATE INDEX security_transfer_legs_delivery ON security_transfer_legs(delivery_id) WHERE delivery_id IS NOT NULL;
PRAGMA user_version = 51;
