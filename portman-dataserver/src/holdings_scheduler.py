"""Lädt datierte ETF-Bestandslisten und bewahrt frühere Snapshots auf."""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from factsheet_fetch import KNOWN_ETF_ISINS

from portfolio_config import config_section


ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("PORTMAN_DATA_DIR", ROOT / "data"))
HOLDINGS_DIR = DATA_DIR / "etf_holdings"
INDEX_FILE = DATA_DIR / "etf_holdings.json"
LOG = logging.getLogger("portman.holdings")

ISHARES_PRODUCT_IDS = config_section("ishares_product_ids", {})
REBALIX_URL = "https://rebalix.com/api/etf/composizione?isin={isin}&lang=en"
ISHARES_API = (
    "https://www.ishares.com/varnish-api/uk-retail01-product-data/product-data/api/v2/"
    "get-product-data?appSubType=ISHARES&appType=PRODUCT_PAGE&component=holdings.all&"
    "excludeContent=true&locale=de_DE&portfolioId={product_id}&targetSite=de-ishares-v2&userType=individual"
)
ISHARES_BASE = "https://www.ishares.com/de/privatanleger/de/produkte/{product_id}"
REBALIX_PAGE = "https://rebalix.com/en/etf/{isin}"


def fetch(url: str, *, referer: str | None = None) -> tuple[bytes, dict[str, str]]:
    headers = {"User-Agent": "Portman-Dataserver/1.0 (ETF holdings downloader)", "Accept": "application/json, text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, */*"}
    if referer:
        headers["Referer"] = referer
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=45) as response:
        return response.read(), {key.lower(): value for key, value in response.headers.items()}


def write_new(path: Path, content: bytes) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return False
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_bytes(content)
    try:
        temporary.replace(path)
    except OSError:
        temporary.unlink(missing_ok=True)
        if path.exists():
            return False
        raise
    return True


def write_index(index: dict[str, Any]) -> None:
    """Ersetzt das Verzeichnis in einem Schritt: Der Webserver liest es gleichzeitig."""
    INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = INDEX_FILE.with_suffix(".json.part")
    temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(INDEX_FILE)


def _listed(index: dict[str, Any], isin: str, as_of: str) -> bool:
    return any(row.get("as_of") == as_of for row in index.get(isin, {}).get("snapshots", ()))


def ishares_rows(payload: dict[str, Any]) -> tuple[str, list[str], list[dict[str, Any]]]:
    try:
        container = payload["componentsByNameMap"]["holdings"]["containersByNameMap"]["all"]
        points = container["dataPointsByNameMap"]
    except (KeyError, TypeError) as error:
        raise ValueError("iShares lieferte keine vollständige Positionsliste") from error
    date_value = points.get("asOfDate", {}).get("value")
    date_raw = date_value[0] if isinstance(date_value, list) and date_value else date_value
    if isinstance(date_raw, int):
        as_of = f"{date_raw:08d}"
        as_of = f"{as_of[:4]}-{as_of[4:6]}-{as_of[6:8]}"
    else:
        as_of = str(date_raw or "")
    arrays = {key: value.get("value") for key, value in points.items() if isinstance(value, dict)}
    size = max((len(value) for value in arrays.values() if isinstance(value, list)), default=0)
    columns = [key for key, value in arrays.items() if isinstance(value, list) and len(value) == size]
    if size == 0 or not columns:
        raise ValueError("iShares-Positionsliste ist leer")
    rows = [{key: arrays[key][index] for key in columns} for index in range(size)]
    return as_of, columns, rows


