-- Letzter Kurs und Kursdatum je Depotposition laut Finanzreport (V10-98); fehlend bleibt NULL (unbekannt).
ALTER TABLE depot_report_positions ADD COLUMN price_decimal TEXT COLLATE PORTMAN_DECIMAL
    CHECK (price_decimal IS NULL OR portman_is_decimal(price_decimal) = 1);
ALTER TABLE depot_report_positions ADD COLUMN price_date TEXT CHECK (price_date IS NULL OR length(price_date) = 10);
PRAGMA user_version = 24;
