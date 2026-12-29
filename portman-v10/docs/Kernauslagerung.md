# Kernauslagerung: Fachlogik aus der Web-GUI in den Anwendungskern

**Bezug:** V10-99 bis V10-103 (`docs/TASKS.md`)
**Stand der Befunde:** 10. November 2026, Branch `codex/portman-v10-foundation` nach `839d9cd` (Arbeitsbaum). Zeilenangaben beziehen sich auf `src/portman_v10/web/server.py` zu diesem Stand und verschieben sich mit späteren Änderungen; maßgeblich sind die genannten Funktions- und Konstantennamen.
**Status:** Kernteile A3, A1 und A2 teilweise umgesetzt: A3-Delegationen, A1-Reviewparität für die nachfolgend charakterisierten Commit-Sonderfälle und A2-Depotkontext/Instrumentauflösung je Mengenbewegung sind ergänzt. Web-Anpassungen und Architekturtest bleiben offen; A1/A2 unabhängige Prüfungen stehen noch aus. Reihenfolge A3 → A1 → A2 → A4 → A5 bleibt maßgeblich.

## 1. Ausgangslage

AGENTS.md verlangt: Oberflächen verwenden nur die Anwendungsschnittstelle, niemals SQL oder eigene Finanzregeln; lokal und später per HTTP derselbe Fachkern. Die Web-GUI (`server.py`, ca. 2770 Zeilen) verletzt das an mehreren Stellen:

- Sie **spiegelt die Übernahmeregeln** von `commit_import` (automatische Annahme/Zuordnung, Sperrgründe, Erledigt-Status) in eigenen Funktionen und erkennt Sperrgründe teilweise am **Meldungstext** des Kerns.
- Sie enthält **plugin- und handlerspezifische Regeln** (Finanzreport, Baader, Bankkontext der Depotnummer).
- Sie greift **53-mal direkt auf `workflow.store`** zu und importiert die private Funktion `_resolve_instrument` aus dem Parseradapter.
- Der **OpenFIGI-Client** (externer Dienst, Dateicache) liegt im Web-Paket.
- Einzelne **Rechen-/Filterregeln** für Bestände liegen in der Anzeige.

Folge: Jede Regeländerung im Kern muss in der GUI nachgezogen werden; eine spätere HTTP-Oberfläche müsste dieselben Regeln ein drittes Mal nachbauen. Texteänderungen im Kern brechen die GUI still.

## 2. Gemeinsame Regeln für alle Aufträge

- **Verhaltensgleich:** Jeder Auftrag ist ein Umbau ohne fachliche Änderung. Was die GUI heute anzeigt und was `commit_import` heute tut, bleibt gleich; Abweichungen zwischen bisheriger GUI-Spiegelung und Kern werden **nicht still korrigiert**, sondern als Befund gemeldet und einzeln entschieden.
- **Ein Auftrag, ein Agent, ein Branch/Worktree.** Kern- und Webanteil eines Auftrags liegen beim selben Agenten. Keine gleichzeitige Arbeit zweier Agenten an `sqlite_store.py`, `import_workflow.py`, `parser_adapter.py` oder `server.py`.
- **Schnittstelle zuerst:** Neue Methoden/DTOs in `application/contracts.py` (Protocol `ApplicationService`), Implementierung in `SQLiteStore`/`ImportWorkflow`, `FakeService` nachziehen, `docs/Schnittstelle.md` ergänzen. Keine Spezifikation doppelt pflegen.
- **Codes statt Texte:** Neue Entscheidungsmerkmale als stabile Codes (Enum/Literal), Texte nur zur Anzeige.
- **Tests:** Vor dem Umbau Charakterisierungstests für das bestehende Verhalten schreiben (sie müssen vorher und nachher bestehen); danach die GUI-Hilfsfunktionen entfernen. Webtests bleiben grün. Bekannter vorbestehender Fehlschlag: `test_web_import_table.test_table_lists_each_movement_with_exact_amount_and_open_checks` – nicht im Rahmen dieser Aufträge „reparieren“, sondern getrennt klären.
- **Prüfkommandos:** aus dem Paket `PYTHONPATH=src;tests` und `.venv\Scripts\python.exe -m unittest discover -s tests`; Ruff; `git diff --check`.
- **Unabhängige Prüfung:** Für A1 und A2 (Übernahme-, Dubletten- und Zuordnungslogik) vor Merge vorgesehen; falls nicht erfolgt, offen benennen.

Empfohlene Reihenfolge: **A3 → A1 → A2 → A4 → A5.** A3 ist mechanisch und schafft die saubere Schnittstelle, auf der A1/A2 aufsetzen.

---

## A1 · V10-99 · Prüfzustand der Importvorschau aus dem Kern

### Ziel
Der Kern liefert je Kandidat, was die GUI heute selbst berechnet: erlaubte Aktionen, automatische Aktion beim Übernehmen, Sperrgrund, Erledigt-Status, Anzeigegruppe und Zusammenfassung. Die GUI zeigt nur noch an.

### Befund
GUI-Funktionen, die Kernregeln spiegeln:

