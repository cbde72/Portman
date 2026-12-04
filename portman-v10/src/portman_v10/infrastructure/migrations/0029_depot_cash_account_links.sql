CREATE TABLE depot_cash_account_links (
    link_id TEXT PRIMARY KEY,
    depot_account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    cash_account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    role TEXT NOT NULL CHECK (role IN ('settlement', 'income_credit')),
    valid_from TEXT,
    valid_to TEXT,
    is_default INTEGER NOT NULL CHECK (is_default IN (0, 1)),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    CHECK (valid_from IS NULL OR length(valid_from) = 10),
    CHECK (valid_to IS NULL OR length(valid_to) = 10),
    CHECK (valid_from IS NULL OR valid_to IS NULL OR valid_from <= valid_to),
    CHECK (depot_account_id <> cash_account_id)
) STRICT;

CREATE INDEX depot_cash_links_by_depot ON depot_cash_account_links(depot_account_id, role, valid_from, valid_to);

INSERT INTO depot_cash_account_links(link_id, depot_account_id, cash_account_id, role, valid_from, valid_to, is_default, revision)
SELECT 'legacy-' || account_id, account_id, reference_account_id, 'settlement', NULL, NULL, 1, 1
FROM accounts
WHERE kind = 'position' AND reference_account_id IS NOT NULL;

CREATE TRIGGER depot_cash_link_validate_insert BEFORE INSERT ON depot_cash_account_links
BEGIN
    SELECT CASE WHEN (SELECT kind FROM accounts WHERE account_id = NEW.depot_account_id) <> 'position'
        THEN RAISE(ABORT, 'depot_cash_link_depot_must_be_position') END;
    SELECT CASE WHEN (SELECT kind FROM accounts WHERE account_id = NEW.cash_account_id) <> 'cash'
        THEN RAISE(ABORT, 'depot_cash_link_cash_must_be_cash') END;
END;

CREATE TRIGGER depot_cash_link_validate_update BEFORE UPDATE OF depot_account_id, cash_account_id ON depot_cash_account_links
BEGIN
    SELECT CASE WHEN (SELECT kind FROM accounts WHERE account_id = NEW.depot_account_id) <> 'position'
        THEN RAISE(ABORT, 'depot_cash_link_depot_must_be_position') END;
    SELECT CASE WHEN (SELECT kind FROM accounts WHERE account_id = NEW.cash_account_id) <> 'cash'
        THEN RAISE(ABORT, 'depot_cash_link_cash_must_be_cash') END;
END;

CREATE TRIGGER account_kind_preserves_depot_cash_links BEFORE UPDATE OF kind ON accounts
WHEN NEW.kind <> OLD.kind AND EXISTS (
    SELECT 1 FROM depot_cash_account_links WHERE depot_account_id = OLD.account_id OR cash_account_id = OLD.account_id
)
BEGIN
    SELECT RAISE(ABORT, 'account_kind_used_by_depot_cash_link');
END;
