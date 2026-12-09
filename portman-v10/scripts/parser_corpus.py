"""V10-108: Lokaler Prüfstand – installierten Parser gegen einen Ordner mit Original-PDFs laufen lassen.

Die PDFs und das Ergebnis bleiben lokal (Standardausgabe unter ``data/parser-corpus/``, nicht im Repository).
Das Ergebnis enthält je Beleg nur Kennzahlen – keine Beträge, IBANs oder Buchungstexte. Mit ``--baseline``
wird gegen einen früheren Lauf verglichen; jede Verschlechterung ergibt Exitcode 1 (Sperre vor einem Parser-Update).

Beispiel (PowerShell, aus dem Paket):
    $env:PYTHONPATH = 'src'
    python scripts/parser_corpus.py "C:\\Pfad\\zu\\Originale" --baseline data/parser-corpus/basis.json
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sys
from importlib.metadata import PackageNotFoundError, version

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = PACKAGE_ROOT / "data" / "parser-corpus"
_FILE_DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
# Kennzahlen, bei denen ein höherer Wert besser ist bzw. schlechter.
HIGHER_IS_BETTER = ("events", "sections_balanced")
LOWER_IS_BETTER = ("sections_unbalanced", "errors")


def _value(field):
    """FieldValue → Wert; MissingValue/unbekannt → None (ohne Parser-Import auf Modulebene)."""
    value = getattr(field, "value", field)
    if type(value).__name__ == "MissingValue":
        return None
    return getattr(value, "value", value)


def year_of(path: Path) -> str:
    match = _FILE_DATE.search(path.name)
    return match.group(3) if match else "unbekannt"


def analyse_result(result) -> dict:
    """Kennzahlen eines ParsedDocument; Abschnittssaldo = Alter Saldo + Buchungen des Kontos = Neuer Saldo (exakt)."""
    balances: dict[str, dict[str, Decimal]] = {}
    for balance in result.account_balances:
        kind = str(_value(balance.balance_type) or "").casefold()
        amount = _value(balance.amount)
        if kind in ("opening", "closing") and amount is not None:
            balances.setdefault(balance.account_id, {})[kind] = Decimal(str(amount))
    sums: dict[str, Decimal] = {}
    movements = 0
    for event in result.events:
        for movement in event.cash_movements:
            movements += 1
            if movement.account_id:
                sums[movement.account_id] = sums.get(movement.account_id, Decimal(0)) + Decimal(str(movement.amount))
    balanced = unbalanced = unknown = 0
    for account in result.accounts:
        values = balances.get(account.account_id, {})
        if "opening" in values and "closing" in values:
            if values["opening"] + sums.get(account.account_id, Decimal(0)) == values["closing"]:
                balanced += 1
            else:
                unbalanced += 1
        else:
            unknown += 1
    issues = Counter(f"{_value(issue.severity)}/{issue.code}" for issue in result.issues)
    return {
        "status": "ok",
        "events": len(result.events),
        "cash_movements": movements,
        "accounts": len(result.accounts),
        "accounts_without_iban": sum(1 for account in result.accounts if not _value(account.iban)),
        "sections_balanced": balanced,
        "sections_unbalanced": unbalanced,
        "sections_unknown": unknown,
        "errors": sum(count for key, count in issues.items() if key.startswith("ERROR/")),
        "issues": dict(sorted(issues.items())),
    }


def analyse_file(path: Path, extract_pdf, registry) -> dict:
    """Ein Beleg; jede Ausnahme wird als Status erfasst, der Lauf geht weiter."""
    try:
        document = extract_pdf(path)
    except Exception as error:  # noqa: BLE001 - Prüfstand zählt jede Fehlerart
        return {"status": "extraction_error", "error": type(error).__name__}
    try:
        detection = registry.select(document)
    except Exception as error:  # noqa: BLE001
        return {"status": "unrecognized", "error": f"{type(error).__name__}: {str(error)[:120]}"}
    if detection is None:
        return {"status": "unrecognized", "error": "kein Handler"}
    try:
        result = registry.parse(document, detection)
    except Exception as error:  # noqa: BLE001
        return {"status": "abort", "plugin": detection.plugin_id, "error": f"{type(error).__name__}: {str(error)[:120]}"}
    return {"plugin": detection.plugin_id, **analyse_result(result)}


def summarize(documents: dict) -> dict:
    """Jahresübersicht nur aus Kennzahlen."""
    years: dict[str, Counter] = {}
    for entry in documents.values():
        counter = years.setdefault(entry["year"], Counter())
        counter["belege"] += 1
        counter[entry["status"]] += 1
        for key in ("events", "sections_balanced", "sections_unbalanced", "sections_unknown", "errors"):
            counter[key] += entry.get(key, 0)
    return {year: dict(counter) for year, counter in sorted(years.items())}


def compare(baseline: dict, current: dict) -> tuple[list[str], list[str]]:
    """Verschlechterungen und Verbesserungen je Beleg (Schlüssel: Datei-Hash, also umbenennungsfest)."""
    regressions, improvements = [], []
    for digest, before in baseline.get("documents", {}).items():
        after = current.get("documents", {}).get(digest)
        name = (after or before).get("name", digest[:12])
        if after is None:
            regressions.append(f"{name}: im aktuellen Lauf nicht enthalten")
            continue
        if before["status"] == "ok" and after["status"] != "ok":
            regressions.append(f"{name}: {before['status']} → {after['status']} ({after.get('error', '')})")
            continue
        if before["status"] != "ok" and after["status"] == "ok":
            improvements.append(f"{name}: {before['status']} → ok")
            continue
        for key in HIGHER_IS_BETTER:
            if after.get(key, 0) < before.get(key, 0):
                regressions.append(f"{name}: {key} {before.get(key, 0)} → {after.get(key, 0)}")
            elif after.get(key, 0) > before.get(key, 0):
                improvements.append(f"{name}: {key} {before.get(key, 0)} → {after.get(key, 0)}")
        for key in LOWER_IS_BETTER:
            if after.get(key, 0) > before.get(key, 0):
                regressions.append(f"{name}: {key} {before.get(key, 0)} → {after.get(key, 0)}")
            elif after.get(key, 0) < before.get(key, 0):
                improvements.append(f"{name}: {key} {before.get(key, 0)} → {after.get(key, 0)}")
    return regressions, improvements


def restore_baseline_years(baseline: dict, report: dict) -> None:
    """Behalte Jahrgruppen der Baseline, wenn lokale Prüfkopien umbenannt wurden."""
    previous = baseline.get("documents", {})
    for digest, entry in report.get("documents", {}).items():
        baseline_entry = previous.get(digest)
        if baseline_entry and baseline_entry.get("year"):
            entry["year"] = baseline_entry["year"]
    report["years"] = summarize(report.get("documents", {}))


def run(folder: Path, extract_pdf=None, registry=None) -> dict:
    if extract_pdf is None or registry is None:
        from portman_parsers.extraction import extract_pdf as default_extract
        from portman_parsers.registry import default_registry
        extract_pdf = extract_pdf or default_extract
        registry = registry or default_registry()
    documents = {}
    for path in sorted(folder.rglob("*.pdf"), key=lambda value: str(value).casefold()):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest in documents:
            continue  # gleicher Inhalt in mehreren Ordnern nur einmal zählen
        documents[digest] = {"name": path.name, "year": year_of(path), **analyse_file(path, extract_pdf, registry)}
    try:
        parser_version = version("portman-parsers")
    except PackageNotFoundError:
        parser_version = None
    return {"parser_version": parser_version, "created": datetime.now().isoformat(timespec="seconds"),
            "documents": documents, "years": summarize(documents)}


def run_baseline_files(files: list[Path], extract_pdf=None, registry=None) -> dict:
    """Parst eine explizite, lokal verteilte Dateiliste; Namen bleiben aus dem Ergebnis heraus."""
    if extract_pdf is None or registry is None:
        from portman_parsers.extraction import extract_pdf as default_extract
        from portman_parsers.registry import default_registry
        extract_pdf = extract_pdf or default_extract
        registry = registry or default_registry()
    documents = {}
    for path in files:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest in documents:
            continue
        documents[digest] = {"name": path.name, "year": year_of(path), **analyse_file(path, extract_pdf, registry)}
    try:
        parser_version = version("portman-parsers")
    except PackageNotFoundError:
        parser_version = None
    return {"parser_version": parser_version, "created": datetime.now().isoformat(timespec="seconds"),
            "documents": documents, "years": summarize(documents)}


def format_summary(report: dict) -> str:
    columns = ("belege", "ok", "abort", "unrecognized", "extraction_error", "events", "sections_balanced",
               "sections_unbalanced", "sections_unknown", "errors")
    header = ("Jahr", "Belege", "ok", "Abbruch", "unerkannt", "Extraktion", "Ereignisse", "Saldo ok", "Saldo falsch",
              "Saldo unbek.", "ERROR")
    rows = [header] + [(year, *(str(values.get(key, 0)) for key in columns)) for year, values in report["years"].items()]
    widths = [max(len(row[index]) for row in rows) for index in range(len(header))]
    lines = [f"Parser {report.get('parser_version')} · {len(report['documents'])} Belege"]
    lines += ["  ".join(cell.rjust(width) for cell, width in zip(row, widths)) for row in rows]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, help="Ordner mit Original-PDFs (rekursiv)")
    parser.add_argument("--out", type=Path, help="Ergebnisdatei (Standard: data/parser-corpus/<Parserversion>-<Zeit>.json)")
    parser.add_argument("--baseline", type=Path, help="früherer Lauf; Verschlechterung ergibt Exitcode 1")
    parser.add_argument("--baseline-hash-root", type=Path,
                        help="finde die Baseline-Belege anhand SHA-256 rekursiv unter diesem Stammordner")
    parser.add_argument("--baseline-files", type=Path,
                        help="JSON-Datei mit lokalem Hash→Pfad-Verzeichnis der Baseline-PDFs")
    parser.add_argument("--quiet-gate", action="store_true",
                        help="nur Jahreskennzahlen und Anzahl der Gate-Abweichungen ausgeben")
    args = parser.parse_args(argv)
    if (args.baseline_hash_root or args.baseline_files) and not args.baseline:
        parser.error("Baseline-Dateioptionen erfordern --baseline")
    if args.baseline_hash_root and args.baseline_files:
        parser.error("--baseline-hash-root und --baseline-files schließen sich aus")
    if not args.baseline_hash_root and not args.baseline_files and not args.folder.is_dir():
        parser.error(f"Ordner nicht gefunden: {args.folder}")
    if args.baseline_files:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        expected = set(baseline.get("documents", {}))
        path_map = json.loads(args.baseline_files.read_text(encoding="utf-8"))
        files = []
        for digest in expected:
            path = Path(path_map.get(digest, ""))
            try:
                if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    continue
            except OSError:
                continue
            files.append(path)
        if len(files) != len(expected):
            print(f"Gate nicht ausgeführt: {len(expected) - len(files)} Baseline-Belege fehlen")
            return 2
        report = run_baseline_files(files)
    elif args.baseline_hash_root:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        expected = set(baseline.get("documents", {}))
        files = []
        seen = set()
        for path in args.baseline_hash_root.rglob("*.pdf"):
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
            if digest in expected and digest not in seen:
                files.append(path)
                seen.add(digest)
        if len(seen) != len(expected):
            if args.quiet_gate:
                print(f"Gate nicht ausgeführt: {len(expected) - len(seen)} Baseline-Belege fehlen")
            else:
                print(f"Gate nicht ausgeführt: {len(expected) - len(seen)} Baseline-Belege fehlen")
            return 2
        report = run_baseline_files(files)
    else:
        report = run(args.folder)
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        restore_baseline_years(baseline, report)
    out = args.out or DEFAULT_OUT_DIR / f"{report['parser_version'] or 'unbekannt'}-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    if args.baseline_hash_root:
        report["documents"] = {digest: {key: value for key, value in entry.items() if key != "name"}
                               for digest, entry in report["documents"].items()}
        out.write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    if args.quiet_gate:
        print(format_summary(report))
    else:
        print(format_summary(report))
        print(f"Ergebnis: {out}")
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        regressions, improvements = compare(baseline, report)
        if args.quiet_gate:
            print(f"Gate: {len(regressions)} Verschlechterungen, {len(improvements)} Verbesserungen")
        else:
            print(f"Vergleich mit {args.baseline.name} (Parser {baseline.get('parser_version')}): "
                  f"{len(regressions)} Verschlechterungen, {len(improvements)} Verbesserungen")
            for line in regressions[:50]:
                print(f"  - {line}")
        if regressions:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
