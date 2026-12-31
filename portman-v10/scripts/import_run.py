"""Messlauf Abschluss comdirect-Import: alle Belege chronologisch in ein frisches Profil übernehmen und messen.

Ablauf je Beleg (nur über die Anwendungsschnittstelle, wie die Weboberfläche):
  Upload → Vorschau → vollständige, laut Kern unbedenkliche Kandidaten annehmen → Übernahme, wenn der Kern
  ``commit_ready`` meldet; sonst bleibt der Beleg offen und seine Sperrgründe werden gezählt.
Danach wird je übernommenem Beleg der Schlusssaldo laut Report mit dem V10-Stand am Stichtag verglichen.

Das frische Profil erhält vorab nur Stammdaten (Konten samt Kennungen, Instrumente) aus ``--seed-profile``;
dessen Datenbank wird dabei nur als Kopie geöffnet. Ausgabe nur als Kennzahlen (keine Beträge, IBANs oder Texte)
unter ``data/import-run/`` (gitignoriert). Belege und Ergebnisse bleiben lokal.

Beispiel (PowerShell, aus dem Paket):
    $env:PYTHONPATH = 'src'
    python scripts/import_run.py "C:\\Pfad\\zu\\Originale" --seed-profile data/web-test-neu-2026-11-07
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = PACKAGE_ROOT / "data" / "import-run"
_ISO_PREFIX = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_GERMAN_DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")


def document_date(path: Path) -> date | None:
    """Belegdatum aus dem Dateinamen (``JJJJ-MM-TT_…`` oder ``… TT.MM.JJJJ …``); unbekannt bleibt None."""
    match = _ISO_PREFIX.match(path.name)
    if match:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    match = _GERMAN_DATE.search(path.name)
    if match:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    return None


def unique_documents(root: Path) -> list[tuple[date | None, str, Path]]:
    """Alle PDFs rekursiv, je Inhalt (SHA-256) einmal, chronologisch; Datei ohne Datum ans Ende."""
    seen: dict[str, Path] = {}
    for path in sorted(root.rglob("*.pdf")):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        seen.setdefault(digest, path)
    documents = [(document_date(path), digest, path) for digest, path in seen.items()]
    return sorted(documents, key=lambda value: (value[0] is None, value[0] or date.min, value[2].name))


def all_pages(list_page):
    items, cursor = [], None
    while True:
        page = list_page(cursor, 500)
        items.extend(page.items)
        cursor = page.next_cursor
        if not cursor:
            return items


def seed_master_data(workflow, seed_profile: Path, scratch: Path) -> dict[str, int]:
    """Konten (mit IDs, Kennungen, Referenzkonto) und Instrumente aus einer Kopie des Seed-Profils übernehmen."""
    from portman_v10.application.contracts import AccountInput, InstrumentInput
    from portman_v10.infrastructure.server_sync_profile import copy_database
    from portman_v10.infrastructure.sqlite_store import SQLiteStore

    copy = scratch / "seed.sqlite"
    copy_database(seed_profile / "v10.sqlite", copy)  # V10-495: im WAL-Modus nie die Datei allein kopieren
    source = SQLiteStore(copy)
    source.migrate()
    accounts = all_pages(source.list_accounts)
    # Geldkonten zuerst, damit Referenzkonten der Depots existieren.
    for account in sorted(accounts, key=lambda value: value.kind != "cash"):
        workflow.save_account(AccountInput(
            account.name, account.kind, account.subtype, account.institution, account.currency,
            account.reference_account_id, account.account_id, tuple(account.identifiers)), None)
    instruments = all_pages(source.list_instruments)
    for instrument in instruments:
        # Neue ID im frischen Profil; zugeordnet wird ohnehin über ISIN/WKN und weitere Kennungen.
        workflow.save_instrument(InstrumentInput(
            instrument.name, instrument.asset_type, instrument.isin, instrument.wkn,
            None, tuple(instrument.identifiers)), None)
    return {"accounts": len(accounts), "instruments": len(instruments)}


def accept_ready_candidates(workflow, import_id: str) -> int:
    """Wie „Übernehmen“ in der Weboberfläche: vollständige Kandidaten ohne Entscheidung und ohne Kern-Sperrgrund annehmen."""
    from portman_v10.application.contracts import ConflictDecision

    accepted = 0
    preview = workflow.get_import_preview(import_id)
    review = {state.candidate_id: state for state in workflow.get_import_review_state(import_id).items}
    for item in preview.items:
        state = review.get(item.candidate_id)
        # Gleiche Regel wie die Weboberfläche: Hinweise (z. B. Kein Treffer) hindern nicht; mögliche Dubletten schon.
        if (state is None or state.decision is not None or state.resolved
                or state.blocker_code in {"POSSIBLE_DUPLICATE", "STALE_REVISION"}
                or "accept" not in state.allowed_actions or item.review_status != "complete_candidate"
                or item.missing_fields or item.conflicts):
            continue
        preview = workflow.resolve_import_item(
            import_id, ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision), preview.revision)
        accepted += 1
    return accepted


def booked_change(workflow, account_id: str, currency: str | None, after: date, until: date) -> str:
    """Summe der in V10 gebuchten Geldbeträge des Kontos mit Buchungstag in (after, until] – exakt als Dezimaltext."""
    from datetime import timedelta
    from portman_v10.application.contracts import Search
    from portman_v10.domain.values import sum_decimal_text

    amounts, cursor = [], None
    while True:
        page = workflow.search_transactions(Search(account_ids=(account_id,), date_from=after + timedelta(days=1), date_to=until,
                                                   currency=currency, cursor=cursor, limit=500))
        amounts.extend(item.amount.text for item in page.items if item.amount is not None)
        cursor = page.next_cursor
        if not cursor:
            return sum_decimal_text(amounts) if amounts else "0"


def section_balance_checks(workflow, preview) -> Counter:
    """Je Kontoabschnitt: (Neuer − Alter Saldo laut Report) gegen die in V10 gebuchte Veränderung im selben Zeitraum.

    Absolute Kontostände sind ohne Eröffnungsbestand in V10 „unbekannt“; die Veränderung prüft trotzdem, ob jede
    Buchung des Abschnitts genau einmal angekommen ist.
    """
    from portman_v10.domain.values import compare_decimal_text, sum_decimal_text

    result = Counter()
    for item in preview.items:
        checks = {check.balance_type: check for check in item.balance_checks}
        opening, closing = checks.get("opening"), checks.get("closing")
        # Ältere Layouts datieren Alter und Neuer Saldo auf denselben Reporttag: kein Prüfzeitraum → unbekannt.
        if not (opening and closing and closing.account_id and opening.account_id == closing.account_id
                and opening.as_of and closing.as_of and opening.as_of < closing.as_of
                and opening.reported_amount and closing.reported_amount):
            if closing is not None:
                result["unbekannt"] += 1
            continue
        opening_text = opening.reported_amount.text.lstrip("+")
        negated_opening = opening_text[1:] if opening_text.startswith("-") else "-" + opening_text
        expected = sum_decimal_text([closing.reported_amount.text, negated_opening])
        booked = booked_change(workflow, closing.account_id, closing.currency, opening.as_of, closing.as_of)
        result["stimmt" if compare_decimal_text(expected, booked) == 0 else "weicht_ab"] += 1
    return result


def run(source: Path, seed_profile: Path | None, out_dir: Path, limit: int | None = None) -> dict:
    from portman_v10.application.contracts import ApplicationError, CommitImport, DocumentUpload, ImportStart
    from portman_v10.infrastructure.import_workflow import ImportWorkflow
    from portman_v10.infrastructure.sqlite_store import SQLiteStore

    documents = unique_documents(source)[:limit] if limit else unique_documents(source)
    scratch = Path(tempfile.mkdtemp(prefix="v10-import-run-"))
    store = SQLiteStore(scratch / "v10.sqlite")
    store.migrate()
    workflow = ImportWorkflow(store, scratch)
    report = {"created": datetime.now().isoformat(timespec="seconds"), "profile_dir": str(scratch),
              "documents": len(documents), "seed": None, "per_document": [], "years": {}}
    try:
        if seed_profile is not None:
            report["seed"] = seed_master_data(workflow, seed_profile, scratch)
        for index, (document_day, digest, path) in enumerate(documents, start=1):
            year = str(document_day.year) if document_day else "unbekannt"
            entry = {"key": digest[:12], "year": year, "committed": False, "blockers": {}, "accepted": 0}
            try:
                upload = workflow.upload_document(DocumentUpload(path.name, path.read_bytes()))
                # V10-130: Ordner relativ zum Quellordner (Name des Quellordners vorne, wie bei der Ordnerauswahl im Browser).
                folder = "/".join((source.name, *path.relative_to(source).parent.parts))
                job = workflow.wait(workflow.start_import(ImportStart(
                    (upload.document.document_id,), source_folders=((upload.document.document_id, folder),))).job_id, timeout=900)
                entry["job_state"] = job.state
                if job.state != "needs_review":
                    entry["blockers"] = {f"JOB_{job.state.upper()}": 1}
                else:
                    entry["accepted"] = accept_ready_candidates(workflow, job.import_id)
                    state = workflow.get_import_review_state(job.import_id)
                    preview = workflow.get_import_preview(job.import_id)
                    entry["candidates"] = len(preview.items)
                    entry["automatic"] = sum(1 for value in state.items if value.automatic_action)
                    kinds = {item.candidate_id: item.kind for item in preview.items}
                    entry["blockers"] = dict(Counter(value.blocker_code or "ENTSCHEIDUNG_FEHLT"
                                                     for value in state.items if not value.resolved))
                    # Art je Sperrgrund, damit der Lauf zeigt, welche Kandidaten hängen (z. B. Depotbestand).
                    entry["blocker_kinds"] = dict(Counter(f"{kinds.get(value.candidate_id, '?')}/{value.blocker_code or 'ENTSCHEIDUNG_FEHLT'}"
                                                          for value in state.items if not value.resolved))
                    if state.commit_ready:
                        try:
                            workflow.commit_import(CommitImport(job.import_id, preview.revision, f"import-run-{digest[:16]}"))
                            entry["committed"] = True
                            try:
                                entry["closing"] = dict(section_balance_checks(workflow, preview))
                            except (ApplicationError, ValueError) as error:  # Messfehler nie den ganzen Lauf abbrechen lassen
                                entry["closing"] = {"unbekannt": 1}
                                entry["saldo_fehler"] = type(error).__name__
                        except ApplicationError as error:
                            entry["blockers"] = {f"COMMIT_{error.code.value}": 1}
            except ApplicationError as error:
                entry["blockers"] = {f"FEHLER_{error.code.value}": 1}
            report["per_document"].append(entry)
            print(f"[{index}/{len(documents)}] {year} {'übernommen' if entry['committed'] else 'offen'} "
                  f"{','.join(sorted(entry['blockers'])) or '-'}", flush=True)
    finally:
        workflow.close()
    report["years"] = summarize(report["per_document"])
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"import-run-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    report["output"] = str(out)
    return report


def summarize(entries: list[dict]) -> dict:
    years: dict[str, Counter] = defaultdict(Counter)
    blockers: dict[str, Counter] = defaultdict(Counter)
    for entry in entries:
        counter = years[entry["year"]]
        counter["belege"] += 1
        counter["übernommen"] += 1 if entry["committed"] else 0
        counter["automatisch"] += entry.get("automatic", 0)
        counter["angenommen"] += entry.get("accepted", 0)
        for key, value in entry.get("closing", {}).items():
            counter[f"saldo_{key}"] += value
        if not entry["committed"]:
            blockers[entry["year"]].update(entry.get("blocker_kinds") or entry["blockers"])
    return {year: {**dict(counter), "sperrgründe": dict(blockers[year].most_common())} for year, counter in sorted(years.items())}


def print_summary(report: dict) -> None:
    print(f"\nBelege: {report['documents']} · Stammdaten: {report['seed']} · Ergebnis: {report.get('output')}")
    print("Jahr       Belege übernommen  Saldo stimmt/weicht ab/unbekannt  häufigste Sperrgründe")
    for year, values in report["years"].items():
        reasons = ", ".join(f"{code} {count}" for code, count in list(values["sperrgründe"].items())[:3])
        print(f"{year:10s} {values['belege']:6d} {values['übernommen']:10d}  "
              f"{values.get('saldo_stimmt', 0):5d}/{values.get('saldo_weicht_ab', 0):d}/{values.get('saldo_unbekannt', 0):d}"
              f"{'':20s}{reasons}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="Ordner mit Original-PDFs (rekursiv, Dubletten per Hash nur einmal)")
    parser.add_argument("--seed-profile", type=Path, help="Profilordner, aus dem nur Konten und Instrumente übernommen werden")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--limit", type=int, help="nur die ersten N Belege (chronologisch)")
    args = parser.parse_args(argv)
    if not args.source.is_dir():
        print(f"Ordner nicht gefunden: {args.source}", file=sys.stderr)
        return 2
    report = run(args.source, args.seed_profile, args.out, args.limit)
    print_summary(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