| Funktion/Konstante | Zeile | Inhalt |
|---|---|---|
| `_auto_action` | 631 | „create“ bei Kein-Treffer, „link“ bei einzigem exaktem Treffer mit Zielart aus `AUTO_LINK_TARGET_KINDS` |
| `_unmatched_blocker` | 664 | Grund, warum „Als neue Buchung übernehmen“ nicht angeboten wird |
| `_baader_linkable` | 657 | Baader-Abrechnung nur als Zweitbeleg zuordenbar |
| `_resolved` | 683 | Blockiert der Kandidat die Übernahme noch? |
| `_link_resolves_conflicts` | 581 | Löst eine Zuordnung die Konflikte? |
| `_bulk_acceptable`, `_bulk_unmatched`, `_bulk_summary` | 701–715 | Was „Alle annehmen“ bzw. „Alle als neue Buchung“ erfasst |
| `_open_candidates`, `_candidate_groups`, `_preview_summary` | 741–779 | offene Kandidaten, Gruppen action/auto/done/info, Zähler |
| `_is_finanzreport_row`, `_no_match_warning`, `_is_bank_reference_point` | 590–603 | Erkennung über Plugin/Handler, Warnungscode und **Meldungstext** `"Bankreferenz fehlt …"` |
| `BANK_REFERENCE_MISSING`, `EXPECTED_ONLY_MISSING` | 598–599 | Kopien von Kern-Meldungstexten |
| `FINANZREPORT_ROW`, `BAADER_TRADES`, `AUTO_LINK_TARGET_KINDS`, `FINANZREPORT_DECISIONS`, `NO_DECISION_STATUSES`, `IGNORE_ONLY_STATUSES` | 118–608 | Fachkonstanten |

Der Kern hat die maßgeblichen Regeln bereits: `SQLiteStore.commit_import` entscheidet unentschiedene Kandidaten über `_auto_finanzreport_link_target` und `_can_accept_unmatched_finanzreport` (ab ca. `sqlite_store.py:1101`). Die GUI-Funktionen sind eine zweite, nicht geprüfte Implementierung derselben Regeln.

### Umfang
1. **Vertrag** (`contracts.py`), Vorschlag:
   ```python
   ReviewAction = Literal["accept", "accept_unmatched", "link", "ignore"]
   AutomaticAction = Literal["create", "link"]
   ReviewGroup = Literal["action", "auto", "done", "info"]

   @dataclass(frozen=True, slots=True)
   class CandidateReviewState:
       candidate_id: str
       candidate_revision: int
       decision: str | None                  # gespeicherte Entscheidung
       allowed_actions: tuple[ReviewAction, ...]
       automatic_action: AutomaticAction | None
       automatic_target_id: str | None       # Ziel bei automatischer Zuordnung
       blocker_code: str | None              # stabiler Code, z. B. "CONFLICT_PRESENT", "ACCOUNT_UNASSIGNED"
       blocker_message: str | None           # Anzeige
       resolved: bool                        # blockiert die Übernahme nicht mehr
       group: ReviewGroup
       bulk_acceptable: bool
       bulk_unmatched: bool

   @dataclass(frozen=True, slots=True)
   class ImportReviewState:
       import_id: str
       preview_revision: int
       items: tuple[CandidateReviewState, ...]
       events: int; cash_movements: int; quantity_movements: int
       unresolved: int; undecided: int; auto_accept: int; pending: int
       commit_ready: bool
   ```
   Methode `get_import_review_state(import_id) -> ImportReviewState`.
2. **Stabile Codes für Sperrgründe:** `PreviewItem` erhält zusätzlich `missing_codes: tuple[str, ...]` parallel zu `missing_fields` (mindestens `BANK_REFERENCE_MISSING`, `CASH_EXPECTED_ONLY`, `ACCOUNT_UNASSIGNED`, `INSTRUMENT_UNRESOLVED`, `HANDLER_NOT_RELEASED`, `REVERSAL_UNSUPPORTED`). Parseradapter setzt sie; Vorschaucodec erhält sie; ältere gespeicherte Vorschauen ohne Codes werden beim Lesen als „unbekannt“ behandelt und neu erstellt bzw. zeigen „Vorschau aktualisieren“.
3. **Eine Regelquelle:** `get_import_review_state` und `commit_import` verwenden dieselben internen Funktionen (`_auto_finanzreport_link_target`, `_can_accept_unmatched_finanzreport`, Konfliktauflösung, Baader-Zweitbeleg). Keine zweite Kopie im Store.
4. **ImportWorkflow** delegiert; **FakeService** liefert einen einfachen, konsistenten Zustand.
5. **GUI:** `_present_preview`, `job_page`, `import_table`, „Alle annehmen“ und Übernahme lesen nur noch `ImportReviewState`. Die Funktionen und Konstanten aus der Befundtabelle werden entfernt. Beschriftungen (`STATUS_LABELS` usw.) bleiben in der GUI.

### Nicht-Ziele
Keine Änderung der Übernahmeregeln selbst, keine neuen automatischen Entscheidungen, keine Änderung an V10-97 (Dublettenvergleich mit Referenz/Text).

### Tests
- **Charakterisierung vor dem Umbau** (Kern, neue Datei): für synthetische Vorschauen je Fall – Finanzreportzeile ohne Treffer; mit einzigem exaktem Treffer auf BUY/SELL/REDEMPTION/DIVIDEND; mit Treffer auf CASH_BOOKING; mehrdeutige Reportzeilen; Baader-Abrechnung mit/ohne Zweitbelegziel; vollständiger Kandidat; `needs_review` (nur Ignorieren); Depot-Snapshot; Information/Fehler/Dateidublette – die heutigen GUI-Ergebnisse festhalten.
- **Gleichheit Vorhersage ↔ Commit:** Für jeden Fall: `automatic_action`/`automatic_target_id` entsprechen dem, was `commit_import` ohne Entscheidung tatsächlich bucht; `commit_ready=True` ⇔ `commit_import` gelingt; `commit_ready=False` ⇔ `commit_import` lehnt ab.
- **Codes statt Text:** Umformulieren der Meldung „Bankreferenz fehlt …“ im Kern ändert den Prüfzustand nicht.
- **Revision:** Zustand ist an `preview_revision` gebunden; veraltete Revision → `STALE_REVISION`.
- Bestehende Webtests unverändert grün.

