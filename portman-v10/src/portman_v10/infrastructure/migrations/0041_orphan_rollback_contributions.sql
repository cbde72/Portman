-- Nutzerbefund 13. November 2026: Nach der Rücknahme eines Belegimports, dessen Zweitbelege an Reportbuchungen
-- hingen, blieben Beitragsmarken für längst entfernte Stückpositionen und Steuer-/Gebührendetails stehen
-- (Behaltebedingung der Rücknahme war zu weit) und sperrten „Importe löschen“. Entfernt werden nur Marken
-- zurückgenommener Importe, deren Position bzw. Detail nicht mehr existiert; Buchungen bleiben unberührt.
DELETE FROM import_contributions
WHERE action = 'create' AND target_type = 'event'
  AND import_id IN (SELECT import_id FROM imports WHERE status = 'rolled_back')
  AND ((field_name LIKE 'position:%'
        AND NOT EXISTS (SELECT 1 FROM positions p WHERE 'position:' || p.position_id = import_contributions.field_name))
    OR (field_name LIKE 'component:%'
        AND NOT EXISTS (SELECT 1 FROM event_components c WHERE 'component:' || c.component_id = import_contributions.field_name)));
PRAGMA user_version = 41;
