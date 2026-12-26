"""Client für die lokal bereitgestellten ISIN-Factsheet-Endpunkte."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from http.client import HTTPException
from urllib.request import urlopen


def load_factsheet(isin: str) -> dict:
    base = os.environ.get("PORTMAN_V10_FACTSHEET_API_URL", "http://gotify:8765").rstrip("/")
    result = {"isin": isin, "ter_text": None, "ter_percent_decimal": None, "distribution_text": None,
              "distribution_kind": None, "as_of": None, "source": None, "fetched_at": datetime.now().astimezone().isoformat(), "http_status": 200}
    for key, endpoint, field in (("ter", "ter", "ter_text"), ("distribution", "distribution", "distribution_text")):
        try:
            with urlopen(f"{base}/api/v1/factsheets/{quote(isin, safe='')}/{endpoint}", timeout=4) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict):
                raise RuntimeError(f"Factsheet-API liefert für {endpoint} kein JSON-Objekt")
            value = payload.get(endpoint)
            result[field] = str(value).strip() if value is not None else None
            result["as_of"] = result["as_of"] or payload.get("as_of")
            result["source"] = result["source"] or payload.get("source")
        except HTTPError as error:
            result["http_status"] = error.code
            if error.code != 404:
                raise RuntimeError(f"Factsheet-API antwortet mit HTTP {error.code}") from error
        except (URLError, OSError, HTTPException, json.JSONDecodeError, UnicodeDecodeError) as error:
            raise RuntimeError(f"Factsheet-API nicht erreichbar oder ungültige Antwort: {error}") from error
    ter = result["ter_text"]
    if ter:
        match = re.search(r"\d+(?:[.,]\d+)?", ter)
        if match:
            try:
                number = Decimal(match.group().replace(",", "."))
                if number <= 100:
                    result["ter_percent_decimal"] = format(number.normalize(), "f")
            except InvalidOperation:
                pass
    distribution = (result["distribution_text"] or "").casefold()
    if "thesaur" in distribution:
        result["distribution_kind"] = "T"
    elif "ausschütt" in distribution or "ausschuett" in distribution:
        result["distribution_kind"] = "A"
    else:
        result["distribution_kind"] = "unbekannt"
    return result