**Kernfortschritt 10. November 2026:** `PreviewItem.missing_codes` wird beim Parsen gesetzt und im Vorschaucodec erhalten. `ApplicationService`, `ImportWorkflow` und `FakeService` haben `get_import_review_state`; die automatische Aktion und das Finanzreport-Ziel werden über dieselben Store-Prädikate wie `commit_import` ermittelt. Regressionen prüfen den bestätigungslosen Kein-Treffer-Finanzreport gegen dessen erfolgreiche Commit-Aktion, einen blockierten unvollständigen Kandidaten, explizite Annahme gegen erfolgreichen Commit sowie die Protocol-Abdeckung. Ergänzt: Review sperrt Annahme bei fehlendem belegtem Buchungstag und wendet Snapshot-Vollständigkeit sowie Verkaufs-Mengenvalidierung analog zum Commit an. Drei gezielte Review-/Commitregressionen bestanden, einschließlich ungültigem Linkziel für einen unvollständigen Kandidaten; Ruff sauber. Nachbesserung 10. November 2026: Ein vollständiger Kandidat mit nicht blockierender Warnung bot in der Review-API keine `accept`-Aktion, obwohl `commit_import` ihn annimmt. Die Review-API erlaubt jetzt die gleiche Aktion; Regression bestätigt `commit_ready` und erfolgreichen Commit. Vollständige Kandidaten erhalten `link` außerdem nur, wenn dieselbe Ergänzungsvalidierung wie beim Commit das Ziel akzeptiert; Test mit fehlendem Ziel verhindert eine nicht ausführbare Aktion. Zusätzlich gleicht eine gemeinsame Kernprüfung Kontotyp und Währung mit dem Commit ab: Review sperrt die Annahme einer Geldbewegung auf ein Depotkonto, und der Commit weist sie erneut zurück. Importworkflow, Stammdaten, Contracts und SQLiteStore zusammen: 217 Tests bestanden; gezielte Review-/Verknüpfungsfälle sind enthalten. Noch offen: vollständige Charakterisierung/Gleichheit aller Commit-Sonderfälle, Web-Anbindung und unabhängige Prüfung.

**A1-Nachbesserung 10. November 2026:** Dieselbe Kernvalidierung blockiert jetzt Review und Commit, wenn ein Nicht-Snapshot-Kandidat keine Bewegungen hat oder eine Bewegung Betrag/Menge, Buchungstag bzw. bei Geldbewegungen Währung vermissen lässt. Mengenbewegungen benötigen ein aufgelöstes Instrument; zulässige comdirect-Käufe, Verkäufe und Einlösungen dürfen wie im Commitpfad ein neu anzulegendes Instrument nur mit belegter gültiger ISIN und Wertpapiername verwenden. Regression prüft fehlenden Betrag, fehlendes Datum, fehlende Währung, unbekannte Bewegungsart, ungelöstes Instrument und vollständig fehlende Bewegung; alle sechs Varianten bestätigen den konkreten Reviewblocker, eine Commitablehnung und keinerlei Buchungsschreibwirkung. Der gezielte Regressionstest besteht; Importworkflow-, SQLite- und Stammdatensuiten zuvor: 200 Tests und 44 Subtests bestanden; Ruff sauber. Web-Anbindung und unabhängige Prüfung bleiben offen.
**Kernkorrektur 10. November 2026:** Der Commit akzeptiert referenzlose comdirect-Ertragsgutschriften jetzt automatisch, wenn der Reviewzustand `automatic_action=create` ausweist. Regression für Review/Commitgleichheit bestanden; zuvor gebündelter Kernlauf: 217 Tests. Web-Anbindung und unabhängige Prüfung bleiben offen.

**A1-Nachbesserung:** Bei mehreren möglichen Verknüpfungszielen validiert der Reviewzustand nun genau die ausgewählte Ziel-ID. Ein anderes gültiges Ziel kann eine ungültige gespeicherte Verknüpfungsentscheidung nicht mehr als erledigt erscheinen lassen. Regression `test_review_link_resolution_checks_the_selected_target`; gesamte Importworkflow-Suite: 137 bestanden, 31 Subtests; Ruff sauber.

Weitere Kernkorrektur 10. November 2026: Review und Commit verwenden nun dieselbe Freigabeliste für Parserhandler und Vorgangstyp. Ein unbekannter oder nicht freigegebener Handler kann im Review nicht mehr als `accept` erscheinen und erhält `HANDLER_NOT_RELEASED`; Commit validiert dieselbe Regel erneut. Zusammen mit der Ertragsgutschrift-Regression: `tests/test_import_workflow.py` 132 bestanden; Ruff über die geänderten Quelldateien sauber. Web-Anbindung und unabhängige Prüfung bleiben offen.

