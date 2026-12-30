-- V10-473 (30. Dezember 2026): Prüfbefunde Bestand und Rendite. Eine Abspaltung nach einem Teilverkauf setzt die Kosten des
-- Tranchenrests herab; die verkauften Stücke behalten ihren gebuchten Einstand. Die Sperre gilt daher nicht für Tranchen, die
-- gerade durch eine Abspaltung (oder deren Rücknahme) geändert werden. Der Bestandsindex wird beim Anwenden neu aufgebaut:
-- Fehlt eine Position in einem neueren vollständigen Report, steht sie ab diesem Tag mit 0 Stück im Index.
DROP TRIGGER acquisition_lot_sale_cost_immutable;
CREATE TRIGGER acquisition_lot_sale_cost_immutable
BEFORE UPDATE OF original_cost_decimal,cost_currency ON acquisition_lots
WHEN EXISTS(SELECT 1 FROM sale_lot_allocations WHERE lot_id=OLD.lot_id)
 AND NOT EXISTS(SELECT 1 FROM corporate_action_lot_sources s JOIN events e ON e.event_id=s.event_id
                 WHERE s.lot_id=OLD.lot_id AND e.kind='capital_spin_off')
 AND (NEW.original_cost_decimal IS NOT OLD.original_cost_decimal OR NEW.cost_currency IS NOT OLD.cost_currency)
BEGIN
    SELECT RAISE(ABORT, 'acquisition lot cost cannot change after a sale allocation');
END;
PRAGMA user_version = 78;
