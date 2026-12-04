ALTER TABLE event_components ADD COLUMN component_subtype TEXT;
ALTER TABLE event_components ADD COLUMN source_evidence_ids_json TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(source_evidence_ids_json));
PRAGMA user_version = 28;
