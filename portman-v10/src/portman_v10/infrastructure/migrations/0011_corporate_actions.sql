CREATE TABLE corporate_action_lot_sources (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    lot_id TEXT NOT NULL REFERENCES acquisition_lots(lot_id) ON DELETE CASCADE,
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    source_position_id TEXT NOT NULL,
    allocation_quantity TEXT NOT NULL CHECK (portman_is_decimal_positive(allocation_quantity)=1),
    allocated_cost_rational TEXT COLLATE PORTMAN_RATIONAL,
    retained_cost_rational TEXT COLLATE PORTMAN_RATIONAL,
    original_cost_decimal TEXT,
    cost_currency TEXT,
    PRIMARY KEY(event_id,lot_id),
    CHECK (allocated_cost_rational IS NULL OR portman_is_rational(allocated_cost_rational)=1),
    CHECK (retained_cost_rational IS NULL OR portman_is_rational(retained_cost_rational)=1),
    CHECK (original_cost_decimal IS NULL OR portman_is_decimal(original_cost_decimal)=1)
) STRICT;
CREATE INDEX corporate_action_lot_sources_source ON corporate_action_lot_sources(account_id,instrument_id,source_position_id);

CREATE TABLE corporate_action_resets (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    effective_date TEXT NOT NULL CHECK(length(effective_date)=10),
    residual_quantity TEXT NOT NULL CHECK(portman_is_decimal(residual_quantity)=1),
    PRIMARY KEY(event_id,account_id,instrument_id)
) STRICT;
CREATE INDEX corporate_action_resets_lookup ON corporate_action_resets(account_id,instrument_id,effective_date);

CREATE TABLE sale_lot_allocations (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    position_id TEXT NOT NULL REFERENCES positions(position_id) ON DELETE CASCADE,
    lot_id TEXT NOT NULL REFERENCES acquisition_lots(lot_id) ON DELETE RESTRICT,
    allocation_order INTEGER NOT NULL CHECK(allocation_order > 0),
    quantity_decimal TEXT NOT NULL CHECK(portman_is_decimal_positive(quantity_decimal)=1),
    cost_rational TEXT COLLATE PORTMAN_RATIONAL,
    proceeds_rational TEXT COLLATE PORTMAN_RATIONAL,
    realized_result_rational TEXT COLLATE PORTMAN_RATIONAL,
    cost_currency TEXT,
    PRIMARY KEY(event_id,position_id,lot_id),
    UNIQUE(event_id,position_id,allocation_order),
    CHECK(cost_rational IS NULL OR portman_is_rational(cost_rational)=1),
    CHECK(proceeds_rational IS NULL OR portman_is_rational(proceeds_rational)=1),
    CHECK(realized_result_rational IS NULL OR portman_is_rational(realized_result_rational)=1),
    CHECK((cost_rational IS NULL AND cost_currency IS NULL) OR (cost_rational IS NOT NULL AND cost_currency IS NOT NULL))
) STRICT;
CREATE INDEX sale_lot_allocations_lot ON sale_lot_allocations(lot_id,event_id);

CREATE TABLE lot_quantity_consumptions (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    position_id TEXT NOT NULL REFERENCES positions(position_id) ON DELETE CASCADE,
    lot_id TEXT NOT NULL REFERENCES acquisition_lots(lot_id) ON DELETE RESTRICT,
    quantity_decimal TEXT NOT NULL CHECK(portman_is_decimal_positive(quantity_decimal)=1),
    PRIMARY KEY(event_id,position_id,lot_id)
) STRICT;
CREATE INDEX lot_quantity_consumptions_lot ON lot_quantity_consumptions(lot_id,event_id);

CREATE TABLE sale_lot_reviews (
    event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    position_id TEXT NOT NULL REFERENCES positions(position_id) ON DELETE CASCADE,
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    sold_quantity_decimal TEXT NOT NULL CHECK(portman_is_decimal_positive(sold_quantity_decimal)=1),
    status TEXT NOT NULL CHECK(status IN ('unmatched_lots','unknown_costs')),
    note TEXT NOT NULL,
    PRIMARY KEY(event_id,position_id)
) STRICT;

CREATE TRIGGER acquisition_lot_sale_cost_immutable
BEFORE UPDATE OF original_cost_decimal,cost_currency ON acquisition_lots
WHEN EXISTS(SELECT 1 FROM sale_lot_allocations WHERE lot_id=OLD.lot_id)
 AND (NEW.original_cost_decimal IS NOT OLD.original_cost_decimal OR NEW.cost_currency IS NOT OLD.cost_currency)
BEGIN
    SELECT RAISE(ABORT, 'acquisition lot cost cannot change after a sale allocation');
END;

CREATE TABLE fund_characteristics (
    characteristic_id TEXT PRIMARY KEY,
    instrument_id TEXT NOT NULL REFERENCES instruments(instrument_id) ON DELETE RESTRICT,
    fund_type TEXT NOT NULL CHECK(fund_type IN ('equity','mixed','real_estate','other')),
    partial_exemption_rate TEXT NOT NULL CHECK(portman_is_decimal(partial_exemption_rate)=1),
    valid_from TEXT NOT NULL CHECK(length(valid_from)=10),
    valid_to TEXT CHECK(valid_to IS NULL OR length(valid_to)=10),
    source_document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK(revision>=1),
    CHECK(partial_exemption_rate COLLATE PORTMAN_DECIMAL >= '0' AND partial_exemption_rate COLLATE PORTMAN_DECIMAL <= '1'),
    CHECK(valid_to IS NULL OR valid_to>=valid_from)
) STRICT;
CREATE INDEX fund_characteristics_lookup ON fund_characteristics(instrument_id,valid_from,valid_to,revision DESC);

PRAGMA user_version = 11;
