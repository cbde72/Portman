"""Lädt Factsheets der ETFs aus der lokalen Exportliste über justETF-Verweise."""

from __future__ import annotations

import csv
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from portfolio_config import config_section


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
FACTSHEET_DIR = DATA_DIR / "factsheets"
KID_DIR = DATA_DIR / "kids"
ISIN_LIST = DATA_DIR / "etf_factsheet_isins.json"
INDEX_FILE = DATA_DIR / "etf_factsheets.json"
KID_INDEX_FILE = DATA_DIR / "etf_kids.json"
# ISINs in the depot export, geprüft anhand der Wertpapierbezeichnungen.
KNOWN_ETF_ISINS = set(config_section("known_etf_isins", []))
DIRECT_FACTSHEETS = config_section("direct_factsheets", {})
DIRECT_KIDS = config_section("direct_kids", {})
ISSUER_PAGES = config_section("issuer_pages", {})


class Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.anchors: list[tuple[str, str]] = []
        self._href = ""
        self._text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._text = ""

    def handle_data(self, data: str) -> None:
        self._text += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href:
            self.anchors.append((self._text.strip(), self._href))


def load_holdings(csv_path: Path) -> list[dict[str, str]]:
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter=";"))
    securities = [
        {"isin": row.get("ISIN", "").strip(), "name": row.get("Name", "").strip()}
        for row in rows
        if row.get("ISIN", "").strip() in KNOWN_ETF_ISINS
    ]
    found = {row["isin"] for row in securities}
    missing = KNOWN_ETF_ISINS - found
    if missing:
        print(f"Nicht in Exportliste gefunden: {', '.join(sorted(missing))}")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    write_json(ISIN_LIST, securities)
    return securities


def write_json(path: Path, document: Any) -> None:
    """Ersetzt die Datei in einem Schritt: Der Webserver liest sie gleichzeitig."""
    temporary = path.with_suffix(".json.part")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Portman-Dataserver/1.0 (ETF factsheet downloader)"})
    with urllib.request.urlopen(request, timeout=40) as response:
        return response.read()


def issuer_document_url(isin: str, terms: tuple[str, ...]) -> str | None:
    page = ISSUER_PAGES.get(isin)
    if not page:
        return None
    parser = Links()
    parser.feed(fetch(page).decode("utf-8", errors="replace"))
    for label, href in parser.anchors:
        normalized = re.sub(r"\s+", " ", label).casefold()
        url = urllib.parse.urljoin(page, href)
        candidate_text = f"{normalized} {url}".casefold()
        if any(term in candidate_text for term in terms) and any(token in url.casefold() for token in (".pdf", "pdfdocuments/", "/document/")):
            try:
                if fetch(url).startswith(b"%PDF-"):
                    return url
            except (OSError, urllib.error.URLError):
                continue
    return None


def factsheet_url(isin: str) -> str:
    direct = DIRECT_FACTSHEETS.get(isin)
    if direct:
        try:
            if fetch(direct).startswith(b"%PDF-"):
                return direct
        except (OSError, urllib.error.URLError):
            pass
    for host, country in (("www.amundietf.fr", "FRA"), ("www.amundietf.ch", "CHE"), ("www.amundietf.fi", "FIN"), ("www.amundietf.lu", "LUX")):
        candidate = f"https://{host}/pdfDocuments/monthly-factsheet/{isin}/ENG/{country}/INSTITUTIONNEL/ETF"
        try:
            if fetch(candidate).startswith(b"%PDF-"):
                return candidate
        except (OSError, urllib.error.URLError):
            continue
    issuer_url = issuer_document_url(isin, ("factsheet", "fact sheet"))
    if issuer_url:
        return issuer_url
    page = f"https://www.justetf.com/en/etf-profile.html?isin={urllib.parse.quote(isin)}"
    parser = Links()
    parser.feed(fetch(page).decode("utf-8", errors="replace"))
    matches = []
    for label, href in parser.anchors:
        normalized = re.sub(r"\s+", " ", label).casefold()
        url = urllib.parse.urljoin(page, href)
        if "factsheet" in normalized and "kiid" not in normalized and "key information" not in normalized:
            if urllib.parse.urlparse(url).hostname == "api.fundinfo.com" and ".pdf" in url.casefold():
                matches.append((0 if "de" in normalized else 1, url))
    if not matches and isin.startswith("LU"):
        # Amundi stellt den aktuellen Monats-Factsheet-Endpunkt stabil per ISIN bereit.
        for country in ("FRA", "DEU", "GBR", "LUX"):
            candidate = f"https://www.amundietf.fr/pdfDocuments/monthly-factsheet/{isin}/ENG/{country}/INSTITUTIONNEL/ETF"
            try:
                if fetch(candidate).startswith(b"%PDF-"):
                    return candidate
            except (OSError, urllib.error.URLError):
                continue
    if not matches:
        raise RuntimeError("Kein Factsheet-PDF-Link auf der Produktseite gefunden")
    return sorted(matches)[0][1]


