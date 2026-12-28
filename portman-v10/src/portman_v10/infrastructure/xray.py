"""Datenserver-Adapter für die ETF-Durchschau."""
import csv
import io
import json
import hashlib
import os
import time
from collections import OrderedDict
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import urlencode
from http.client import HTTPException
from urllib.request import Request, urlopen

from portman_v10.domain.rational import RationalAmount

_lock = Lock()

# Zwischenspeicher (Leistung „Weitere Gewichtungen“, 20.12.2026): Der Datenserver liefert die kombinierte Liste nur in
# Seiten zu 500 Zeilen und rechnet jede Seite neu (je ~0,7 s, bei ~7.600 Zeilen über 10 s). Alle Reiter verwenden
# dieselbe Liste; sie wird daher je Depotstand, Stichtag und Katalogstand einmal geladen. Der Katalog wird bei jedem
# Aufruf abgefragt (wenige Millisekunden): neue Positionslisten ändern seinen Fingerabdruck und damit den Schlüssel.
# Fundamentaldaten, Marktkapitalisierungen und datierte Fondslisten gelten eine begrenzte Zeit.
_CACHE_SECONDS = 600
_CACHE_ENTRIES = 4
_cache_lock = Lock()
_combined_cache: OrderedDict = OrderedDict()
_resource_cache: OrderedDict = OrderedDict()
_RESOURCE_ENTRIES = 256


def clear_cache():
    """Zwischenspeicher leeren (Tests, manuelle Aktualisierung)."""
    with _cache_lock:
        _combined_cache.clear()
        _resource_cache.clear()


def _cached(cache, key, limit, load):
    now = time.monotonic()
    with _cache_lock:
        hit = cache.get(key)
        if hit is not None and now - hit[0] < _CACHE_SECONDS:
            cache.move_to_end(key)
            return hit[1]
    value = load()
    with _cache_lock:
        cache[key] = (now, value)
        cache.move_to_end(key)
        while len(cache) > limit:
            cache.popitem(last=False)
    return value


_warming = Lock()


def warm_combined_positions(weighting, holdings, masters, *, holdings_as_of=None):
    """Lädt die vollständige Liste samt Sektorquellen im Hintergrund vor (höchstens ein Vorgang gleichzeitig).

    Nur Netzabrufe und Zwischenspeicher; Fehler bleiben folgenlos, der Reiter lädt dann wie bisher selbst."""
    if not _warming.acquire(blocking=False):
        return False

    def run():
        try:
            combined_positions(weighting, holdings, masters, all_positions=True, holdings_as_of=holdings_as_of)
        except Exception:  # noqa: BLE001 - Vorladen ist optional
            pass
        finally:
            _warming.release()

    from threading import Thread
    Thread(target=run, name="xray-vorladen", daemon=True).start()
    return True


def _copy_result(result):
    """Flache Kopie je Zeile: die Anreicherung setzt nur Felder der obersten Ebene."""
    return {**result, "rows": [dict(row) for row in result["rows"]]}


