-- Nutzerentscheidung 20. November 2026: Anteilige Anschaffungskosten und Gebühren einer übertragenen Teiltranche
-- (z. B. 7 von 30 Stück) sind oft kein endlicher Dezimalbruch. Sie werden dann exakt als Bruch gespeichert
-- (gleiches Format wie die Kosten- und Gebührenanteile in sale_lot_allocations); die Dezimalspalte bleibt leer.
-- Die bestehende Prüfregel bindet cost_currency an original_cost_decimal; die Währung exakter Bruchkosten steht
-- deshalb in einer eigenen Spalte. Gebührenwährung (fee_currency) ist nicht gebunden und gilt für beide Formen.
ALTER TABLE acquisition_lots ADD COLUMN original_cost_rational TEXT COLLATE PORTMAN_RATIONAL
    CHECK (original_cost_rational IS NULL OR portman_is_rational(original_cost_rational) = 1);
ALTER TABLE acquisition_lots ADD COLUMN rational_cost_currency TEXT
    CHECK ((original_cost_rational IS NULL AND rational_cost_currency IS NULL)
           OR (original_cost_rational IS NOT NULL AND rational_cost_currency IS NOT NULL AND length(rational_cost_currency) > 0));
ALTER TABLE acquisition_lots ADD COLUMN fee_rational TEXT COLLATE PORTMAN_RATIONAL
    CHECK (fee_rational IS NULL OR portman_is_rational(fee_rational) = 1);
PRAGMA user_version = 52;
