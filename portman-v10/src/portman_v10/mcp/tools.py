"""Lesewerkzeuge für KI-Assistenten: wählen Kernwerte aus und formatieren sie, rechnen aber nicht selbst.

Kontokennungen (IBAN, Depot-, Karten-, Kundennummern) werden nie ausgegeben; lange Ziffernfolgen in Kontonamen und
Buchungstexten werden ersetzt. Buchungstexte gibt es nur, wenn der Nutzer sie beim Start freigibt.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from http.client import HTTPException
from json import JSONDecodeError
import re
from typing import Any, Callable

from portman_v10.application.contracts import Search
from portman_v10.domain.rational import RationalAmount

MASK = "[Nummer entfernt]"
_NUMBERS = re.compile(r"\b(?P<isin>[A-Z]{2}[A-Z0-9]{9}\d)\b|\b[A-Za-z]{2}\d{2}(?:[ ]?[A-Za-z0-9]{4}){3,7}(?:[ ]?[A-Za-z0-9]{1,3})?\b|\d(?:[ /_-]?\d){5,}")
PAYMENTS = {"ertraege": "earnings", "dividenden": "dividends", "zinsen": "interest", "gebuehren": "fees", "steuern": "taxes"}
GRANULARITY = {"monat": "month", "quartal": "quarter", "jahr": "year"}
# X-Ray: Auswahl → Zusatzangaben, die der Kern dafür vom Datenserver holt (wie die Reiter der Gewichtung)
XRAY = {"unternehmen": {}, "sektor": {}, "branche": {"industry_groups": True}, "region": {"geography": True},
        "land": {"geography": True}, "groesse": {"market_caps": True}}
XRAY_ROWS, XRAY_MEMBERS = 25, 5  # Zeilen ohne Angabe bzw. größte Unternehmen je Gruppe
DIMENSIONS = {"asset": "wertpapier", "klasse": "anlageklasse", "depot": "depot", "waehrung": "kurswaehrung"}


def masked(text: str | None) -> str | None:
    return _NUMBERS.sub(lambda match: match["isin"] or MASK, text) if text else text  # eine ISIN ist öffentlich


def number(value, places: int = 2, factor: int = 1) -> str | None:
    """Kernwert als gerundeter Dezimaltext; None bleibt unbekannt."""
    if value is None:
        return None
    with localcontext() as context:
        context.prec = 60
        if isinstance(value, RationalAmount):
            exact = Decimal(value.numerator) / Decimal(value.denominator)
        elif value.text is None:
            return None
        else:
            exact = Decimal(value.text)
        return format((exact * factor).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP), "f")


def percent(value) -> str | None:
    return number(value, 2, 100)


def points(value) -> str | None:
    """Prozentangabe des Datenservers als gerundeter Dezimaltext; None bleibt unbekannt."""
    return None if value is None else number(RationalAmount.from_decimal(format(Decimal(str(value)), "f")))


def day(value: date | None) -> str | None:
    return value.isoformat() if value else None


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    text: str
    properties: dict[str, dict]
    call: Callable[..., Any]
    required: tuple[str, ...] = ()

    def description(self) -> dict:
        return {"name": self.name, "title": self.title, "description": self.text,
                "inputSchema": {"type": "object", "properties": self.properties, "required": list(self.required), "additionalProperties": False},
                "annotations": {"title": self.title, "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}}

    def run(self, arguments) -> Any:
        if not isinstance(arguments, dict):
            raise ValueError("arguments muss ein Objekt sein")
        if unknown := set(arguments) - set(self.properties):
            raise ValueError("Unbekannte Angabe: " + ", ".join(sorted(map(str, unknown))))
        values = {}
        for name, value in arguments.items():
            rule = self.properties[name]
            if value is None and name not in self.required:
                continue
            if rule["type"] == "integer":
                if type(value) is not int or not rule["minimum"] <= value <= rule["maximum"]:
                    raise ValueError(f"{name}: ganze Zahl von {rule['minimum']} bis {rule['maximum']} erwartet")
            elif not isinstance(value, str) or len(value) > 200:
                raise ValueError(f"{name}: Text bis 200 Zeichen erwartet")
            elif "enum" in rule and value not in rule["enum"]:
                raise ValueError(f"{name}: erlaubt sind {', '.join(rule['enum'])}")
            elif rule.get("format") == "date":
                try:
                    value = date.fromisoformat(value)
                except ValueError:
                    raise ValueError(f"{name}: Datum als JJJJ-MM-TT erwartet") from None
            values[name] = value
        if missing := [name for name in self.required if name not in values]:
            raise ValueError("Es fehlt: " + ", ".join(missing))
        return self.call(**values)


DATE = {"type": "string", "format": "date"}
AS_OF = {**DATE, "description": "Stichtag JJJJ-MM-TT; ohne Angabe heute"}
DEPOT = {"type": "string", "description": "Name des Depots (auch ein eindeutiger Teil); ohne Angabe alle Depots"}


class PortmanTools:
    def __init__(self, service, *, with_bookings: bool = False, today: Callable[[], date] = date.today):
        self.service, self.with_bookings, self.today = service, with_bookings, today

    def tools(self) -> tuple[Tool, ...]:
        limit = {"type": "integer", "minimum": 1, "maximum": 100, "description": "Höchstzahl der Zeilen, ohne Angabe 50"}
        tools = [
            Tool("vermoegen", "Vermögen und Konten", "Gesamtvermögen, Geldbestand und alle aktiven Konten und Depots je Bank mit ihrem Wert.",
                 {"stichtag": AS_OF}, self.wealth),
            Tool("depotbestand", "Depotbestand", "Offene Wertpapierpositionen je Depot: Stückzahl, Kurs, Kurswert, Kaufwert, Gewinn und Rendite. Kaufwert ist der Einstand "
                 "der heute gehaltenen Stücke, nicht das investierte Kapital aus rendite; der Gewinn ist daher nur der noch nicht realisierte.",
                 {"stichtag": AS_OF, "depot": DEPOT}, self.holdings),
            Tool("gewichtung", "Gewichtung", "Anteile am Kurswert in EUR je Wertpapier, Anlageklasse, Depot und Kurswährung.",
                 {"stichtag": AS_OF, "depot": DEPOT}, self.weighting),
            Tool("xray", "X-Ray der Fonds und ETFs",
                 "Zerlegt Fonds und ETFs in ihre Unternehmen und fasst sie mit Direktbeständen zusammen: Anteile am Depot je Unternehmen, "
                 "Sektor, Branche, Region, Land oder Unternehmensgröße. Kann beim ersten Aufruf dauern.",
                 {"stichtag": AS_OF, "depot": DEPOT,
                  "nach": {"type": "string", "enum": list(XRAY), "description": "Ohne Angabe: unternehmen"},
                  "hoechstens": {**limit, "description": f"Höchstzahl der Unternehmen bzw. Gruppen, ohne Angabe {XRAY_ROWS}"}}, self.xray),
            Tool("rendite", "Rendite der Depots", "TTWROR, interner Zinsfuß, Wertzuwachs und Rendite je Kalenderjahr. Kann beim ersten Aufruf dauern. Investiert sind Käufe und "
                 "Einlieferungen minus Verkaufserlöse und Auslieferungen seit Beginn, nicht der Kaufwert aus depotbestand; der Gewinn enthält "
                 "deshalb auch realisierte Kursgewinne, aber keine ausgeschütteten Erträge.",
                 {"stichtag": AS_OF, "depot": DEPOT}, self.returns),
            Tool("wertpapier_renditen", "Rendite je Wertpapier",
                 "TTWROR, interner Zinsfuß, Gewinn und Erträge je Wertpapier seit dem Kauf. Kann beim ersten Aufruf dauern.",
                 {"stichtag": AS_OF, "depot": DEPOT,
                  "auswahl": {"type": "string", "enum": ["gehalten", "verkauft", "alle"], "description": "Ohne Angabe: gehalten"}},
                 self.instrument_returns),
            Tool("zahlungen", "Erträge, Gebühren und Steuern", "Summen je Monat, Quartal oder Jahr und je Wertpapier oder Konto in EUR.",
                 {"art": {"type": "string", "enum": list(PAYMENTS)}, "von": {**DATE, "description": "Beginn JJJJ-MM-TT"},
                  "bis": {**DATE, "description": "Ende JJJJ-MM-TT; ohne Angabe heute"},
                  "raster": {"type": "string", "enum": list(GRANULARITY), "description": "Ohne Angabe: jahr"}, "depot": DEPOT},
                 self.payments, ("art", "von")),
            Tool("dividenden", "Dividenden und Vorschau", "Netto-Dividenden je Jahr und die Schätzung für das kommende Jahr je Monat und Wertpapier.",
                 {"depot": DEPOT}, self.dividends),
            Tool("verkaeufe", "Realisierte Gewinne", "Verkäufe eines Jahres mit Erlös, Einstand nach FIFO und Ergebnis.",
                 {"jahr": {"type": "integer", "minimum": 1990, "maximum": 2100}, "depot": DEPOT}, self.sales, ("jahr",)),
        ]
        if self.with_bookings:
            tools.append(Tool("buchungen_suchen", "Buchungen suchen", "Einzelne Buchungen nach Text und Zeitraum, neueste zuerst.",
                              {"text": {"type": "string", "description": "Suchtext, z. B. Gegenpartei"}, "von": DATE, "bis": DATE, "hoechstens": limit},
                              self.bookings))
        return tuple(tools)

    # Namen -------------------------------------------------------------------------------------------------------
    @staticmethod
    def _all(list_page) -> dict:
        found, cursor = [], None
        while True:
            page = list_page(cursor, 500)
            found.extend(page.items)
            cursor = page.next_cursor
            if cursor is None:
                return found

    def _accounts(self) -> dict:
        return {account.account_id: account for account in self._all(self.service.list_accounts)}

    def _instruments(self) -> dict:
        return {item.instrument_id: item for item in self._all(self.service.list_instruments)}

    @staticmethod
    def _account_name(accounts, account_id) -> str | None:
        account = accounts.get(account_id)
        return masked(account.name) if account else None

    @staticmethod
    def _security(instruments, instrument_id) -> dict:
        item = instruments.get(instrument_id)
        return {"wertpapier": item.name if item else None, "isin": item.isin if item else None}

    def _scope(self, depot: str | None) -> tuple[str, ...]:
        """Ein genannter, aber nicht eindeutiger Name ist ein Fehler: nie stillschweigend alle Depots auswerten."""
        if depot is None:
            return ()
        wanted = depot.strip().casefold()
        depots = [account for account in self._accounts().values() if account.kind == "position"]
        exact = [account for account in depots if wanted in (account.name.casefold(), masked(account.name).casefold())]
        found = exact or [account for account in depots if wanted and wanted in account.name.casefold()]
        if len(found) != 1:
            names = ", ".join(sorted(masked(account.name) for account in (found or depots)))
            raise ValueError(f"Depot {'nicht eindeutig' if found else 'nicht gefunden'}. Möglich: {names or 'keines'}")
        return (found[0].account_id,)

    # Werkzeuge ---------------------------------------------------------------------------------------------------
    def wealth(self, stichtag: date | None = None) -> dict:
        as_of = stichtag or self.today()
        report = self.service.get_wealth_by_institution(as_of)

        def totals(values):
            return [{"waehrung": item.currency, "betrag": number(item.amount), "vollstaendig": item.completeness == "complete"} for item in values]
        return {"stichtag": day(as_of), "gesamtvermoegen": totals(report.wealth), "geldbestand": totals(report.cash), "banken": [
            {"bank": bank.institution or None, "summe": totals(bank.totals), "konten": [
                {"name": masked(member.account.name), "art": member.account.subtype, "in_gesamtsumme": member.account.include_in_total,
                 "werte": [{"waehrung": value.currency, "betrag": number(value.amount)} for value in member.values]}
                for member in bank.accounts]} for bank in report.institutions]}

    def holdings(self, stichtag: date | None = None, depot: str | None = None) -> dict:
        as_of = stichtag or self.today()
        report = self.service.get_depot_holdings(as_of, self._scope(depot), include_history=False, include_closed=False, include_evidence=False)
        accounts, instruments = self._accounts(), self._instruments()
        rows = []
        for item in report.items:
            value = item.valuation
            rows.append({"depot": self._account_name(accounts, item.account_id), **self._security(instruments, item.instrument_id),
                         "art": instruments[item.instrument_id].asset_type if item.instrument_id in instruments else None,
                         "stueck": number(item.current_quantity, 6),
                         "kurs": number(value.price, 4) if value else None, "kurs_waehrung": value.price_currency if value else None,
                         "kurs_datum": day(value.price_date) if value else None, "waehrung": value.currency if value else None,
                         "kurswert": number(value.market_value) if value else None, "kaufwert": number(value.purchase_value) if value else None,
                         "gewinn": number(value.gain_loss) if value else None, "rendite_prozent": percent(value.return_ratio) if value else None,
                         # V10-482: diese Stücke zählen in Kaufwert, Gewinn und Rendite nicht mit, im Kurswert schon.
                         "stueck_ohne_kaufpreis": number(value.uncovered_quantity, 6) if value and value.uncovered_quantity is not None else None})
        return {"stichtag": day(as_of), "positionen": rows}

    def weighting(self, stichtag: date | None = None, depot: str | None = None) -> dict:
        as_of = stichtag or self.today()
        report = self.service.get_portfolio_weighting(as_of, self._scope(depot))
        accounts, instruments = self._accounts(), self._instruments()

        def label(dimension, key):
            if dimension == "asset":
                return self._security(instruments, key)
            return {"gruppe": self._account_name(accounts, key) if dimension == "depot" else key}
        return {"stichtag": day(as_of), "waehrung": report.currency, "gewichtungen": {
            DIMENSIONS[item.key]: {"summe": number(item.total), "ohne_kurswert": len(item.unvalued_instrument_ids), "gruppen": [
                {**label(item.key, group.key), "betrag": number(group.amount), "anteil_prozent": percent(group.ratio)} for group in item.groups]}
            for item in report.dimensions}}

    def xray(self, stichtag: date | None = None, depot: str | None = None, nach: str = "unternehmen", hoechstens: int = XRAY_ROWS) -> dict:
        """Dieselbe Durchschau wie der Schalter X-Ray der Gewichtung; hier werden nur Zeilen ausgewählt und benannt."""
        from portman_v10.application.company_size_analysis import size_groups
        from portman_v10.application.region_analysis import country_groups, region_groups
        from portman_v10.application.sector_analysis import row_ratio, sector_groups

        as_of, scope = stichtag or self.today(), self._scope(depot)
        weighting = self.service.get_portfolio_weighting(as_of, scope)
        holdings = self.service.get_depot_holdings(as_of, scope, include_history=False, include_closed=False, include_combined=True,
                                                   include_costs=False, include_evidence=False)
        options = {**XRAY[nach], **({"market_cap_as_of": as_of} if nach == "groesse" else {})}
        try:
            result = self.service.get_xray_positions(weighting, holdings, self._instruments(), all_positions=True, holdings_as_of=as_of, **options)
        except (OSError, HTTPException, JSONDecodeError):  # ohne Adresse und Einzelheiten
            raise ValueError("Der Datenserver ist nicht erreichbar oder antwortet unerwartet; X-Ray ist gerade nicht verfügbar.") from None
        answer = {"stichtag": day(as_of), "nach": nach, "fondslisten_stand": result.get("data_as_of"), "nicht_aufgeloeste_fonds": [
            {"fonds": fund["name"], "anteil_prozent": points(fund["weight_pct"])} for fund in result.get("unresolved_funds", ()) if fund["weight_pct"] > 0]}
        if nach == "unternehmen":
            rows = sorted(((row_ratio(row), row) for row in result["rows"]), key=lambda item: item[0], reverse=True)
            rows = [(ratio, row) for ratio, row in rows if ratio.numerator > 0]
            return {**answer, "anzahl": len(rows), "unternehmen": [
                {"name": row["name"], "isin": row.get("isin"), "anteil_prozent": percent(ratio),
                 "direkt_prozent": points((row.get("direct_holding") or {"contribution_pct": 0}).get("contribution_pct")),
                 "ueber_fonds": [{"fonds": fund["name"], "anteil_prozent": points(fund.get("contribution_pct")), "stand": fund.get("as_of")}
                                 for fund in row.get("funds", ()) if fund.get("allocation_pct", 0) > 0]} for ratio, row in rows[:hoechstens]]}
        groups = (size_groups(result["rows"], as_of) if nach == "groesse" else region_groups(result["rows"]) if nach == "region"
                  else country_groups(result["rows"]) if nach == "land"
                  else sector_groups(result["rows"], dimension="industry" if nach == "branche" else "sector"))

        def details(group):
            if nach == "region":
                return {"laender": [{"land": item.name, "anteil_prozent": percent(item.ratio)} for item in group.countries]}
            return {"anzahl": len(group.positions), "groesste": [{"name": item.name, "isin": item.isin, "anteil_prozent": percent(item.ratio)}
                                                                 for item in group.positions[:XRAY_MEMBERS]]}
        return {**answer, "anzahl": len(groups), "gruppen": [
            {"gruppe": group.name, "anteil_prozent": percent(group.ratio), **details(group)} for group in groups[:hoechstens]]}

    def returns(self, stichtag: date | None = None, depot: str | None = None) -> dict:
        as_of = stichtag or self.today()
        report = self.service.get_dashboard_returns(as_of, self._scope(depot))
        capital, metrics = report.capital, report.metrics
        return {"stichtag": day(as_of), "waehrung": report.currency,
                "kapital": capital and {"depotwert": number(capital.value), "investiert": number(capital.invested), "gewinn": number(capital.gain),
                                        "gewinn_prozent": percent(capital.gain_ratio)},
                "kennzahlen": metrics and {"von": day(metrics.since), "bis": day(metrics.until), "wertzuwachs": number(metrics.gain),
                                           "ttwror_prozent": percent(metrics.ttwr), "ttwror_pro_jahr_prozent": percent(metrics.ttwr_annual),
                                           "izf_pro_jahr_prozent": percent(metrics.irr)},
                "jahre": [{"jahr": item.year, "ttwror_prozent": percent(item.ttwr), "stand": item.ttwr_status, "wertzuwachs": number(item.change)}
                          for item in (metrics.years if metrics else ())]}

    def instrument_returns(self, stichtag: date | None = None, depot: str | None = None, auswahl: str = "gehalten") -> dict:
        as_of = stichtag or self.today()
        report = self.service.get_instrument_returns(as_of, self._scope(depot))
        instruments = self._instruments()
        rows = [{**self._security(instruments, item.instrument_ids[-1]), "gehalten": item.held, "seit_erstem_kauf": item.complete,
                 "von": day(item.since), "bis": day(item.until), "ttwror_prozent": percent(item.ttwror),
                 "izf_pro_jahr_prozent": percent(item.irr), "gewinn": number(item.gain), "ertraege": number(item.earnings)}
                for item in report.lines if auswahl == "alle" or item.held == (auswahl == "gehalten")]
        return {"stichtag": day(as_of), "waehrung": "EUR", "wertpapiere": rows}

    def payments(self, art: str, von: date, bis: date | None = None, raster: str = "jahr", depot: str | None = None) -> dict:
        until = bis or self.today()
        if von > until:
            raise ValueError("von darf nicht nach bis liegen")
        report = self.service.get_payments(von, until, PAYMENTS[art], GRANULARITY[raster], self._scope(depot))
        accounts, instruments = self._accounts(), self._instruments()
        return {"art": art, "von": day(von), "bis": day(until), "waehrung": report.currency, "summe": number(report.total),
                "vollstaendig": report.total_completeness == "complete",
                "perioden": [{"periode": period, "betrag": number(total), "vollstaendig": state == "complete"}
                             for period, total, state in zip(report.periods, report.period_totals, report.period_completeness)],
                "zeilen": [{**self._security(instruments, row.instrument_id), "konto": self._account_name(accounts, row.account_id),
                            "summe": number(row.total), "vollstaendig": row.total_completeness == "complete"} for row in report.rows]}

    def dividends(self, depot: str | None = None) -> dict:
        report = self.service.get_dividend_calendar(self.today(), self._scope(depot))
        instruments = self._instruments()

        def year(item):
            return {"jahr": item.year, "summe": number(item.total), "vollstaendig": item.completeness == "complete"}
        return {"waehrung": report.currency, "netto": report.net, "jahre": [year(item) for item in report.years],
                "schaetzung": {**year(report.forecast), "monate": [number(value) for value in report.forecast.months], "wertpapiere": [
                    {**self._security(instruments, line.instrument_id), "schaetzung": number(line.estimate)} for line in report.forecast_lines]}}

    def sales(self, jahr: int, depot: str | None = None) -> dict:
        report = self.service.get_realized_gains(jahr, self._scope(depot))
        accounts, instruments = self._accounts(), self._instruments()
        return {"jahr": jahr, "summen": [{"waehrung": item.currency, "erloes": number(item.proceeds), "einstand": number(item.cost),
                                          "ergebnis": number(item.result), "nicht_enthaltene_verkaeufe": item.excluded_count} for item in report.totals],
                "verkaeufe": [{"datum": day(item.sale_date), "depot": self._account_name(accounts, item.account_id),
                               **self._security(instruments, item.instrument_id), "stueck": number(item.quantity, 6), "waehrung": item.currency,
                               "erloes": number(item.proceeds), "einstand": number(item.cost), "ergebnis": number(item.result), "stand": item.status}
                              for item in report.items]}

    def bookings(self, text: str = "", von: date | None = None, bis: date | None = None, hoechstens: int = 50) -> dict:
        page = self.service.search_transactions(Search(text=text, date_from=von, date_to=bis, limit=hoechstens))
        accounts, instruments = self._accounts(), self._instruments()
        return {"treffer_insgesamt": page.total_count, "buchungen": [
            {"datum": day(item.booking_date), "konten": [self._account_name(accounts, key) for key in item.account_ids],
             "text": masked(item.description), "gegenpartei": masked(item.counterparty), "verwendungszweck": masked(item.purpose),
             "wertpapiere": [self._security(instruments, key)["wertpapier"] for key in item.instrument_ids],
             "betrag": number(item.amount), "waehrung": item.currency, "kategorie": item.category_name} for item in page.items]}
