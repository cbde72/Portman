-- SQLite kann CHECK-Constraints hier nicht erweitern, ohne die von vielen Tabellen
-- referenzierte accounts-Tabelle neu aufzubauen. Der öffentliche Kontovertrag
-- liest diese Erweiterung als Unterart credit_card; im Basisschema bleibt der
-- kompatible Geldkonto-Untertyp checking erhalten.
CREATE TABLE account_subtype_extensions (
    account_id TEXT PRIMARY KEY REFERENCES accounts(account_id) ON DELETE RESTRICT,
    subtype TEXT NOT NULL CHECK (subtype = 'credit_card')
) STRICT;

CREATE TRIGGER account_subtype_extension_validate_insert
BEFORE INSERT ON account_subtype_extensions
BEGIN
    SELECT CASE WHEN (SELECT kind FROM accounts WHERE account_id = NEW.account_id) <> 'cash'
        THEN RAISE(ABORT, 'account_subtype_extension_requires_cash') END;
    SELECT CASE WHEN (SELECT subtype FROM accounts WHERE account_id = NEW.account_id) <> 'checking'
        THEN RAISE(ABORT, 'credit_card_storage_subtype_must_be_checking') END;
END;

CREATE TRIGGER account_subtype_extension_validate_update
BEFORE UPDATE OF account_id, subtype ON account_subtype_extensions
BEGIN
    SELECT CASE WHEN (SELECT kind FROM accounts WHERE account_id = NEW.account_id) <> 'cash'
        THEN RAISE(ABORT, 'account_subtype_extension_requires_cash') END;
    SELECT CASE WHEN (SELECT subtype FROM accounts WHERE account_id = NEW.account_id) <> 'checking'
        THEN RAISE(ABORT, 'credit_card_storage_subtype_must_be_checking') END;
END;

CREATE TRIGGER account_kind_preserves_credit_card_subtype
BEFORE UPDATE OF kind, subtype ON accounts
WHEN EXISTS (SELECT 1 FROM account_subtype_extensions WHERE account_id = OLD.account_id)
 AND (NEW.kind <> 'cash' OR NEW.subtype <> 'checking')
BEGIN
    SELECT RAISE(ABORT, 'account_kind_preserves_credit_card_subtype');
END;
