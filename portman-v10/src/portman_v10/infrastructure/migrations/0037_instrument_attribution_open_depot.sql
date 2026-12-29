-- V10-121: Wertpapierzuordnung auch ohne eindeutiges Depot ("Depot offen"), damit Erträge, Steuern,
-- Gebühren und Kosten je Instrument auswertbar bleiben. Das Depot wird nie geraten.
CREATE TABLE event_instrument_attributions_v37 (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    depot_account_id TEXT REFERENCES accounts(account_id) ON DELETE RESTRICT,
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT
) STRICT;
INSERT INTO event_instrument_attributions_v37(event_id, import_id, depot_account_id, instrument_id)
    SELECT event_id, import_id, depot_account_id, instrument_id FROM event_instrument_attributions;
DROP TABLE event_instrument_attributions;
ALTER TABLE event_instrument_attributions_v37 RENAME TO event_instrument_attributions;
CREATE UNIQUE INDEX event_instrument_attributions_key
    ON event_instrument_attributions(event_id, import_id, instrument_id, COALESCE(depot_account_id, ''));
CREATE INDEX event_instrument_attributions_lookup
    ON event_instrument_attributions(depot_account_id, instrument_id, event_id);
CREATE INDEX event_instrument_attributions_by_instrument
    ON event_instrument_attributions(instrument_id, event_id);
PRAGMA user_version = 37;
