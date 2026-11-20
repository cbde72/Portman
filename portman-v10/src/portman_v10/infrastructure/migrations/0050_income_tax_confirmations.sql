-- Nutzerentscheidung 19. November 2026: Ein Ertrag ohne Abrechnung oder Steuermitteilung hat eine unbekannte Steuer.
-- Der Nutzer kann je Vorgang manuell bestätigen, dass keine Steuer einbehalten wurde (Steuer = 0, Herkunft manuell).
-- Die Bestätigung verschwindet mit dem Vorgang; Anlage und Aufhebung stehen im Änderungsprotokoll.
CREATE TABLE income_tax_confirmations (
    event_id TEXT PRIMARY KEY REFERENCES events(event_id) ON DELETE CASCADE,
    confirmed_at TEXT NOT NULL,
    data_revision INTEGER NOT NULL CHECK (data_revision >= 1)
) STRICT;
PRAGMA user_version = 50;
