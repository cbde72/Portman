ALTER TABLE corporate_action_lot_sources ADD COLUMN original_fee_decimal TEXT
    CHECK (original_fee_decimal IS NULL OR portman_is_decimal(original_fee_decimal)=1);
ALTER TABLE corporate_action_lot_sources ADD COLUMN original_fee_currency TEXT;
UPDATE corporate_action_lot_sources
SET original_fee_decimal=(SELECT fee_decimal FROM acquisition_lots WHERE acquisition_lots.lot_id=corporate_action_lot_sources.lot_id),
    original_fee_currency=(SELECT fee_currency FROM acquisition_lots WHERE acquisition_lots.lot_id=corporate_action_lot_sources.lot_id);
PRAGMA user_version = 32;
