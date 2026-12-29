-- Nutzerauftrag 10. Dezember 2026: Fehlt einem Kauf, Verkauf oder einer Rückzahlung die Geldbuchung (z. B. FNZ-Sparplan),
-- kann der Nutzer den Betrag (ohne Vorzeichen) manuell nachtragen. Der Beleg bleibt unverändert; Summen kennzeichnen den
-- Wert als „manuell ergänzt“. Anlage, Änderung, Löschung und Rückgängig stehen im Änderungsprotokoll (manual_change_log).
-- Der Eintrag verschwindet mit dem Vorgang (wie income_tax_confirmations, Migration 0050).
CREATE TABLE manual_trade_amounts (
    event_id TEXT PRIMARY KEY REFERENCES events(event_id) ON DELETE CASCADE,
    amount_decimal TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(currency)),
    note TEXT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    data_revision INTEGER NOT NULL CHECK (data_revision >= 1),
    updated_at TEXT NOT NULL
) STRICT;
PRAGMA user_version = 65;
