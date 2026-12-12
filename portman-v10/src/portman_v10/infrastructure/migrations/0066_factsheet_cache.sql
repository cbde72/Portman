-- V10-181: Factsheet-Kennzahlen nach ISIN lokal speichern, damit sie nicht bei jedem Aufruf geladen werden.
CREATE TABLE instrument_factsheet_cache (
    isin TEXT PRIMARY KEY CHECK (length(isin) = 12),
    ter_text TEXT,
    ter_percent_decimal TEXT CHECK (ter_percent_decimal IS NULL OR (portman_is_decimal(ter_percent_decimal) = 1 AND substr(ter_percent_decimal, 1, 1) <> '-')),
    distribution_text TEXT,
    distribution_kind TEXT CHECK (distribution_kind IS NULL OR distribution_kind IN ('A', 'T', 'unbekannt')),
    as_of TEXT,
    source TEXT,
    fetched_at TEXT NOT NULL,
    http_status INTEGER NOT NULL
) STRICT;
PRAGMA user_version = 66;