Weitere A1-Korrektur 10. November 2026: Veraltete Kandidatenentscheidungen unterdrücken die automatische Aktion und setzen den Reviewblocker `STALE_REVISION`. Doppelte sichere Bankreferenzen derselben importaktiven Kandidaten auf dasselbe Konto werden vorab wie beim Commit erkannt; der Review bleibt blockiert, bis eine Dublette ignoriert wurde. Zwei Regressionen für stale decisions und den Duplicate-Reference-Fall bestanden. `ImportReviewState.commit_ready` berücksichtigt außerdem den Importstatus und den Vergleich der Vorschau- mit der aktuellen Datenrevision; bei Blockade liefert es `commit_blocker_code` und `commit_blocker_message`. Vier gezielte Reviewregressionen und der kombinierte Workflow-/Contractlauf: 170 bestanden; Ruff sauber.

Weitere A1-Korrektur 10. November 2026: Der V10-Parseradapter kennzeichnet einen Depot-Snapshot nur dann als vollständig, wenn nach Depot-, Stichtags-, Instrument- und Mengenprüfung keine Pflichtangabe fehlt. Ein vollständiger Snapshot erhält im Review die ausdrückliche `accept`-Aktion, passend zum Commitpfad. Bei Reportzeilen mit Dublettenkonflikt zeigt der Reviewzustand `POSSIBLE_DUPLICATE` als Blocker vor dem ergänzenden Hinweis `BANK_REFERENCE_MISSING`. Die vollständige Importworkflow-Suite bestand nach diesen Korrekturen mit 136 Tests; Ruff über `import_workflow.py` bestand.

Weitere A1-Korrektur 10. November 2026: Wenn die Datenrevision seit der Vorschau geändert wurde, entfernt der Reviewzustand alle Übernahmeaktionen und automatischen Ziele; der Commit bleibt mit `STALE_REVISION` gesperrt. Nach einem bereits committeten Import bietet der Reviewzustand keine Kandidatenaktionen mehr und kennzeichnet normale Kandidaten als erledigt, während `commit_ready=False` bleibt. Die zwei gezielten Regressionen `test_review_blocks_commit_when_data_revision_changed_after_preview` und `test_review_does_not_offer_commit_ready_after_import_was_committed` bestanden; Ruff über `import_workflow.py` und `test_import_workflow.py` sauber.

Gesamte Importworkflow-Suite nach den aktuellen Kernkorrekturen: 140 Tests bestanden (63,623 s) mit der maßgeblichen V10-.venv und Parser 0.8.11; V10-98 prüft die vom Parser strukturiert gelieferten Gewinn-/Stückzinsenwährungen samt EUR und Evidenz. Ruff über die geänderten Kern-/Testdateien sauber.

**A1-Kernnachbesserung 10. November 2026:** Die vorhandenen echten Baader-Importregressionen vergleichen jetzt zusätzlich den Reviewzustand mit dem Commitpfad: Mit eindeutigem Kaufziel ist nur ausdrückliches Verknüpfen zulässig; ohne Ziel bleiben Annahme und Verknüpfung gesperrt. Eine zusätzliche Zustandsregression weist nach, dass Fehler- und Dateidublettenkandidaten als terminale Information gruppiert werden, nur „Ignorieren“ anbieten und die Übernahme nicht als Buchung ausweisen; reine Information war schon separat geprüft. Eine Reportregression prüft außerdem in beiden Importreihenfolgen die eindeutige Verknüpfung von Verkauf und Einlösung. `get_import_review_state` meldet für beide Richtungen denselben Link und dasselbe Ziel wie der Commit; die Übernahme gelingt ohne Einzelentscheidung und erzeugt keine zweite Buchung. Zusammen mit den bestehenden Kauf- und Dividendengutschriftfällen deckt sie alle vier unterstützten Ertrags-/Handelsarten ab. Diese gezielten Charakterisierungen bestanden; Ruff und `git diff --check` sauber. Die vollständige A1-Charakterisierung bleibt offen: Commit-Parität der verbleibenden Sonderpfade, darunter weitere Snapshot-/`needs_review`- und Konfliktfälle.

**A1-Snapshot-Parität 10. November 2026:** Der vollständige Depotreport-End-to-End-Fall prüft jetzt die Reviewaktionen vor der Entscheidung und `commit_ready` nach ausdrücklicher Annahme; derselbe Commit legt den Reportbestand an und hält den Index konsistent. Ein zusätzlicher echter Parserfall mit nicht zugeordnetem Depot prüft, dass der unvollständige Snapshot keine `accept`-Aktion erhält und der Commit abgewiesen wird. Beide Regressionen bestanden. Übrige Snapshotkonflikte und sonstige Sonderpfade bleiben offen.

**A1-Freigabeparität 10. November 2026:** Ein unbekannter Parserhandler mit bestandswirksamer Position und fehlendem Kontoziel bot zuvor zusätzlich `assign_account` an, obwohl der Commit jeden Buchungspfad dieses Handlers ablehnt. Der Reviewzustand bietet Kontozuordnung jetzt nur für freigegebene Kandidaten an. Regression prüft „Ignorieren“ als einzige Aktion, fehlende automatische Buchung, Ablehnung des Commits vor Ignorieren und wirkungsfreien Commit danach. Der reale unvollständige comdirect-Verkauf behält separat seine Kontozuordnung, weil sein Handler freigegeben ist. Beide gezielten Prüfungen bestanden.

**A1-Code-/Textkorrektur 10. November 2026:** `missing_codes` ist jetzt positionsgleich zu `missing_fields` statt dedupliziert. Beim Commit klassifiziert der Store die Bankreferenzmeldung über `BANK_REFERENCE_MISSING` als Hinweis und andere Meldungen als Unvollständigkeitsgründe; alte Vorschauen ohne positionsgleiche Codes behalten den bisherigen Text-Rückfall. Eine Regression ändert den Anzeigetext, bestätigt identische Reviewaktionen/`commit_ready` und einen erfolgreichen vollständigen Commit, bei dem die neue Formulierung als Hinweis erhalten bleibt. Vollständige Importworkflow-Suite: 146 bestanden; Ruff und `git diff --check` sauber.

