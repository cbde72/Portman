-- Nutzerentscheidung 23. November 2026: Der Teilfreistellungssatz einer Steuermitteilung (Anteil ohne Währung, 0.3 = 30 %)
-- bleibt als Buchungsbestandteil an der Buchung. Nur dieser Satz darf einen Betrag ohne Währung tragen; jeder andere
-- Betrag braucht weiterhin eine Währung. Tabelle ohne Fremdschlüssel- oder Triggerbezüge, daher Neuaufbau mit Kopie.
CREATE TABLE event_components_new (
    component_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE RESTRICT,
    component_type TEXT NOT NULL CHECK (component_type IN ('trade_value', 'fee', 'tax', 'gross', 'withholding', 'interest', 'other')),
    amount_decimal TEXT COLLATE PORTMAN_DECIMAL,
    currency TEXT,
    component_subtype TEXT,
    source_evidence_ids_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(source_evidence_ids_json)),
    CHECK (amount_decimal IS NULL OR (portman_is_decimal(amount_decimal) = 1 AND (
        (currency IS NOT NULL AND length(currency) > 0)
        OR (currency IS NULL AND component_type = 'other' AND component_subtype = 'partial_exemption_rate'
            AND amount_decimal COLLATE PORTMAN_DECIMAL >= '0' AND amount_decimal COLLATE PORTMAN_DECIMAL <= '1'))))
) STRICT;
INSERT INTO event_components_new(component_id, event_id, component_type, amount_decimal, currency, component_subtype, source_evidence_ids_json)
SELECT component_id, event_id, component_type, amount_decimal, currency, component_subtype, source_evidence_ids_json FROM event_components;
DROP TABLE event_components;
ALTER TABLE event_components_new RENAME TO event_components;
CREATE INDEX event_components_event ON event_components(event_id);
PRAGMA user_version = 56;
