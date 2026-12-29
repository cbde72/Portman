-- Performance 14. November 2026: Importbeiträge werden je Buchung (event_id) bzw. Beleg (document_id) gelesen,
-- etwa in load_event und der Dublettenprüfung. Der vorhandene Index beginnt mit target_type und war dafür
-- unbrauchbar (vollständiger Tabellenscan je Abfrage). Rein additive Indizes, keine Datenänderung.
CREATE INDEX import_contributions_event ON import_contributions(event_id);
CREATE INDEX import_contributions_document ON import_contributions(document_id);
PRAGMA user_version = 46;
