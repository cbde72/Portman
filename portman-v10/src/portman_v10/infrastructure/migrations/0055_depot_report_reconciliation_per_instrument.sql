-- Prüfbefund 22. November 2026: Erwarteter Bestand aus dem Vorreport je Report UND Wertpapier. Mit report_id als
-- alleinigem Schlüssel überschrieb beim Neuaufbau jede Wertpapierreihe den Wert der vorherigen; die Depotseite zeigte
-- so bei allen Wertpapieren eines Reports den Wert eines einzigen. Die alten Werte sind nicht verlässlich und werden
-- verworfen; migrate() baut den Bestandsindex nach dieser Migration neu auf und schreibt sie je Wertpapier.
DROP TABLE depot_report_reconciliations;
CREATE TABLE depot_report_reconciliations (
    report_id TEXT NOT NULL REFERENCES depot_report_snapshots(report_id) ON DELETE CASCADE,
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE CASCADE,
    expected_quantity_decimal TEXT COLLATE PORTMAN_DECIMAL
        CHECK (expected_quantity_decimal IS NULL OR portman_is_decimal(expected_quantity_decimal) = 1),
    data_revision INTEGER NOT NULL CHECK(data_revision>=1),
    PRIMARY KEY (report_id, instrument_id)
) STRICT;
PRAGMA user_version = 55;
