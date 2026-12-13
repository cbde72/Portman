-- Nutzerauftrag 13. Dezember 2026: Ein Verkauf ohne Geldbuchung kann der Bank zur Begleichung von Depotgebühren dienen
-- (z. B. VL-Depot: Anteile im Wert der Gebühr verkauft). purpose 'fee': der nachgetragene Erlös ist eine Gebühr, keine Entnahme.
-- NULL = gewöhnlicher Kauf/Verkauf (Einlage bzw. Entnahme), wie bisher.
ALTER TABLE manual_trade_amounts ADD COLUMN purpose TEXT CHECK (purpose IS NULL OR purpose = 'fee');
PRAGMA user_version = 69;