def _connection():
    """Adresse und Lesefunktionen des Datenservers; Antworten werden begrenzt lange zwischengespeichert."""
    base = os.environ.get("PORTMAN_V10_DATASERVER_URL", "http://192.168.22.81:8765").rstrip("/")
    if not base.endswith("/api/v1"):
        base += "/api/v1"

    def fetch(path, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(base + path, data=data, headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=20) as response:
            return json.load(response)

    def call(path, payload=None):
        # Unveränderliche bzw. selten geänderte Lesezugriffe zwischenspeichern; Fehler werden nicht gespeichert.
        if payload is None and (path.startswith("/fundamentals") or path.startswith("/market-capitalizations")
                                or "/positions?" in path):
            return _cached(_resource_cache, ("json", base, path), _RESOURCE_ENTRIES, lambda: fetch(path))
        return fetch(path, payload)

    def fetch_text(url):
        def load():
            with urlopen(url, timeout=20) as response:
                return response.read().decode("utf-8-sig")
        return _cached(_resource_cache, ("text", url), _RESOURCE_ENTRIES, load)

    return base, fetch, call, fetch_text


def security_facts(isins, *, as_of=None):
    """Zeilen mit Sektor, Branche, Land und Marktkapitalisierung je ISIN nach denselben Regeln wie die Gewichtungen, aber
    ohne Depotbestand und ohne die lange kombinierte Positionsliste (V10-432)."""
    base, fetch, call, fetch_text = _connection()
    rows = [{"name": isin, "isin": isin, "total_weight_pct": 1} for isin in sorted(set(isins))]
    if not rows:
        return []
    catalog = fetch("/holdings" + ("?" + urlencode({"as_of": as_of.isoformat()}) if as_of else ""))
    for row in rows:      # ohne Depotbestand kommt jede Fondsliste als Quelle in Frage
        row["funds"] = [{"isin": fund["isin"]} for fund in catalog["data"]]
    _enrich_sectors(rows, catalog["data"], base, call, fetch_text)
    _enrich_countries(rows, catalog["data"], base, call, fetch_text)
    _enrich_industries(rows, call)
    _enrich_market_caps(rows, call, as_of)
    return rows


def combined_positions(weighting, holdings, masters, *, all_positions=False, industry_groups=False, geography=False, market_caps=False, market_cap_as_of=None, holdings_as_of=None):
    """Bewerteten Depotbestand übertragen und die aufgelösten Positionen abrufen."""
    base, fetch, call, fetch_text = _connection()

    asset = weighting.dimensions[0]
    quantities = {item.instrument_id: item.current_quantity for item in holdings.combined}
    rows, ratios = [], {}
    for group in asset.groups:
        master = masters.get(group.key)
        quantity = quantities.get(group.key)
        ticker = next((identifier.value for identifier in master.identifiers if identifier.identifier_type.lower() == "ticker"), None) if master else None
        if not master or not (master.isin or ticker) or quantity is None or quantity.numerator <= 0:
            raise ValueError("Für mindestens eine bewertete Position fehlt eine Wertpapierkennung oder Stückzahl.")
        rows.append({"isin": master.isin, "ticker": ticker, "name": master.name, "quantity": quantity.display(12),
                     "price": (group.amount / quantity).display(12), "currency": weighting.currency,
                     "is_fund": master.asset_type.casefold() in {"etf", "fund"}})
        ratios[master.isin] = (group.ratio * RationalAmount(100)).display(12)
    if not rows:
        raise ValueError("Keine bewerteten Depotpositionen vorhanden.")
    date_query = urlencode({"as_of": holdings_as_of.isoformat()}) if holdings_as_of else ""
    catalog = fetch("/holdings" + ("?" + date_query if date_query else ""))
    funds = [fund["isin"] for fund in catalog["data"] if fund.get("latest")]
    params = [("limit", "500" if all_positions else "25")]
    if holdings_as_of:
        params.append(("as_of", holdings_as_of.isoformat()))
    params.extend(("allocation", f"{isin}:{ratios.get(isin, '0')}") for isin in funds)
    fingerprint = hashlib.sha256(json.dumps([catalog, rows, params], sort_keys=True, default=str).encode("utf-8")).hexdigest()

    cache_key = (base, all_positions, fingerprint)

    def load_combined():
        # Der Bestand geht mit jeder Anfrage mit und bleibt nicht auf dem Datenserver (V10-398). Ältere Datenserver
        # halten ihn global: Übertragen und Abrufen bleiben dort ein gesperrter Ablauf.
        if catalog.get("depot_in_request"):
            body = {"rows": rows, "allocation": [value for name, value in params if name == "allocation"],
                    **{name: value for name, value in params if name != "allocation"}}

            def combined(offset):
                return fetch("/holdings/combined", {**body, "offset": offset})
        else:
            def combined(offset):
                if not offset:
                    fetch("/depotstand", {"rows": rows})
                return fetch("/holdings/combined?" + urlencode([("portfolio", "1"), *params, ("offset", str(offset))]))
        with _lock:
            # Ein laufendes Vorladen hat die Liste womöglich gerade gespeichert: dann nicht erneut laden.
            with _cache_lock:
                hit = _combined_cache.get(cache_key)
            if hit is not None and time.monotonic() - hit[0] < _CACHE_SECONDS:
                return hit[1]
            loaded = combined(0)
            while all_positions and len(loaded["rows"]) < loaded["total"]:
                page = combined(len(loaded["rows"]))
                if not page["rows"]:
                    raise ValueError("Die kombinierte Positionsliste wurde unvollständig geladen.")
                loaded["rows"].extend(page["rows"])
            return loaded

    result = _copy_result(_cached(_combined_cache, cache_key, _CACHE_ENTRIES, load_combined))
    if not all_positions:
        return result

    if market_caps:
        _enrich_market_caps(result["rows"], call, market_cap_as_of)
    elif geography:
        _enrich_countries(result["rows"], catalog["data"], base, call, fetch_text)
    elif industry_groups:
        _enrich_industries(result["rows"], call)
    else:
        _enrich_sectors(result["rows"], catalog["data"], base, call, fetch_text)
    return result


def _enrich_market_caps(rows, call, as_of):
    # Der Datenserver filtert die wachsende Historie vor der Übertragung.
    query = urlencode({"as_of": as_of.isoformat()}) if as_of else ""
    try:
        response = call("/market-capitalizations" + ("?" + query if query else ""))
        values = {item["isin"]: (item,) for item in response.get("data", ()) if item.get("isin")}
    except HTTPError as failure:
        if failure.code != 404:
            raise
        # Kompatibilität mit älteren Datenserver-Versionen.
        fundamentals = call("/fundamentals")
        values = {item["isin"]: item["market_cap_snapshots"] for item in fundamentals.get("data", ())
                  if item.get("isin") and item.get("market_cap_snapshots")}
    for row in rows:
        row["market_cap_snapshots"] = values.get(row.get("isin"), ())


def _enrich_industries(rows, call):
    # Der zentrale ISIN-Branchenstamm ist in den Stammdaten der
    # Fundamentaldaten-API enthalten. Fehlende Zuordnungen bleiben sichtbar.
    fundamentals = call("/fundamentals")
    classifications = {item["isin"]: item["industry_classification"]
                       for item in fundamentals.get("data", ())
                       if item.get("isin") and item.get("industry_classification")}
    for row in rows:
        row["industry_classification"] = classifications.get(row.get("isin"))


def _enrich_sectors(rows, funds, base, call, fetch_text):
    # Manche Emittentenlisten enthalten keine Sektorinformation. Bei gleicher ISIN
    # kann eine andere datierte Positionsliste die fehlende Klassifikation liefern.
    from portman_v10.application.sector_analysis import sector_label
    missing = {row["isin"] for row in rows
               if row.get("isin") and row["total_weight_pct"] and not sector_label(row.get("sector"))}
    classifications = {}
    for fund in funds:
        snapshot = fund.get("latest")
        if not missing or not snapshot or snapshot.get("format") != "csv":
            continue
        try:
            path = base + "/holdings/" + fund["isin"] + ".csv?" + urlencode({"as_of": snapshot["as_of"]})
            records = csv.DictReader(io.StringIO(fetch_text(path)))
            for record in records:
                isin = record.get("isin") or record.get("ISIN")
                sector = sector_label(record.get("sectorName") or record.get("Sector") or record.get("sector"))
                if isin in missing and sector:
                    classifications[isin] = sector
                    missing.remove(isin)
        except (OSError, UnicodeError, csv.Error):
            continue

    missing_by_fund = {}
    for row in rows:
        if row.get("isin") in missing:
            for fund in row.get("funds", ()):
                missing_by_fund.setdefault(fund["isin"], set()).add(row["isin"])
    for fund in funds:
        snapshot = fund.get("latest")
        needed = missing_by_fund.get(fund["isin"], set()) & missing
        if not needed or not snapshot or snapshot.get("format") != "xlsx":
            continue
        try:
            offset = 0
            while needed:
                page = call(f"/holdings/{fund['isin']}/positions?limit=500&offset={offset}&as_of={snapshot['as_of']}")
                for record in page["rows"]:
                    isin = record.get("isin") or record.get("ISIN")
                    sector = sector_label(record.get("sectorName") or record.get("Sector") or record.get("sector"))
                    if isin in needed and sector:
                        classifications[isin] = sector
                        missing.remove(isin)
                        needed.remove(isin)
                offset += len(page["rows"])
                if not page["rows"] or offset >= page["total"]:
                    break
        except (OSError, ValueError, KeyError):
            continue

    # Fundamentaldaten enthalten je nach Quelle entweder General.GicSector,
    # General.Sector oder Sector. Unbekannte Klassifikationen bleiben offen.
    if missing:
        try:
            fundamentals = call("/fundamentals")
            for item in fundamentals.get("data", ()):
                if item.get("isin") not in missing:
                    continue
                for provider in item.get("providers", {}).values():
                    metrics = provider.get("metrics") or {}
                    if not isinstance(metrics, dict):
                        continue
                    general = metrics.get("General") or {}
                    sector = sector_label(general.get("GicSector") or general.get("Sector") or metrics.get("Sector"))
                    if sector:
                        classifications[item["isin"]] = sector
                        break
        except (OSError, ValueError):
            pass
    for row in rows:
        row["sector"] = sector_label(row.get("sector")) or classifications.get(row.get("isin"))


def _read_text(url):
    with urlopen(url, timeout=20) as response:
        return response.read().decode("utf-8-sig")


def _enrich_countries(rows, funds, base, call, fetch_text=_read_text):
    """Ergänzt Herkunftsländer mit Vorrang für explizite Country-of-Risk-Daten."""
    from portman_v10.application.region_analysis import country_code

    identifiers = {row["isin"] for row in rows if row.get("isin") and row["total_weight_pct"]}
    risk_countries = {}
    fallback = {}
    for fund in funds:
        snapshot = fund.get("latest")
        if not snapshot or snapshot.get("format") != "csv":
            continue
        try:
            records = csv.DictReader(io.StringIO(fetch_text(base + "/holdings/" + fund["isin"] + ".csv?"
                                                             + urlencode({"as_of": snapshot["as_of"]}))))
            for record in records:
                isin = record.get("isin") or record.get("ISIN")
                if isin not in identifiers:
                    continue
                risk = country_code(record.get("countryOfRisk"))
                if risk:
                    date = snapshot.get("as_of") or ""
                    previous = risk_countries.get(isin)
                    if previous is None or date > previous[0]:
                        risk_countries[isin] = (date, risk)
                    elif date == previous[0] and risk != previous[1]:
                        risk_countries[isin] = (date, None)
                else:
                    code = country_code(record.get("Country") or record.get("country"))
                    if code:
                        fallback.setdefault(isin, code)
        except (OSError, HTTPException, UnicodeError, csv.Error):
            continue

    for row in rows:
        isin = row.get("isin")
        if isin in risk_countries:
            row["country_code"] = risk_countries[isin][1]
            if row["country_code"]:
                row["country_basis"] = "Risikoland aus Fondspositionsliste"
            # Widersprüchliche gleichzeitige Risikoangaben bleiben unbekannt.
            if row["country_code"] is None:
                row["country"] = None
        else:
            row["country_code"] = country_code(row.get("country")) or fallback.get(isin)
            if row["country_code"]:
                row["country_basis"] = "Länderangabe aus Fondspositionsliste"

    missing = {row["isin"] for row in rows if row.get("isin") in identifiers
               and not row.get("country_code") and row["isin"] not in risk_countries}
    missing_by_fund = {}
    for row in rows:
        if row.get("isin") in missing:
            for fund in row.get("funds", ()):
                missing_by_fund.setdefault(fund["isin"], set()).add(row["isin"])
    classifications = {}
    for fund in funds:
        snapshot = fund.get("latest")
        needed = missing_by_fund.get(fund["isin"], set()) & missing
        if not needed or not snapshot or snapshot.get("format") != "xlsx":
            continue
        try:
            offset = 0
            while needed:
                page = call(f"/holdings/{fund['isin']}/positions?limit=500&offset={offset}&as_of={snapshot['as_of']}")
                for record in page["rows"]:
                    isin = record.get("isin") or record.get("ISIN")
                    code = country_code(record.get("countryOfRisk") or record.get("Country") or record.get("country"))
                    if isin in needed and code:
                        classifications[isin] = (code, "Länderangabe aus Fondspositionsliste")
                        needed.remove(isin)
                        missing.remove(isin)
                offset += len(page["rows"])
                if not page["rows"] or offset >= page["total"]:
                    break
        except (OSError, ValueError, KeyError):
            continue

    if missing:
        try:
            fundamentals = call("/fundamentals")
            for item in fundamentals.get("data", ()):
                isin = item.get("isin")
                if isin not in missing:
                    continue
                country = item.get("country_classification") or {}
                code = country_code(country.get("country_code"))
                basis = country.get("basis") or "Unternehmensland aus Fundamentaldaten"
                if not code:
                    for provider in item.get("providers", {}).values():
                        metrics = provider.get("metrics") or {}
                        if not isinstance(metrics, dict):
                            continue
                        general = metrics.get("General") or {}
                        if not isinstance(general, dict):
                            continue
                        code = country_code(general.get("CountryOfRisk") or general.get("CountryName")
                                            or metrics.get("CountryOfRisk") or metrics.get("Country"))
                        if code:
                            break
                if code:
                    classifications[isin] = (code, basis)
        except (OSError, ValueError):
            pass
    for row in rows:
        if not row.get("country_code") and row.get("isin") not in risk_countries:
            code, basis = classifications.get(row.get("isin"), (None, None))
            row["country_code"] = code
            row["country_basis"] = basis
