-- Auftrag 4.81 (8. Dezember 2026): Buchungstag der Stücke im Depot laut Beleg (Parser: SecurityMovement.depot_booking_date).
-- Die Stückposition bleibt am Handelstag (effective_date). Ein Depotreport, dessen Stichtag vor diesem Buchungstag liegt,
-- enthält die Bewegung noch nicht; der Bestandsindex zählt sie dort erst nach dem Report. Unbekannt bleibt NULL.
ALTER TABLE positions ADD COLUMN depot_booked_on TEXT
    CHECK (depot_booked_on IS NULL OR length(depot_booked_on) = 10);
PRAGMA user_version = 64;
