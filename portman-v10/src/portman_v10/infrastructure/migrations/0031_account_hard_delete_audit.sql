DROP TRIGGER manual_change_log_no_update;
DROP TRIGGER manual_change_log_no_delete;
ALTER TABLE manual_change_log RENAME TO manual_change_log_before_delete_audit;

CREATE TABLE manual_change_log (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    data_revision INTEGER NOT NULL CHECK(data_revision>=1),
    occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actor_id TEXT,
    device_id TEXT,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    operation TEXT NOT NULL CHECK(operation IN ('create','update','deactivate','decision','delete')),
    before_json TEXT CHECK(before_json IS NULL OR json_valid(before_json)),
    after_json TEXT CHECK(after_json IS NULL OR json_valid(after_json)),
    CHECK(operation='delete' OR after_json IS NOT NULL)
) STRICT;

INSERT INTO manual_change_log(audit_id,data_revision,occurred_at,actor_id,device_id,entity_type,entity_id,operation,before_json,after_json)
SELECT audit_id,data_revision,occurred_at,actor_id,device_id,entity_type,entity_id,operation,before_json,after_json
FROM manual_change_log_before_delete_audit;
DROP TABLE manual_change_log_before_delete_audit;

CREATE INDEX manual_change_log_revision ON manual_change_log(data_revision DESC,audit_id DESC);
CREATE INDEX manual_change_log_entity ON manual_change_log(entity_type,entity_id,audit_id DESC);
CREATE TRIGGER manual_change_log_no_update BEFORE UPDATE ON manual_change_log BEGIN SELECT RAISE(ABORT,'manual change log is append-only'); END;
CREATE TRIGGER manual_change_log_no_delete BEFORE DELETE ON manual_change_log BEGIN SELECT RAISE(ABORT,'manual change log is append-only'); END;
PRAGMA user_version = 31;
