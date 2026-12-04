ALTER TABLE acquisition_lots
    ADD COLUMN origin_position_id TEXT REFERENCES positions(position_id) ON DELETE CASCADE;

CREATE TRIGGER acquisition_lot_origin_consistent_insert
BEFORE INSERT ON acquisition_lots
WHEN NEW.origin_position_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM positions p
        WHERE p.position_id = NEW.origin_position_id
          AND p.account_id = NEW.account_id
          AND p.instrument_id = NEW.instrument_id
    ) THEN RAISE(ABORT, 'acquisition lot origin must match its source position') END;
END;

PRAGMA user_version = 8;

CREATE TRIGGER acquisition_lot_origin_consistent_update
BEFORE UPDATE OF origin_position_id, account_id, instrument_id ON acquisition_lots
WHEN NEW.origin_position_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM positions p
        WHERE p.position_id = NEW.origin_position_id
          AND p.account_id = NEW.account_id
          AND p.instrument_id = NEW.instrument_id
    ) THEN RAISE(ABORT, 'acquisition lot origin must match its source position') END;
END;
