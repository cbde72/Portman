ALTER TABLE acquisition_lots ADD COLUMN fee_decimal TEXT
    CHECK (fee_decimal IS NULL OR portman_is_decimal(fee_decimal)=1);
ALTER TABLE acquisition_lots ADD COLUMN fee_currency TEXT;
ALTER TABLE sale_lot_allocations ADD COLUMN fee_rational TEXT COLLATE PORTMAN_RATIONAL
    CHECK (fee_rational IS NULL OR portman_is_rational(fee_rational)=1);
PRAGMA user_version = 27;
