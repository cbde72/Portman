CREATE TABLE cash_flow_categories (
    category_id TEXT PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE CHECK(length(trim(name)) > 0),
    revision INTEGER NOT NULL CHECK(revision >= 1)
) STRICT;

CREATE TABLE cash_flow_category_rules (
    rule_id TEXT PRIMARY KEY,
    counterparty TEXT NOT NULL CHECK(length(trim(counterparty)) > 0),
    counterparty_key TEXT NOT NULL UNIQUE CHECK(length(counterparty_key) > 0),
    category_id TEXT NOT NULL REFERENCES cash_flow_categories(category_id) ON DELETE RESTRICT,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    revision INTEGER NOT NULL CHECK(revision >= 1)
) STRICT;

CREATE TABLE event_category_assignments (
    assignment_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    category_id TEXT NOT NULL REFERENCES cash_flow_categories(category_id) ON DELETE RESTRICT,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('manual','rule')),
    import_id TEXT REFERENCES imports(import_id) ON DELETE CASCADE,
    rule_id TEXT REFERENCES cash_flow_category_rules(rule_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK(revision >= 1),
    created_at TEXT NOT NULL,
    CHECK((source_kind='manual' AND import_id IS NULL AND rule_id IS NULL) OR
          (source_kind='rule' AND rule_id IS NOT NULL))
) STRICT;
CREATE UNIQUE INDEX event_category_manual_current ON event_category_assignments(event_id) WHERE source_kind='manual';
CREATE UNIQUE INDEX event_category_source_identity ON event_category_assignments(event_id,source_kind,COALESCE(import_id,''),COALESCE(rule_id,''));
CREATE INDEX event_category_lookup ON event_category_assignments(event_id,source_kind,revision DESC);
CREATE INDEX event_category_rule_import ON event_category_assignments(rule_id,import_id);

PRAGMA user_version = 15;
