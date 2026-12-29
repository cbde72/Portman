-- Nutzerwunsch 14. November 2026: Dauer des Einlesens je Import anzeigen. Zeitpunkt, an dem der Importjob das
-- Einlesen erstmals abgeschlossen hat (Vorschau bereit, fehlgeschlagen oder abgebrochen). updated_at eignet sich
-- nicht, weil spätere Schritte (Übernahme) ihn erneut setzen. Bestehende Importe bleiben ohne Wert (Dauer unbekannt).
ALTER TABLE import_jobs ADD COLUMN read_finished_at TEXT;
PRAGMA user_version = 47;
