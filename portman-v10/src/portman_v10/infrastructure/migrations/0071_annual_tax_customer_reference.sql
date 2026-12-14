-- Bankdokumente-Ordnerprüfung P5 (14. Dezember 2026): Jahressummen ohne Depot (Renault, Bank of Scotland) nennen nur die
-- Kundennummer. Sie wird belegt mit abgelegt; die Zuordnung zum Steuerbezug erfolgt beim Lesen über die Kennung
-- customer_number an dessen Konten. NULL = keine Kundennummer belegt (ältere Importe bis zur Nachauswertung).
ALTER TABLE annual_tax_statements ADD COLUMN customer_reference TEXT;
PRAGMA user_version = 71;
