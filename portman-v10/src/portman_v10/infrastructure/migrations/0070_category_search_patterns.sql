ALTER TABLE cash_flow_category_rules ADD COLUMN search_pattern TEXT;
CREATE UNIQUE INDEX cash_flow_category_pattern_unique ON cash_flow_category_rules(lower(search_pattern))
    WHERE search_pattern IS NOT NULL;
PRAGMA user_version = 70;
