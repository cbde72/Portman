-- Nutzerentscheidung 20. November 2026: Kirchensteuer steht auf keinem Beleg, wenn keine anfällt. Am Steuerbezug
-- (Bank/Inhaber) lässt sich „keine Kirchensteuerpflicht“ festhalten; die Steuerübersicht führt KiSt dann für
-- Vorgänge auf dessen Konten ohne eigene KiSt-Angabe als 0 (Herkunft manuell, nicht in der Buchung gespeichert).
ALTER TABLE tax_subjects ADD COLUMN no_church_tax INTEGER NOT NULL DEFAULT 0 CHECK (no_church_tax IN (0, 1));
PRAGMA user_version = 53;
