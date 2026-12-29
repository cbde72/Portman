CREATE TABLE tax_institution_settings (
    institution_key TEXT PRIMARY KEY CHECK (length(trim(institution_key)) > 0),
    institution TEXT NOT NULL CHECK (length(trim(institution)) > 0),
    track_loss_pots INTEGER NOT NULL CHECK (track_loss_pots IN (0, 1)),
    revision INTEGER NOT NULL CHECK (revision >= 1)
) STRICT;
PRAGMA user_version = 72;
