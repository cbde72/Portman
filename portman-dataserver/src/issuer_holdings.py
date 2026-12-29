"""Positionslisten direkt von den Fondsanbietern, meist vom letzten Börsentag.

Swap-ETFs halten einen Sicherheitenkorb, der mit ihrem Index nichts zu tun hat. Dafür zählt nur die Indexliste (Invesco);
veröffentlicht der Anbieter nur den Korb, gibt es keine Liste (``CollateralOnly``).
Jede Funktion liefert ``Listing`` oder ``None``, wenn der Anbieter das Papier nicht führt.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date, datetime
from typing import Any, NamedTuple

COLUMNS = ["Name", "ISIN", "Ticker", "Type", "Sector", "Country", "Currency", "Weight %"]
ISHARES_DIRECTORY = ("https://www.ishares.com/varnish-api/blk-product-screener-server/api/v1/product-screener/product-data"
                     "?country=de&language=de&siteName=de-ishares-v2&userType=individual")
AMUNDI_API = "https://www.amundietf.de/mapi/ProductAPI/getProductsData"
INVESCO_API = "https://dng-api.invesco.com/cache/v1/accounts/en_GB/shareclasses/{isin}/holdings/index?idType=isin"
DWS_EXPORT = "https://etf.dws.com/etfdata/export/GBR/ENG/excel/product/constituent/{isin}/"
SPDR_FILE = "https://www.ssga.com/de/de/intermediary/library-content/products/fund-data/etfs/emea/holdings-daily-emea-en-{ticker}-gy.xlsx"
XETRA_TICKERS = {"ussc": "zprv", "eusc": "zprx"}   # Yahoo nennt nur Londoner Kürzel; die ISIN in der Datei entscheidet
Fetch = Callable[..., tuple[bytes, dict[str, str]]]


class CollateralOnly(Exception):
    """Swap-ETF, zu dem der Anbieter nur den Sicherheitenkorb zeigt."""


class Listing(NamedTuple):
    provider: str
    source: str
    as_of: str
    rows: list[dict[str, Any]]


def _row(name: Any, isin: Any, weight: float | None, **more: Any) -> dict[str, Any]:
    isin = str(isin or "").strip().upper()
    row = {"Name": str(name or "").strip() or "Barbestand", "ISIN": isin if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}\d", isin) else "",
           "Weight %": "" if weight is None else format(round(weight, 6), "f")}
    return {column: row.get(column, more.get(column) or "") for column in COLUMNS}


def _checked(listing: Listing) -> Listing:
    """Eine Liste ist nur brauchbar, wenn ihre Gewichte annähernd den ganzen Fonds abdecken."""
    date.fromisoformat(listing.as_of)
    total = sum(float(row["Weight %"] or 0) for row in listing.rows)
    if not 90 <= total <= 110:
        raise ValueError(f"Gewichte der Positionsliste ergeben {total:.1f} %")
    return listing


def amundi(isin: str, name: str, fetch: Fetch) -> Listing | None:
    query = {"context": {"countryCode": "DEU", "languageCode": "de", "userProfileName": "RETAIL"}, "productIds": [isin], "productType": "PRODUCT",
             "characteristics": ["ISIN", "REPLICATION_METHODOLOGY", "POSITION_AS_OF_DATE"],
             "composition": {"compositionFields": ["type", "bbg", "isin", "name", "weight", "currency", "sector", "countryOfRisk"]}}
    products = json.loads(fetch(AMUNDI_API, data=json.dumps(query).encode())[0]).get("products") or []
    if not products:
        return None
    facts = products[0].get("characteristics") or {}
    if not str(facts.get("REPLICATION_METHODOLOGY") or "").casefold().startswith("direct"):
        raise CollateralOnly
    rows = []
    for entry in (products[0].get("composition") or {}).get("compositionData") or []:
        item, weight = entry.get("compositionCharacteristics") or {}, entry.get("weight")
        rows.append(_row(item.get("name"), item.get("isin"), None if weight is None else weight * 100, Ticker=item.get("bbg"), Type=item.get("type"),
                         Sector=item.get("sector"), Country=item.get("countryOfRisk"), Currency=item.get("currency")))
    return _checked(Listing("Amundi", f"https://www.amundietf.de/de/privatanleger/etf-products/{isin}", str(facts.get("POSITION_AS_OF_DATE") or ""), rows))


def invesco(isin: str, name: str, fetch: Fetch) -> Listing | None:
    payload = json.loads(fetch(INVESCO_API.format(isin=isin))[0])
    items = payload.get("holdings") or []
    if not items:
        return None
    total = sum(item.get("weight") or 0 for item in items)
    # Lizenzgeber wie S&P erlauben nur gerundete Gewichte; die Summe weicht dann von 100 % ab.
    scale = 100 / total if 90 <= total <= 110 and abs(total - 100) > 0.5 else 1
    rows = [_row(item.get("name"), item.get("isin"), None if item.get("weight") is None else item["weight"] * scale) for item in items]
    return _checked(Listing("Invesco", INVESCO_API.format(isin=isin), str(payload.get("effectiveDate") or ""), rows))


def _table(rows: list[list[str]]) -> list[dict[str, str]]:
    """Zeilen unter der Kopfzeile mit der ISIN-Spalte."""
    start = next((number for number, row in enumerate(rows) if "ISIN" in row and len(row) > 4), None)
    if start is None:
        raise ValueError("Positionstabelle ohne ISIN-Spalte")
    head = rows[start]
    return [dict(zip(head, row + [""] * (len(head) - len(row)))) for row in rows[start + 1:] if len(row) > 4]


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def dws(isin: str, name: str, fetch: Fetch, today: date | None = None) -> Listing | None:
    from holdings_scheduler import xlsx_to_rows

    try:
        body, _headers = fetch(DWS_EXPORT.format(isin=isin))
    except urllib.error.HTTPError as error:
        if error.code in {404, 500}:        # so antwortet DWS auf fremde ISINs
            return None
        raise
    if "swap" in name.casefold():
        raise CollateralOnly
    rows = []
    for item in _table(xlsx_to_rows(body)[1]):
        weight = _number(item.get("Weighting", ""))
        rows.append(_row(item.get("Name"), item.get("ISIN"), None if weight is None else weight * 100, Type=item.get("Type of Security"),
                         Sector=item.get("Industry Classification"), Country=item.get("Country"), Currency=item.get("Currency")))
    # Die Datei nennt kein Standdatum: Es gilt der Tag des Abrufs.
    return _checked(Listing("DWS / Xtrackers (Stand: Tag des Abrufs)", DWS_EXPORT.format(isin=isin), (today or date.today()).isoformat(), rows))


def spdr(isin: str, name: str, fetch: Fetch, search: Callable[[str], list[dict[str, Any]]] | None = None) -> Listing | None:
    from holdings_scheduler import xlsx_to_rows

    if name and not re.search(r"SPDR|State Street", name, re.I):
        return None
    if search is None:
        from yahoo_added import candidates

        def search(wanted: str) -> list[dict[str, Any]]:
            return candidates(wanted, "")
    for ticker in dict.fromkeys(str(row.get("symbol") or "").split(".")[0].lower() for row in search(isin)):
        ticker = XETRA_TICKERS.get(ticker, ticker)
        if not re.fullmatch(r"[a-z0-9]{3,6}", ticker):
            continue
        try:
            sheet = xlsx_to_rows(fetch(SPDR_FILE.format(ticker=ticker))[0])[1]
        except urllib.error.HTTPError as error:
            if error.code == 404:
                continue
            raise
        head = {row[0].strip(): row[1] for row in sheet[:5] if len(row) > 1}
        if head.get("ISIN:") != isin:
            continue
        rows = [_row(item.get("Security Name"), item.get("ISIN"), _number(item.get("Percent of Fund", "")) or 0.0, Sector=item.get("Sector Classification"),
                     Country=item.get("Trade Country Name"), Currency=item.get("Currency")) for item in _table(sheet)]
        as_of = datetime.strptime(head.get("Holdings As Of:", ""), "%d-%b-%Y").date().isoformat()
        return _checked(Listing("State Street / SPDR", SPDR_FILE.format(ticker=ticker), as_of, rows))
    return None


ISSUERS = {"amundi": amundi, "invesco": invesco, "dws": dws, "spdr": spdr}


def ishares_ids(fetch: Fetch) -> dict[str, str]:
    """ISIN → Produktnummer aller iShares-Fonds."""
    return {str(item["isin"]): number for number, item in json.loads(fetch(ISHARES_DIRECTORY)[0]).items() if isinstance(item, dict) and item.get("isin")}


def overlap(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> float:
    """Gemeinsames Gewicht zweier Listen in Prozent, nach ISIN."""
    def weights(rows: list[dict[str, Any]]) -> dict[str, float]:
        return {row["ISIN"]: _number(str(row.get("Weight %") or "")) or 0 for row in rows if row.get("ISIN")}
    first, second = weights(old), weights(new)
    return sum(min(weight, second.get(isin, 0)) for isin, weight in first.items())