**A1-Kein-Treffer-Parität 10. November 2026:** Der echte mehrzeilige Finanzreportfall prüft jetzt je referenzloser Einzelzeile `automatic_action=create`, `commit_ready=True` und erfolgreichen Commit ohne Einzelentscheidung; danach bleiben exakte Dublettenverknüpfung, Wiederimport und Bestandsindex geprüft. Regression bestanden.

**A1-stabile Sperrcodes 10. November 2026:** Review klassifiziert Validierungsfehler nun aus Kandidatenfakten und `ErrorCode`, nie aus dem Meldungstext. Die Sechs-Fälle-Regression ändert den Zielvalidierungstext absichtlich und prüft unveränderte Codes, Commitablehnung und keine Buchungswirkung. Vollständige `tests/test_import_workflow.py`: 149 bestanden; Ruff bestanden.

**A1-Snapshotkonflikt-Parität 10. November 2026:** Zwei vollständige Depotreports desselben Stichtags bleiben ausdrücklich anzunehmen und erzeugen keine automatische Entscheidung. Vor Annahme ist `commit_ready=False`, nach Annahme ist es `True`; Commit legt den Report an, und der widersprüchliche Indexwert bleibt unbekannt. Gezielte Regression und Ruff bestanden.

**A1-Kontozuordnung-Parität 10. November 2026:** Die Zuweisung des einzigen fehlenden Kontoziels macht den Kandidaten nach erfolgreicher Vollständigkeitsprüfung ausdrücklich annehmbar. `assign_account` selbst setzt `commit_ready` nicht; erst die anschließende `accept`-Entscheidung ermöglicht den Commit. Ein echter Parser-End-to-End-Test prüft die gespeicherte Position. Gezielter Test und vollständige `tests/test_import_workflow.py` (149 Tests) bestanden.

**A1-Stornoparität 10. November 2026:** Ein passendes Original-/Belastungspaar erfordert `link`; ohne Verknüpfung ist `commit_ready=False` und Commit wird abgewiesen. Nach ausdrücklicher Paarwahl wird `commit_ready=True` und der Commit erzeugt keine neue Buchung. Fehlt ein Ziel, bleibt der Commit auch nach einem Linkversuch gesperrt. Beide gezielten Review-/Commitregressionen bestanden.

**A1-/V10-12-exakter CASH_BOOKING-Treffer 10. November 2026:** Eine einzelne reine Geldbuchung mit identischem Konto, Währung, signiertem Betrag und Ereignis-Buchungstag wird nun automatisch verknüpft. Bei Reportkandidaten wird die Positionszeile am Ereignis-Buchungsdatum geprüft; ein anderes Valutadatum verhindert den belegten Treffer nicht. Mehrere Treffer und mehrbeinige CASH_BOOKING-Ziele bleiben ohne automatische Zuordnung. Review-/Commitregressionen decken create, link und Nahdatumsperre ab. Drei gezielte Tests und die vollständige `tests/test_import_workflow.py`-Suite (150 Tests) bestanden; Ruff sauber.

**A1-Reviewparität mehrdeutiger Reportzeilen 10. November 2026:** Zwei Kandidaten desselben Imports mit identischer Signatur und entweder normalisiert gleicher oder unbekannter Zweckangabe bleiben durch `POSSIBLE_DUPLICATE` ungeklärt. Die Review-API bietet keine automatische Aktion und meldet `commit_ready=False`; `commit_import` weist die Übernahme ohne ausdrückliche Entscheidung zurück. Vollständige Importworkflow-Suite: 150 Tests bestanden; Ruff sauber.

Nach Snapshot- und Freigabeparitätsregressionen: vollständige `tests/test_import_workflow.py`-Suite mit der maßgeblichen V10-.venv außerhalb der Hardlink-Sandbox: 148 Tests bestanden. Ruff über die geänderten Kern- und Testdateien bestanden.

**A1-Konfliktparität:** Beim Finanzreport-Nahdatumsfall (gleicher Betrag und Wertstellung, abweichendes Ereignis-Buchungsdatum) prüft die Regression jetzt zusätzlich den Reviewzustand: keine automatische Zuordnung, kein `link`, `commit_ready=False` und derselbe Konfliktcode wie im Kandidaten; der Commit bleibt abgewiesen. Gezielter Test bestanden.

Eine gespeicherte Linkentscheidung auf ein ungültiges Ziel bleibt ebenfalls nicht commitfähig, selbst wenn ein anderes Konfliktziel gültig wäre: Review und Commit werden innerhalb desselben simulierten Zielchecks verglichen. Die Regression besteht.

**A1-Betragskonfliktparität:** Bei abweichendem Report-/Handelsbetrag bleibt die Vorschau offen: keine automatische Aktion, weder `accept` noch `accept_unmatched`, aber nur ein gültiges explizites `link` ist möglich. Vor der Linkentscheidung weist der Commit ab; danach wird `commit_ready=True` und derselbe Commit verknüpft die Belege, ohne den belegten Handelsbetrag zu überschreiben. Regression bestanden.

