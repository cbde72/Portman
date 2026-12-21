"""Ergänzt wenige hoch gewichtete fehlende ISIN-Zuordnungen aus öffentlichen Termsheets."""
import argparse
import io
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from collect_industry_classifications import fetch, table, GICS_SOURCE


def enrich(path, base, count):
    import pandas as pd
    document = json.loads(path.read_text(encoding="utf-8"))
    classifications = document["data"]
    hierarchy = table(GICS_SOURCE, {"Industry Group", "Industry Group.1"})
    labels = {str(r["Industry Group"]): str(r["Industry Group.1"]) for r in hierarchy.to_dict("records")}
    def get(endpoint):
        return json.loads(fetch(base + endpoint))
    catalog = get("/holdings")
    depot = get("/depotstand")["rows"]
    total = sum(row["market_value"] for row in depot)
    allocations = {row["isin"]: row["market_value"] / total * 100 for row in depot if row.get("isin")}
    params = [("portfolio", "1"), ("limit", "500")]
    params += [("allocation", f"{fund['isin']}:{allocations.get(fund['isin'], 0)}")
               for fund in catalog["data"] if fund.get("latest")]
    rows = get("/holdings/combined?" + urlencode(params))["rows"]
    missing = [row for row in rows if row.get("isin") and row["isin"] not in classifications
               and row["total_weight_pct"] > 0 and row["isin"] not in {"DE000A0S9GB0", "XC000A2YY6Q6"}
               and not str(row.get("asset_class") or "").lower().startswith(("rohstoff", "cash"))]
    for row in missing[:count]:
        isin = row["isin"]
        if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", isin):
            continue
        source = f"https://www.ayondo.com/en/isin-termsheet/{isin}"
        try:
            tables = pd.read_html(io.BytesIO(fetch(source)))
            # Die öffentlich einsehbare Wertpapierübersicht enthält ISIN und
            # 8-stelligen GICS-Code in derselben Tabelle.
            for t in tables:
                if t.shape[1] < 3:
                    continue
                actual_isin = t[t.iloc[:, 1].astype(str).str.startswith("ISIN  INTERNATIONAL", na=False)]
                gics = t[t.iloc[:, 1].astype(str).str.startswith("GICS  Global Industry", na=False)]
                if actual_isin.empty or gics.empty or str(actual_isin.iloc[0, 2]) != isin:
                    continue
                code = str(gics.iloc[0, 2]).split(".")[0]
                if re.fullmatch(r"\d{8}", code) and code[:4] in labels:
                    classifications[isin] = {"industry_group_code": code[:4], "industry_group": labels[code[:4]],
                                             "classification_system": "GICS (öffentliches Wertpapier-Termsheet)",
                                             "source": source, "as_of": datetime.now(timezone.utc).date().isoformat(),
                                             "subindustry_code": code, "name": row["name"]}
                    print(isin, labels[code[:4]], flush=True)
                    break
        except (OSError, ValueError):
            pass
        time.sleep(1)
    document["as_of"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Zuordnungen insgesamt:", len(classifications), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--api-url", default="http://192.168.22.81:8765/api/v1")
    parser.add_argument("--count", type=int, default=25)
    args = parser.parse_args()
    enrich(args.path, args.api_url, args.count)
