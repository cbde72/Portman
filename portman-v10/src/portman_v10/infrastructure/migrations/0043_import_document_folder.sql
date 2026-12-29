-- V10-130 (Nutzerwunsch 13. November 2026): Importübersicht nach Ordnern. Gespeichert wird je Import und Beleg nur der
-- relative Ordner innerhalb des beim Hochladen gewählten Ordners (Browser liefert keinen absoluten Pfad). Altbestand: NULL
-- = „Ordner unbekannt“.
ALTER TABLE import_documents ADD COLUMN source_folder TEXT
    CHECK (source_folder IS NULL OR (length(source_folder) BETWEEN 1 AND 500 AND source_folder NOT LIKE '/%' AND source_folder NOT LIKE '%/'));
CREATE INDEX import_documents_folder ON import_documents(source_folder, import_id);
PRAGMA user_version = 43;
