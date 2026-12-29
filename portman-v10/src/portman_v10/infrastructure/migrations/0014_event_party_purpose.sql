ALTER TABLE events ADD COLUMN counterparty TEXT;
ALTER TABLE events ADD COLUMN counterparty_key TEXT;
ALTER TABLE events ADD COLUMN purpose TEXT;
ALTER TABLE events ADD COLUMN counterparty_evidence_ids_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(counterparty_evidence_ids_json));
ALTER TABLE events ADD COLUMN purpose_evidence_ids_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(purpose_evidence_ids_json));
ALTER TABLE import_contributions ADD COLUMN source_evidence_ids_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(source_evidence_ids_json));
CREATE INDEX events_counterparty ON events(counterparty_key);
CREATE INDEX events_purpose ON events(purpose);
PRAGMA user_version = 14;
