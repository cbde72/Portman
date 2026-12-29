-- Kurswährung und Verwahrart je Depotposition aus dem Finanzreport (V10-98).
ALTER TABLE depot_report_positions ADD COLUMN price_currency TEXT;
ALTER TABLE depot_report_positions ADD COLUMN custody_type TEXT;
PRAGMA user_version = 25;
