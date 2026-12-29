-- V10-126 (Nutzerwunsch 13. November 2026): automatische und manuelle Belegzuordnungen getrennt anzeigen
-- („Auto Zuordnung“ neben „Zugeordnet“). auto = beim Import oder durch die Zuordnungsautomatik verknüpft,
-- manual = im Fenster „Belege“ ausdrücklich zugeordnet. Bestand: manuell, wenn das Änderungsprotokoll die
-- Zuordnung im Fenster belegt, sonst automatisch.
ALTER TABLE document_assignments ADD COLUMN assigned_by TEXT CHECK (assigned_by IS NULL OR assigned_by IN ('auto', 'manual'));
UPDATE document_assignments SET assigned_by = CASE
    WHEN EXISTS (SELECT 1 FROM manual_change_log l WHERE l.entity_type = 'document_assignment'
                 AND l.entity_id = document_assignments.assignment_id AND l.after_json LIKE '%"status":"assigned"%') THEN 'manual'
    ELSE 'auto' END
WHERE status = 'assigned';
PRAGMA user_version = 40;