def save_ishares(isin: str, product_id: str, index: dict[str, Any]) -> tuple[bool, str]:
    api_url = ISHARES_API.format(product_id=product_id)
    body, _ = fetch(api_url, referer=ISHARES_BASE.format(product_id=product_id))
    payload = json.loads(body)
    as_of, columns, rows = ishares_rows(payload)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of):
        raise ValueError(f"iShares-Positionsliste enthält kein gültiges Standdatum: {as_of!r}")
    folder = HOLDINGS_DIR / isin
    json_file = f"{isin}-{as_of}.json"
    csv_file = f"{isin}-{as_of}.csv"
    snapshot = folder / json_file
    if snapshot.exists() and _listed(index, isin, as_of):
        return False, as_of
    csv_buffer = io.StringIO(newline="")
    writer = csv.DictWriter(csv_buffer, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    csv_content = csv_buffer.getvalue().encode("utf-8-sig")
    write_new(snapshot, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
    write_new(folder / csv_file, csv_content)
    product_page = f"https://www.ishares.com/de/privatanleger/de/produkte/{product_id}"
    index.setdefault(isin, {"isin": isin, "snapshots": []})["snapshots"].append(
        {
            "as_of": as_of,
            "provider": "iShares / BlackRock",
            "source": product_page,
            "filename": csv_file,
            "json_filename": json_file,
            "format": "csv",
            "positions": len(rows),
        }
    )
    return True, as_of


def xlsx_to_rows(content: bytes) -> tuple[list[str], list[list[str]]]:
    """Liest die erste Excel-Tabelle ohne zusätzliche Paketabhängigkeiten aus."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships", "rel": "http://schemas.openxmlformats.org/package/2006/relationships"}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            shared = ["".join(node.itertext()) for node in root.findall("m:si", ns)]
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        sheet = workbook.find("m:sheets/m:sheet", ns)
        if sheet is None:
            raise ValueError("Excel-Datei enthält kein Arbeitsblatt")
        relationship_id = sheet.attrib.get(f"{{{ns['r']}}}id")
        relationships = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        target = next(item.attrib["Target"] for item in relationships.findall("rel:Relationship", ns) if item.attrib.get("Id") == relationship_id)
        sheet_path = target.lstrip("/") if target.startswith("/") else "xl/" + target
        root = ElementTree.fromstring(archive.read(sheet_path))
        rows: list[list[str]] = []
        for row in root.findall(".//m:sheetData/m:row", ns):
            cells: list[str] = []
            for cell in row.findall("m:c", ns):
                reference = cell.attrib.get("r", "")
                column_name = re.match(r"[A-Z]+", reference)
                column = 0
                if column_name:
                    for char in column_name.group(0):
                        column = column * 26 + ord(char) - 64
                    column -= 1
                while len(cells) <= column:
                    cells.append("")
                value = cell.find("m:v", ns)
                text = value.text if value is not None and value.text else ""
                if cell.attrib.get("t") == "s" and text:
                    text = shared[int(text)]
                elif cell.attrib.get("t") == "inlineStr":
                    inline = cell.find("m:is", ns)
                    text = "".join(inline.itertext()) if inline is not None else ""
                cells[column] = text
            rows.append(cells)
    return next((row for row in rows if any(cell.strip() for cell in row)), []), rows


def save_rebalix(isin: str, index: dict[str, Any]) -> tuple[bool, str]:
    body, headers = fetch(REBALIX_URL.format(isin=urllib.parse.quote(isin)))
    if not body.startswith(b"PK") or "spreadsheetml" not in headers.get("content-type", "").lower():
        raise ValueError("Rebalix lieferte keine Excel-Positionsdatei")
    disposition = headers.get("content-disposition", "")
    name = re.search(r"filename=\"[^\"]*-posizioni-(\d{4}-\d{2}-\d{2})\.xlsx\"", disposition)
    as_of = name.group(1) if name else ""
    if not as_of:
        raise ValueError("Rebalix-Datei enthält kein Standdatum im Dateinamen")
    filename = f"{isin}-{as_of}.xlsx"
    target = HOLDINGS_DIR / isin / filename
    if target.exists() and _listed(index, isin, as_of):
        return False, as_of
    _, sheet_rows = xlsx_to_rows(body)
    write_new(target, body)
    index.setdefault(isin, {"isin": isin, "snapshots": []})["snapshots"].append(
        {
            "as_of": as_of,
            "provider": "Rebalix (Invesco-/Emittentenbestand)",
            "source": REBALIX_PAGE.format(isin=isin),
            "issuer_source": "Emittenten-Positionslisten; direkte Originalquelle ist je ETF verlinkt auf der Anbieter-Produktseite.",
            "filename": filename,
            "format": "xlsx",
            "positions": max(0, len(sheet_rows) - 1),
        }
    )
    return True, as_of


def run_once() -> dict[str, int]:
    HOLDINGS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        index: dict[str, Any] = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        index = {"as_of": None, "data": {}}
    data = index.setdefault("data", {})
    updated = current = failed = 0
    for isin in sorted(KNOWN_ETF_ISINS):
        item = data.setdefault(isin, {"isin": isin, "snapshots": []})
        try:
            if isin in ISHARES_PRODUCT_IDS:
                changed, as_of = save_ishares(isin, ISHARES_PRODUCT_IDS[isin], data)
            else:
                changed, as_of = save_rebalix(isin, data)
            if changed:
                updated += 1
                LOG.info("%s: neue Positionsliste vom %s gespeichert.", isin, as_of)
            else:
                current += 1
                LOG.info("%s: Positionsliste vom %s bereits vorhanden; nichts überschrieben.", isin, as_of)
            item.pop("last_error", None)
        except (OSError, urllib.error.URLError, json.JSONDecodeError, zipfile.BadZipFile, StopIteration, KeyError, ValueError) as error:
            failed += 1
            item["last_error"] = f"{type(error).__name__}: {error}"[:300]
            item["last_attempt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            LOG.warning("%s: Positionsliste nicht verfügbar: %s", isin, item["last_error"])
        write_index(index)
        time.sleep(0.5)
    index["as_of"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    write_index(index)
    result = {"updated": updated, "already_current": current, "failed": failed}
    LOG.info("ETF-Positionsabruf beendet: %d neu, %d bereits aktuell, %d fehlgeschlagen.", updated, current, failed)
    return result


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_once()