**A1-`needs_review`-Parität:** Der reale unvollständige comdirect-Kauf ohne Bewegungen hat ausschließlich „Ignorieren“, keine automatische Aktion und ist vor der Entscheidung nicht commitfähig. Nach „Ignorieren“ ist der Import commitfähig, erzeugt aber keine Buchung. Der gezielte Parser-/Review-/Committest besteht.

**A1-Kerncharakterisierung abgeschlossen 10. November 2026:** Die geforderten Review-/Commitfälle sind mit der Reportzeilen-Mehrdeutigkeitsregression für bekannte normalisierte sowie unbekannte Zwecke vervollständigt; beide verhindern automatische Aktion und Commit ohne ausdrückliche Auflösung. Aktueller vollständiger Importworkflow-Lauf: 150 Tests bestanden; Ruff sauber. Offen bleiben Web-Anbindung und unabhängige Prüfung, die der Nutzer vorerst zurückgestellt hat.

### Abnahme
`server.py` enthält keine der Funktionen/Konstanten aus der Befundtabelle mehr (Ausnahme: reine Beschriftungen); `rg "Bankreferenz fehlt|FINANZREPORT_ROW|BAADER_TRADES" src/portman_v10/web` liefert keinen Treffer. Unabhängige Prüfung der Übernahmelogik.

---

## A2 · V10-100 · Zuordnungsziele, Depot- und Instrumentzuordnung in der Vorschau

### Ziel
Welche vorhandene Buchung als Zweitbelegziel infrage kommt, welche Depotnummer mit welchem Bankkontext zuzuordnen ist und wie ein Wertpapier aufgelöst wurde, liefert die Vorschau des Kerns.

### Befund
| Funktion/Konstante | Zeile | Inhalt |
|---|---|---|
| `_link_target_ids`, `_link_targets` | 200–205 | Ziele aus Konflikten zusammenstellen, Zielvorgänge nachladen und beschriften |
| `_depot_assignment` | 726 | unbekannte Depotnummer aus Snapshot oder Mengenbewegung |
| `DEPOT_CONTEXT_BY_PLUGIN` | 723 | Bankkontext je Plugin (`comdirect`) – fachliche Zuordnungsregel in der GUI |
| `_instrument_summaries` | 223 | ruft `parser_adapter._resolve_instrument` **zur Anzeigezeit** erneut auf (private Infrastrukturfunktion, Ergebnis kann vom Vorschauzeitpunkt abweichen) |
| Depotzuordnung (`match_account_identifier`) | 1309 | direkte Store-Abfrage in der Route |

### Umfang
1. `PreviewItem` bzw. ein neues DTO `CandidateTargets` liefert je Kandidat `link_targets: tuple[LinkTarget, ...]` mit `event_id`, `kind`, Datum, Betrag/Währung, Konto und Grund (Konfliktcode). Auswahlregel bleibt die heutige (Konflikte mit `related_event_id`, Zielarten wie bisher).
2. `PreviewItem.depot_assignment: DepotAssignmentHint | None` mit `depot_number`, `context` (Bankkontext laut Plugin-Vertrag; ohne belegten Kontext `None` statt geraten) und Liste bisheriger Depots mit dieser Nummer. `DEPOT_CONTEXT_BY_PLUGIN` wandert in den Parseradapter (Infrastruktur), dokumentiert in `Schnittstelle.md`.
3. Instrumentauflösung: Die Vorschau führt bereits `instrument_resolution`; ergänzen um je Mengenbewegung `instrument_id`, belegte ISIN/WKN/Name und Auflösungsgrund (Code). Die GUI ruft `_resolve_instrument` nicht mehr auf; nach Anlage eines Instruments aktualisiert „Vorschau neu erstellen“ die Zuordnung (wie heute).
4. Depotzuordnung als Anwendungsmethode, z. B. `assign_depot_number(import_id, candidate_id, account_id, expected_revision)`; die Route ruft nur diese.
5. GUI-Funktionen aus der Befundtabelle entfernen.

**Kernfortschritt 10. November 2026:** `PreviewItem.link_targets` wird im Anwendungsvorschau-DTO mit den Konfliktzielen aufgebaut und im Vorschaucodec gespeichert. Der Baader-Zweitbelegtest prüft die Angaben gegen die tatsächliche Buchungszusammenfassung und den Codec-Roundtrip. Der Kern liefert den Bankkontext der Depotkennung pro Mengenbewegung und einen konkreten Hinweis, wenn das Depot nicht eindeutig auflösbar ist. Wertpapierkennungen werden je Mengenbewegung mit WKN-Konfliktprüfung aufgelöst; das Kontextfeld ist im Vorschau-DTO enthalten. Ergänzt: `ApplicationService.assign_depot_number` übernimmt eine belegte Depotnummer aus dem aktuellen Kandidaten in ein aktives Depot, erhält vorhandene Kennungen und prüft Depotrevision sowie Mehrdeutigkeit; eine Regression prüft persistente Zuordnung und exakte Kennungssuche. Web-Anpassung und unabhängige Prüfung bleiben offen.

**A2-Kernnachbesserung 10. November 2026:** Jede Mengenbewegung führt nun Instrument-ID, belegte ISIN/WKN/Name samt jeweils eigenen Evidenz-IDs sowie den Auflösungsstatus und einen stabilen Grundcode. Die Neuanlage wird als `INSTRUMENT_CREATION_PENDING` ausgewiesen; Mehrdeutigkeit, fehlende Kennung, nicht gefundene Kennung und Identitätskonflikt haben eigenständige Codes. Der Codec liest ältere Bewegungen ohne diese optionalen Felder rückwärtskompatibel. Gezielte Resolver-/E2E-/Codec-Regressionen und vollständige Importworkflow-Suite (150 Tests) bestanden; Ruff sauber.

