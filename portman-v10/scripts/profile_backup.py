"""Kommandozeilenwerkzeug für lokale V10-Profilpakete."""
import argparse
from pathlib import Path
import sys

from portman_v10.application.contracts import ApplicationError
from portman_v10.infrastructure.backup import ProfileBackup, profile_database
from portman_v10.infrastructure.sqlite_store import SQLiteStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup", help="Datenbank, referenzierte Belege und Einstellungen sichern")
    backup.add_argument("--profile", type=Path, required=True, help="V10-Profil mit v10.sqlite (oder portman.sqlite3) und documents/")
    backup.add_argument("--destination", type=Path, required=True, help="Neues Sicherungspaket-Verzeichnis")
    restore = commands.add_parser("restore", help="Sicherung in ein neues oder leeres Profil wiederherstellen")
    restore.add_argument("--bundle", type=Path, required=True, help="Sicherungspaket-Verzeichnis")
    restore.add_argument("--destination-profile", type=Path, required=True, help="Neues oder leeres Zielprofil")
    check = commands.add_parser("check", help="Profilintegrität read-only prüfen")
    check.add_argument("--profile", type=Path, required=True, help="V10-Profil mit v10.sqlite (oder portman.sqlite3) und documents/")
    args = parser.parse_args()

    if args.command == "backup":
        result = ProfileBackup(SQLiteStore(profile_database(args.profile))).create(args.destination)
        print(f"Sicherung erstellt: {result}")
    elif args.command == "restore":
        ProfileBackup.restore(args.bundle, args.destination_profile)
        print(f"Profil wiederhergestellt: {args.destination_profile.resolve()}")
    else:
        report = SQLiteStore(profile_database(args.profile)).check_integrity()
        print(f"Datenrevision: {report.data_revision}")
        if report.is_clean:
            print("Integritätsprüfung: keine Befunde")
        else:
            for item in report.findings:
                print(f"{item.severity.upper()} {item.code}: {item.message} (Anzahl: {item.count})")
            return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ApplicationError as error:
        print(f"Fehler: {error.message}", file=sys.stderr)
        raise SystemExit(1) from None
