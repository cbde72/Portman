-- V10-126 (Nutzerwunsch 13. November 2026): Zuordnungen von Zweitbelegen im Fenster „Belege“ auflösen.
-- Kein neues Schema: Beim Anwenden legt der Speicher für bereits automatisch verknüpfte Zweitbelege
-- (Kauf-/Verkaufsabrechnung, Ertrags-/Dividendengutschrift, Steuermitteilung) einen zugeordneten Eintrag
-- in document_assignments an, damit sie dort sichtbar und einzeln auflösbar sind.
PRAGMA user_version = 39;
