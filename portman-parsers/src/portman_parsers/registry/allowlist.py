"""Explicit parser allowlist; variants are registered without filesystem discovery."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class HandlerMetadata:
    handler_id: str
    document_type: str
    implemented: bool = False
    readiness: str = ""

    def __post_init__(self) -> None:
        value = self.readiness or ("IMPLEMENTED" if self.implemented else "METADATA_ONLY")
        if value not in {"IMPLEMENTED", "PARTIAL", "METADATA_ONLY", "DISABLED"}:
            raise ValueError(f"invalid handler readiness: {value}")
        if value == "IMPLEMENTED" and not self.implemented:
            raise ValueError("implemented handlers must be marked implemented")
        object.__setattr__(self, "readiness", value)


@dataclass(frozen=True, slots=True)
class PluginMetadata:
    plugin_id: str
    group: str
    version: str
    handlers: tuple[HandlerMetadata, ...]


def _handlers(*items: tuple[str, str]) -> tuple[HandlerMetadata, ...]:
    return tuple(HandlerMetadata(*item) for item in items)


APPROVED_PLUGINS: tuple[PluginMetadata, ...] = (
    PluginMetadata("user.comdirect-ertraege", "comdirect", "2.4", (
        HandlerMetadata("fondsfusion_information", "comdirect Fondsfusion", True, "PARTIAL"),
        HandlerMetadata("ausfuehrungsbestaetigung_information", "comdirect Ausführungsbestätigung", True, "PARTIAL"),
        HandlerMetadata("verwahrentgelt_information", "comdirect Verwahrentgelt Xetra Gold", True, "PARTIAL"),
        HandlerMetadata("hauptversammlung", "comdirect Hauptversammlungseinladung", True),
        HandlerMetadata("jahressteuerbescheinigung", "comdirect Jahressteuerbescheinigung", True, "IMPLEMENTED"),
        HandlerMetadata("dividendengutschrift", "comdirect Dividendengutschrift", True),
        HandlerMetadata("ertragsgutschrift", "comdirect Ertragsgutschrift", True),
        HandlerMetadata("einloesung", "comdirect Einlösung", True),
        HandlerMetadata("kosteninformation_mifid_ii", "comdirect MiFID-II-Kosteninformation", True),
        HandlerMetadata("kostenreport_jahr", "comdirect Kosteninformation Jahresreport (MiFID II ex post)", True),
        HandlerMetadata("ertragsthesaurierung", "comdirect Ertragsthesaurierung (Gutschrift fälliger Wertpapier-Erträge)", True),
        HandlerMetadata("depotausgang", "comdirect Depotausgang (Übertrag an andere Bank)", True),
        HandlerMetadata("investment_ausschuettung", "comdirect Investment-Ausschüttung", True),
        HandlerMetadata("dividende_steuer_inland", "comdirect inländische Dividendensteuer", True),
        HandlerMetadata("vorabpauschale", "comdirect Vorabpauschale", True),
        HandlerMetadata("verkauf_investmentfonds_steuer", "comdirect Steuermitteilung Verkauf/fiktiver Verkauf Investmentfonds", True),
        HandlerMetadata("einloesung_steuer", "comdirect Steuermitteilung Einlösung", True),
        HandlerMetadata("freistellungsauftrag_aenderung", "comdirect Steuermitteilung Änderung Freistellungsauftrag", True),
        HandlerMetadata("geschaeftsvorgang_steuer", "comdirect Steuermitteilung Geschäftsvorgang (Neuabrechnung)", True),
        HandlerMetadata("steuerkorrektur", "comdirect Steuermitteilung Korrektur Vorjahr (Differenz Bemessungsgrundlage)", True),
        HandlerMetadata("wertpapierkauf", "comdirect Wertpapierkauf", True),
        HandlerMetadata("wertpapierverkauf", "comdirect Wertpapierverkauf", True),
    )),
    PluginMetadata("comdirect.finanzreport", "comdirect", "3.2", (
        HandlerMetadata("finanzreport", "comdirect Finanzreport", True),
        HandlerMetadata("depotuebersicht", "comdirect Depotübersicht (CSV)", True),
    )),
    PluginMetadata("portfolio-performance.comdirect", "comdirect", "pp-c08d5053.1", (
        HandlerMetadata("dividendengutschrift", "PP comdirect Dividendengutschrift", True),
        HandlerMetadata("ertragsgutschrift", "PP comdirect Ertragsgutschrift", True),
        HandlerMetadata("einloesung", "PP comdirect Einlösung", True),
        HandlerMetadata("investment_ausschuettung", "PP comdirect Investment-Ausschüttung", True),
        HandlerMetadata("dividende_steuer_inland", "PP comdirect Dividendensteuer", True),
        HandlerMetadata("vorabpauschale", "PP comdirect Vorabpauschale", True),
        HandlerMetadata("wertpapierkauf", "PP comdirect Wertpapierkauf", True),
        HandlerMetadata("wertpapierverkauf", "PP comdirect Wertpapierverkauf", True),
        HandlerMetadata("finanzreport", "PP comdirect Finanzreport", True),
    )),
    PluginMetadata("baader.pdf", "Baader", "2.8", (
        HandlerMetadata("ex_ante_kosteninformation", "Baader Ex-ante-Kosteninformation", True),
        HandlerMetadata("zinsinformation", "Baader Zinsinformation", True),
        HandlerMetadata("hauptversammlung", "Baader Hauptversammlung", True),
        HandlerMetadata("agb_information", "Baader Geschäftsbedingungen", True),
        HandlerMetadata("kapitalmassnahme_information", "Baader Kapitalmaßnahmeninformation", True, "PARTIAL"),
        HandlerMetadata("servicebestaetigung", "Baader Servicebestätigung", True),
        HandlerMetadata("wertpapier_avis", "Baader Wertpapier-Avis / Übernahmeangebot", True, "PARTIAL"),
        HandlerMetadata("rechnungsabschluss_information", "Baader Rechnungsabschluss / Zinsstaffel", True, "PARTIAL"),
    ) + tuple(
        HandlerMetadata(handler, label, True) for handler, label in (
            ("quartalsaufstellung", "Baader Quartalsaufstellung"),
            ("jahresdepotauszug", "Baader Jahresdepotauszug"),
            ("dividende", "Baader Dividendenabrechnung"),
            ("vorabpauschale", "Baader Vorabpauschale"),
            ("depotuebertrag", "Baader Depotein-/auslieferung"),
            ("wertpapierabrechnung", "Baader Wertpapierabrechnung"),
            ("tageskontoauszug", "Baader Tageskontoauszug"),
            ("periodenkontoauszug", "Baader Perioden-Kontoauszug"),
            ("kapitalmassnahme", "Baader Buchungsanzeige Kapitalmaßnahme"),
            ("steuerausgleich", "Baader Steuerausgleichsrechnung"),
            ("zero_depotuebersicht", "finanzen.net zero Depotübersicht (CSV)"),
            ("kryptoabrechnung", "Baader Kryptoabrechnung (Kauf)"),
            ("ertraegnisaufstellung", "Baader Erträgnisaufstellung (Summennachweis)"),
            ("steuerbescheinigung", "Baader Jahressteuerbescheinigung"),
        )
    )),
    PluginMetadata("user.ing-wertpapiere", "ING", "2.4", (
        HandlerMetadata("orderbestaetigung_information", "ING Orderbestätigung", True),
        HandlerMetadata("kapitalmassnahme_information", "ING Kapitalmaßnahmeninformation", True),
        HandlerMetadata("kundeninformation", "ING Kundeninformation", True),
        HandlerMetadata("bargeld_aktivierung", "ING Bargeld Aktivierungsmitteilung", True),
        HandlerMetadata("entgeltaufstellung_information", "ING Entgeltaufstellung Girokonto", True, "PARTIAL"),
        HandlerMetadata("order_loeschung_information", "ING Order-Löschungsmitteilung", True),
        HandlerMetadata("verlustverrechnung_zusatzbeleg", "ING Verlustverrechnung Zusatzbeleg", True),
        HandlerMetadata("hauptversammlungsmitteilung", "ING Hauptversammlungsmitteilung", True),
        HandlerMetadata("dividendengutschrift", "ING Dividendengutschrift", True),
        HandlerMetadata("kauf", "ING Wertpapierkauf", True),
        HandlerMetadata("verkauf", "ING Wertpapierverkauf", True),
        HandlerMetadata("vorabpauschale", "ING Vorabpauschale", True),
        HandlerMetadata("steuerverrechnung", "ING Steuerverrechnung", True),
        HandlerMetadata("kostenaufstellung", "ING Kostenaufstellung (MiFID II ex post)", True),
        HandlerMetadata("jahresdepotauszug", "ING Jahresdepotauszug", True),
        HandlerMetadata("girokontoauszug", "ING Girokontoauszug", True),
        HandlerMetadata("depotuebersicht", "ING Depotübersicht (CSV)", True),
        HandlerMetadata("bestandsveraenderung", "ING Bestandsveränderung (Übertrag, Umtausch, Wertpapier Eingang/Ausgang)", True),
    )),
    PluginMetadata("user.deka-quartalsbericht", "Deka", "1.7", (
        HandlerMetadata("depottagesauszug_information", "Deka Depot-Tagesauszug", True, "PARTIAL"),
        HandlerMetadata("marktinformation", "Deka Marktinformation", True),
        HandlerMetadata("kundeninformation", "Deka Kundeninformation", True),
        HandlerMetadata("vertragsbedingungen", "Deka Vertragsbedingungen", True),
        HandlerMetadata("agb_information", "Deka Änderung der Geschäftsbedingungen / Preisverzeichnis", True),
        HandlerMetadata("quartalsbericht", "Deka Quartalsbericht/Jahresdepotauszug", True),
        HandlerMetadata("steuerbescheinigung", "Deka Jahressteuerbescheinigung", True),
        # D5: Depot-Tagesauszug mit Ertragsausschüttung / Kauf aus Ertrag (Einzelabrechnung je Unterdepot).
        HandlerMetadata("ertragsabrechnung", "Deka Ertragsabrechnung (Depot-Tagesauszug)", True),
    )),
    PluginMetadata("fnz.finvesto", "FNZ / Finvesto", "2.10", (
        HandlerMetadata("depotinformationen", "FNZ Ausführliche Depotinformationen", True, "PARTIAL"),
        HandlerMetadata("fondsmitteilung", "FNZ Fondsmitteilung", True),
        HandlerMetadata("kundeninformation", "FNZ Kundeninformation", True),
        HandlerMetadata("agb_information", "FNZ Geschäftsbedingungen", True),
        HandlerMetadata("depotbestand_information", "FNZ Depotbestand (Bestandsübersicht)", True, "PARTIAL"),
        HandlerMetadata("kosteninformation_aggregiert", "FNZ Individuelle Kosteninformation (Ex-post aggregiert)", True, "PARTIAL"),
        HandlerMetadata("ertraegnisaufstellung_information", "FNZ Erträgnisaufstellung", True, "PARTIAL"),
        HandlerMetadata("ertraegnisaufstellung", "FNZ Erträgnisaufstellung (steuerrelevante Umsätze)", True),
        HandlerMetadata("umsatzabrechnung", "FNZ Umsatzabrechnung", True),
        HandlerMetadata("depotauszug", "FNZ Depotauszug", True),
        HandlerMetadata("kontoauszug", "finvesto Konto flex Kontoauszug", True),
        HandlerMetadata("vorabpauschale", "FNZ Vorabpauschale je Depotposition", True),
        HandlerMetadata("steuerbescheinigung", "FNZ Jahressteuerbescheinigung", True),
    )),
    PluginMetadata("renault.kontoauszug", "Renault", "2.5", (
        HandlerMetadata("umsatzuebersicht", "Renault Umsatzübersicht", True, "PARTIAL"),
        HandlerMetadata("kontoauszug", "Renault Kontoauszug", True),
        HandlerMetadata("zinsmitteilung", "Renault Zinsmitteilung", True),
        HandlerMetadata("steuerbescheinigung", "Renault Jahressteuerbescheinigung", True),
    ) + _handlers(
        ("freistellungsauftrag", "Renault Freistellungsauftrag"),
        ("archiv", "Renault Archivdokument"),
    )),
    PluginMetadata("chase.kontoauszug", "Chase", "1.0", (
        HandlerMetadata("kontoauszug", "Chase Kontoauszug", True),
    )),
    # 0.68.0: Miles & More Kreditkarte (Deutsche Bank) – monatliche Umsatzabrechnung des Kartenkontos.
    PluginMetadata("miles-and-more.kreditkarte", "Miles & More", "1.0", (
        HandlerMetadata("umsatzabrechnung", "Miles & More Kreditkarten-Umsatzabrechnung", True),
    )),
    PluginMetadata("user.bank-of-scotland-kontoauszug", "Bank of Scotland", "1.3", (
        HandlerMetadata("festgeldanlage_information", "Bank of Scotland Festgeldanlage", True, "PARTIAL"),
        HandlerMetadata("festgeldschliessung_information", "Bank of Scotland Festgeldschließung", True, "PARTIAL"),
        HandlerMetadata("zinsinformation", "Bank of Scotland Zinsinformation", True),
        HandlerMetadata("bereitstellungsmitteilung", "Bank of Scotland Bereitstellungsmitteilung", True),
        HandlerMetadata("steuerbescheinigung_information", "Bank of Scotland Steuerbescheinigung", True),
        HandlerMetadata("einlagensicherung_information", "Bank of Scotland Einlagensicherungsinformation", True),
        HandlerMetadata("kundeninformation", "Bank of Scotland Kundeninformation", True),
        HandlerMetadata("kontoauszug", "Bank of Scotland Kontoauszug", True),
    )),
    PluginMetadata("user.pbb-direkt", "pbb direkt", "1.3", (
        HandlerMetadata("festgeldbestaetigung_information", "pbb direkt Festgeldbestätigung", True, "PARTIAL"),
        HandlerMetadata("kontoauszug", "pbb direkt Kontoauszug", True),
        HandlerMetadata("rechnungsabschluss", "pbb direkt Konto-Rechnungsabschluss", True),
        HandlerMetadata("steuerreport", "pbb direkt Steuerreport", True),
        HandlerMetadata("steuerbescheinigung", "pbb direkt Steuerbescheinigung", True),
        HandlerMetadata("steueroptimierung", "pbb direkt Steueroptimierung zum Jahresende", True),
        HandlerMetadata("archiv", "pbb direkt Informationsdokument", True),
    )),
    PluginMetadata("generic.kontoauszug", "Generischer Dokument-Fallback", "1.0", _handlers(
        ("generic", "Generisches prüfpflichtiges Dokument"),
    )),
)

BLOCKED_MODULES = frozenset({"pbb_direkt", "baader_krypto"})


def validate_allowlist() -> None:
    ids = [plugin.plugin_id for plugin in APPROVED_PLUGINS]
    if len(ids) != len(set(ids)):
        raise RuntimeError("duplicate plugin id in allowlist")
    # 4.70: + Baader-Kryptoabrechnung (Kauf); 4.76: + Chase Kontoauszug; B6: + Baader-Erträgnisaufstellung; F3: + FNZ-Steuerbescheinigung; D2: + Deka-Steuerbescheinigung; + Baader-Steuerbescheinigung; D5: + Deka-Ertragsabrechnung; 0.68.0: + Miles & More Umsatzabrechnung
    if sum(len(plugin.handlers) for plugin in APPROVED_PLUGINS) != 118:
        raise RuntimeError("allowlist must contain exactly 118 handlers")
    if {plugin.group for plugin in APPROVED_PLUGINS} != {
        "comdirect", "Baader", "ING", "Deka", "FNZ / Finvesto", "Renault",
        "Bank of Scotland", "pbb direkt", "Chase", "Miles & More", "Generischer Dokument-Fallback",
    }:
        raise RuntimeError("allowlist must contain exactly the approved groups")


validate_allowlist()
