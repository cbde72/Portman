-- V10-208 (Nutzerauftrag 19. November 2026): belegte Buchungsart des Parsers (CashMovement.movement_type) je
-- Geldposition. Nur aussagekräftige Arten; OTHER/fehlend = unbekannt (keine Zeile). Herkunft ist der Import, der die
-- Position angelegt oder ergänzt hat; Nachauswertung (Reparse) füllt nur fehlende Werte mit derselben Importherkunft.
-- Mit der Position bzw. dem gelöschten Import verschwindet auch die Buchungsart.
CREATE TABLE position_cash_types (
    position_id TEXT PRIMARY KEY REFERENCES positions(position_id) ON DELETE CASCADE,
    movement_type TEXT NOT NULL CHECK (length(trim(movement_type)) > 0 AND movement_type <> 'OTHER'),
    import_id TEXT NOT NULL REFERENCES imports(import_id) ON DELETE CASCADE,
    document_id TEXT,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('import', 'reparse')),
    recorded_at TEXT NOT NULL
) STRICT;
CREATE INDEX position_cash_types_import ON position_cash_types(import_id);
PRAGMA user_version = 49;
