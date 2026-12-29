CREATE TABLE event_completeness_items (
    item_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    item_text TEXT NOT NULL CHECK(length(trim(item_text)) > 0),
    item_kind TEXT NOT NULL CHECK(item_kind IN ('reason','notice')),
    source_import_id TEXT REFERENCES imports(import_id) ON DELETE RESTRICT,
    resolved_by_import_id TEXT REFERENCES imports(import_id) ON DELETE RESTRICT,
    UNIQUE(event_id,item_text,item_kind,source_import_id)
) STRICT;
CREATE INDEX event_completeness_event ON event_completeness_items(event_id,item_kind,item_text);
CREATE TEMP TABLE migration_0016_before AS SELECT event_id,completeness FROM events;

-- Vorhandene Gründe soweit möglich aus der gespeicherten Vorschau der Anlageherkunft übernehmen.
INSERT OR IGNORE INTO event_completeness_items(item_id,event_id,item_text,item_kind,source_import_id)
SELECT lower(hex(randomblob(16))),c.event_id,j.value,
       CASE WHEN j.value='Bankreferenz fehlt oder ist nicht eindeutig; Dubletten können nicht sicher automatisch zugeordnet werden' THEN 'notice' ELSE 'reason' END,
       c.import_id
FROM import_contributions c
JOIN import_previews p ON p.import_id=c.import_id
JOIN json_each(p.normalized_preview_json,'$.items') i
  ON json_extract(i.value,'$.candidate_id')=json_extract(CASE WHEN json_valid(c.value_text) THEN c.value_text ELSE '{}' END,'$.candidate_id')
JOIN json_each(i.value,'$.missing_fields') j
WHERE c.target_type='event' AND c.field_name='event' AND c.action='create'
  AND c.import_id IS NOT NULL AND c.value_text IS NOT NULL
  AND json_valid(c.value_text);

-- Ohne verfügbare Vorschau bleibt der historische Grund ausdrücklich unbekannt.
INSERT OR IGNORE INTO event_completeness_items(item_id,event_id,item_text,item_kind,source_import_id)
SELECT lower(hex(randomblob(16))),e.event_id,'unbekannt','reason',NULL
FROM events e
WHERE e.completeness='incomplete'
  AND NOT EXISTS (SELECT 1 FROM event_completeness_items r WHERE r.event_id=e.event_id);

UPDATE app_state SET data_revision=data_revision+1
WHERE EXISTS (SELECT 1 FROM event_completeness_items);
UPDATE balance_index SET data_revision=(SELECT data_revision FROM app_state WHERE singleton=1)
WHERE EXISTS (SELECT 1 FROM event_completeness_items);
UPDATE events SET completeness=CASE WHEN completeness='unknown' THEN 'unknown' WHEN EXISTS (
    SELECT 1 FROM event_completeness_items r WHERE r.event_id=events.event_id AND r.item_kind='reason'
  ) THEN 'incomplete' ELSE 'complete' END,
  revision=revision+1
WHERE EXISTS (SELECT 1 FROM event_completeness_items r WHERE r.event_id=events.event_id)
   OR (completeness <> 'unknown' AND completeness <> CASE WHEN EXISTS (
    SELECT 1 FROM event_completeness_items r WHERE r.event_id=events.event_id AND r.item_kind='reason'
  ) THEN 'incomplete' ELSE 'complete' END);
INSERT INTO manual_change_log(data_revision,entity_type,entity_id,operation,before_json,after_json)
SELECT (SELECT data_revision FROM app_state WHERE singleton=1),'event_completeness',e.event_id,'update',
       json_object('completeness',old.completeness),
       json_object('completeness',e.completeness,'reasons',json(COALESCE((SELECT json_group_array(item_text) FROM event_completeness_items r WHERE r.event_id=e.event_id AND r.item_kind='reason'),'[]')))
FROM events e JOIN migration_0016_before old ON old.event_id=e.event_id
WHERE e.completeness<>old.completeness
   OR EXISTS (SELECT 1 FROM event_completeness_items r WHERE r.event_id=e.event_id);
DROP TABLE migration_0016_before;

PRAGMA user_version = 16;
