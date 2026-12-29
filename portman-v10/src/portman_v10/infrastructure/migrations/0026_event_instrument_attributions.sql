-- Belegte Zuordnung einer Buchung zu Depot und Wertpapier, auch bei Geld-only-Erträgen (V10-90).
CREATE TABLE event_instrument_attributions (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    depot_account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    PRIMARY KEY(event_id, import_id, depot_account_id, instrument_id)
) STRICT;
CREATE INDEX event_instrument_attributions_lookup
    ON event_instrument_attributions(depot_account_id, instrument_id, event_id);
PRAGMA user_version = 26;
