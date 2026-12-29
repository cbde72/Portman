CREATE TABLE change_feed (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    data_revision INTEGER NOT NULL CHECK(data_revision>=1),
    entity_type TEXT NOT NULL CHECK(length(trim(entity_type))>0),
    entity_id TEXT NOT NULL CHECK(length(trim(entity_id))>0),
    source_import_id TEXT REFERENCES imports(import_id) ON DELETE RESTRICT
) STRICT;
CREATE INDEX change_feed_revision ON change_feed(data_revision,entity_type,entity_id,entry_id);

-- Historische Importe erhalten einen einmaligen vollständigen Abgleichspunkt.
INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id)
SELECT (SELECT data_revision FROM app_state WHERE singleton=1),'import',import_id,import_id
FROM imports WHERE status IN ('committed','rolled_back');
INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id)
SELECT DISTINCT (SELECT data_revision FROM app_state WHERE singleton=1),'transaction',event_id,import_id
FROM import_contributions WHERE import_id IN (SELECT import_id FROM imports WHERE status IN ('committed','rolled_back'))
  AND event_id IS NOT NULL;
INSERT INTO change_feed(data_revision,entity_type,entity_id,source_import_id)
SELECT DISTINCT (SELECT data_revision FROM app_state WHERE singleton=1),'instrument',instrument_id,import_id
FROM import_contributions WHERE import_id IN (SELECT import_id FROM imports WHERE status IN ('committed','rolled_back'))
  AND instrument_id IS NOT NULL;

PRAGMA user_version = 17;