def resolve_kid_url(isin: str) -> str:
    direct = DIRECT_KIDS.get(isin)
    if direct:
        return direct
    issuer_url = issuer_document_url(isin, ("kid", "kiid", "key information"))
    if issuer_url:
        return issuer_url
    # Amundi bietet KIDs über einen aktuellen ISIN-Endpunkt an. Je nach Fondsdomizil
    # sind unterschiedliche Länderkennungen hinterlegt.
    if isin.startswith(("LU", "IE")):
        countries = ("LUX", "IRL", "FRA", "GBR", "DEU") if isin.startswith("LU") else ("IRL", "LUX", "GBR", "DEU")
        for country in countries:
            candidate = f"https://www.amundietf.com/pdfDocuments/kid-priips/{isin}/ENG/{country}"
            try:
                if fetch(candidate).startswith(b"%PDF-"):
                    return candidate
            except (OSError, urllib.error.URLError):
                continue
    raise RuntimeError("Kein KID-Link auf der Emittentenseite gefunden")


def run() -> dict[str, int]:
    csv_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent / "export" / "depot-wertpapiere-2026-12-03.csv"
    securities = load_holdings(csv_path)
    FACTSHEET_DIR.mkdir(parents=True, exist_ok=True)
    KID_DIR.mkdir(parents=True, exist_ok=True)
    index: dict[str, Any] = json.loads(INDEX_FILE.read_text(encoding="utf-8")) if INDEX_FILE.exists() else {}
    kid_index: dict[str, Any] = json.loads(KID_INDEX_FILE.read_text(encoding="utf-8")) if KID_INDEX_FILE.exists() else {}
    ok = failed = 0
    for security in securities:
        isin = security["isin"]
        target = FACTSHEET_DIR / f"{isin}.pdf"
        if target.is_file() and target.read_bytes()[:5] == b"%PDF-":
            index[isin] = {"name": security["name"], "file": target.name, "source": index.get(isin, {}).get("source"), "status": "downloaded"}
            ok += 1
        else:
            try:
                url = factsheet_url(isin)
                content = fetch(url)
                if not content.startswith(b"%PDF-"):
                    raise RuntimeError("Die Factsheet-Adresse lieferte kein PDF")
                target.write_bytes(content)
                index[isin] = {"name": security["name"], "file": target.name, "source": url, "status": "downloaded"}
                ok += 1
                print(f"Factsheet gespeichert: {isin} ({len(content)} Bytes)", flush=True)
            except (OSError, urllib.error.URLError, RuntimeError) as error:
                index[isin] = {"name": security["name"], "status": "unavailable", "error": str(error)[:200]}
                failed += 1
                print(f"Factsheet nicht verfügbar: {isin}: {error}", flush=True)
        write_json(INDEX_FILE, index)
        kid_target = KID_DIR / f"{isin}.pdf"
        if kid_target.is_file() and kid_target.read_bytes()[:5] == b"%PDF-":
            kid_index[isin] = {"name": security["name"], "file": kid_target.name, "status": "downloaded", **{k: v for k, v in kid_index.get(isin, {}).items() if k == "source"}}
            ok_kids = True
        else:
            try:
                kid_url_for_item = resolve_kid_url(isin)
                kid_content = fetch(kid_url_for_item)
                if not kid_content.startswith(b"%PDF-"):
                    raise RuntimeError("Die KID-Adresse lieferte kein PDF")
                kid_target.write_bytes(kid_content)
                kid_index[isin] = {"name": security["name"], "file": kid_target.name, "source": kid_url_for_item, "status": "downloaded"}
                ok_kids = True
                print(f"KID gespeichert: {isin} ({len(kid_content)} Bytes)", flush=True)
            except (OSError, urllib.error.URLError, RuntimeError) as error:
                kid_index[isin] = {"name": security["name"], "status": "unavailable", "error": str(error)[:200]}
                ok_kids = False
        write_json(KID_INDEX_FILE, kid_index)
        if not ok_kids:
            print(f"KID nicht verfügbar: {isin}: {kid_index[isin].get('error', '')}", flush=True)
        time.sleep(1)
    write_json(INDEX_FILE, index)
    write_json(KID_INDEX_FILE, kid_index)
    result = {"etfs": len(securities), "factsheets_downloaded": ok, "factsheets_failed": failed, "kids_downloaded": sum(item.get("status") == "downloaded" for item in kid_index.values())}
    print(json.dumps(result, ensure_ascii=False))
    return result


if __name__ == "__main__":
    run()
