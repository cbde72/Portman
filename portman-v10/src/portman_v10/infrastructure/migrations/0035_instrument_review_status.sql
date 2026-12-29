ALTER TABLE instruments ADD COLUMN review_status TEXT NOT NULL DEFAULT 'confirmed'
    CHECK (review_status IN ('auto_created', 'confirmed'));
ALTER TABLE instruments ADD COLUMN created_by_import_id TEXT REFERENCES imports(import_id) ON DELETE RESTRICT;
ALTER TABLE instruments ADD COLUMN reviewed_at TEXT;

UPDATE instruments
SET review_status='auto_created',
    created_by_import_id=(
        SELECT c.import_id FROM import_contributions c
        WHERE c.instrument_id=instruments.instrument_id AND c.target_type='instrument' AND c.action='create'
        ORDER BY c.created_at, c.import_id LIMIT 1
    )
WHERE EXISTS (
    SELECT 1 FROM import_contributions c
    WHERE c.instrument_id=instruments.instrument_id AND c.target_type='instrument' AND c.action='create'
);
PRAGMA user_version = 35;
