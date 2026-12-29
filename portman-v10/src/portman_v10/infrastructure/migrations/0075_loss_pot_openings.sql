-- Manuelle Anfangsstände als belegdatierte Ersatzwerte je Bank, Steuerbezug, Verlusttopf und Jahr.
CREATE TABLE loss_pot_openings (
    bank_key TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    pot TEXT NOT NULL CHECK (pot IN ('STOCK_LOSSES','OTHER_LOSSES')),
    tax_year INTEGER NOT NULL CHECK (tax_year BETWEEN 1900 AND 2100),
    opening_date TEXT NOT NULL CHECK (length(opening_date)=10),
    amount_decimal TEXT NOT NULL COLLATE PORTMAN_DECIMAL CHECK (portman_is_decimal(amount_decimal) AND amount_decimal >= '0' COLLATE PORTMAN_DECIMAL),
    document_id TEXT REFERENCES documents(document_id) ON DELETE SET NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    PRIMARY KEY (bank_key, scope_id, pot, tax_year)
) STRICT;
PRAGMA user_version=75;