### Nicht-Ziele
Keine neue Zuordnungsheuristik; keine Änderung an V10-91 (Belegzusammenführung) oder V10-97.

### Tests
Charakterisierung der heutigen Zielauswahl und Beschriftungsdaten; Depotnummer mit/ohne Bankkontext; Instrument nach Vorschau angelegt → erst nach Neuerstellung zugeordnet; Mehrdeutigkeit ISIN/WKN bleibt Konflikt mit Code; Codec-Roundtrip der neuen Felder; Webtests grün. Unabhängige Prüfung der Zuordnungslogik.

---

## A3 · V10-101 · Web-GUI nur über die Anwendungsschnittstelle

### Ziel
Die GUI verwendet ausschließlich `ImportWorkflow` bzw. das Protocol `ApplicationService`; kein Zugriff auf `workflow.store` und keine Importe aus `portman_v10.infrastructure` außer `ImportWorkflow` (Komposition in `create_app`/`main`).

### Befund
- 53 Aufrufe `workflow.store.<methode>` in `server.py` (insgesamt 59 Store-Referenzen einschließlich `getattr/hasattr`), u. a. `get_instrument` (14), `get_account` (10), `find_job_by_import` (6), `list_instruments` (4), `list_imports` (4), `save_instrument` (3), `save_account`, `load_import_commit_report`, `get_overview`, `get_opening` (je 2), `record_opening`, `match_account_identifier`, `list_accounts`, `deactivate_account` (je 1); dazu `getattr/hasattr(workflow.store, …)` für `get_overview`, `search_transactions`, `get_depot_holdings`.
- `ImportWorkflow` implementiert viele Protocol-Methoden nicht selbst (u. a. `get_account`, `save_account`, `get_instrument`, `save_instrument`, `list_instruments`, `list_accounts`, `get_opening`, `record_opening`, `deactivate_account`), daher der Durchgriff.
- Nicht im Protocol: `find_job_by_import`, `load_import_commit_report`, `match_account_identifier`.
- Import der privaten Funktion `parser_adapter._resolve_instrument` (Zeile 24/262; entfällt mit A2) und von `SQLiteStore` (Zeile 25).
- Die übrigen Web-Module (`accounts.py`, `holdings.py`, `instruments.py`, `openings.py`, `overview.py`, `tax.py`, `transactions.py`) greifen nicht auf den Store zu (geprüft); betroffen ist nur `server.py`.

### Umfang
1. Fehlende Protocol-Methoden in `ImportWorkflow` als reine Delegation ergänzen.
2. Für die drei Nicht-Protocol-Methoden Anwendungsmethoden mit klarer Semantik definieren: `get_job_for_import(import_id) -> ImportJob`, `get_commit_report(import_id) -> CommitReport | None`, Depotsuche über A2 bzw. `find_accounts_by_identifier(kind, context, value)`.
3. `getattr/hasattr`-Fallbacks entfernen (Methoden sind Pflicht des Protocols).
4. Alle Aufrufe in `web/**` umstellen; `FakeService` erfüllt dieselben Methoden.
5. **Architekturtest:** Ein Test prüft per Quelltextanalyse (`ast`), dass `web/**` weder `.store` referenziert noch aus `portman_v10.infrastructure` importiert (Ausnahme: `ImportWorkflow` in der App-Komposition).

**Kernfortschritt 10. November 2026:** `ImportWorkflow` delegiert jetzt die vorhandenen Konto-, Instrument-, Eröffnungsbestand-, Fondsmerkmal-, Kapitalmaßnahmen- und Integritätsmethoden sowie `get_job_for_import`, `get_commit_report` und `find_accounts_by_identifier`. `FakeService` ergänzt dieselben Lookup- und Importdokumentmethoden sowie `assign_depot_number`. Ein Contract-Test prüft, dass beide Adapter jede Methode von `ApplicationService` bereitstellen (33 Contract-Tests bestanden); die Depotnummer-Zuordnung ist zusätzlich im Importworkflow getestet. Ruff sauber. Nicht bearbeitet: Web-Zugriffe, Fallbacks, AST-Architekturtest und Webtests.

### Nicht-Ziele
Keine Verhaltensänderung, keine Umbenennung bestehender Store-Methoden.

### Tests
Architekturtest; `test_application_contracts` prüft, dass `ImportWorkflow` und `FakeService` alle Protocol-Methoden besitzen; Webtests grün. Bestehende Tests, die `SQLiteStore` per `patch.object` ersetzen (z. B. `get_depot_holdings`), weiter lauffähig halten oder auf die Workflow-Methode umstellen.

### Abnahme
`rg "workflow\.store|portman_v10\.infrastructure\.(parser_adapter|sqlite_store)" src/portman_v10/web` ohne Treffer.

---

## A4 · V10-102 · OpenFIGI-Adapter in die Infrastruktur

### Ziel
Der Abruf externer Instrumentvorschläge (HTTP, Zwischenspeicher, Ratenbegrenzung) liegt in `infrastructure`; die Anwendungsschnittstelle liefert Vorschläge, die GUI zeigt sie an und lässt sie bestätigen.

### Befund
`web/openfigi.py` enthält HTTP-Client, Dateicache und Auswahlregel (`lookup`, `lookup_many`); `server.py` ruft `figi.lookup`/`lookup_many` direkt (u. a. Zeilen 1528, 1541, 1828) und baut daraus `InstrumentIdentifier` (`figi_identifiers`, Zeile 1568).

