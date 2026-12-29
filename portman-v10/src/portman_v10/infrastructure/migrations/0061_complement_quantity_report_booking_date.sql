-- Nutzerbefund 1. Dezember 2026: Kauf-/Verkaufsabrechnungen, die vor dem 29. November 2026 eine Reportbuchung
-- ergänzt haben, tragen ihre Stückposition mit Valuta/Handelstag der Abrechnung statt mit dem Buchungstag der
-- Reportbuchung. Liegt ein Depotreport dazwischen, zählt der Folgebestand die Stücke doppelt.
-- Kein neues Schema: Beim Anwenden setzt der Speicher diese Stückpositionen wie der heutige Import auf den
-- Buchungstag der Reportbuchung und baut den Bestandsindex neu auf. Anschaffungsdatum der Tranche bleibt.
PRAGMA user_version = 61;