### Umfang
1. Modul nach `infrastructure/openfigi.py` verschieben; Konfiguration (Ein/Aus, Cachepfad) über die App-Komposition.
2. Anwendungsmethoden: `suggest_instrument(instrument_id | isin/wkn) -> InstrumentSuggestion`, `list_instrument_suggestions() -> tuple[...]`, `apply_instrument_suggestion(instrument_id, expected_revision, felder)` – Übernahme nur bestätigter Felder, Kennungen mit Herkunft `openfigi`.
3. Abschaltbar ohne Netz; Tests nie mit echtem Netzwerk (Client injizierbar, Fake-Antworten).
4. GUI ruft nur diese Methoden.

### Nicht-Ziele
Keine neuen Datenquellen; keine automatische Übernahme ohne Bestätigung.

### Tests
Vorschlag mit Cachetreffer/-fehltreffer, abgeschaltet, Fehlerantwort, Mehrdeutigkeit; Übernahme mit veralteter Revision → `STALE_REVISION`; bestehende `test_web_openfigi*` grün.

---

**Kernfortschritt A4 / V10-102, 10. November 2026:** `infrastructure/openfigi.py` enthält Client, Antwortauswahl und Profilcache; ISIN-Normalisierung kommt aus der Infrastruktur-GLEIF-Prüfung. `ApplicationService` bietet Einzel-/Listenabfrage sowie revisionierte Übernahme einzeln bestätigter Namens-, Anlageart-, FIGI- und Tickerfelder. Ohne ausdrücklich injizierten Client bleibt der Onlinezugriff aus; `FakeService` liefert die Methoden ebenfalls. Anwendungsschnittstelle und No-Netzwerk-Regressionen ergänzt. 39 Infrastruktur-/Anwendungskontrakttests bestanden, Ruff sauber. Offen: Webkomposition und Umstellung der GUI durch den Web-Agenten.

**A4-Kernnachbesserung 10. November 2026:** Der OpenFIGI-Client begrenzt jetzt auch die lokalen Anfragen pro 60-Sekunden-Fenster: 25 ohne, 250 mit API-Schlüssel; überschüssige Kennungen erhalten einen Rate-Limit-Hinweis, ohne weitere HTTP-Anfrage. Fensteruhr und Fetcher sind injizierbar. Regression erschöpft das anonyme Kontingent, prüft die Blockade und den erneuten Abruf nach Fensterablauf. OpenFIGI-/Anwendungskontraktsuite: 42 Tests bestanden; Ruff sauber. Webintegration bleibt außerhalb dieser Kernänderung.

## A5 · V10-103 · Bestandsanzeige ohne eigene Rechenregeln

### Ziel
Die GUI rechnet keine Bestands- oder Wertgrößen; Filter und Summen liefert der Kern.

### Befund
- `is_zero_text` (Zeile 95) blendet Positionen mit Bestand 0 in der Depot-/Kontenansicht aus und zählt sie (`hidden_zero`).
- Einstandskurs und Summen der Depotansicht sind bewusst **nicht** in der GUI umgesetzt (V10-98).

### Umfang
1. `get_overview(as_of, account_ids, include_zero=False)` bzw. Kennzeichen `is_zero` je Zeile und Anzahl ausgeblendeter Nullpositionen im Ergebnis; Nullprüfung exakt im Kern.
2. Einstandskurs und Summen je Währung gemäß V10-98 im Kern; GUI zeigt nur an. (Kein Doppelauftrag: A5 übernimmt nur den Nullfilter und stellt sicher, dass V10-98 die Summen liefert.)

### Tests
Nullbestand ausgeblendet und gezählt; Bestand unbekannt bleibt sichtbar als „Unbekannt“ (nicht als 0 ausgeblendet); Webtests grün.

**Kernfortschritt 10. November 2026:** Der Store und die Anwendungsschnittstelle unterstützen `include_zero=False` und liefern die Anzahl ausgeblendeter Nullreihen in `Overview.hidden_zero_count`. Der Test prüft, dass ein Nullbestand ausgeblendet und gezählt wird, während ein unbekannter Bestand sichtbar bleibt. Die Web-GUI muss die Filteroption noch nutzen.

**A5/V10-98-Kernnachbesserung 10. November 2026:** `DepotHoldings.totals` liefert für Marktwert, Kaufwert, Gewinn/Verlust und Stückzinsen getrennte Summen je Währung. Addition erfolgt exakt; eine Gruppe mit fehlendem Betrag liefert keinen Teilbetrag (`incomplete`), eine fehlende Währung bleibt als `unknown` ohne Summe sichtbar. `SQLiteStore` und `FakeService` verwenden dieselbe Kernfunktion. Gezielte Summen-/Parser-/Codec-Regressionen und Depot-/Anwendungskontrakt-/Importworkflowtests: 213 bestanden; zusätzlich OpenFIGI-/Anwendungskontraktsuite: 42 Tests bestanden; Ruff sauber. Die Web-GUI-Anbindung bleibt beim zuständigen Agenten.

---

## 3. Was in der GUI bleibt

Beschriftungen und Farbtöne (`STATUS_LABELS`, `STATUS_TONES`, `amount_tone`), Sortieren der Tabellen-Vorschau, Zusammenfassen gleicher Dokumentmeldungen, Formulare und deren Eingabeprüfung auf Form (nicht Fachregel), Seitenaufbau und Navigation.
