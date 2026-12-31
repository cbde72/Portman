"""Independent comdirect handlers; no V09 compatibility layer."""
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from itertools import product
import re
from portman_parsers.api import (
    Account, AccountBalance, AccountFunction, AccountSection, AccountType, AdvanceTaxCalculation, AdvanceTaxCarryforward,
    CashMovement, CashMovementType, CashStatus, CostEvent, CostInformationType, Depot, DepotAccountLink, ExchangeRate,
    DepotPosition, DepotSnapshot, DepotType, SnapshotCompleteness, Detection, Evidence, FeeEffect, FeeEvent, FieldValue,
    FinancialEvent, Issue, IssueNature, IssueSeverity, MissingValue, ParsedDocument, ReviewStatus,
    ReversalDetails, SecurityMovement, SecurityTrade, SecurityTransferDetails, TransferDirection, TaxApprovalStatus, TaxComponent, TaxEvent, TaxYearState, LossOffsetPot, LossOffsetPotState, LossOffsetSource, LossOffsetStatement, LossOffsetTax,
    CostCategory, CostReport, CostReportLine, CostReportPosition,
)
from portman_parsers.registry.allowlist import APPROVED_PLUGINS
from portman_parsers.utilities import stable_id
from portman_parsers.plugins import comdirect_depot_csv

A=r"\d[\d.]*,\d+"; D=r"\d{2}\.\d{2}\.\d{4}"
TITLES=(("kostenreport_jahr",r"Kosteninformation\s+zum\s+Wertpapiergesch\S*\s+Jahresreport.*?Gesamtkosten\s+auf\s+Einzelproduktebene"),("kosteninformation_mifid_ii",r"Kosteninformation\s+zum\s+Wertpapiergesch"),("ertragsthesaurierung",r"Gutschrift\s+f.lliger\s+Wertpapier-Ertr.ge.*?Ertragsthesaurierung"),("depotausgang",r"Nachstehende\s+Werte\s+haben\s+wir\s+Ihrem\s+Depot\s+entnommen"),("verkauf_investmentfonds_steuer",r"Steuerliche\s*Behandlung:\s*(?:Storno\s*-\s*)?(?:Fiktiver\s+)?Verkauf\b"),("einloesung_steuer",r"Steuerliche\s*Behandlung:\s*(?:Storno\s*-\s*)?Einl[öo]sung\b"),("freistellungsauftrag_aenderung",r"Steuerliche\s*Behandlung:\s*(?:Storno\s*-\s*)?(?:Ä|Ae|A)nderung\s+Freistellungsauftrag"),("geschaeftsvorgang_steuer",r"Steuerliche\s*Behandlung:\s*(?:Storno\s*-\s*)?Gesch(?:ä|ae|.)ftsvorgang\s+Nr\."),("steuerkorrektur",r"Ermittelte\s+Differenz\s+Steuerbemessungsgrundlage"),("vorabpauschale",r"Steuerliche\s+Behandlung:\s*Vorabpauschale"),("investment_ausschuettung",r"Steuerliche\s*Behandlung:.*Investment-Aussch"),("dividende_steuer_inland",r"Steuerliche\s*Behandlung:.*Dividende"),("dividendengutschrift",r"Abrechnung\s*Dividendengutschrift"),("ertragsgutschrift",r"Abrechnung\s*Ertragsgutschrift"),("einloesung",r"Abrechnung\s*Einl[öo]sung"),("wertpapierkauf",r"Wertpapierkauf"),("wertpapierverkauf",r"Wertpapierverkauf|Verkauf\s+der\s+Spitze\s+resultierend\s+aus\s+FUSION"))
ISIN=re.compile(r"\b[A-Z]{2}[A-Z0-9]{9}\d\b"); IBAN=re.compile(r"DE(?:\s*\d){20}"); DEPOT=re.compile(r"Depot(?:nummer|nr\.)\s*:?\s*(\d+(?:\s+\d+)?)",re.I)
# comdirect klebt Kennungen und Namen ohne Trennzeichen aneinander, z. B.
# "A0H074iSh.DJ ..." oder "DE0007164600Inhaber-Aktien".  Deshalb werden
# Kandidaten ohne nachlaufende Wortgrenze gesucht und anschließend validiert.
ISIN_CANDIDATE=re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")
WKN_CANDIDATE=re.compile(r"(?<![A-Z0-9])[A-Z0-9]{6}")
IDENTITY_HEADER=re.compile(r"Wertpapier\s*-?\s*Bezeichnung.*?(?:WKN|WPKNR)\s*/\s*ISIN",re.I)
IDENTITY_ROW_STOP=re.compile(r"^(?:Emissionsland|zahlbar|Abrechnung|Bruttobetrag|Zu\s+Ihren|Verrechnung|Information|Ihre\s+comdirect|Gesch(?:ä|ae)ftstag|Schlusstag|Ausf(?:ü|ue)hrungstag|Ausf(?:ü|ue)hrung|Depot|IBAN|Valuta|Kurs|Kurswert|Provision|Steuer|Referenz|F(?:ä|ae)lligkeit|Nennwert|Gesch(?:ä|ae)ftsnummer|Rechnungsnummer|Kundennr|BLZ|Telefon)\b",re.I)
IDENTITY_ROW_PREFIX=re.compile(r"^\s*(?:p\s*e\s*r\s+\d{2}\.\d{2}\.\d{4}|(?:S\s*T\s*K)\.?\s*-?\s*[\d.,]+)\s*",re.I)  # Layouttext trennt Buchstaben ("p er", "S TK")
IDENTITY_REASON={"PARTIAL":"nur WKN oder Name erkannt","AMBIGUOUS":"mehrere Kennungen im selben Wertpapierblock","INVALID":"ISIN-Prüfziffer oder ISIN-Format ungültig"}
QTY=re.compile(r"(?:Stk\.?|STK)\s*("+A+r")",re.I); NENNWERT_QTY=re.compile(r"Nennwert\s*Zum\s*(?:Misch)?Kurs\s*von\s*(?:St\.?|Stk\.?)\s*("+A+r")",re.I); VALUTA=re.compile(r"(?:Valuta|zahlbar\s+ab)\s*("+D+r")",re.I)
DIVIDEND_REVERSAL=re.compile(r"\bStorno\s*[-–]?\s*Abrechnung\s+(?:Dividenden|Ertrags)gutschrift\b",re.I)
# 0.10.7: Steuermitteilungen ohne Zuflussangabe nennen den steuerlichen Vorgang mit Datum, z. B.
# „Steuerliche Behandlung: Inländische Investment-Ausschüttung vom 01.09.2016“ oder „Vorabpauschale Ausland vom 02.01.2025“.
TAX_TREATMENT_DATE=re.compile(r"Steuerliche\s*Behandlung:[^\n]*?\bvom\s*("+D+r")",re.I)
ORIGINAL_REFERENCE=re.compile(r"\bReferenz\s+(?:der|zur)\s+ursprünglichen\s+(?:Abrechnung|Gutschrift)\s*:?\s*([A-Z0-9][A-Z0-9-]{5,39})",re.I)
ORIGINAL_EX_DATE=re.compile(r"\bEx[- ]Tag(?:\s+der\s+ursprünglichen\s+(?:Dividenden-)?Gutschrift)?\s*:?\s*("+D+r")",re.I)
ORIGINAL_PAYMENT_DATE=re.compile(r"\b(?:Zahlungs|Zahlungs-)tag(?:\s+der\s+ursprünglichen\s+(?:Dividenden-)?Gutschrift)?\s*:?\s*("+D+r")|\bZahltag(?:\s+der\s+ursprünglichen\s+(?:Dividenden-)?Gutschrift)?\s*:?\s*("+D+r")",re.I)
ORIGINAL_BUSINESS_DATE=re.compile(r"\bGeschäftstag\s+der\s+ursprünglichen\s+(?:Abrechnung|Gutschrift)\s*:?\s*("+D+r")|\bStorno\s+unserer\s+(?:Gutschrift|Abrechnung)\s+vom\s+("+D+r")",re.I)  # 0.10.6: comdirect-Storno nennt das Datum der Ursprungsgutschrift
ORIGINAL_VALUE_DATE=re.compile(r"\bValuta\s+der\s+ursprünglichen\s+(?:Abrechnung|Gutschrift)\s*:?\s*("+D+r")",re.I)
ORIGINAL_BOOKING_DATE=re.compile(r"\bBuchungstag\s+der\s+ursprünglichen\s+(?:Abrechnung|Gutschrift)\s*:?\s*("+D+r")",re.I)
ORIGINAL_QUANTITY=re.compile(r"\b(?:Stückzahl|Stück|Nominale)\s+der\s+ursprünglichen\s+Gutschrift\s*:?\s*(?:STK\s*)?("+A+r")",re.I)
TAX_YEAR=re.compile(r"(?:Steuerjahr|Veranlagungsjahr)\s*:?\s*((?:19|20)\d{2})\b",re.I)
# 0.10.8: Beschriftungen der comdirect-Steuermitteilung (Bestandsaufnahme über 357 echte Belege, nur lokal).
TAX_GROSS=re.compile(r"Zu\s+Ihren\s+Gunsten\s+vor\s+Steuern\s*:?\s*(?:EUR)?\s*(-?"+r"\d[\d.]*,\d+"+r")",re.I)
TAX_BASIS_BEFORE=re.compile(r"Steuerbemessungsgrundlage\s+vor\s+Verlustverrechnung(?:\s*\(\d+\))*\s*(?:EUR)?\s*(-?\d[\d.]*,\d+)",re.I)
TAX_BASIS_AFTER=re.compile(r"Steuerbemessungsgrundlage\s+nach\s+Verlustverrechnung(?:\s*\(\d+\))*\s*(?:EUR)?\s*(-?\d[\d.]*,\d+)",re.I)
TAX_BASIS_PLAIN=re.compile(r"(?<!Gestundete\s)(?<!Differenz\s)Steuerbemessungsgrundlage(?:\s*\(\d+\))*\s*(?:EUR)?\s*(-?\d[\d.]*,\d+)",re.I)
TAX_FSA_USED=re.compile(r"in\s+Anspruch\s+genommener\s+Freistellungsauftrag\s*(?:EUR)?\s*(-?\d[\d.]*,\d+)",re.I)
TAX_LOSS_USED=re.compile(r"(?:verrechnete\s+(?:sonstige\s+|Aktien)?Verluste|(?m:^)\s*Verlustverrechnung)\s*(?:EUR)?\s*(-?\d[\d.]*,\d+)",re.I|re.M)
TAX_WITHHELD=re.compile(r"abgef.hrte\s+Steuern\s*(?:EUR)?\s*(-?\d[\d.]*,\d+)",re.I)
TAX_PARTIAL=re.compile(r"Teilfreistellung\s*\(?\s*(\d+(?:,\d+)?)\s*%",re.I)
TAX_STATE_TOKEN=re.compile(r"(?<![\d,.])((?:19|20)\d{2})(?![\d,.])|(-?\d{1,3}(?:\.\d{3})*,\d{2})(?!\d)")
FSA_CONSUMPTION=re.compile(r"(?:Verbrauch(?:ter)?\s+(?:des\s+)?Freistellungsauftrags|Freistellungsauftrag\s+(?:verbraucht|genutzt))\s*:?\s*(?:EUR\s*)?("+A+r")",re.I)
WKN=re.compile(r"\bWKN\s*:?[ \t]*([A-Z0-9]{6})\b",re.I)
FUSION_FRACTION=re.compile(r"Verkauf\s+der\s+Spitze\s+resultierend\s+aus\s+FUSION\s+unter\s+Ausbuchung\s+von:\s*(?P<name>[^\n]+?)\s*\n\s*"
                           r"Wertpapier-Kenn-Nr\.\s*(?P<wkn>[A-Z0-9]{6})\b[^\n]*(?:\n[^\n]*){0,3}?\n\s*STK\s*-\s*(?P<qty>"+A+r")",re.I)
FUSION_TRADE_DATE=re.compile(r"Geschtag\s*:\s*("+D+r")",re.I)
FUSION_VALUTA=re.compile(r"Valuta\s*:?\s*("+D+r")",re.I)
FUSION_PRICE=re.compile(r"Kurs\s+pro\s+St(?:ü|ue)cke?\s*(?P<cur1>[A-Z]{3})\s*(?P<a>"+A+r")(?P<cur2>)",re.I)
BANK_REFERENCE=re.compile(r"\bReferenz(?!\s+(?:der|zur)\s+ursprünglichen)(?:\s*[- ]?\s*(?:Nr\.?|nummer))?\s*:?\s*([A-Z0-9][A-Z0-9\s]*?)(?=\s*(?:Referenz|Depotnummer|Depotnr|Kundennummer|comdirect)|[^A-Z0-9\s]|\n\s*\n|$)",re.I)
LIQUIDATION_ADJUSTMENT=re.compile(r"\bNachbesserung[ \t]+(?:Liquizlg\b\.?|Liquidationszahlung\b)(?:[ \t]+(ETF[0-9]{3})\b)?",re.I)
SETTLEMENT_DATE=re.compile(r"\b("+D+r")\b")
SETTLEMENT_COLUMNS=re.compile(r"Verrechnung\s+über\s+Konto\s*\(IBAN\)(?P<columns>[^\n]{0,180})",re.I)
SETTLEMENT_ROW_DATE=re.compile(r"DE(?:\s*\d){20}\s+[A-Z]{3}\s+(?P<date>"+D+r")\s+[A-Z]{3}\s+[+-]?"+A,re.I)
TRADE_LINE=re.compile(r"Stk\.?\s*(?P<qty>-?\d[\d.]*(?:,\d+)?)\s+(?P<name>.+?)\s*,?\s*WKN\s*/\s*ISIN\s*:\s*(?P<wkn>[A-Z0-9]{6})\s*/\s*(?P<isin>[A-Z]{2}[A-Z0-9]{9}\d)",re.I)
TRADE_EXECUTION=re.compile(r"Nennwert\s*Zum\s*(?:Misch)?Kurs\s*von\s*(?:St\.\s*(?P<qty>\d[\d.]*(?:,\d+)?)\s*)?EUR\s*(?P<price>\d[\d.]*(?:,\d+)?)\s*Kurswert\s*:?\s*EUR\s*(?P<market>"+A+r")",re.I)
TRADE_DAY=re.compile(r"(?:Wertpapierkauf|Wertpapierverkauf|Gesch\.ftsvorgang)\s*Nr\.?\s*\d+\s*vom\s*("+D+r")",re.I)
TRADE_DATE=re.compile(r"(?:Geschäftstag|Schlusstag)\s*:?[ \t]*("+D+r")",re.I)
EXECUTION_DATE=re.compile(r"(?:Ausführungstag|Ausführung)\s*:?[ \t]*("+D+r")",re.I)
PRICE=re.compile(r"(?:Ausführungskurs|Kurs)\s*:?[ \t]*(?:(?P<cur1>[A-Z]{3})\s*)?(?P<a>"+A+r")(?:\s*(?P<cur2>[A-Z]{3}))?",re.I)
MARKET_VALUE=re.compile(r"(?:Kurswert|Gegenwert)\s*:?[ \t]*(?P<cur>[A-Z]{3})\s*(?P<a>"+A+r")",re.I)
GROSS=re.compile(r"(?:Bruttobetrag|Bruttoertrag|Bruttodividende)\s*:?[ \t]*(?P<cur>[A-Z]{3})\s*(?P<a>"+A+r")",re.I)
FX=re.compile(r"(?:Devisenkurs|Umrechnungskurs)\s*:?[ \t]*("+A+r")",re.I)
EXPLICIT_FX_PAIR=re.compile(r"(?:Devisen|Umrechnungs)?kurs(?:\s+am\s+(?P<date>"+D+r"))?\s*:?\s*1\s+(?P<base>[A-Z]{3})\s*=\s*(?P<rate>\d[\d.]*,\d+)\s+(?P<quote>[A-Z]{3})\b",re.I)
NAME=re.compile(r"(?:Wertpapierbezeichnung|Bezeichnung)\s*:?[ \t]*(.+)",re.I)
SETTLE=re.compile(r"(?:Zu\s*Ihren\s*(?P<dir>Lasten|Gunsten)|(?:^|\n)Gutschrift|(?:^|\n)Zahlungsbetrag).{0,80}?(?P<cur>[A-Z]{3})\s*-?\s*(?P<a>"+A+r")",re.I|re.S)
TAX=(("CAPITAL_GAINS_TAX",r"Kapitalertragsteuer\s*(?:EUR)?\s*-?("+A+r")"),("SOLIDARITY_SURCHARGE",r"Solidarit.tszuschlag\s*(?:EUR)?\s*-?("+A+r")"),("CHURCH_TAX",r"Kirchensteuer\s*(?:EUR)?\s*-?("+A+r")"),("WITHHOLDING_TAX",r"Quellensteuer\s*(?:[A-Z]{3})?\s*-?("+A+r")"))
ISSUER_TAX_LABELS=(("ISSUER_WITHHELD_CAPITAL_GAINS_TAX",r"Kapitalertragsteuer"),("ISSUER_WITHHELD_SOLIDARITY_SURCHARGE",r"Solidarit.tszuschlag"))
ISSUER_WITHHOLDING=re.compile(r"(?:bereits\s+)?(?:durch\s+den|vom)\s+Emittenten[\s\S]{0,100}?einbehalten",re.I)
def issuer_withheld_components(text):
 labels=tuple(re.compile(pattern,re.I) for _kind,pattern in ISSUER_TAX_LABELS)
 matches=sorted((match for label in labels for match in label.finditer(text)),key=lambda match:match.start())
 components=[]
 for index,match in enumerate(matches):
  previous=matches[index-1].end() if index else max(0,match.start()-100)
  following=matches[index+1].start() if index+1<len(matches) else min(len(text),match.end()+160)
  segment=text[previous:following]
  if not ISSUER_WITHHOLDING.search(segment):
   continue
  amount_match=re.search(r"(?:EUR\s*)?(-?"+A+r")",text[match.end():following],re.I)
  if amount_match is None:
   amount_match=re.search(r"(?:EUR\s*)?(-?"+A+r")",text[previous:match.start()],re.I)
  if amount_match is None:
   continue
  kind=next(kind for kind,pattern in ISSUER_TAX_LABELS if re.fullmatch(pattern,match.group(0),re.I))
  components.append((kind,dec(amount_match.group(1)),segment.strip()))
 return tuple(components)
FEE=(("provision",r"Provision\s*:?\s*(?:EUR)?\s*-?("+A+r")"),("foreign_expenses",r"(?:Fremdspesen|fremde\s+Spesen)\s*:?\s*(?:EUR)?\s*-?("+A+r")"),("exchange_fee",r"(?:B.rsenplatz.*Entgelt|B.rsengeb.hr)\s*:?\s*(?:EUR)?\s*-?("+A+r")"),("clearing_fee",r"Abwickl\S*entgelt\s*Clearstream\s*:?\s*(?:EUR)?\s*-?("+A+r")"))
# Gebührenzeilen in defekter Schrift: Bezeichnung lesbar (bzw. mit verschobenen Großbuchstaben), Doppelpunkt, "EUR" und Betrag verschlüsselt.
CIPHER_FEE_LABELS=(("provision",r"P?rovision"),("clearing_fee",r"\Sbwickl\Sentgelt{sp}\Slearstream"),("exchange_fee",r"\S.rsenplatzabh.ng\S{sp}\Sntgelt"))
CIPHER_TRADE=re.compile(r"Nennwert\s*Zum\s*(?:Misch)?[Kk]urs\s*von\s*\n\s*St\S(?P<sp>\S)(?P=sp)*(?P<qty>(?:(?!(?P=sp))\S)+)(?P=sp)+\SUR(?P=sp)+(?P<price>\S+?)(?P=sp)*\n"
                        r"(?P=sp)*Kurswert(?P=sp)+\S(?P=sp)\SUR(?P=sp)+(?P<market>\S+?)(?P=sp)*\n")
CIPHER_ACCOUNT=re.compile(r"Steuern\s*\nDE(?P<iban>\S+?)(?P<sp>\S)\SUR(?P=sp)+(?P<valuta>\S{10})")
NUMBER_TEXT=re.compile(r"\d{1,3}(?:\.\d{3})*(?:,\d+)?")
CIPHER_DATE=re.compile(r"ftstag(\S)\1*\S\1(\S{10})"); CIPHER_NUMBER=re.compile(r"nummer(\S)\1*\S\1((?:(?!\1)\S)+)\1((?:(?!\1)\S)+)")


def _cipher_trade(head,tail):
  """Entschlüsselt Stückzahl, Kurs und Kurswert aus Seite 1 mit defekter Schrift.

  comdirect bettet je Dokument eine Schrift ohne Unicode-Zuordnung ein; die Zeichen
  sind aufsteigend sortiert, aber je Variante verschoben. Der Schlüssel wird aus dem
  lesbaren Steuerabschnitt gewonnen; bis zu zwei fehlende Ziffern werden über die
  Sortierung eingegrenzt. Werte gelten nur bei genau einer Lösung mit Stück x Kurs = Kurswert.
  """
  trade=CIPHER_TRADE.search(head)
  if not trade: return None
  line=TRADE_LINE.search(tail); settle=re.search(r"Lasten\s*vor\s*Steuern:?\s*EUR\s*-?("+A+r")",tail,re.I)
  day=re.search(r"\bvom\s*("+D+r")",tail); number=re.search(r"\bNr\.\s*(\d{6,})",tail)
  coded_day=CIPHER_DATE.search(head); coded_number=CIPHER_NUMBER.search(head)
  account=re.search(r"Valuta\s*("+D+r")\s*auf\s*Konto\s*EUR\s*mit\s*der\s*IBAN\s*DE(\d[\d ]*\d)",tail); coded_account=CIPHER_ACCOUNT.search(head)
  plain_qty=line and line.group("qty")
  # Der Steuerabschnitt ergänzt Nachkommanullen ("2,230" statt "2,23"); auf ganze Stück gekürzte Werte sind kein belegter Anker.
  while plain_qty and len(plain_qty)>len(trade["qty"]) and "," in plain_qty and plain_qty.endswith("0"): plain_qty=plain_qty[:-1]
  pairs=((trade["qty"],plain_qty),(coded_day and coded_day.group(2),day and day.group(1)),
         (coded_number and coded_number.group(2)+coded_number.group(3),number and number.group(1)),
         (coded_account and coded_account["iban"].replace(coded_account["sp"],"")+coded_account["valuta"],
          account and account.group(2).replace(" ","")+account.group(1)))
  key={}
  for coded,plain in pairs:
   if coded and plain and len(coded)==len(plain):
    for c,p in zip(coded,plain):
     if key.setdefault(c,p)!=p: return None

  def solve(key):
   # Der Kurswert hat immer zwei Nachkommastellen; damit ist das Komma-Zeichen bekannt.
   key=dict(key)
   if len(trade["market"])>3 and key.setdefault(trade["market"][-3],",")!=",": return []
   if len(set(key.values()))!=len(key): return []
   known={int(p):c for c,p in key.items() if p.isdigit()}
   unknown=sorted({c for name in ("qty","price","market") for c in trade[name]}-set(key))
   def candidates(code):
    return [str(d) for d in range(10) if d not in known
            and all(c<code for k,c in known.items() if k<d) and all(c>code for k,c in known.items() if k>d)]
   solutions=[]
   for digits in product(*(candidates(code) for code in unknown)) if len(unknown)<=2 else ():
    if len(set(digits))<len(digits): continue
    trial={**key,**dict(zip(unknown,digits))}
    try:
     texts=["".join(trial[c] for c in trade[name]) for name in ("qty","price","market")]
     # dec() entfernt Punkte; ein als Ziffer geratener Tausenderpunkt darf deshalb nicht durchrutschen.
     if not all(NUMBER_TEXT.fullmatch(t) for t in texts): continue
     qty,price,market=(dec(t) for t in texts)
    except (KeyError,ArithmeticError,ValueError):
     continue
    if qty>0 and (qty*price).quantize(Decimal("0.01"),ROUND_HALF_UP)==market: solutions.append((qty,price,market,trial))
   return solutions

  solutions=solve(key)
  # Die Belastung entspricht dem Kurswert nur ohne Entgelte; sie gilt daher nur, wenn der entschlüsselte Kurswert ihr exakt entspricht.
  if len(solutions)!=1 and settle and len(settle.group(1))==len(trade["market"]):
   hint=dict(zip(trade["market"],settle.group(1)))
   if all(key.get(c,p)==p for c,p in hint.items()):
    solutions=[x for x in solve({**hint,**key}) if x[2]==dec(settle.group(1))]
  return solutions[0] if len(solutions)==1 else None


def _cipher_fees(head,tail,cipher):
  """Entschlüsselt Gebührenzeilen mit dem Schlüssel aus `_cipher_trade`.

  Ein Wert gilt nur, wenn jedes Zeichen im belegten Schlüssel steht und der Kurswert
  zuzüglich aller entschlüsselten Gebühren exakt der lesbaren Belastung vor Steuern
  entspricht. Wie in `_cipher_trade` werden bis zu zwei unbekannte Ziffern nur über die
  aufsteigende Sortierung der Schrift eingegrenzt; es muss genau eine Lösung bleiben.
  Sonst bleiben die Gebühren leer; es werden keine Beträge abgeleitet.
  """
  trade=CIPHER_TRADE.search(head); settle=re.search(r"Lasten\s*vor\s*Steuern:?\s*EUR\s*-?("+A+r")",tail,re.I)
  if not (cipher and trade and settle): return ()
  sp=re.escape(trade["sp"]); key=cipher[3]; coded=[]
  for kind,label in CIPHER_FEE_LABELS:
   line=re.compile(r"(?:^|\n)"+sp+r"*(?:"+label.format(sp=sp)+r")"+sp+r"+\S"+sp+r"\SU\S?"+sp+r"+(?P<amt>(?:(?!"+sp+r")\S)+)"+sp+r"*(?:\n|$)")
   coded+=[(kind,match["amt"]) for match in line.finditer(head)]
  if not coded or len({k for k,_ in coded})!=len(coded): return ()
  known={int(p):c for c,p in key.items() if p.isdigit()}
  unknown=sorted({c for _,amount in coded for c in amount}-set(key))
  if len(unknown)>2: return ()
  def candidates(code):
   return [str(d) for d in range(10) if d not in known
           and all(c<code for k,c in known.items() if k<d) and all(c>code for k,c in known.items() if k>d)]
  solutions=[]
  for digits in product(*(candidates(code) for code in unknown)):
   if len(set(digits))<len(digits): continue
   trial={**key,**dict(zip(unknown,digits))}
   texts=["".join(trial[c] for c in amount) for _,amount in coded]
   if not all(re.fullmatch(r"\d{1,3}(?:\.\d{3})*,\d{2}",t) for t in texts): continue
   fees=tuple((kind,dec(t)) for (kind,_),t in zip(coded,texts))
   if cipher[2]+sum(a for _,a in fees)==dec(settle.group(1)): solutions.append(fees)
  return solutions[0] if len(solutions)==1 else ()


@dataclass(frozen=True)
class _SecurityIdentity:
  name: str | None = None
  wkn: str | None = None
  isin: str | None = None
  status: str = "NOT_FOUND"
  reason: str = ""
  name_rows: tuple[str, ...] = ()
  name_source: str | None = None


def _valid_isin(value):
  value = re.sub(r"\s+", "", str(value or "")).upper()
  if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", value):
   return False
  digits = "".join(str(ord(char) - 55) if char.isalpha() else char for char in value)
  total = sum((int(char) * (2 if (len(digits) - index) % 2 == 0 else 1)) // 10 +
              (int(char) * (2 if (len(digits) - index) % 2 == 0 else 1)) % 10
              for index, char in enumerate(digits))
  return total % 10 == 0


def _join_spaced_letters(value):
  """Repair PDF glyph spacing only for an unambiguous letter run."""
  value = re.sub(r"\s+", " ", str(value or "")).strip()
  pattern = re.compile(r"(?<![\wÄÖÜäöüß])(?:[A-Za-zÄÖÜäöüß]\s+){3,}[A-Za-zÄÖÜäöüß](?![\wÄÖÜäöüß])")
  def collapse(match):
   return re.sub(r"\s+", "", match.group(0))
  value = pattern.sub(collapse, value)
  value = re.sub(r"\s*-\s*", "-", value)
  value = re.sub(r"\s*\.\s*", ".", value)
  value = re.sub(r"(?<=[A-Za-zÄÖÜäöüß])o\.N\.", " o.N.", value, flags=re.I)
  return value


def _isin_candidates(value):
  """Return ISIN candidates with offsets, tolerating glued surrounding text.

  A candidate must not be embedded in a longer digit run.  Checksum validity
  is returned separately so invalid identifiers can be reported as INVALID
  instead of silently disappearing.
  """
  result = []
  for match in ISIN_CANDIDATE.finditer(value):
    start, end = match.span()
    if start and value[start - 1].isdigit():
     continue
    if end < len(value) and value[end].isdigit():
     continue
    candidate = match.group(0).upper()
    result.append((candidate, start, end, _valid_isin(candidate)))
  return result


def _wkn_candidates(value, isin_spans):
  """Find WKN candidates without reusing characters of an ISIN.

  A WKN is six alphanumeric characters and always contains at least one digit.
  The missing trailing word boundary is intentional: comdirect writes
  ``716460SAP SE`` and ``A0H074iSh.DJ ...``.
  """
  result = []
  for match in WKN_CANDIDATE.finditer(value):
    candidate = match.group(0).upper()
    if not any(char.isdigit() for char in candidate):
     continue
    if match.end() < len(value) and value[match.end()].isdigit():
     continue
    if any(match.start() < end and start < match.end() for start, end in isin_spans):
     continue
    result.append((candidate, match.start(), match.end()))
  return result


def _identity_fragments(row, isins, wkns):
  """Split an identity row into name fragments around all identifiers."""
  spans = sorted({(start, end) for _, start, end, _ in isins} |
                 {(start, end) for _, start, end in wkns})
  parts = []
  cursor = 0
  for start, end in spans:
   if cursor < start:
    parts.append(row[cursor:start])
   cursor = max(cursor, end)
  if cursor < len(row):
   parts.append(row[cursor:])
  fragments = []
  for part in parts:
   part = IDENTITY_ROW_PREFIX.sub("", part).strip(" \t,;")
   if part and re.search(r"[A-Za-zÄÖÜäöüß]", part):
    fragments.append(part)
  return fragments


def _strip_country_artifact(fragment, country):
  """Drop the country prefix that comdirect places before the ISIN row.

  Only a standalone trailing token equal to the ISIN country is removed.
  Legal suffixes such as ``SE`` are never treated as artefacts.
  """
  if country and country != "SE" and re.search(rf"\s{re.escape(country)}$", fragment):
   return re.sub(rf"\s{re.escape(country)}$", "", fragment).strip()
  return fragment


def _extract_comdirect_security_identity(text, layout_text=None):
  """Extract one validated identity block, including glued identifiers."""
  source = layout_text or text
  lines = source.splitlines()
  for index, header in enumerate(lines):
   if not IDENTITY_HEADER.search(header):
    continue
   rows = []
   for line in lines[index + 1:index + 6]:
    if not line.strip() or IDENTITY_ROW_STOP.match(line.strip()):
     break
    rows.append(line)
    if len(rows) == 4:
     break
   if not rows:
    continue
   parsed = []
   for row in rows:
    isins = _isin_candidates(row)
    raw_isin_spans = [match.span() for match in ISIN_CANDIDATE.finditer(row)]
    wkns = _wkn_candidates(row, raw_isin_spans)
    adjustment_name = LIQUIDATION_ADJUSTMENT.search(row)
    if adjustment_name and adjustment_name.group(1) and any(item[3] for item in isins) and any(entry[2] for entry in parsed):
     # Die ETF-Nummer in der Namensfortsetzung ist keine zweite WKN.
     wkns = [item for item in wkns if item[1:] != adjustment_name.span(1)]
    parsed.append((row, isins, wkns))
   identifier_rows = [position for position, (_, isins, wkns) in enumerate(parsed) if isins or wkns]
   if not identifier_rows:
    continue
   valid_isins = [item for _, isins, _ in parsed for item in isins if item[3]]
   invalid_isins = [item for _, isins, _ in parsed for item in isins if not item[3]]
   distinct_isins = tuple(dict.fromkeys(item[0] for item in valid_isins))
   distinct_wkns = tuple(dict.fromkeys(item[0] for _, _, wkns in parsed for item in wkns))
   if len(distinct_wkns) > 1 or len(distinct_isins) > 1:
    return _SecurityIdentity(status="AMBIGUOUS", reason=IDENTITY_REASON["AMBIGUOUS"])
   if invalid_isins and not valid_isins:
    return _SecurityIdentity(status="INVALID", reason=IDENTITY_REASON["INVALID"])
   wkn = distinct_wkns[0] if distinct_wkns else None
   isin = distinct_isins[0] if distinct_isins else None
   country = isin[:2] if isin else None
   fragments = []
   first_identifier, last_identifier = identifier_rows[0], identifier_rows[-1]
   for position, (row, isins, wkns) in enumerate(parsed):
    if isins or wkns:
     fragments.extend(_identity_fragments(row, isins, wkns))
    elif position < first_identifier or first_identifier < position < last_identifier:
     # Namensfortsetzung ohne eigene Kennung, aber keine Fremdzeile danach.
     continuation = IDENTITY_ROW_PREFIX.sub("", row).strip()
     if continuation:
      fragments.append(continuation)
   name_rows = tuple(dict.fromkeys(
     cleaned for cleaned in (_join_spaced_letters(_strip_country_artifact(fragment, country))
                             for fragment in fragments if fragment) if cleaned))
   name = " ".join(name_rows) or None
   status = "RECOGNIZED" if isin else "PARTIAL" if (wkn or name) else "NOT_FOUND"
   reason = IDENTITY_REASON.get(status, "")
   name_source = rows[identifier_rows[0]] if identifier_rows else None
   return _SecurityIdentity(name, wkn, isin, status, reason, name_rows, name_source)
  return _SecurityIdentity()


def extract_comdirect_security_identity(text, layout_text=None):
  """Backward-compatible tuple API for the validated identity extractor."""
  identity = _extract_comdirect_security_identity(text, layout_text)
  return identity.name, identity.wkn, identity.isin


def _document_layout_text(document):
  try:
   import json
   pages = json.loads(document.metadata.get("text_preparation_json", "{}"))
   return "\n".join(page.get("layout_text", "") for page in pages.get("pages", ()) if page.get("layout_text"))
  except (AttributeError, TypeError, ValueError):
   return ""


_FR_LEADING_DATES=re.compile(r"^(?:\s*\d{2}\.\d{2}\.\d{4})+\s*")


def _finanzreport_booking_type(purpose,amount):
 """Parserauftrag 4.37: Buchungsart einer Finanzreport-Kontobuchung aus der belegten Vorgangsbezeichnung am Anfang
 des Buchungstexts und dem Vorzeichen des Betrags. None = keine belegte Aussage (Aufrufer bleibt bei seiner Regel).
 Richtungsabhängige Bezeichnungen werden nur bei passendem Vorzeichen typisiert; Beträge bleiben unverändert."""
 head=_FR_LEADING_DATES.sub("",purpose or "")
 if amount is None or amount==0: return None
 credit=amount>0
 if re.match(r"Storno\b",head,re.I): return CashMovementType.REVERSAL
 if re.match(r"(?:Kupon|Ertr(?:ä|ae)gnisgutschrift|Ertragsgutschrift|Aussch(?:ü|ue)ttung|Dividende)",head,re.I):
  return CashMovementType.DIVIDEND_CREDIT if credit else None
 if re.match(r"(?:Wertpapiereinl(?:ö|oe)sung|Wertpapierverkauf|F(?:ä|ae)lligkeit)",head,re.I):
  return CashMovementType.SECURITY_SELL if credit else None
 if re.match(r"(?:Wertpapierkauf|Wertpapierbezug|Sparplan)",head,re.I):
  return None if credit else CashMovementType.SECURITY_BUY
 if re.match(r"Wertpapiere\b",head,re.I):
  return CashMovementType.SECURITY_SELL if credit else CashMovementType.SECURITY_BUY
 if re.match(r"(?:Steuerverrechnung|Kapitalertrags?steuer|Vorabpauschale|Solidarit(?:ä|ae)tszuschlag|Kirchensteuer)",head,re.I):
  return CashMovementType.TAX_REFUND if credit else CashMovementType.TAX_DEBIT
 if re.search(r"Sollzins",head,re.I) and not credit: return CashMovementType.INTEREST_DEBIT
 return None

def _squash(text):
  """Whitespace-free lowercase form for locating cleaned excerpts (e.g. repaired glyph spacing)."""
  return re.sub(r"\s+","",str(text)).lower()

def _page_for_offset(document,offset):
  """Map a character offset within the joined document text to its PDF page."""
  consumed=0
  for page in document.pages:
    consumed+=len(page.text)
    if offset<consumed: return page.number
    consumed+=1  # newline joining consecutive pages
  return document.pages[-1].number

def evidence_page(document,excerpt,offset=None,alternatives=()):
  """Determine the PDF page of a finding without guessing a default page.

  Regex matches carry their exact offset in the joined text; raw values are
  located per page, including a whitespace-insensitive pass for values that
  were cleaned (for example collapsed glyph spacing in security names).
  Unlocatable excerpts raise instead of silently claiming page 1.
  """
  if offset is not None and 0<=offset<=len(document.text): return _page_for_offset(document,offset)
  for page in document.pages:
    if excerpt in page.text: return page.number
  for candidate in (excerpt,*alternatives):
    key=_squash(candidate)
    if key:
     for page in document.pages:
      if key in _squash(page.text): return page.number
  raise ValueError(f"evidence excerpt does not occur in any PDF page: {str(excerpt)[:60]!r}")

def _original_excerpt(document,candidates):
  """Return the first candidate as it literally occurs in a PDF page, else None.

  Names are normalised (layout text, collapsed glyph spacing, row order), so a
  candidate may differ from the page text only by whitespace.  In that case the
  original page span is returned, never the normalised text and never a
  substitute finding.
  """
  for candidate in candidates:
    if not candidate or not str(candidate).strip(): continue
    candidate=str(candidate)
    for page in document.pages:
      if candidate in page.text: return candidate
    key=_squash(candidate)
    if not key: continue
    for page in document.pages:
      positions=[i for i,ch in enumerate(page.text) if not ch.isspace()]
      squashed="".join(page.text[i] for i in positions).lower()
      start=squashed.find(key)
      if start>=0: return page.text[positions[start]:positions[start+len(key)-1]+1]
  return None

# Seitenrahmen (Kopf/Fuß und Fortsetzungskopf) gehört nie in einen Buchungsausschnitt.
PAGE_FRAME_LINE=re.compile(r"^(?:Finanzreport\s+Nr\.?\s*\S+\s+(?:per|vom)\s+\S+\s*-\s*Seite\s+\d+|Kontonummer\s+\d+\s*/\s*BLZ\s*[\d ]+|Umsätze(?:\s+EUR)?\s*\(Fortsetzung\).*|comdirect bank AG\s+\S\s+25449 Quickborn\b.*|(?:Seite|Page)\s+\d+(?:\s+von\s+\d+)?)$")

def _excerpt_page_parts(document,excerpt,offset=None,squashed_pages=None):
  """Split a multi-line excerpt into consecutive per-page parts.

  Each line is assigned to the first page (from the start page onwards) whose
  text contains it; page frame lines are dropped.  Lines that cannot be located
  stay with the current page part.  Returns ``[(page_number, part), ...]``.
  """
  squashed=squashed_pages or {page.number:_squash(page.text) for page in document.pages}
  order=[page.number for page in document.pages]
  lines=[line for line in str(excerpt).split("\n") if line.strip() and not PAGE_FRAME_LINE.match(" ".join(line.split()))]
  position=order.index(_page_for_offset(document,offset)) if offset is not None and 0<=offset<=len(document.text) and order else None
  parts=[]
  for line in lines:
    key=_squash(line)
    if position is None:
      position=next((index for index,number in enumerate(order) if key in squashed[number]),None)
      if position is None: continue
    elif key not in squashed[order[position]]:
      later=next((index for index in range(position+1,len(order)) if key in squashed[order[index]]),None)
      if later is not None: position=later
    if parts and parts[-1][0]==order[position]: parts[-1][1].append(line)
    else: parts.append((order[position],[line]))
  return [(page,"\n".join(part)) for page,part in parts]

def evidence_recorder(document,plugin_id,handler_id,plugin_version):
  """Evidence factory whose field values always share the evidence page.

  ``ev`` accepts a regex match (exact page via match offset) or a plain value
  (located per page).  ``fv`` builds a PDF FieldValue with the page of the
  referenced Evidence, never a hardcoded page number.  A multi-line excerpt
  that runs over a page break is recorded as one Evidence per page (without
  page frame lines); ``ev`` returns the first one and ``ev.with_continuations``
  returns all of them.
  """
  evidence=[]; pages={}; continuations={}; squashed_pages={}
  def squashed():
    if not squashed_pages: squashed_pages.update({page.number:_squash(page.text) for page in document.pages})
    return squashed_pages
  def record(field,excerpt,page,offset):
    eid=stable_id("evidence",document.document_id,page,field,excerpt,len(evidence))
    line_ref=f"page:{page}"
    if offset is not None and 0<=offset<=len(document.text):
     line_ref+=f":{document.text.count(chr(10),0,offset)+1}"
    evidence.append(Evidence(eid,document.document_id,page,field,excerpt,line_ref,document.source_hash,plugin_id,handler_id,plugin_version)); pages[eid]=page; return eid
  def ev(field,source,*alternatives,offset=None):
    excerpt=source.group(0) if hasattr(source,"group") else str(source)
    if offset is None and hasattr(source,"start"): offset=source.start()
    try:
      page=evidence_page(document,excerpt,offset,alternatives)
    except ValueError:
      page=None
    if page is not None and ("\n" not in excerpt or _squash(excerpt) in squashed().get(page,"")):
      return record(field,excerpt,page,offset)
    parts=_excerpt_page_parts(document,excerpt,offset,squashed())
    if not parts:
      if page is None: raise ValueError(f"evidence excerpt does not occur in any PDF page: {excerpt[:60]!r}")
      return record(field,excerpt,page,offset)
    first=record(field,parts[0][1],parts[0][0],offset)
    continuations[first]=tuple(record(field,part,part_page,None) for part_page,part in parts[1:])
    return first
  def with_continuations(eid):
    return (eid,*continuations.get(eid,())) if eid else ()
  ev.with_continuations=with_continuations
  def fv(value,eid,review_status=ReviewStatus.UNREVIEWED):
    return FieldValue.from_pdf(value,pages[eid],eid,review_status=review_status)
  return ev,fv,evidence

def dec(v): return Decimal(v.replace(".","").replace(",","."))


def _tax_year_state_rows(text):
 """Jahresstand-Tabelle der Steuermitteilung: zwei Zeilen desselben Jahres mit je acht Werten (vor/nach).

 Zeile 1: Kapitalertragsteuer, Solidaritätszuschlag, Kirchensteuer, angerechnete ausländische Quellensteuer.
 Zeile 2: Verrechnungssalden Aktien, sonstige, anrechenbare ausländische Quellensteuer, verfügbarer Freistellungsauftrag.
 Nicht eindeutig lesbar → None (kein geratener Stand)."""
 start=text.find("Verrechnungssalden")
 if start<0:
  return None,None
 end=text.find("Hinweise zur Ermittlung",start)
 segment=text[start:end if end>=0 else len(text)]
 tokens=[(m.group(1),m.group(2)) for m in TAX_STATE_TOKEN.finditer(segment)]
 rows=[]; index=0
 while index<len(tokens) and len(rows)<2:
  year,_amount=tokens[index]
  values=[value for _year,value in tokens[index+1:index+9]]
  if year and len(values)==8 and all(values):
   rows.append((int(year),[dec(value) for value in values])); index+=9; continue
  index+=1
 if len(rows)!=2 or rows[0][0]!=rows[1][0]:
  return None,None
 return rows,segment
def date(v): return datetime.strptime(v,"%d.%m.%Y").date()

def _settlement_column_date(text):
 """Return a payment-row date only when the same table explicitly labels its meaning."""
 headers=tuple(SETTLEMENT_COLUMNS.finditer(text))
 if len(headers)!=1: return None
 header=headers[0]
 label=re.search(r"\b(Valuta|Buchungstag)\b",header.group("columns"),re.I)
 if not label: return None
 row=SETTLEMENT_ROW_DATE.search(text,header.end(),min(len(text),header.end()+500))
 if not row: return None
 date_match=re.compile(D).search(text,row.start("date"),row.end("date"))
 return (date(row.group("date")),"value_date" if label.group(1).casefold()=="valuta" else "booking_date",date_match)

def _reversal_details(text,ev):
 """Extract only facts explicitly attributed to the original credit."""
 reference=ORIGINAL_REFERENCE.search(text); ex_date=ORIGINAL_EX_DATE.search(text)
 payment_date=ORIGINAL_PAYMENT_DATE.search(text); booking_date=ORIGINAL_BOOKING_DATE.search(text)
 business_date=ORIGINAL_BUSINESS_DATE.search(text); value_date=ORIGINAL_VALUE_DATE.search(text)
 quantity=ORIGINAL_QUANTITY.search(text)
 reference_id=ev("reversal_original_reference",reference) if reference else None
 ex_date_id=ev("reversal_original_ex_date",ex_date) if ex_date else None
 payment_date_id=ev("reversal_original_payment_date",payment_date) if payment_date else None
 business_date_id=ev("reversal_original_business_date",business_date) if business_date else None
 value_date_id=ev("reversal_original_value_date",value_date) if value_date else None
 booking_date_id=ev("reversal_original_booking_date",booking_date) if booking_date else None
 quantity_id=ev("reversal_original_quantity",quantity) if quantity else None
 return ReversalDetails(
     original_reference=reference.group(1) if reference else MissingValue.UNKNOWN,
     original_reference_evidence_ids=(reference_id,) if reference_id else (),
     original_ex_date=date(ex_date.group(1)) if ex_date else MissingValue.UNKNOWN,
     original_ex_date_evidence_ids=(ex_date_id,) if ex_date_id else (),
     original_payment_date=date(next(value for value in payment_date.groups() if value)) if payment_date else MissingValue.UNKNOWN,
     original_payment_date_evidence_ids=(payment_date_id,) if payment_date_id else (),
     original_business_date=date(next(value for value in business_date.groups() if value)) if business_date else MissingValue.UNKNOWN,
     original_business_date_evidence_ids=(business_date_id,) if business_date_id else (),
     original_value_date=date(value_date.group(1)) if value_date else MissingValue.UNKNOWN,
     original_value_date_evidence_ids=(value_date_id,) if value_date_id else (),
     original_booking_date=date(booking_date.group(1)) if booking_date else MissingValue.UNKNOWN,
     original_booking_date_evidence_ids=(booking_date_id,) if booking_date_id else (),
     quantity=dec(quantity.group(1)) if quantity else MissingValue.UNKNOWN,
     quantity_evidence_ids=(quantity_id,) if quantity_id else (),
 )

def _value_of(field):
 return getattr(field,"value",field)


# 4.68: Jahresreport der Kosteninformation (MiFID II ex post) als bankneutraler Kostenausweis. Je nach Jahrgang steht der
# Betrag in derselben oder in der folgenden Zeile; jede Kosten- und „davon“-Zeile wird mit Fundstelle belegt.
COST_LINE=re.compile(r"(?m)^[ \t]*(\S[^\n]*?)[ \t]*$")
# 2023/2024 fehlt die WKN hinter dem Schrägstrich; dann bleibt nur der Bankname des Wertpapiers.
COST_POSITION=re.compile(r"^(\S.*?) /(?: ([A-Z0-9]{6}))?(?: ("+A+r"))?$")
COST_AMOUNT=re.compile(r"^("+A+r")$")
COST_DETAIL_LABELS=((re.compile(r"^Dienstleistungskosten der Bank(?: ("+A+r"))?$"),CostCategory.SERVICE),
                    (re.compile(r"^Dienstleistungskosten fremd(?: ("+A+r"))?$"),CostCategory.THIRD_PARTY_SERVICE),
                    (re.compile(r"^Produktkosten \(nach Zahlung von Dritten\)(?: ("+A+r"))?$"),CostCategory.PRODUCT),
                    (re.compile(r"^Depotentgelte / Pauschalentgelte / Vermögensverwaltungshonorare(?: ("+A+r"))?$"),CostCategory.ACCOUNT_FEES))
COST_SHARES=((re.compile(r"^(?:davon erhält die Bank als Zahlung von Dritten|Von Dritten erhält die Bank Zahlungen in Höhe von) ("+A+r") EUR$"),CostCategory.INDUCEMENT),
             (re.compile(r"^davon erstattet ("+A+r") EUR$"),CostCategory.REFUNDED))
COST_OVERVIEW=((r"Summe Dienstleistungskosten der Bank",CostCategory.SERVICE),(r"Summe Dienstleistungskosten fremd",CostCategory.THIRD_PARTY_SERVICE),
               (r"Summe Produktkosten \(nach Zahlung von Dritten\)",CostCategory.PRODUCT),(r"Gesamtkosten",CostCategory.TOTAL))
COST_COMPONENTS=(CostCategory.SERVICE,CostCategory.THIRD_PARTY_SERVICE,CostCategory.PRODUCT)


def _cost_share(value):
 return next(((found,kind) for pattern,kind in COST_SHARES for found in (pattern.match(value),) if found),None)


def _cost_check(values,owner):
 if CostCategory.TOTAL not in values: raise ValueError(f"comdirect-Kostenreport: Gesamtkosten fehlen ({owner})")
 parts=sum((values[k][0] for k in COST_COMPONENTS if k in values),Decimal(0))
 if parts!=values[CostCategory.TOTAL][0]:
  raise ValueError(f"comdirect-Kostenreport: Summe der Kostenarten {parts} ungleich Gesamtkosten {values[CostCategory.TOTAL][0]} ({owner})")


def _cost_collect(target,category,amount,evidence_ids,add=False):
 if category in target and not add: raise ValueError(f"comdirect-Kostenreport: Kostenart {category.value} doppelt")
 old=target.get(category,(Decimal(0),()))
 target[category]=(old[0]+amount,old[1]+tuple(evidence_ids))


def _comdirect_cost_report(doc,text,ev,eid):
 period=re.search(r"Zeitraum:\s*("+D+r")\s*-\s*("+D+r")",text)
 overview=re.search(r"Gesamtkosten im Detail[^\n]*",text); performance=re.search(r"Wertentwicklung vor und nach Kosten",text)
 detail=re.search(r"Gesamtkosten auf Einzelproduktebene",text)
 if not (period and overview and performance and detail) or not overview.end()<performance.start()<detail.start():
  raise ValueError("comdirect-Kostenreport: Zeitraum, Gesamtkostenübersicht oder Einzelproduktebene fehlt")
 totals={}
 # Übersicht: „Rendite % Betrag“ folgt dem Kostenlabel, dazwischen höchstens „davon …“-Zeilen.
 for label,category in COST_OVERVIEW:
  found=re.compile(r"(?m)^"+label+r"((?:\n(?:davon|Von Dritten)[^\n]*)*)[ \t\n]+-?"+A+r" %[ \t\n]+("+A+r")[ \t]*$").search(text,overview.end(),performance.start())
  if found: _cost_collect(totals,category,dec(found.group(2)),(ev("cost_total",found),))
 for line in COST_LINE.finditer(text,overview.end(),performance.start()):
  share=_cost_share(line.group(1))
  if share: _cost_collect(totals,share[1],dec(share[0].group(1)),(ev("cost_share",line),),add=True)
 positions=[]; current=None; asset_class=MissingValue.UNKNOWN; pending=None
 def finish():
  if current is None: return
  name,wkn,klass,values,evidence_ids=current
  _cost_check(values,f"Wertpapier {name}")
  positions.append(CostReportPosition(stable_id("cost-position",doc.document_id,name,len(positions)),name,wkn,MissingValue.UNKNOWN,klass,
                                      tuple(CostReportLine(k,v[0],v[1]) for k,v in values.items()),evidence_ids))
 for line in COST_LINE.finditer(text,detail.end()):
  value=line.group(1)
  if pending:
   target,category,label_ev=pending; amount=COST_AMOUNT.match(value)
   if not amount: raise ValueError(f"comdirect-Kostenreport: Betrag zu {category.value} fehlt")
   _cost_collect(target,category,dec(amount.group(1)),label_ev+(ev("cost_amount",line),)); pending=None; continue
  klass=re.match(r"^Wertpapierart: (.+)$",value)
  if klass: asset_class=klass.group(1); continue
  head=COST_POSITION.match(value)
  if head:
   finish(); head_ev=ev("cost_position",line)
   current=(" ".join(head.group(1).split()),head.group(2) or MissingValue.UNKNOWN,asset_class,{},(head_ev,))
   if head.group(3): current[3][CostCategory.TOTAL]=(dec(head.group(3)),(head_ev,))
   else: pending=(current[3],CostCategory.TOTAL,(head_ev,))
   continue
  share=_cost_share(value)
  if share:
   if current is None: raise ValueError("comdirect-Kostenreport: Zuwendung ohne Wertpapier")
   _cost_collect(current[3],share[1],dec(share[0].group(1)),(ev("cost_share",line),),add=True); continue
  label=next(((found,category) for pattern,category in COST_DETAIL_LABELS for found in (pattern.match(value),) if found),None)
  if label:
   found,category=label; label_ev=ev("cost_label",line)
   if category is CostCategory.ACCOUNT_FEES:
    finish(); current=None; target=totals
   elif current is None: raise ValueError(f"comdirect-Kostenreport: {category.value} ohne Wertpapier")
   else: target=current[3]
   if found.group(1): _cost_collect(target,category,dec(found.group(1)),(label_ev,))
   else: pending=(target,category,(label_ev,))
   continue
  if current is not None and not value.startswith("Kosteninformation zum Wertpapiergesch") and re.search(r"kosten|zahlung|zuwendung|erstatt",value,re.I):
   raise ValueError(f"comdirect-Kostenreport: unbekannte Kostenzeile „{value[:60]}“")
 if pending: raise ValueError("comdirect-Kostenreport: Betrag am Belegende fehlt")
 finish()
 _cost_check(totals,"Gesamtübersicht")
 if not positions: raise ValueError("comdirect-Kostenreport: keine Wertpapiere auf Einzelproduktebene")
 customer=re.search(r"Kundennummer:\s*(\d[\d ]*\d)",text)
 customer_number=re.sub(r"\s","",customer.group(1)) if customer else MissingValue.UNKNOWN
 report_id=stable_id("cost-report","comdirect",customer_number if customer else doc.document_id,period.group(1),period.group(2))
 issues=[]
 position_total=sum((line.amount for position in positions for line in position.lines if line.category is CostCategory.TOTAL),Decimal(0))
 fees=totals.get(CostCategory.ACCOUNT_FEES,(Decimal(0),()))[0]
 if position_total+fees!=totals[CostCategory.TOTAL][0]:
  issues.append(Issue(stable_id("issue",report_id,"position-total"),"COST_REPORT_POSITIONS_DIFFER",IssueSeverity.WARNING,
                      f"Summe der Einzelprodukte {position_total+fees} weicht von den Gesamtkosten {totals[CostCategory.TOTAL][0]} ab.",
                      nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
 evidence_ids=(eid,ev("period",period))+((ev("customer_number",customer),) if customer else ())
 report=CostReport(report_id,doc.document_id,"comdirect",date(period.group(1)),date(period.group(2)),customer_number=customer_number,
                   totals=tuple(CostReportLine(k,v[0],v[1]) for k,v in totals.items()),positions=tuple(positions),evidence_ids=evidence_ids)
 return report,tuple(issues)


class ComdirectPlugin:
 metadata=next(x for x in APPROVED_PLUGINS if x.plugin_id=="user.comdirect-ertraege")
 def detect(self,doc):
  if not re.search("comdirect",doc.text,re.I): return ()
  from .document_information import detect_information
  information=detect_information(doc,self.metadata)
  if information: return information
  from .comdirect_documents import INFORMATION_TITLES
  for handler, pattern in INFORMATION_TITLES:
   if re.search(pattern,doc.text,re.I):
    label=next(item.document_type for item in self.metadata.handlers if item.handler_id==handler)
    return (Detection(self.metadata.plugin_id,self.metadata.version,handler,label,Decimal("0.98"),"comdirect-Informationsdokument erkannt"),)
  # 0.32.1: Wertpapierabrechnungen (z. B. Gold-ETC) enthalten einen eigenen Steuerabschnitt „Geschäftsvorgang Nr.“;
  # sie bleiben Kauf/Verkauf. Nur eine eigenständige Steuermitteilung ist geschaeftsvorgang_steuer.
  trade_note=re.search(r"Wertpapier(?:kauf|verkauf)\b",doc.text)
  for h,p in TITLES:
   if h=="geschaeftsvorgang_steuer" and trade_note: continue
   if re.search(p,doc.text,re.I|re.S):
    return (Detection(self.metadata.plugin_id,self.metadata.version,h,next(x.document_type for x in self.metadata.handlers if x.handler_id==h),Decimal("0.98"),"comdirect title recognized"),)
  return ()
 def parse(self,doc,d):
  text=doc.text; ev,fv,evidence=evidence_recorder(doc,self.metadata.plugin_id,d.handler_id,self.metadata.version)
  from .document_information import is_information, parse_information as parse_generic_information
  if is_information(self.metadata,d.handler_id):
   return parse_generic_information(doc,d,self.metadata)
  from .comdirect_documents import INFORMATION_TITLES, parse_information
  if d.handler_id in dict(INFORMATION_TITLES):
   return parse_information(doc,d,self.metadata,ev,evidence)
  title=re.search(next(p for h,p in TITLES if h==d.handler_id),text,re.I|re.S); eid=ev("document_type",title)
  if d.handler_id in {"wertpapierkauf","wertpapierverkauf"}:
   from .comdirect_documents import record_trade_document_date
   record_trade_document_date(doc,ev)
  if d.handler_id=="kostenreport_jahr":
   report,issues=_comdirect_cost_report(doc,text,ev,eid)
   return self.result(doc,d,evidence,(),issues=issues,cost_reports=(report,))
  layout = _document_layout_text(doc)
  identity = _extract_comdirect_security_identity(text, layout)
  security_name, column_wkn, column_isin = identity.name, identity.wkn, identity.isin
  # Sparplan-Abrechnungen tragen die Wertpapieridentität in der Steuerzeile
  # "Stk. n NAME , WKN / ISIN: W / I"; die Seite-1-Tabelle kann defekt sein.
  line_match = TRADE_LINE.search(text)
  line_name = line_match.group("name").strip() if line_match else None
  line_wkn = line_match.group("wkn").upper() if line_match else None
  line_isin = line_match.group("isin").upper() if line_match and _valid_isin(line_match.group("isin")) else None
  identity_conflict = bool(column_isin and line_isin and column_isin != line_isin)
  if identity_conflict:
   identity = _SecurityIdentity(identity.name, identity.wkn, None, "AMBIGUOUS", "unterschiedliche ISINs im Dokument", identity.name_rows, identity.name_source)
  elif line_match and identity.status not in {"AMBIGUOUS", "INVALID"}:
   # Die Steuerzeile "Stk. n NAME , WKN / ISIN: W / I" ist bei
   # Sparplan-Abrechnungen vollständiger als ein defekter Tabellenkopf.
   column_wkn = line_wkn or column_wkn
   column_isin = line_isin or column_isin
   status = "RECOGNIZED" if column_isin else "PARTIAL" if (column_wkn or security_name) else "NOT_FOUND"
   identity = _SecurityIdentity(security_name, column_wkn, column_isin, status, IDENTITY_REASON.get(status, ""), identity.name_rows, identity.name_source)
  if line_name:
   security_name = line_name
  global_isins = [match.group(0).upper() for match in ISIN.finditer(text) if _valid_isin(match.group(0))]
  other_isins = {value for value in global_isins if value != column_isin and value != line_isin}
  if (column_isin or line_isin) and other_isins:
   identity = _SecurityIdentity(identity.name, identity.wkn or line_wkn, None, "AMBIGUOUS", "unterschiedliche ISINs im Dokument", identity.name_rows, identity.name_source)
  isin = None if other_isins or identity.status == "AMBIGUOUS" else (column_isin or line_isin)
  if not isin and identity.status in {"NOT_FOUND", "MISSING"} and len(set(global_isins)) == 1:
   isin = global_isins[0]
  depot_m=DEPOT.search(text); depot_id=None; depots=()
  if depot_m:
   number=re.sub(r"\s", "",depot_m.group(1)); de=ev("depot_number",depot_m); depot_id=stable_id("depot","comdirect",number)
   depots=(Depot(depot_id,bank_name=fv("comdirect",de),depot_number=fv(number,de),base_currency=fv("EUR",de),depot_type=FieldValue.manual(DepotType.WERTPAPIER)),)
  if d.handler_id=="kosteninformation_mifid_ii":
   cost_patterns=(("PRODUCT_COST",r"Produktkosten[^\n]*?("+A+r")\s*EUR"),("SERVICE_COST",r"Dienstleistungskosten[^\n]*?("+A+r")\s*EUR"),("ONE_OFF_COST",r"Einmalige Kosten[^\n]*?("+A+r")\s*EUR"),("ONGOING_COST",r"Laufende Kosten[^\n]*?("+A+r")\s*EUR"),("TRANSACTION_COST",r"Transaktionskosten[^\n]*?("+A+r")\s*EUR"),("INDUCEMENT",r"Zuwendungen[^\n]*?("+A+r")\s*EUR"))
   event_id=stable_id("event",doc.document_id,d.handler_id); info_type=CostInformationType.MIFID_EX_POST if re.search(r"ex[ -]?post",text,re.I) else CostInformationType.MIFID_EX_ANTE
   costs=[]
   for kind,pattern in cost_patterns:
    m=re.search(pattern,text,re.I)
    if m:
     ce=ev(kind.lower(),m); costs.append(CostEvent(stable_id("cost",event_id,kind),event_id,kind,dec(m.group(1)),"EUR",informational=True,evidence_ids=(ce,),information_type=info_type,document_id=doc.document_id,bank_id="comdirect",depot_id=depot_id,security_id=isin))
   if not costs:
    values=[dec(x) for x in re.findall(r"("+A+r")\s*EUR",text)]; costs=[CostEvent(stable_id("cost",event_id),event_id,"MIFID_DISCLOSURE",sum(values,Decimal()),"EUR",informational=True,evidence_ids=(eid,),information_type=info_type,document_id=doc.document_id,bank_id="comdirect",depot_id=depot_id,security_id=isin)]
   from .comdirect_documents import cost_document_date
   attributes,date_issues=cost_document_date(doc,ev)
   result=self.result(doc,d,evidence,(FinancialEvent(event_id,doc.document_id,"MIFID_COST_INFORMATION",cost_events=tuple(costs),evidence_ids=(eid,)),),depots,issues=date_issues)
   return replace(result,attributes=attributes)
  if d.handler_id=="depotausgang":
   # 4.42: Depotausgang (Übertrag an eine andere Bank). Belegt: eigenes Depot, Empfänger-BLZ/-Depot, Stück, WKN/ISIN, Valuta, Referenz.
   own=re.search(r"DEPOTNR\.?:\s*(\d{6,12})",text); target=re.search(r"Z\.G\.\s*BLZ\s*(\d{8})\s*,\s*NR\s*(\d{6,12})",text)
   row=re.search(r"STK\s+("+r"\d[\d.]*(?:,\d+)?"+r")\s+([A-Z0-9]{6})\s+(\S[^\n]*)",text)
   isin_m=re.search(r"\b([A-Z]{2}[A-Z0-9]{9}\d)\b",text[row.end():]) if row else None
   valuta=re.search(r"VALUTA\s*(\d{2}\.\d{2}\.\d{2,4})",text); ref=re.search(r"AUFTRAGS-REFERENZ\s+(\S+)",text)
   if not (own and row and isin_m and valuta and _valid_isin(isin_m.group(1))):
    raise ValueError("comdirect-Depotausgang: Depot, Position, ISIN oder Valuta fehlt")
   quantity=dec(row.group(1)) if "," in row.group(1) else Decimal(row.group(1).replace(".",""))
   raw_day=valuta.group(1); transfer_day=datetime.strptime(raw_day,"%d.%m.%y" if len(raw_day)==8 else "%d.%m.%Y").date()
   isin_value=isin_m.group(1); own_number=own.group(1); reference=ref.group(1) if ref else None
   depot_id=stable_id("depot","comdirect",own_number); de=ev("depot_number",own)
   depots=(Depot(depot_id,bank_name=fv("comdirect",de),depot_number=fv(own_number,de),base_currency=fv("EUR",de),depot_type=FieldValue.manual(DepotType.WERTPAPIER)),)
   row_ev=ev("inventory_position",row); isin_ev=ev("position_isin",isin_m.group(0)); day_ev=ev("transfer_date",valuta)
   ref_ev=ev("reference",ref) if ref else None; target_ev=ev("target_depot",target) if target else None
   event_id=stable_id("event","comdirect","depotausgang",own_number,reference or raw_day,isin_value)
   details=SecurityTransferDetails(direction=TransferDirection.OUTBOUND,direction_evidence_ids=(eid,),
                                   source_depot_ref=own_number,source_depot_ref_evidence_ids=(de,),
                                   target_depot_ref=target.group(2) if target else MissingValue.UNKNOWN,target_depot_ref_evidence_ids=(target_ev,) if target else (),
                                   security_isin=isin_value,security_isin_evidence_ids=(isin_ev,),quantity=quantity,quantity_evidence_ids=(row_ev,),
                                   transfer_date=transfer_day,transfer_date_evidence_ids=(day_ev,),
                                   reference=reference or MissingValue.UNKNOWN,reference_evidence_ids=(ref_ev,) if ref_ev else ())
   movement=SecurityMovement(stable_id("security",event_id),event_id,isin_value,-quantity,(row_ev,),depot_id)
   event=FinancialEvent(event_id,doc.document_id,"TRANSFER_OUT",transfer_day,security_movements=(movement,),evidence_ids=tuple(x for x in (eid,row_ev,isin_ev,day_ev,ref_ev,target_ev) if x),
                        security_name=" ".join(row.group(3).split()),security_wkn=row.group(2),security_isin=isin_value,security_identity_evidence_ids=(isin_ev,),
                        bank_reference=reference or MissingValue.UNKNOWN,bank_reference_status="RECOGNIZED" if reference else "MISSING",
                        bank_reference_evidence_ids=(ref_ev,) if ref_ev else (),transfer_details=details)
   return self.result(doc,d,evidence,(event,),depots)
  if d.handler_id=="ertragsthesaurierung":
   # 4.40: thesaurierter Ertrag ohne Barausschüttung; Steuer steht in der separaten Steuermitteilung. Keine Geld-/Stückbewegung.
   holding=re.search(r"STK\s+("+A+r")\s+([A-Z]{2}[A-Z0-9]{9}\d)",text)
   head=re.search(r"per\s+("+D+r")\s+([A-Z0-9]{6})\s+(\S[^\n]*)",text)
   per_unit=re.search(r"([A-Z]{3})\s+("+A+r")\s+Thesaurierung\s+pro\s+St.ck(?:\s+f.r\s+Gesch.ftsjahr\s+(\S+)\s+bis\s+(\S+))?",text)
   inflow=re.search(r"Zuflu(?:ß|ss)\s*:\s*("+D+r")",text)
   reference=re.search(r"Referenz-Nr\.\s*([A-Z0-9]+)",text)
   if not holding or not per_unit or not inflow or not _valid_isin(holding.group(2)):
    raise ValueError("comdirect-Ertragsthesaurierung: Bestand, ISIN, Satz je Stück oder Zuflussdatum fehlt")
   isin_value=holding.group(2); event_id=stable_id("event",doc.document_id,d.handler_id,isin_value)
   evidence_ids=tuple(ev(name,match) for name,match in (("holding",holding),("accumulation_per_unit",per_unit),("accrual_date",inflow)))
   identity_evidence=(evidence_ids[0],)+((ev("security_name",head),) if head else ())
   attributes={"quantity":holding.group(1),"accumulation_per_unit":per_unit.group(2),"accumulation_currency":per_unit.group(1),
               "accrual_date":inflow.group(1),"income_kind":"ertragsthesaurierung"}
   if per_unit.group(3): attributes.update(fiscal_year_from=per_unit.group(3),fiscal_year_to=per_unit.group(4))
   if reference: ev("tax_notice_reference",reference); attributes["tax_notice_reference"]=reference.group(1)
   event=FinancialEvent(event_id,doc.document_id,"ACCUMULATION_NOTICE",date(inflow.group(1)),evidence_ids=(eid,*evidence_ids),
                        security_name=" ".join(head.group(3).split()) if head else MissingValue.UNKNOWN,
                        security_wkn=head.group(2) if head else MissingValue.UNKNOWN,security_isin=isin_value,
                         security_identity_evidence_ids=identity_evidence,event_date_evidence_ids=(evidence_ids[2],))
   result=self.result(doc,d,evidence,(event,),depots)
   return replace(result,attributes=attributes)
  if d.handler_id in {"vorabpauschale","investment_ausschuettung","dividende_steuer_inland","verkauf_investmentfonds_steuer","einloesung_steuer","freistellungsauftrag_aenderung","geschaeftsvorgang_steuer","steuerkorrektur"}:
   # 4.58: „Steuerliche Behandlung: Geschäftsvorgang Nr. … vom …“ – Steuermitteilung zu einer Neuabrechnung (z. B. nach
   # Storno einer Dividende); Aufbau wie die übrigen Mitteilungen, Bezug über Wertpapier, Valuta und Referenz-Nr.
   by_customer=False
   if depot_id is None:
    customer=TAX_CUSTOMER.search(text)
    if customer:
     # Wie im Finanzreport: Ohne eigene Depotnummer ist die Kundennummer die Depotkennung.
     by_customer=True; number=customer.group(1); de=ev("depot_number",number,offset=customer.start(1)); depot_id=stable_id("depot","comdirect",number)
     depots=(Depot(depot_id,bank_name=fv("comdirect",de),depot_number=fv(number,de),base_currency=fv("EUR",de),depot_type=FieldValue.manual(DepotType.WERTPAPIER)),)
   event_id=stable_id("event",doc.document_id,d.handler_id,isin); comps=tuple(TaxComponent(k,dec(m.group(1)),"EUR") for k,p in TAX for m in [re.search(p,text,re.I)] if m)
   # 4.22: Steuermitteilung zum (fiktiven) Fondsverkauf. Sie bewegt weder Geld noch Stücke; der Verkauf selbst
   # (bzw. bei der Investmentsteuerreform 2018 der fiktive Verkauf zum 31.12.2017) ist nur steuerlich wirksam.
   sale_notice=None
   if d.handler_id=="verkauf_investmentfonds_steuer":
    treatment=re.search(r"Steuerliche\s*Behandlung:\s*(Storno\s*-\s*)?(Fiktiver\s+)?Verkauf[^\n]*",text,re.I)
    sale_notice=("FICTIONAL_SALE" if treatment and treatment.group(2) else "SALE")+("_REVERSAL" if treatment and treatment.group(1) else "")
   # 0.10.9: Steuerwerte nur aus dem Hauptteil; der Anhang „Hinweise zur Ermittlung“ wiederholt Grundlagen (älteres Layout).
   main_end=min([index for index in (text.find("Bisher einbehaltene"),text.find("Hinweise zur Ermittlung")) if index>=0] or [len(text)])
   main=text[:main_end]
   advance=re.search(r"Vorabpauschale\s+EUR\s+("+A+r")",text,re.I); fsa=TAX_FSA_USED.search(main) or FSA_CONSUMPTION.search(text); stated_tax_year=TAX_YEAR.search(text)
   loss=TAX_LOSS_USED.search(main); basis_before=TAX_BASIS_BEFORE.search(main); basis_after=TAX_BASIS_AFTER.search(main); basis_plain=TAX_BASIS_PLAIN.search(main)
   gross=TAX_GROSS.search(main); stated_withheld=TAX_WITHHELD.search(main); state_rows,state_segment=_tax_year_state_rows(text)
   # Bemessungsgrundlage vor Verrechnung; steuerpflichtig = „nach Verlustverrechnung“, im alten Layout ohne
   # Freistellungs-/Verlustzeile die einzige Grundlage. Sonst bleibt „steuerpflichtig“ unbekannt.
   basis=basis_before or basis_plain
   taxable=basis_after or (basis_plain if not basis_before and not fsa and not loss else None)
   credit_valuta=re.search(r"(?:Gutschrift|Belastung)\s+erfolgt\s+mit\s+Valuta\s*("+D+r")",text,re.I)
   partial=TAX_PARTIAL.search(text); accrual=re.search(r"(?:steuerlicher Zufluss|Zuflussdatum)\s*("+D+r")",text,re.I) or TAX_TREATMENT_DATE.search(text); booking=re.search(r"Buchungstag\s*("+D+r")",text,re.I)
   if d.handler_id=="steuerkorrektur":
    # 0.69.1: Steuerkorrektur Vorjahr – die „Ermittelte Differenz Steuerbemessungsgrundlage“ ist die Änderung der
    # Bemessungsgrundlage, die die Bank in die Verrechnungstöpfe des laufenden Jahres bucht (die darunter genannte
    # Steuerbemessungsgrundlage 0,00 ist das Ergebnis nach Freistellung). Stichtag ist das Belegdatum.
    difference=re.search(r"Ermittelte\s+Differenz\s+Steuerbemessungsgrundlage\s*(?:\(\d+\))?\s*(?:EUR)?\s*(-?"+A+r")",main,re.I)
    basis=difference; taxable=None
    if difference:
     difference_date=re.search(r"Datum:\s*("+D+r")",text)
     if difference_date and not accrual: accrual=difference_date
   if sale_notice:
    # Bemessungsgrundlage: bei fiktivem Verkauf meist gestundet; nur ein belegter Betrag wird übernommen.
    taxable=re.search(r"(?:Gestundete\s+)?Steuerbemessungsgrundlage(?:\s*\(\d+\))?\s*(?:EUR)?\s*(-?"+A+r")",text,re.I)
   withheld=abs(dec(stated_withheld.group(1))) if stated_withheld else sum((x.amount for x in comps),Decimal())
   # 4.57: Änderung des Freistellungsauftrags – nachträglich in Anspruch genommener Freistellungsauftrag, die Steuern
   # werden erstattet („erstattete Steuern“). Steuerbestandteile bleiben vorzeichenlos; die Richtung trägt die Art
   # TAX_REFUND, der tatsächliche Steuerabzug ist negativ (Erstattung). Geld bucht der Konto-/Finanzreport.
   refund=re.search(r"erstattete\s+Steuern\s*(?:EUR)?\s*(-?\d[\d.]*,\d+)",main,re.I) if d.handler_id=="freistellungsauftrag_aenderung" else None
   if refund: withheld=-abs(dec(refund.group(1)))
   year_state=None
   if state_rows:
    first,second=state_rows[0][1],state_rows[1][1]
    year_state=TaxYearState(state_rows[0][0],*first,*second,evidence_ids=(ev("tax_year_state",state_segment.strip()),))
   identity_name_excerpt=_original_excerpt(doc,(identity.name_source,*identity.name_rows,security_name)) if security_name else None
   identity_wkn_excerpt=_original_excerpt(doc,(column_wkn,)) if column_wkn else None
   identity_isin_excerpt=_original_excerpt(doc,(isin,)) if isin else None
   identity_issues=[]
   if security_name and not identity_name_excerpt:
    identity_issues.append(Issue(stable_id("issue",event_id,"security-name-evidence"),"COMDIRECT_SECURITY_NAME_UNVERIFIED",IssueSeverity.WARNING,
                                 "Wertpapiername im PDF-Text nicht belegbar; Name bleibt leer.",event_id=event_id,nature=IssueNature.MISSING_INFORMATION))
   if identity.status in {"AMBIGUOUS","INVALID"}:
    identity_issues.append(Issue(stable_id("issue",event_id,"security-identity",identity.status),"COMDIRECT_SECURITY_"+identity.status,IssueSeverity.WARNING,
                                 identity.reason or "Wertpapieridentität muss manuell geprüft werden.",event_id=event_id,nature=IssueNature.UNSECURED_ASSIGNMENT))
   accrual_evidence=ev("tax_accrual_date",accrual) if accrual else None
   tax_year_evidence=ev("tax_year",stated_tax_year) if stated_tax_year else ev("tax_year",accrual) if accrual else None
   consumption_evidence=ev("exemption_order_consumed",fsa) if fsa else None
   tax_year=int(stated_tax_year.group(1)) if stated_tax_year else date(accrual.group(1)).year if accrual else None
   if tax_year is None and year_state is not None:
    # 0.10.8: ohne andere Jahresangabe ist das Jahr der Jahresstand-Tabelle belegt (z. B. fiktiver Verkauf 31.12.2017).
    tax_year=year_state.tax_year; tax_year_evidence=year_state.evidence_ids[0]
   tax=TaxEvent(
       stable_id("tax",event_id),event_id,"ADVANCE_TAX" if d.handler_id=="vorabpauschale" else "TAX_REFUND" if refund else sale_notice or d.handler_id,
       comps,evidence_ids=(eid,),depot_id=depot_id,isin=isin,bank_id="comdirect",tax_year=tax_year,
       tax_year_evidence_ids=(tax_year_evidence,) if tax_year_evidence else (),
       accrual_date=date(accrual.group(1)) if accrual else None,
       accrual_date_evidence_ids=(accrual_evidence,) if accrual_evidence else (),
       booking_date=date(booking.group(1)) if booking else MissingValue.NOT_FOUND,
       # 0.10.9: Valuta der Gutschrift/Belastung laut Mitteilung ("Die Gutschrift erfolgt mit Valuta TT.MM.JJJJ").
       value_date=date(credit_valuta.group(1)) if credit_valuta else MissingValue.NOT_FOUND,
       advance_before_partial_exemption=dec(advance.group(1)) if advance else MissingValue.NOT_FOUND,
       assessment_basis=dec(basis.group(1)) if basis else MissingValue.NOT_FOUND,
       taxable_amount=dec(taxable.group(1)) if taxable else MissingValue.NOT_FOUND,
       gross_income=dec(gross.group(1)) if gross else MissingValue.NOT_FOUND,
       year_state=year_state,
       exemption_order_used=dec(fsa.group(1)) if fsa else MissingValue.UNKNOWN,
       exemption_order_used_evidence_ids=(consumption_evidence,) if consumption_evidence else (),
       loss_offset_used=dec(loss.group(1)) if loss else MissingValue.UNKNOWN,
       partial_exemption_rate=dec(partial.group(1))/Decimal("100") if partial else MissingValue.UNKNOWN,
       actually_withheld_tax=withheld)
   identity_evidence=tuple(ev(field,excerpt)
                           for field,value,excerpt in (("security_name",security_name,identity_name_excerpt),
                                                       ("security_wkn",column_wkn,identity_wkn_excerpt),
                                                       ("security_isin",isin,identity_isin_excerpt)) if value and excerpt)
   events=(FinancialEvent(event_id,doc.document_id,"ADVANCE_TAX" if d.handler_id=="vorabpauschale" else "TAX_NOTICE",
                          tax_events=(tax,),evidence_ids=(eid,),
                          security_name=(security_name if identity_name_excerpt else MissingValue.NOT_FOUND),
                          security_wkn=column_wkn if identity_wkn_excerpt else MissingValue.NOT_FOUND,
                          security_isin=isin if identity_isin_excerpt else MissingValue.NOT_FOUND,
                          security_identity_evidence_ids=identity_evidence),)
   calculations=(); carryforwards=()
   if d.handler_id=="vorabpauschale":
    calculations=(AdvanceTaxCalculation(tax.tax_event_id,MissingValue.UNKNOWN,MissingValue.UNKNOWN,MissingValue.UNKNOWN,tax.advance_before_partial_exemption,tax.taxable_amount,withheld,comps,approval_status=TaxApprovalStatus.SYNTHETIC_ONLY),)
    # Vortrag = Bemessungsgrundlage vor Freistellung/Verlustverrechnung (wie bis 0.10.7), nicht der steuerpflichtige Rest.
    carry=tax.assessment_basis if isinstance(tax.assessment_basis,Decimal) else tax.taxable_amount
    if depot_id and isin and tax.tax_year and isinstance(carry,Decimal): carryforwards=(AdvanceTaxCarryforward(stable_id("carryforward",tax.tax_event_id),tax.tax_event_id,depot_id,isin,tax.tax_year,carry,(eid,)),)
   # 4.55 (Schema 1.22.0): Jahresstand der Steuermitteilung zusätzlich im bankneutralen Schema der Verlustverrechnung.
   loss_offsets=()
   state_day=next((value for value in (tax.value_date,tax.booking_date,tax.accrual_date) if hasattr(value,"isoformat")),None)
   if state_day is None:
    # Steuerkorrektur ohne Valuta/Zufluss: Stand zum Belegdatum („Datum: TT.MM.JJJJ“).
    dated=re.search(r"Datum:\s*(\d{2}\.\d{2}\.\d{4})",text)
    state_day=date(dated.group(1)) if dated else None
   if year_state is not None and state_day is not None:
    s=year_state
    pots=(LossOffsetPotState(LossOffsetPot.STOCK_BALANCE,s.stock_balance_before,s.stock_balance_after,s.evidence_ids),
          LossOffsetPotState(LossOffsetPot.OTHER_BALANCE,s.other_balance_before,s.other_balance_after,s.evidence_ids),
          LossOffsetPotState(LossOffsetPot.FOREIGN_TAX,s.creditable_foreign_tax_before,s.creditable_foreign_tax_after,s.evidence_ids),
          LossOffsetPotState(LossOffsetPot.CREDITED_FOREIGN_TAX,s.credited_foreign_tax_before,s.credited_foreign_tax_after,s.evidence_ids),
          LossOffsetPotState(LossOffsetPot.EXEMPTION_REMAINING,s.exemption_available_before,s.exemption_available_after,s.evidence_ids))
    taxes=(LossOffsetTax("CAPITAL_GAINS_TAX",0,MissingValue.UNKNOWN,s.capital_gains_tax_before,s.capital_gains_tax_after,evidence_ids=s.evidence_ids),
           LossOffsetTax("SOLIDARITY_SURCHARGE",0,MissingValue.UNKNOWN,s.solidarity_surcharge_before,s.solidarity_surcharge_after,evidence_ids=s.evidence_ids),
           LossOffsetTax("CHURCH_TAX",0,MissingValue.UNKNOWN,s.church_tax_before,s.church_tax_after,evidence_ids=s.evidence_ids))
    depot_number=next((_value_of(x.depot_number) for x in depots if x.depot_id==depot_id),None) if depot_id else None
    loss_offsets=(LossOffsetStatement(stable_id("loss-offset","comdirect",tax.tax_event_id),doc.document_id,"comdirect",LossOffsetSource.TAX_NOTICE_STATE,
                                      s.tax_year,state_day,depot_number=depot_number or MissingValue.UNKNOWN,pots=pots,taxes=taxes,evidence_ids=s.evidence_ids),)
   result=self.result(doc,d,evidence,events,depots,issues=tuple(identity_issues),tax_calculations=calculations,tax_carryforwards=carryforwards,loss_offsets=loss_offsets)
   # 0.71.2: Die Kundennummer gilt für alle Depots des Kunden; die Herkunft bleibt deshalb erkennbar.
   return replace(result,attributes={**result.attributes,"depot_number_source":"CUSTOMER_NUMBER"}) if by_customer else result
  return self.transaction(doc,d,evidence,ev,fv,depots,depot_id,isin,eid,security_name,column_wkn,column_isin,identity)
 def transaction(self,doc,d,evidence,ev,fv,depots,depot_id,isin,eid,security_name=None,column_wkn=None,column_isin=None,identity=None):
  text=doc.text; h=d.handler_id; kind="BUY" if h=="wertpapierkauf" else "SELL" if h=="wertpapierverkauf" else "REDEMPTION" if h=="einloesung" else "DIVIDEND"
  # P7 (0.66.0): Barabgeltung der Bruchteile nach Fondsfusion. Ausgebucht wird der alte Fonds unter „unter Ausbuchung
  # von:“ (Name, „Wertpapier-Kenn-Nr.“, „STK -n“); der Kopf nennt den neuen Fonds. Steuern kommen per Steuermitteilung.
  fraction=FUSION_FRACTION.search(text) if h=="wertpapierverkauf" else None
  if fraction:
   security_name=fraction.group("name").strip(); column_wkn=fraction.group("wkn").upper(); isin=None
   identity=_SecurityIdentity(security_name,column_wkn,None,"PARTIAL",IDENTITY_REASON.get("PARTIAL",""),(security_name,),security_name)
  reversal=DIVIDEND_REVERSAL.search(text) if kind=="DIVIDEND" else None
  if reversal:
   kind="REVERSAL"
  # Werte aus der "Steuerlichen Behandlung" sind nur Ersatz, wenn die Abrechnung selbst keinen Wert liefert.
  tax_section=re.search(r"Steuerliche\s*Behandlung",text); head=text[:tax_section.start()] if tax_section else text
  quantity_match=fraction if fraction else NENNWERT_QTY.search(head) or QTY.search(head) or QTY.search(text)
  qty=dec(fraction.group("qty")) if fraction else dec(quantity_match.group(1)) if quantity_match and dec(quantity_match.group(1))>0 else None
  line_match=TRADE_LINE.search(text)
  exec_match=TRADE_EXECUTION.search(head)
  cipher=None if exec_match else _cipher_trade(head,text[len(head):])
  if cipher: qty=cipher[0]
  if quantity_match is None and cipher is None and line_match is not None:
   candidate=dec(line_match.group("qty"))
   if candidate>0: qty=candidate
  if quantity_match is None and qty is None and exec_match is not None and exec_match.group("qty"):
   candidate=dec(exec_match.group("qty"))
   if candidate>0: qty=candidate
  settlement=SETTLE.search(text,reversal.end() if reversal else 0); valuta=(FUSION_VALUTA if fraction else VALUTA).search(text)
  column_date=_settlement_column_date(text) if valuta is None else None
  if reversal and settlement and (settlement.group("dir") or "").lower()!="lasten":
   settlement=None
  event_id=stable_id("event",doc.document_id,h,isin,settlement.group("a") if settlement else "")
  adjustment=LIQUIDATION_ADJUSTMENT.search(head) if kind=="REDEMPTION" else None
  issues=[]
  identity = identity or _SecurityIdentity()
  labelled_wkn = next((match.group(1).upper() for match in WKN.finditer(text)), None)
  if labelled_wkn and not re.fullmatch(r"[A-Z0-9]{6}", labelled_wkn):
   labelled_wkn = None
  resolved_wkn = column_wkn or labelled_wkn or (line_match.group("wkn").upper() if line_match else None)
  # Der Name stammt ggf. aus dem Layouttext (andere Spaltenfolge/Zeichenabstände);
  # als Evidence zählt nur Originaltext der Seiten, sonst bleibt der Name leer.
  name_excerpt=_original_excerpt(doc,(identity.name_source,*identity.name_rows,security_name)) if security_name else None
  if security_name and not name_excerpt:
   issues.append(Issue(stable_id("issue",event_id,"security-name-evidence"),"COMDIRECT_SECURITY_NAME_UNVERIFIED",IssueSeverity.WARNING,
                       "Wertpapiername im PDF-Text nicht belegbar; Name bleibt leer.",event_id=event_id,nature=IssueNature.MISSING_INFORMATION))
   security_name=None
  if identity.status in {"AMBIGUOUS", "INVALID"}:
   issues.append(Issue(stable_id("issue", event_id, "security-identity", identity.status),
                       "COMDIRECT_SECURITY_" + identity.status, IssueSeverity.WARNING,
                       identity.reason or "Wertpapieridentität muss manuell geprüft werden.",
                       event_id=event_id, nature=IssueNature.UNSECURED_ASSIGNMENT))
  for code,missing,message in (("COMDIRECT_SECURITY_MISSING",not (isin or resolved_wkn),"Wertpapieridentität fehlt."),("COMDIRECT_QUANTITY_MISSING",qty is None,"Stückzahl fehlt."),("COMDIRECT_SETTLEMENT_MISSING",settlement is None,"Settlementbetrag fehlt.")):
   if missing: issues.append(Issue(stable_id("issue",event_id,code),code,IssueSeverity.WARNING,message,event_id=event_id,nature=IssueNature.MISSING_INFORMATION))
  if kind in {"BUY","SELL","REDEMPTION"} and exec_match is None and cipher is None and CIPHER_TRADE.search(head) and not (PRICE.search(head) and MARKET_VALUE.search(head)):
   issues.append(Issue(stable_id("issue",event_id,"COMDIRECT_TRADE_VALUES_UNRESOLVED"),"COMDIRECT_TRADE_VALUES_UNRESOLVED",IssueSeverity.WARNING,
                       "Kurs und Kurswert stehen in einer defekten eingebetteten Schrift und sind nicht eindeutig entschlüsselbar; sie bleiben leer.",
                       event_id=event_id,nature=IssueNature.MISSING_INFORMATION))
  event_ev=ev("economic_event",settlement if settlement else re.search(next(p for x,p in TITLES if x==h),text,re.I|re.S)); iban=IBAN.search(text); account_id=None; accounts=()
  event_date=date(valuta.group(1)) if valuta else column_date[0] if column_date else None
  event_date_type="value_date" if valuta or column_date and column_date[1]=="value_date" else "booking_date" if column_date else MissingValue.UNKNOWN
  event_date_evidence=ev(event_date_type,valuta if valuta else column_date[2]) if valuta or column_date else None
  event_evidence=(event_ev,)+( (event_date_evidence,) if event_date_evidence else () )
  if reversal:
   reversal_ev=ev("dividend_reversal",reversal)
   event_evidence+=(reversal_ev,)
   missing_reversal_cash=[]
   if not settlement: missing_reversal_cash.append("Belastungsbetrag/-richtung oder Währung")
   if not iban: missing_reversal_cash.append("Kontokennung")
   if not event_date: missing_reversal_cash.append("Valuta oder Buchungstag")
   if missing_reversal_cash:
    issues.append(Issue(stable_id("issue",event_id,"reversal-cash-unconfirmed"),"COMDIRECT_REVERSAL_CASH_UNCONFIRMED",IssueSeverity.WARNING,
                        "Storno-Geldbewegung bleibt erwartet; nicht eindeutig belegt: "+", ".join(missing_reversal_cash)+".",
                        evidence_id=reversal_ev,event_id=event_id,nature=IssueNature.MISSING_INFORMATION))
   issues.append(Issue(stable_id("issue",event_id,"dividend-reversal"),"COMDIRECT_DIVIDEND_REVERSAL_UNLINKED",
                       IssueSeverity.WARNING,"Dividendenstorno: Originalbuchung und gebuchten Endbetrag separat abgleichen.",
                       evidence_id=reversal_ev,event_id=event_id,nature=IssueNature.UNSECURED_ASSIGNMENT))
  if adjustment:
   adjustment_ev=ev("liquidation_adjustment",adjustment)
   event_evidence+=(adjustment_ev,)
   if quantity_match:
    event_evidence+=(ev("reference_holding_quantity",quantity_match),)
   issues.append(Issue(stable_id("issue",event_id,"liquidation-adjustment"),"COMDIRECT_LIQUIDATION_ADJUSTMENT_UNCONFIRMED",
                       IssueSeverity.WARNING,"Liquidationsnachzahlung: Der gebuchte Endbetrag ist separat zu belegen.",
                       evidence_id=adjustment_ev,event_id=event_id,nature=IssueNature.MISSING_INFORMATION))
  if iban:
   iban_value=re.sub(r"\s","",iban.group(0)); ie=ev("iban",iban); account_id=stable_id("account","comdirect",iban_value); accounts=(Account(account_id,bank_name=fv("comdirect",ie),iban=fv(iban_value,ie),currency=fv("EUR",ie)),)
  links=()
  if depot_id and account_id:
   links=(DepotAccountLink(stable_id("depot-account",depot_id,account_id,doc.document_id),depot_id,account_id,fv("SETTLEMENT",ie),valid_from=fv(date(valuta.group(1)),event_ev) if valuta else FieldValue.unknown(),is_default=FieldValue.manual(False)),)
  cash=()
  security=()
  if settlement:
    sign=-1 if kind=="BUY" or (settlement.group("dir") or "").lower()=="lasten" else 1
    cash_status=CashStatus.ACTUAL if account_id and (not reversal or event_date is not None) and not adjustment else CashStatus.EXPECTED
    movement_type=(CashMovementType.REVERSAL if reversal else CashMovementType.OTHER if adjustment else CashMovementType.SECURITY_BUY if kind=="BUY" else
                   CashMovementType.SECURITY_SELL if kind in {"SELL","REDEMPTION"} else CashMovementType.DIVIDEND_CREDIT)
    cash=(CashMovement(stable_id("cash",event_id),event_id,dec(settlement.group("a"))*sign,settlement.group("cur"),cash_status,
                       account_id=account_id,evidence_ids=event_evidence,status_evidence_ids=event_evidence,
                       value_date=date(valuta.group(1)) if valuta else MissingValue.UNKNOWN,
                       value_date_evidence_ids=(event_ev,) if valuta else (),movement_type=movement_type),)
  # A dividend credit carries identity but is not a purchase, sale or depot
  # position change.  Never synthesize a SecurityMovement for it.
  security=() if adjustment or kind not in {"BUY", "SELL", "REDEMPTION"} or not(qty and isin) else (SecurityMovement(stable_id("security",event_id),event_id,isin,qty if kind=="BUY" else -qty,(event_ev,),depot_id),)
  fees=tuple(FeeEvent(stable_id("fee",event_id,k),"trading",k,dec(m.group(1)),"EUR",date(valuta.group(1)) if valuta else date("01.01.1970"),FeeEffect.INCLUDED_IN_SETTLEMENT,doc.document_id,"comdirect",depot_id=depot_id,account_id=account_id,security_id=isin,transaction_id=event_id,evidence_ids=(event_ev,)) for k,p in FEE for m in [re.search(p,text,re.I)] if m)
  # Nur Käufe: dort ist die Belastung vor Steuern genau Kurswert plus Entgelte; Klartextgebühren haben Vorrang.
  if kind=="BUY" and cipher and not fees:
   fees=tuple(FeeEvent(stable_id("fee",event_id,k),"trading",k,amount,"EUR",date(valuta.group(1)) if valuta else date("01.01.1970"),FeeEffect.INCLUDED_IN_SETTLEMENT,doc.document_id,"comdirect",depot_id=depot_id,account_id=account_id,security_id=isin,transaction_id=event_id,evidence_ids=(event_ev,)) for k,amount in _cipher_fees(head,text[len(head):],cipher))
  # P8: ausdrücklich vom Emittenten einbehaltene Steuern sind Steuerdetails der Dividende, keine comdirect-Steuern.
  issuer_components=issuer_withheld_components(text) if kind in {"DIVIDEND","REVERSAL"} else ()
  issuer_by_tax_kind={special.removeprefix("ISSUER_WITHHELD_"):amount for special,amount,_excerpt in issuer_components}
  # Die "Steuerliche Behandlung" eines Kaufs wirkt nur auf den Verrechnungstopf; ihre 0,00-Zeilen sind keine einbehaltene Steuer.
  comps=tuple(TaxComponent(k,dec(m.group(1)),"EUR") for k,p in TAX for m in [re.search(p,text,re.I)]
             if m and k not in issuer_by_tax_kind and (kind!="BUY" or dec(m.group(1))>0))
  comps+=tuple(TaxComponent(special,amount,"EUR",(ev("issuer_withheld_tax",excerpt),))
               for special,amount,excerpt in issuer_components)
  gross_income=None
  if issuer_components and settlement:
   printed_gross=GROSS.search(text)
   gross_amount=dec(printed_gross.group("a")) if printed_gross else dec(settlement.group("a"))+sum((amount for _special,amount,_excerpt in issuer_components),Decimal(0))
   gross_income=-gross_amount if reversal else gross_amount
  taxes=(TaxEvent(stable_id("tax",event_id),event_id,"REVERSAL_CORRECTION" if reversal else "WITHHOLDING",comps,evidence_ids=(event_ev,),depot_id=depot_id,isin=isin,bank_id="comdirect",account_id=account_id,
                  gross_income=gross_income if gross_income is not None else MissingValue.UNKNOWN),) if comps or gross_income is not None else ()
  trades=()
  if not adjustment and kind in {"BUY","SELL","REDEMPTION"}:
   pm=(FUSION_PRICE if fraction else PRICE).search(head); mm=MARKET_VALUE.search(head); gm=GROSS.search(head); fx=FX.search(head); nm=NAME.search(text); tm=(FUSION_TRADE_DATE if fraction else TRADE_DATE).search(text); xm=EXECUTION_DATE.search(text); dm=TRADE_DAY.search(text)
   name_value=nm.group(1).strip() if nm else None
   if name_value and not re.sub(r"[/\s]|WPKNR|WKN|ISIN","",name_value,flags=re.I): name_value=None
   if not name_value: name_value=security_name
   price=dec(pm.group("a")) if pm else (dec(exec_match.group("price")) if exec_match else cipher[1] if cipher else None)
   market=dec(mm.group("a")) if mm else (dec(exec_match.group("market")) if exec_match else cipher[2] if cipher else None)
   trades=(SecurityTrade(stable_id("trade",event_id),event_id,kind,name_value or MissingValue.NOT_FOUND,isin or MissingValue.NOT_FOUND,resolved_wkn or MissingValue.NOT_FOUND,qty if qty is not None else MissingValue.NOT_FOUND,date(tm.group(1)) if tm else (date(dm.group(1)) if dm else MissingValue.NOT_FOUND),date(xm.group(1)) if xm else MissingValue.NOT_FOUND,date(valuta.group(1)) if valuta else column_date[0] if column_date and column_date[1]=="value_date" else MissingValue.NOT_FOUND,price if price is not None else MissingValue.NOT_FOUND,(pm.group("cur1") or pm.group("cur2")) if pm and (pm.group("cur1") or pm.group("cur2")) else ("EUR" if price is not None and not pm else MissingValue.NOT_FOUND),market if market is not None else MissingValue.NOT_FOUND,dec(gm.group("a")) if gm else MissingValue.NOT_FOUND,dec(fx.group(1)) if fx else MissingValue.NOT_FOUND,dec(settlement.group("a")) if settlement else MissingValue.NOT_FOUND,settlement.group("cur") if settlement else MissingValue.NOT_FOUND,depot_id,account_id,event_evidence,
                      booking_date=column_date[0] if column_date and column_date[1]=="booking_date" else MissingValue.UNKNOWN,
                      booking_date_evidence_ids=(event_date_evidence,) if column_date and column_date[1]=="booking_date" else ()),)
  identity_evidence=tuple(ev(label,name_excerpt if label=="security_name" else value)
                          for label,value in (("security_wkn",resolved_wkn),("security_isin",isin),("security_name",security_name)) if value)
  reference_matches=tuple(BANK_REFERENCE.finditer(text))
  reference_values=tuple(re.sub(r"\s+","",match.group(1)) for match in reference_matches)
  valid_references=tuple(value for value in reference_values if 8 <= len(value) <= 40)
  invalid_references=tuple(value for value in reference_values if not 8 <= len(value) <= 40)
  distinct_references=tuple(dict.fromkeys(valid_references))
  if len(distinct_references) > 1:
   reference=MissingValue.NOT_FOUND; reference_status="AMBIGUOUS"
  elif invalid_references:
   reference=MissingValue.NOT_FOUND; reference_status="INVALID"
  elif distinct_references:
   reference=distinct_references[0]; reference_status="RECOGNIZED"
  else:
   reference=MissingValue.UNKNOWN; reference_status="MISSING"
  reference_evidence=tuple(ev("bank_reference",match) for match in reference_matches)
  if reference_status in {"AMBIGUOUS", "INVALID"}:
   issues.append(Issue(stable_id("issue", event_id, "bank-reference", reference_status),
                       "COMDIRECT_BANK_REFERENCE_" + reference_status, IssueSeverity.WARNING,
                       "Bankreferenz ist nicht eindeutig bzw. formal ungültig.", event_id=event_id,
                       nature=IssueNature.UNSECURED_ASSIGNMENT))
  exchange_rates=()
  explicit_rates=tuple(EXPLICIT_FX_PAIR.finditer(text)) if kind in {"BUY","SELL","REDEMPTION"} else ()
  if len(explicit_rates)==1:
   rate_match=explicit_rates[0]
   base=rate_match.group("base").upper(); quote=rate_match.group("quote").upper()
   rate_evidence=ev("exchange_rate",rate_match)
   if base!=quote:
    exchange_rates=(ExchangeRate(stable_id("exchange-rate",event_id,base,quote,rate_match.group("rate")),event_id,
                                  dec(rate_match.group("rate")),base,quote,
                                  date(rate_match.group("date")) if rate_match.group("date") else MissingValue.UNKNOWN,
                                  MissingValue.UNKNOWN,(rate_evidence,)),)
   else:
    issues.append(Issue(stable_id("issue",event_id,"exchange-rate"),"COMDIRECT_EXCHANGE_RATE_INVALID",IssueSeverity.WARNING,
                        "Wechselkurs muss zwei verschiedene, ausdrücklich genannte Währungen enthalten.",rate_evidence,event_id,
                        IssueNature.MISSING_INFORMATION))
  elif len(explicit_rates)>1:
   rate_evidence=ev("exchange_rate_ambiguous","\n".join(match.group(0) for match in explicit_rates))
   issues.append(Issue(stable_id("issue",event_id,"exchange-rate-ambiguous"),"COMDIRECT_EXCHANGE_RATE_AMBIGUOUS",IssueSeverity.WARNING,
                       "Mehrere Wechselkurse im Beleg lassen sich diesem Vorgang nicht eindeutig zuordnen.",rate_evidence,event_id,
                       IssueNature.UNSECURED_ASSIGNMENT))
  event=FinancialEvent(event_id,doc.document_id,kind,event_date,cash,security,tax_events=taxes,fee_events=fees,evidence_ids=event_evidence,trades=trades,security_name=security_name or MissingValue.UNKNOWN,security_wkn=resolved_wkn or MissingValue.UNKNOWN,security_isin=isin or MissingValue.UNKNOWN,security_identity_evidence_ids=identity_evidence,bank_reference=reference,bank_reference_status=reference_status,bank_reference_evidence_ids=reference_evidence,
                       event_date_type=event_date_type,event_date_evidence_ids=(event_date_evidence,) if event_date_evidence else (),
                       exchange_rates=exchange_rates,reversal_details=_reversal_details(text,ev) if reversal else None); return self.result(doc,d,evidence,(event,),depots,accounts,tuple(issues),links)
 def result(self,doc,d,evidence,events,depots=(),accounts=(),issues=(),links=(),tax_calculations=(),tax_carryforwards=(),loss_offsets=(),cost_reports=()): return ParsedDocument(stable_id("result",doc.document_id,self.metadata.version),doc.document_id,self.metadata.plugin_id,self.metadata.version,d.handler_id,events=events,evidence=tuple(evidence),issues=issues,depots=depots,accounts=accounts,depot_account_links=links,tax_calculations=tax_calculations,tax_carryforwards=tax_carryforwards,loss_offsets=loss_offsets,cost_reports=cost_reports)

FR_NAMES=("Girokonto","Tagesgeld PLUS-Konto","Tagesgeld PLUS","Tagesgeldkonto","Verrechnungskonto","O&F-Konto")
FR_ACCOUNT_LINE=re.compile(r"^("+"|".join(FR_NAMES)+r")\s+(DE(?:\s*\d){20})(?:\s+([+-]?"+A+r"))?(?:\s+([A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?))?$")
# Historische Layouts nennen die IBANs je Konto nur im Hinweisblock "Für Ihre Überweisungen ...".
FR_LABELLED_IBAN=re.compile(r"^-?\s*(Girokonto|Tagesgeld PLUS(?:-Konto)?|Tagesgeldkonto|Verrechnungskonto|O&F-Konto)\s*:\s*Konto\s+\d+\s+IBAN\s+(DE(?:\s*\d){20})")
FR_HEADING=re.compile(r"^(Girokonto|Tagesgeld(?: PLUS(?:-Konto)?)?|Tagesgeldkonto|Verrechnungskonto|O&F-Konto)(?:\s+(?:Dispositionskredit|ec|girocard)(?=\b|EUR).*)?$")
FR_VISA_HEADING=re.compile(r"^(Visa-Karte)(?:\s+(.+?))?\s*$",re.I)
FR_VISA_IDENTITY=re.compile(r"^(?:NR\.?\s*)?((?:\*{2,}\s*\d{4})|\d{4,16}(?:\s+\d{2,4})*)(?=\s|$|\+)",re.I)
FR_ACCOUNT_MARKER=re.compile(r"\b(?:Konto|Konten|Karte|Kartenkonto)\b",re.I)
FR_SECTION_PREAMBLE=re.compile(r"^(?:EUR(?:\s|$)|Umsätze EUR$|(?:Visa|ec|girocard)\s+Tages|Dispositionskredit(?:\b|EUR)|Visa\s+Limit\b|Verfügungslimit\b)")
# Kontoübersicht 2012–2016: "Visa-Karte <Endziffern> <Saldo>" ist ein Übersichtssaldo, kein Abschnittskopf.
FR_VISA_OVERVIEW=re.compile(r"^Visa-Karte\s+(\d{4})\s+([+-]?"+A+r")$")
FR_SECTION_TURNOVER=re.compile(r"^Umsätze(?:\s+EUR)?(?:\s*\(Fortsetzung\))?$",re.I)
FR_SECTION_TABLE=re.compile(r"^(?:Buchungstag\b|Alter Saldo\b)",re.I)
FR_SALDO=re.compile(r"^(Alter|Neuer)\s+Saldo\s+("+D+r")(?:\s+([+-]?"+A+r"))?$",re.I)
FR_AMOUNT=re.compile(r"^[+-]?"+A+r"$")
FR_BOOKING_AMOUNT=re.compile(r"^[+-]"+A+r"$")
FR_BOOKING_AMOUNT_TAIL=re.compile(r"^(?P<purpose>.+?)\s+(?P<amount>[+-]"+A+r")$")
# Spaltenlayout 2010–2014: Betragsspalte ohne Leerzeichen am Empfängertext ("-46,00VISA-…").
FR_BOOKING_AMOUNT_LEAD=re.compile(r"^(?P<amount>[+-]\d{1,3}(?:\.\d{3})*,\d{2})(?P<purpose>(?=.*[A-Za-zÄÖÜäöü%])[^\s,.].*)$")
FR_BANK_BOOKING_REFERENCE=re.compile(r"^[A-Z0-9]{8,}/\d{1,8}$",re.I)
FR_LEGACY_CREDITOR_ID=re.compile(r"ID\s+\d+\s*/\s*\d+")
FR_SECURITY_LABEL=re.compile(r"^WPKNR:\s*(?P<wkn>[A-Z0-9]{6})(?:\s+ISIN:\s*(?P<isin>.*))?$",re.I)
FR_DATE_LINE=re.compile(r"^"+D+r"$")
FR_ROW=re.compile(r"^("+D+r")(?:\s+("+D+r"))?\s+(.*?)\s+([+-]"+A+r")$")
FR_ROW_TYPE_FIRST=re.compile(r"^(\D.*?)\s+("+D+r")\s+("+D+r")\s+([+-]"+A+r")$")
FR_DIRECT_DEBIT_REFERENCE=re.compile(
 r"^Lastschrift\s*/\s*Belastung\s*"
 # 0.10.8: Spaltenumbruch – die letzten Ziffern der Nummer stehen allein in der Folgezeile ("WHOCT/12098" + "7").
 r"((?:[A-Z0-9]{16}|[A-Z0-9]{12}\s+[A-Z0-9]{4}|[A-Z0-9]{11}\s+[A-Z0-9]{5})/[0-9]{1,8}(?:\n[0-9]{1,3}(?=\n|$))?)(?=\s|$)"
)
# Buchungsbeträge haben genau zwei Nachkommastellen; direkt folgende Ziffern sind Text ("-0,991.50% ENTGELT").
FR_HISTORICAL_AMOUNT=re.compile(r"(?<![\d,.])([+-]\d{1,3}(?:\.\d{3})*,\d{2})(?![,.]?\d*,\d)")
FR_POSITION_HEAD=re.compile(r"^([A-Z0-9]{6})\s*/\s*(Girosammelverwahrung|Wertpapierrechnung)$")
FR_POSITION_WKN_ONLY=re.compile(r"^[A-Z0-9]{6}$")
FR_POSITION_VALUES=re.compile(r"^("+A+r")\s+("+A+r")(?:\s+([A-Z]{3}))?\s+("+A+r")$")
FR_POSITION_REST=re.compile(r"^([+-]?"+A+r")(?:\s+([+-]"+A+r"))?$")
# Depotbestand 2008–2013 einzeilig: "<WKN> <Anzahl> <Kurs> [EUR] <Kurswert> <Kaufwert> <G/V>", Name in der Folgezeile.
FR_POSITION_LINE=re.compile(r"^([A-Z0-9]{6})\s+("+A+r")(?:\s+STK)?\s+("+A+r")\s+(?:([A-Z]{3})\s*)?("+A+r")(?:\s+("+A+r"|-{3,})\s+([+-]?"+A+r"|-{3,}))?$")

def _one_line_position(match,page,offset,line):
 """Position dict of the one-line depot layout; dashes keep Kaufwert/G-V unknown."""
 rest=[(value,line,offset) for value in match.group(6,7) if value and not value.startswith("-" * 3)]
 return {"wkn":match.group(1),"custody_type":None,"page":page,"offset":offset,"raw":[line],"rows":[(line,offset)],"name":"",
         "quantity":dec(match.group(2)),"price":dec(match.group(3)),"price_currency":match.group(4),"value":dec(match.group(5)),
         "cost":None,"profit":None,"rest":rest if len(rest)==2 else [],"require_name":True,"name_follows":True}

FR_POSITION_ROW=re.compile(r"^([A-Z]{2}[A-Z0-9]{9}\d)\s+("+A+r")\s+("+A+r")\s+EUR\s+("+A+r")\s+EUR\s+("+D+r")$")
# 0.71.1: Steuermitteilungen ohne Depotnummer nennen das Depot nur über „Kundennr.“ im Kopf; die Zeile vor der comdirect-BLZ.
TAX_CUSTOMER=re.compile(r"Kundennr\.(?:[^\n]*\n){1,14}?[ \t]*(\d{7})[ \t]*\n[ \t]*200\s*411\s*\d{2}\b")
FR_CUSTOMER=re.compile(r"Kundennummer:?\s*\d{3}\s+(\d+)")
FR_INTEREST_HEAD=re.compile(r"AbschlussZinsenKto(\d+)EUR.*?von("+D+r")bis("+D+r").*?Habenzinsen",re.I)
FR_INTEREST_CLOSING=re.compile(r"Abschlussrechnung("+A+r")EUR",re.I)
FR_INTEREST_RATES=re.compile(r"(\d[\d.]*,\d{2,4})%ab(\d{2}\.\d{2}\.)("+A+r")EUR",re.I)
FR_ACCOUNT_NUMBER=re.compile(r"Ihre\s+Kontonummer:\s*(\d+)",re.I)
FR_BANK_CODE=re.compile(r"(?:Bankleitzahl|BLZ)\s*:?\s*([\d ]{8,})",re.I)
FR_HEADER_IBAN=re.compile(r"\bIBAN\s*:?\s*(DE(?:\s*\d){20})",re.I)
FR_REPORT_HEADER=re.compile(r"Finanzreport\s+Nr\.?\s*(\S+)",re.I)
FR_REPORT_DATE=re.compile(r"Finanzreport\s+Nr\.\s*\d+\s+(?:per|vom)\s+("+D+r")",re.I)
# 4.72: Finanzreport ab Dezember 2026 (Erzeuger Papyrus) setzt jede Tabellenzelle in eine eigene Textzeile.
FR_SPLIT_LAYOUT_MARKERS=("Ihre aktuellen Salden","Saldo in EUR")
FR_SPLIT_SKIP_EXACT=frozenset({"Ihre aktuellen Salden","IBAN","BIC","Saldo in EUR","Buchungstext","Ausgang","Anzahl / Nominal","letzter","Währung","Kurswert","Kaufwert","Gewinn / Verlust"})
FR_IBAN_ONLY=re.compile(r"^DE(?:\s*\d){20}$")
FR_BIC_ONLY=re.compile(r"^[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?$")
FR_SKIP_EXACT=frozenset({"Buchungstag","Valuta","Vorgang","Referenz","Auftraggeber/Empfänger","IBAN/BIC","Buchungstext Ausgang","Eingang","Kontoübersicht","Ihre aktuellen Salden IBAN Saldo in","EUR","WKN / Verwahrart","Bezeichnung","Anzahl / Nominal letzter","Kurs","Währung Kurswert","Stückzinsen","Kaufwert Gewinn /","Verlust","Depotbestand","Depotbestand EUR EUR","Zinsübersicht","Steuerübersicht","Wichtige Hinweise","Ihre Kontodaten IBAN BIC"})


def _comdirect_iban(bank_code, account_number):
 """Build a German IBAN from an evidenced comdirect bank/account number."""
 bank_code=re.sub(r"\s", "", bank_code or "")
 account_number=re.sub(r"\s", "", account_number or "")
 if not re.fullmatch(r"\d{8}", bank_code) or not re.fullmatch(r"\d{1,10}", account_number): return None
 # Beim siebenstelligen comdirect-Hauptkonto bilden achtstellige Stammnummer
 # und zweistellige Unterkontonummer (Giro = 00) die zehnstellige Kontonummer.
 if len(account_number)==7: account_number=account_number.zfill(8)+"00"
 else: account_number=account_number.zfill(10)
 bban=bank_code+account_number
 remainder=int(bban+"131400")%97  # DE00 -> D=13, E=14
 check_digits=98-remainder
 iban=f"DE{check_digits:02d}{bban}"
 return iban if int(bban+f"1314{check_digits:02d}")%97==1 else None


def _visa_account_details(heading):
 """Return a stable card label and only an evidenced card identifier."""
 match=FR_VISA_HEADING.match(heading)
 if not match: return None,None
 tail=(match.group(2) or "").strip()
 identity=FR_VISA_IDENTITY.match(tail)
 return "Visa-Karte",identity.group(1).strip() if identity else None


def _section_has_table(lines, index, *, require_turnover=False, limit=24):
 """Only treat a heading as a section when its nearby header is structurally contiguous."""
 saw_turnover=False
 for _page,_offset,line in lines[index+1:index+1+limit]:
  if FR_SECTION_TURNOVER.fullmatch(line):
   saw_turnover=True
   continue
  if FR_SECTION_TABLE.match(line):
   return saw_turnover or not require_turnover
  if FR_SECTION_PREAMBLE.match(line):
   continue
  # Header labels like Valuta can appear between the turnover marker and dates.
  if line in {"Valuta", "Soll / Haben", "Buchungstag Valuta Soll / Haben", "Kto. / IBAN BLZ / BIC"}:
   continue
  return False
 return False


def _starts_booking(lines, index):
 """4.20 Punkt 3: Eine Buchung beginnt nur an zwei reinen Datumszeilen mit folgender Vorgangszeile.

 Datumswerte innerhalb des Buchungstexts (z. B. Rechnungs- oder Abrechnungsdaten
 als eigene Zeile) sind Text der laufenden Buchung.
 """
 if index+2>=len(lines): return False
 if not (FR_DATE_LINE.fullmatch(lines[index][2]) and FR_DATE_LINE.fullmatch(lines[index+1][2])): return False
 return bool(re.match(r"[A-Za-zÄÖÜäöü]",lines[index+2][2]))


def _starts_split_booking(lines, index):
 """4.72: Im Zellenlayout beginnt eine Buchung mit Buchungstag, Betrag und Valuta in drei eigenen Zeilen."""
 if index+2>=len(lines): return False
 return bool(FR_DATE_LINE.fullmatch(lines[index][2]) and FR_BOOKING_AMOUNT.fullmatch(lines[index+1][2])
             and FR_DATE_LINE.fullmatch(lines[index+2][2]))


def _valid_german_iban(value):
 compact=re.sub(r"\s", "", value or "").upper()
 if not re.fullmatch(r"DE\d{20}", compact): return False
 rearranged=compact[4:]+compact[:4]
 digits="".join(str(ord(char)-55) if char.isalpha() else char for char in rearranged)
 return int(digits)%97==1


def _finanzreport_lines(document):
 """Significant compacted lines with their PDF page and offset in the joined text."""
 lines=[]; base=0
 for page in document.pages:
  for hit in re.finditer(r"[^\n]+",page.text):
   compact=" ".join(hit.group(0).split())
   if compact: lines.append((page.number,base+hit.start(),compact))
  base+=len(page.text)+1
 return lines


def _account_kind(name):
 lowered=name.lower()
 if "giro" in lowered: return AccountType.GIRO, AccountFunction.PAYMENT
 if "tagesgeld" in lowered: return AccountType.TAGESGELD, AccountFunction.SAVINGS
 return AccountType.OTHER, AccountFunction.SETTLEMENT


def _account_balance_evidence_id(account_balances, account_id):
 """Return one real balance source that locates an account-level reconciliation issue."""
 identifiers=[]
 for balance in account_balances:
  if balance.account_id==account_id:
   identifiers.extend(balance.amount.evidence_ids)
 return next(iter(dict.fromkeys(identifiers)),None)


def _finanzreport_depot_snapshot(doc,text,report_date,positions,depot_expected,depot_section_evidence,depot_values,depot_total_excerpt,depot_total_offset,unrecognized_position_rows,ev,fv,issues):
  """Depot, Snapshot und Depotmeldungen aus erkannten Positionen (Haupt- und Legacy-Pfad)."""
  depots=[]; snapshots=[]
  if positions or depot_expected is not None or depot_section_evidence is not None:
   depot_m=DEPOT.search(text); customer=FR_CUSTOMER.search(text)
   if depot_m: number,depot_excerpt=depot_m.group(1),depot_m
   elif customer: number,depot_excerpt=customer.group(1),customer
   else:
    account_number=FR_ACCOUNT_NUMBER.search(text)
    number,depot_excerpt=(account_number.group(1),account_number) if account_number else (None,None)
   if number:
    number=re.sub(r"\s","",number); de=ev("depot_number",depot_excerpt); did=stable_id("depot","comdirect",number)
    depot_number=fv(number,de)
   else:
    depot_overview=re.search(r"Depot\s+[+-]?"+A,text)
    depot_context=(depot_section_evidence[0] if depot_section_evidence else positions[0]["raw"][0] if positions else depot_overview.group(0))
    depot_offset=depot_section_evidence[1] if depot_section_evidence else positions[0]["offset"] if positions else depot_overview.start()
    de=ev("depot_number_missing",depot_context,offset=depot_offset); did=stable_id("depot","comdirect-unidentified",doc.document_id)
    depot_number=FieldValue.unknown()
    issues.append(Issue(stable_id("issue",doc.document_id,"depot-number-missing"),"DEPOT_NUMBER_MISSING",IssueSeverity.ERROR,"Depotbestand erkannt, aber Depot-, Kunden- und Stammnummer fehlen; Depotnummer bleibt unbekannt.",evidence_id=de,nature=IssueNature.MISSING_INFORMATION))
   depots.append(Depot(did,bank_name=fv("comdirect",de),depot_number=depot_number,base_currency=fv("EUR",de),depot_type=FieldValue.manual(DepotType.WERTPAPIER)))
   if positions:
    position_dates=[block["price_date"] for block in positions if block.get("price_date")]
    if report_date is None and not position_dates:
     raise ValueError("Finanzreport: eindeutiger Stichtag fehlt.")
    asof=date(report_date) if report_date is not None else date(max(position_dates))
    report_ev=ev("report_date",FR_REPORT_DATE.search(text)) if report_date is not None else None
    snapshot_date_ev=report_ev
    if snapshot_date_ev is None and position_dates:
     latest_row=next((row_text,row_offset) for block in positions for row_text,row_offset in block.get("rows",())
                     if (match:=FR_POSITION_ROW.match(row_text)) and match.group(5)==max(position_dates))
     snapshot_date_ev=ev("snapshot_as_of",latest_row[0],offset=latest_row[1])
    te=None; total_value=FieldValue.unknown()
    if depot_values:
     te=ev("depot_total","\n".join(depot_total_excerpt or ["Gesamtkurswert"]),offset=depot_total_offset)
     total_value=fv(depot_values[0],te)
    elif (total:=re.search(r"Depotgesamtwert\s+("+A+r")\s+EUR",text,re.I)):
     te=ev("depot_total",total); total_value=fv(dec(total.group(1)),te)
    dto_positions=[]
    for block in positions:
     position_rows=block.get("rows",((block["raw"][0],block["offset"]),))
     row_for=lambda predicate: next(((row_text,row_offset) for row_text,row_offset in position_rows if predicate(row_text)),position_rows[0])
     security_row=position_rows[0]
     values_row=block.get("values_row") or row_for(lambda value: bool(FR_POSITION_VALUES.match(value)) or bool(FR_POSITION_ROW.match(value)))
     name_rows=block.get("name_rows") or [(row_text,row_offset) for row_text,row_offset in position_rows[1:] if block["name"] and row_text in block["name"]]
     security_ev=ev("depot_position_security_id",security_row[0],offset=security_row[1])
     custody_ev=ev("depot_position_custody_type",security_row[0],offset=security_row[1]) if block.get("custody_type") else None
     quantity_ev=ev("depot_position_quantity",values_row[0],offset=values_row[1])
     market_value_ev=ev("depot_position_market_value",values_row[0],offset=values_row[1])
     currency_ev=ev("depot_position_currency",values_row[0],offset=values_row[1])
     price_ev=ev("depot_position_price",values_row[0],offset=values_row[1])
     name_ev=ev("depot_position_name","\n".join(row_text for row_text,_ in name_rows),offset=name_rows[0][1]) if name_rows else None
     price_date=date(block.get("price_date") or (report_date if report_date is not None else max(position_dates)))
     # Der Kurswert ist laut Spaltenkopf in EUR. Der Kurs steht in der gedruckten Kurswährung (4.78: auch USD
     # usw., ohne Umrechnung); ohne Kurswährung ist nur ein expliziter Nullkurs darstellbar.
     price,price_currency=block["price"],block["price_currency"]
     price_field=fv(price,price_ev) if price_currency or (price_currency is None and price==0) else FieldValue.unknown()
     price_date_ev=ev("depot_position_price_date",next((row_text for row_text,_ in position_rows if FR_POSITION_ROW.match(row_text)),position_rows[0][0]),offset=next((row_offset for row_text,row_offset in position_rows if FR_POSITION_ROW.match(row_text)),position_rows[0][1])) if block.get("price_date") else snapshot_date_ev
     def rest_evidence(value):
      item=next(((row_text,row_offset) for number,row_text,row_offset in block["rest"] if dec(number)==value),None)
      return ev("depot_position_financial_detail",item[0],offset=item[1]) if item else None
     cost_ev=rest_evidence(block["cost"]) if block["cost"] is not None else None
     profit_ev=rest_evidence(block["profit"]) if block["profit"] is not None else None
     interest_value=None
     if len(block["rest"])>=3: interest_value=dec(block["rest"][0][0])
     interest_ev=rest_evidence(interest_value) if interest_value is not None else None
     dto_positions.append(DepotPosition(
      stable_id("position",did,block["wkn"]), fv(block["wkn"],security_ev), fv(block["quantity"],quantity_ev),
      security_name=fv(block["name"],name_ev) if block["name"] and name_ev else FieldValue.unknown(),
      market_value=fv(block["value"],market_value_ev), currency=fv("EUR",currency_ev),
      market_value_currency=fv("EUR",currency_ev), price=price_field,
      price_currency=fv(price_currency,price_ev) if price_currency else FieldValue.unknown(),
      price_date=fv(price_date,price_date_ev) if price_date_ev else FieldValue.unknown(),
      custody_type=fv(block["custody_type"],custody_ev) if custody_ev else FieldValue.unknown(),
      purchase_value=fv(block["cost"],cost_ev) if block["cost"] is not None and cost_ev else FieldValue.unknown(),
      purchase_value_currency=fv("EUR",cost_ev) if cost_ev else FieldValue.unknown(),
      gain_loss=fv(block["profit"],profit_ev) if block["profit"] is not None and profit_ev else FieldValue.unknown(),
      gain_loss_currency=fv("EUR",currency_ev) if block["profit"] is not None and profit_ev else FieldValue.unknown(),
      accrued_interest=fv(interest_value,interest_ev) if interest_value is not None and interest_ev else FieldValue.unknown(),
      accrued_interest_currency=fv("EUR",currency_ev) if interest_value is not None and interest_ev else FieldValue.unknown()))
    # 4.25: vollständig nur bei belegtem Gesamtwert, exakt passender Positionssumme und ohne unerkannte Positionszeile.
    complete=(te is not None and isinstance(total_value.value,Decimal) and not unrecognized_position_rows
              and sum((block["value"] for block in positions),Decimal())==total_value.value)
    snapshots.append(DepotSnapshot(stable_id("snapshot",did,asof,doc.document_id),did,fv(asof,snapshot_date_ev) if snapshot_date_ev else FieldValue.unknown(),tuple(dto_positions),total_value,fv("EUR",te) if te else FieldValue.unknown(),
                                   fv(SnapshotCompleteness.COMPLETE,te) if complete else FieldValue.unknown()))
    reported=depot_values[0] if depot_values else (dec(total.group(1)) if (total:=re.search(r"Depotgesamtwert\s+("+A+r")\s+EUR",text,re.I)) else None)
    if reported is not None:
     calculated=sum((block["value"] for block in positions),Decimal())
     if calculated!=reported:
      issues.append(Issue(stable_id("issue",did,"total"),"DEPOT_TOTAL_MISMATCH",IssueSeverity.ERROR,"Depot position sum differs from total.",te,nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
     if depot_expected is not None and reported!=depot_expected:
      issues.append(Issue(stable_id("issue",did,"expected"),"DEPOT_OVERVIEW_MISMATCH",IssueSeverity.ERROR,"Kontoübersicht und Depotgesamtwert widersprechen sich.",te,nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
   if unrecognized_position_rows or (depot_section_evidence is not None and not positions):
    excerpt,offset=unrecognized_position_rows[0] if unrecognized_position_rows else depot_section_evidence
    position_ev=ev("depot_positions_unrecognized",excerpt,offset=offset)
    issues.append(Issue(stable_id("issue",did,"positions-unrecognized"),"DEPOT_POSITIONS_UNRECOGNIZED",IssueSeverity.ERROR,"Depotbestand ist im Beleg ausgewiesen, aber mindestens eine Depotposition konnte nicht erkannt werden.",position_ev,nature=IssueNature.MISSING_INFORMATION))
  return depots,snapshots


def _legacy_depot_snapshot(document,text,lines,report_date,ev,fv,issues):
 """Depotbestand im Legacy-Layout 2007–2009 (einzeilige Position, Name in der Folgezeile) als Snapshot."""
 start=next((index for index,(_page,_offset,line) in enumerate(lines)
             if line=="Depot" and index+1<len(lines) and lines[index+1][2].startswith("Depotbestand")),None)
 overview=next((match for _page,_offset,line in lines if (match:=re.fullmatch(r"Depot\s+([+-]?"+A+r")",line))),None)
 if start is None or report_date is None:
  return (),()
 positions=[]; pos=None; values=[]; total_excerpt=None; total_offset=None; unrecognized=[]
 def flush():
  nonlocal pos
  if pos is None: return
  block,pos=pos,None
  if block["rest"]:
   block["cost"],block["profit"]=dec(block["rest"][0][0]),dec(block["rest"][1][0])
   if abs(block["value"]-block["cost"]-block["profit"])>Decimal("0.02"):
    issues.append(Issue(stable_id("issue",document.document_id,"position",block["wkn"]),"DEPOT_POSITION_MISMATCH",IssueSeverity.ERROR,"Kurswert, Kaufwert und Gewinn/Verlust der Position %s sind nicht abgestimmt."%block["wkn"],nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
  positions.append(block)
 for page,offset,line in lines[start+2:]:
  if PAGE_FRAME_LINE.match(line) or line.startswith(("comdirect","Bezeichnung","Stückzinsen","Kaufwert","Verlust")) or line in FR_SKIP_EXACT:
   if line.startswith("Stückzinsen gesamt"): break
   continue
  total=re.match(r"Gesamtkurswert\s+("+A+r")",line)
  if total:
   flush(); values.append(dec(total.group(1))); total_excerpt=[line]; total_offset=offset; break
  row=FR_POSITION_LINE.match(line)
  if row:
   flush(); pos=_one_line_position(row,page,offset,line); continue
  if pos is not None and not re.search(A,line):
   pos["name"]=(pos["name"]+" "+line).strip(); pos["raw"].append(line); pos["rows"].append((line,offset)); continue
  if re.search(A,line):
   unrecognized.append((line,offset))
 flush()
 return _finanzreport_depot_snapshot(document,text,report_date,positions,dec(overview.group(1)) if overview else None,
                                     (lines[start][2],lines[start][1]),values,total_excerpt,total_offset,unrecognized,ev,fv,issues)


def _parse_legacy_finanzreport(plugin, document, detection, lines, report_date, evidence, ev, fv):
 """Parse Finanzreports ohne IBAN im getrennten Tabellenlayout älterer PDFs."""
 text = document.text
 account_number_match = FR_ACCOUNT_NUMBER.search(text) or re.search(r"Kontonummer\s*:?\s*(\d+)\s*/\s*BLZ", text, re.I)
 account_number = account_number_match.group(1) if account_number_match else None
 bank_code_match=FR_BANK_CODE.search(text)
 bank_code=re.sub(r"\s", "", bank_code_match.group(1)) if bank_code_match else None
 header_iban_match=FR_HEADER_IBAN.search(text)
 header_iban=re.sub(r"\s", "", header_iban_match.group(1)).upper() if header_iban_match else None
 primary_iban=_comdirect_iban(bank_code,account_number) if bank_code and account_number else None
 if not account_number:
  return None
 heading_positions = []
 for index, (page, offset, line) in enumerate(lines):
  heading = FR_HEADING.match(line)
  visa_heading=FR_VISA_HEADING.match(line)
  section_name=heading.group(1) if heading else visa_heading.group(0) if visa_heading else None
  if section_name:
   name=section_name
   if _section_has_table(lines,index) and name not in {item[3] for item in heading_positions}:
    heading_positions.append((index, page, offset, name))
 unknown_cards=[]
 for index,(page,offset,line) in enumerate(lines):
  if re.match(r"^(?:Visa-Karte|Kreditkarte|Kreditkartenkonto)\b",line,re.I) and (
      not FR_VISA_HEADING.match(line) or not any(item[0]==index for item in heading_positions)):
   if _section_has_table(lines,index):
    unknown_cards.append((line,offset))
 if not heading_positions:
  if unknown_cards:
   excerpt,offset=unknown_cards[0]; evidence_id=ev("account_section_unrecognized",excerpt,offset=offset)
   issue=Issue(stable_id("issue",document.document_id,"unrecognized-card",offset),"ACCOUNT_SECTION_UNRECOGNIZED",IssueSeverity.ERROR,"Kreditkartenabschnitt ist nicht erkannt; Buchungen oder Salden wurden nicht übernommen.",evidence_id=evidence_id,nature=IssueNature.MISSING_INFORMATION)
   return ParsedDocument(stable_id("result",document.document_id,plugin.metadata.version),document.document_id,plugin.metadata.plugin_id,plugin.metadata.version,detection.handler_id,issues=(issue,),evidence=tuple(evidence),attributes={"document_number":FR_REPORT_HEADER.search(text).group(1) if FR_REPORT_HEADER.search(text) else MissingValue.NOT_FOUND,"report_date":report_date or MissingValue.NOT_FOUND,"layout_path":"legacy"})
  return None
 # 4.20 Punkt 5: Nach "Depot"/"Depotbestand" und der Steuerübersicht stehen keine Kontobuchungen mehr.
 block_starts=[index for index,(_page,_offset,line) in enumerate(lines)
               if (line=="Depot" and index+1<len(lines) and lines[index+1][2].startswith("Depotbestand"))
               or line.startswith(("Depotbestand","Steuerübersicht","Aufgelaufene Zinsabschlagsteuer"))]
 def section_stop(start,stop):
  return min([stop,*(index for index in block_starts if index>start)])
 for section_index,(start_index,_page,_offset,_name) in enumerate(heading_positions):
  stop_index=heading_positions[section_index+1][0] if section_index+1<len(heading_positions) else len(lines)
  if any(IBAN.search(row[2]) for row in lines[start_index:stop_index]):
   return None
 if any(re.search(r"(?:Girokonto|Tagesgeld(?:\s+PLUS(?:-Konto)?)?|Tagesgeldkonto|Verrechnungskonto)\s+DE(?:\s*\d){20}", row[2], re.I) for row in lines):
  return None
 accounts=[]; balances=[]; events=[]; issues=[]; events_seen=set()
 for excerpt,offset in unknown_cards:
  evidence_id=ev("account_section_unrecognized",excerpt,offset=offset)
  issues.append(Issue(stable_id("issue",document.document_id,"unrecognized-card",offset),"ACCOUNT_SECTION_UNRECOGNIZED",IssueSeverity.ERROR,"Kreditkartenabschnitt ist nicht erkannt; Buchungen oder Salden wurden nicht übernommen.",evidence_id=evidence_id,nature=IssueNature.MISSING_INFORMATION))
 account_ids={}
 for _index,page,offset,name in heading_positions:
  card_label,card_number=_visa_account_details(name)
  aid=stable_id("account","comdirect-card",card_number) if card_number else stable_id("account","comdirect-legacy",account_number,name,offset)
  if name in account_ids: continue
  account_ids[name]=aid
  section_end=next((heading[0] for heading in heading_positions if heading[0]>_index),len(lines))
  section_end=section_stop(_index,section_end)
  section_text="\n".join(item[2] for item in lines[_index:section_end])
  subaccount_match=FR_INTEREST_HEAD.search(re.sub(r"\s+", "", section_text))
  subaccount_number=subaccount_match.group(1) if subaccount_match else None
  is_visa=bool(FR_VISA_HEADING.match(name))
  account_iban=None if is_visa else primary_iban if name=="Girokonto" else (_comdirect_iban(bank_code,subaccount_number) if bank_code and subaccount_number else None)
  if name=="Girokonto" and header_iban:
   if _valid_german_iban(header_iban) and account_iban==header_iban: account_iban=header_iban
   else:
    account_iban=None
    issues.append(Issue(stable_id("issue",aid,"iban-mismatch"),"ACCOUNT_IBAN_MISMATCH",IssueSeverity.ERROR,"Die IBAN im Reportkopf stimmt nicht mit der IBAN aus Kontonummer und BLZ überein.",nature=IssueNature.UNSECURED_ASSIGNMENT))
  account_ev=ev("account", lines[_index][2], offset=offset)
  account_type,function=(AccountType.CREDIT_CARD,AccountFunction.PAYMENT) if is_visa else _account_kind(name)
  display_name=card_label or name
  account_number_value=card_number if is_visa else subaccount_number or account_number
  accounts.append(Account(aid,bank_name=fv("comdirect",account_ev),account_name=fv(display_name,account_ev),account_type=fv(account_type,account_ev),account_number=fv(account_number_value,account_ev) if account_number_value else FieldValue.unknown(),iban=fv(account_iban,account_ev) if account_iban else FieldValue.unknown(),currency=fv("EUR",account_ev),functions=(FieldValue.manual(function),)))
 for section_index,(start_index,_page,_offset,name) in enumerate(heading_positions):
  if name not in account_ids: continue
  stop_index=section_stop(start_index,heading_positions[section_index+1][0] if section_index+1<len(heading_positions) else len(lines))
  section=lines[start_index+1:stop_index]
  if not any(row[2].startswith("Buchungstag") or row[2].startswith("Umsätze") for row in section): continue
  aid=account_ids[name]; dates=[]; description=[]; description_offsets=[]; pending_amount=None; pending_amount_line=None; pending_offset=None; pending_page=None; opening=None; closing=None
  def flush_booking():
   nonlocal pending_amount,pending_amount_line,dates,description,description_offsets,pending_offset,pending_page
   if pending_amount is not None and len(dates)==2:
    add_booking(pending_amount_line,pending_amount,dates,description,description_offsets,pending_offset,pending_page)
   elif len(dates)==2 and description:
    incomplete_excerpt="\n".join([*dates,*description])
    incomplete_ev=ev("incomplete_booking",incomplete_excerpt,offset=pending_offset)
    issues.append(Issue(stable_id("issue",aid,"legacy-incomplete",pending_offset),"INCOMPLETE_BOOKING",IssueSeverity.WARNING,"Historischer Buchungsblock ohne Betrag; Buchung wurde nicht übernommen.",incomplete_ev,nature=IssueNature.MISSING_INFORMATION))
   pending_amount=None; pending_amount_line=None; dates=[]; description=[]; description_offsets=[]; pending_offset=None; pending_page=None
  def add_booking(amount_line, amount, booking_dates, body_lines, body_offsets, row_offset, row_page):
   if len(booking_dates)!=2:
    return
   booked=date(booking_dates[0]); valuta=date(booking_dates[1]); purpose=" ".join(body_lines).strip()
   key=(aid,booked,valuta,purpose,amount)
   if key in events_seen: return
   events_seen.add(key)
   event_id=stable_id("event",*key)
   excerpt="\n".join([*booking_dates,*body_lines,amount_line]).strip()
   evidence_id=ev("booking",excerpt,offset=row_offset)
   booking_evidence_ids=ev.with_continuations(evidence_id)
   is_visa=bool(FR_VISA_HEADING.match(name))
   original_amount=MissingValue.UNKNOWN; original_currency=MissingValue.UNKNOWN
   original_ev=None; exchange_rates=()
   # 4.51: „ID <Nummer> / <Nummer>“ einer Lastschrift ist eine wiederkehrende Gläubiger-/Kundenkennung (jeden Monat gleich),
   # keine Buchungsreferenz; sie bleibt Verwendungszweck.
   reference_candidates=[line.strip() for line in body_lines if re.fullmatch(r"[A-Z0-9]{8,32}/\d{1,8}",re.sub(r"\s+","",line.strip()),re.I)
                         and not FR_LEGACY_CREDITOR_ID.fullmatch(line.strip())]
   reference=reference_candidates[0] if len(reference_candidates)==1 else None
   if is_visa:
    foreign=re.search(r"Betrag\s*:\s*([+-]?"+A+r")\s+([A-Z]{3})",purpose,re.I)
    if foreign:
     original_amount=dec(foreign.group(1)); original_currency=foreign.group(2).upper()
     original_ev=ev("card_original_amount",foreign.group(0))
    explicit_rate=EXPLICIT_FX_PAIR.search(purpose)
    if explicit_rate:
     rate_ev=ev("exchange_rate",explicit_rate.group(0))
     exchange_rates=(ExchangeRate(stable_id("exchange-rate",event_id),event_id,dec(explicit_rate.group("rate")),explicit_rate.group("base").upper(),explicit_rate.group("quote").upper(),rate_date=date(explicit_rate.group("date")) if explicit_rate.group("date") else MissingValue.UNKNOWN,evidence_ids=(rate_ev,)),)
    elif foreign:
     fx_ev=ev("card_exchange_rate_unoriented",re.search(r"Kurs\s*:?\s*"+A+r"",purpose,re.I).group(0)) if re.search(r"Kurs\s*:?\s*"+A+r"",purpose,re.I) else original_ev
     issues.append(Issue(stable_id("issue",event_id,"card-fx-direction"),"COMDIRECT_CARD_FX_DIRECTION_UNKNOWN",IssueSeverity.WARNING,"Fremdwährungsbetrag erkannt, aber Kursrichtung ist im Beleg nicht eindeutig; kein gerichteter Wechselkurs ausgegeben.",evidence_id=fx_ev,event_id=event_id,nature=IssueNature.MISSING_INFORMATION))
   movement=CashMovement(stable_id("cash",event_id),event_id,amount,"EUR",CashStatus.ACTUAL,account_id=aid,evidence_ids=booking_evidence_ids,status_evidence_ids=booking_evidence_ids,movement_type=CashMovementType.CARD_PAYMENT if is_visa else _finanzreport_booking_type(purpose,amount) or (CashMovementType.INTEREST_CREDIT if re.search(r"Zinsgutschrift|Habenzins|Kontoabschluss",purpose,re.I) and amount>0 else CashMovementType.OTHER),
                         original_amount=original_amount,original_currency=original_currency,original_amount_evidence_ids=(original_ev,) if original_ev else ())
   body_text=" ".join(line for line in body_lines if not re.search(r"(?:Betrag|Kurs)\s*:",line,re.I)
                       and re.sub(r"\s+","",line.strip()) not in {re.sub(r"\s+","",item) for item in reference_candidates})
   reference_evidence=ev("bank_reference",next(line for line in body_lines if line.strip() in reference_candidates)) if reference else None
   purpose_lines=[(line,line_offset) for line,line_offset in zip(body_lines,body_offsets)
                  if line.strip() and not re.search(r"(?:Betrag|Kurs)\s*:",line,re.I)
                  and re.sub(r"\s+","",line.strip()) not in {re.sub(r"\s+","",item) for item in reference_candidates}]
   purpose_evidence_ids=tuple(ev("purpose",line,offset=line_offset) for line,line_offset in purpose_lines)
   events.append(FinancialEvent(event_id,document.document_id,"CASH_BOOKING",booked,(movement,),evidence_ids=booking_evidence_ids,
                                bank_reference=reference or MissingValue.UNKNOWN,bank_reference_status="RECOGNIZED" if reference else "MISSING",
                                bank_reference_evidence_ids=(reference_evidence,) if reference_evidence else (),
                                purpose=body_text.strip() or MissingValue.UNKNOWN,purpose_evidence_ids=purpose_evidence_ids,
                                event_date_type="booking_date",event_date_evidence_ids=(evidence_id,),
                                value_date=date(booking_dates[1]),value_date_evidence_ids=(ev("value_date",booking_dates[1]),),
                                exchange_rates=exchange_rates))
  cursor=0
  while cursor<len(section):
   page,offset,line=section[cursor]; cursor+=1
   if line in {"Umsätze","Umsätze EUR","Umsätze (Fortsetzung)","Umsätze EUR (Fortsetzung)","EUR","Buchungstag","Buchungstag Valuta Soll / Haben","Valuta","Soll / Haben","Kto. / IBAN BLZ / BIC"} or line.startswith(("Finanzreport ","Kundennummer","comdirect","25449 Quickborn","USt-ID:","Gesamtsaldo")) or PAGE_FRAME_LINE.match(line): continue
   saldo_inline=FR_SALDO.match(line)
   if line.startswith(("Alter Saldo","Neuer Saldo")):
    flush_booking()
    saldo_inline=saldo_inline or re.match(r"^(Alter|Neuer) Saldo(?:\s+("+D+r"))?\s+([+-]?"+A+r")$",line,re.I)
    value=saldo_inline.group(3) if saldo_inline and saldo_inline.lastindex>=3 else (saldo_inline.group(2) if saldo_inline else (section[cursor][2] if cursor<len(section) else ""))
    if FR_AMOUNT.fullmatch(value):
     amount=dec(value); kind="opening" if saldo_inline and saldo_inline.group(1).lower()=="alter" else "closing"
     balance_ev=ev(kind+"_balance",line+"\n"+value,offset=offset)
     # 4.74: Ein gedrucktes Saldodatum gilt; ohne Datum ist nur der Neue Saldo per Reportstichtag belegt.
     balance_date=(date(saldo_inline.group(2)) if saldo_inline and saldo_inline.lastindex>=3 and saldo_inline.group(2)
                   else (date(report_date) if report_date and kind=="closing" else None))
     balances.append(AccountBalance(stable_id("balance",aid,kind,offset),aid,fv(balance_date,balance_ev) if balance_date else FieldValue.unknown(),fv(amount,balance_ev),fv("EUR",balance_ev),FieldValue.manual(kind)))
     if kind=="opening": opening=amount
     else: closing=amount
     if not saldo_inline: cursor+=1
    continue
   combined=FR_ROW.match(line)
   type_first=FR_ROW_TYPE_FIRST.match(line)
   if combined and combined.group(2):
    flush_booking()
    dates=[combined.group(1),combined.group(2)]; description=[combined.group(3)]; description_offsets=[offset]
    pending_amount=dec(combined.group(4)); pending_amount_line=line; pending_offset=offset; pending_page=page
    continue
   if type_first:
    flush_booking()
    dates=[type_first.group(2),type_first.group(3)]; description=[type_first.group(1)]; description_offsets=[offset]
    pending_amount=dec(type_first.group(4)); pending_amount_line=line; pending_offset=offset; pending_page=page
    continue
   if FR_DATE_LINE.fullmatch(line):
    if len(dates)==2:
     flush_booking()
    dates.append(line)
    continue
   if FR_VISA_HEADING.match(name) and re.search(r"(?:Betrag|Kurs)\s*:",line,re.I):
    description.append(line)
    description_offsets.append(offset)
    continue
   amount_matches=list(FR_HISTORICAL_AMOUNT.finditer(line))
   if len(amount_matches)==1:
    amount_match=amount_matches[0]
    amount=dec(amount_match.group(1)); purpose=(line[:amount_match.start()]+" "+line[amount_match.end():]).strip()
    if len(dates)==2:
     pending_amount=amount; pending_amount_line=line; pending_offset=offset; pending_page=page
     if purpose: description.append(purpose); description_offsets.append(offset)
    elif pending_amount is None:
     row_evidence=ev("historical_booking_layout",line,offset=offset)
     issues.append(Issue(stable_id("issue",aid,"legacy-booking",offset),"HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED",IssueSeverity.ERROR,"Historischer Buchungsblock hat keine zwei eindeutigen Datumszeilen.",evidence_id=row_evidence,nature=IssueNature.MISSING_INFORMATION))
    continue
   if line in {"Kontoabschluss","Saldo nach Abschluss","Habenzinsen"} or line.startswith(("Abschluss Zinsen Kto","von ","Abschlussrechnung","0,250%","3,800%")):
    if pending_amount is not None and line.startswith("Abschluss Zinsen Kto"):
     flush_booking()
    continue
   if line.strip(): description.append(line); description_offsets.append(offset)
  flush_booking()
  if opening is not None and closing is not None:
   total=sum((event.cash_movements[0].amount for event in events if event.cash_movements and event.cash_movements[0].account_id==aid and event.event_date is not None and report_date and event.event_date<=date(report_date)),Decimal())
   if opening+total!=closing:
    mismatch_evidence=_account_balance_evidence_id(balances,aid)
    issues.append(Issue(stable_id("issue",aid,"balance"),"BALANCE_MISMATCH",IssueSeverity.ERROR,"Anfangssaldo plus Buchungen entspricht nicht dem Endsaldo.",evidence_id=mismatch_evidence,nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
 depots,snapshots=_legacy_depot_snapshot(document,text,lines,report_date,ev,fv,issues)
 return ParsedDocument(stable_id("result",document.document_id,plugin.metadata.version),document.document_id,plugin.metadata.plugin_id,plugin.metadata.version,detection.handler_id,events=tuple(events),evidence=tuple(evidence),issues=tuple(issues),attributes={"document_number":FR_REPORT_HEADER.search(text).group(1) if FR_REPORT_HEADER.search(text) else MissingValue.NOT_FOUND,"report_date":report_date or MissingValue.NOT_FOUND,"layout_path":"legacy"},accounts=tuple(accounts),account_balances=tuple(balances),depots=tuple(depots),depot_snapshots=tuple(snapshots))


# comdirect C1 (11. Dezember 2026): „Steuerübersicht / Steuerliche Daten“ des Finanzreports – kumulierter Bankstand des
# Kunden zum Reportstichtag (alle Konten und Depots). Jede Zeile „Bezeichnung Betrag“ genau einmal, sonst unbekannt.
FR_TAX_OVERVIEW=re.compile(r"Steuer(?:ü|ue)bersicht\S*[ \t]*\n(?:[ \t]*\d[ \t]*\n)?[ \t]*Steuerliche\s+Daten\s+EUR",re.I)
FR_TAX_AMOUNT=r"([+-]?\d{1,3}(?:\.\d{3})*,\d{2})"
FR_TAX_ROWS=(
 ("STOCK_BALANCE",r"Gewinne/Verluste\s+(?:aus\s+)?Aktien\s+\((?:Verrechnungs)?[Ss]aldo\)"),
 ("STOCK_LOSSES",r"Verlustverrechnungstopf\s+Aktien"),
 ("OTHER_BALANCE",r"Gewinne/Verluste\s+Sonstige\s+\((?:Verrechnungs)?[Ss]aldo\)"),
 ("OTHER_LOSSES",r"Verlustverrechnungstopf\s+Sonstige"),
 ("ORDER",r"Eingereichter\s+Freibetrag"),
 ("USED",r"In\s+Anspruch\s+genommener\s+Freibetrag"),
 ("REMAINING",r"Verbleibender\s+Freibetrag"),
 ("FOREIGN_TAX",r"Anrechenbare\s+ausl(?:ä|ae)ndische\s+Quellensteuer"),
 ("CAPITAL_GAINS_TAX",r"Abgef(?:ü|ue)hrte\s+Kapitalertragsteuer"),
 ("SOLIDARITY_SURCHARGE",r"Abgef(?:ü|ue)hrter\s+Solidarit(?:ä|ae)tszuschlag"),
 ("CHURCH_TAX",r"Abgef(?:ü|ue)hrte\s+Kirchensteuer"),
 ("CREDITED_FOREIGN_TAX",r"Angerechnete\s+ausl(?:ä|ae)ndische\s+Quellensteuer"),
)


def _tax_overview_rows(section):
 """C1-Folge (11.12.2026): Zeilen der Steuerübersicht in Zeilenlage („Bezeichnung Betrag“), Wechsellage (Bezeichnung,
 darunter Betrag) oder Spaltenlage (alle Bezeichnungen, dann gleich viele Beträge in derselben Reihenfolge). Bezeichnungen
 ohne Betrag warten in Reihenfolge auf die folgenden reinen Betragszeilen. Jede Unstimmigkeit (Betrag ohne wartende
 Bezeichnung, Bezeichnung mit Betrag oder fremde Zeile während andere warten, doppelte oder übrig bleibende Bezeichnung)
 liefert nichts – nie geraten. Fremde Zeilen ohne wartende Bezeichnung werden übergangen."""
 pending=[]; found=[]; seen=set()
 for raw_line in section.splitlines():
  line=raw_line.strip()
  if not line or line=="EUR" or re.fullmatch(r"\d",line): continue
  amount=re.fullmatch(FR_TAX_AMOUNT,line)
  if amount:
   if not pending: return ()
   key,label=pending.pop(0)
   found.append((key,amount.group(1),label+" "+amount.group(1))); continue
  # Eine Fußnotenziffer klebt mitunter an der Bezeichnung („(Saldo)1 12,34“); der Betrag steht immer mit Abstand.
  pattern=r"({label})\d?(?:[ \t]+"+FR_TAX_AMOUNT+r")?"
  match=next(((key,re.fullmatch(pattern.replace("{label}",label),line)) for key,label in FR_TAX_ROWS
              if re.fullmatch(pattern.replace("{label}",label),line)),None)
  if match is None:
   if pending: return ()
   continue  # fremde Zeile (z. B. „nicht anzeigbar“, andere Bezeichnung) wie in der Zeilenlage übergehen
  if match[0] in seen: return ()
  key,hit=match; seen.add(key)
  if hit.group(2) is None: pending.append((key,hit.group(1)))
  elif pending: return ()
  else: found.append((key,hit.group(2),line))
 if pending: return ()
 return tuple((key,None,amount,excerpt) for key,amount,excerpt in found)


def _with_tax_overview(plugin,doc,d,result):
 """C1: Steuerübersicht als Jahresstand laut Bank (LossOffsetStatement, Quelle TAX_NOTICE_STATE) zum Reportstichtag;
 nur angezeigt und als „Verfügbar laut Bank“ verwendet, nie summiert. Freibetrag nur, wenn eingereicht − in Anspruch
 genommen = verbleibend; sonst Hinweis und kein Freibetragsstand."""
 report_date=result.attributes.get("report_date") if result.attributes else None
 if not isinstance(report_date,str): return result
 page=next((p for p in doc.pages if FR_TAX_OVERVIEW.search(p.text)),None)
 if page is None: return result
 start=FR_TAX_OVERVIEW.search(page.text).end()
 stop=re.search(r"(?m)^\s*\d?\s*Dies(?:es)?\s+ist\s+keine\s+Steuerbescheinigung",page.text[start:])
 section=page.text[start:start+stop.start()] if stop else page.text[start:start+1500]
 evidence=list(result.evidence); issues=list(result.issues)
 def ev(field,excerpt):
  eid=stable_id("evidence",doc.document_id,page.number,field,excerpt,"tax-overview")
  if not any(item.evidence_id==eid for item in evidence):
   evidence.append(Evidence(eid,doc.document_id,page.number,field,excerpt,f"page:{page.number}",doc.source_hash,plugin.metadata.plugin_id,d.handler_id,plugin.metadata.version))
  return eid
 rows={}
 for key,label,amount,excerpt in _tax_overview_rows(section):
  rows[key]=(Decimal(amount.replace("+","").replace(".","").replace(",",".")),ev("tax_overview",excerpt))
 if not rows: return result
 as_of=datetime.strptime(report_date,"%d.%m.%Y").date()
 pots=[]
 for key,pot in (("STOCK_BALANCE",LossOffsetPot.STOCK_BALANCE),("STOCK_LOSSES",LossOffsetPot.STOCK_LOSSES),("OTHER_BALANCE",LossOffsetPot.OTHER_BALANCE),
                 ("OTHER_LOSSES",LossOffsetPot.OTHER_LOSSES),("FOREIGN_TAX",LossOffsetPot.FOREIGN_TAX),("CREDITED_FOREIGN_TAX",LossOffsetPot.CREDITED_FOREIGN_TAX)):
  if key in rows: pots.append(LossOffsetPotState(pot,MissingValue.UNKNOWN,rows[key][0],(rows[key][1],)))
 if all(key in rows for key in ("ORDER","USED","REMAINING")):
  if rows["ORDER"][0]-rows["USED"][0]==rows["REMAINING"][0]:
   pots.append(LossOffsetPotState(LossOffsetPot.EXEMPTION_REMAINING,rows["ORDER"][0],rows["REMAINING"][0],tuple(rows[k][1] for k in ("ORDER","USED","REMAINING"))))
  else:
   issues.append(Issue(stable_id("issue",doc.document_id,"tax-overview-exemption"),"COMDIRECT_STEUERUEBERSICHT_FREIBETRAG",IssueSeverity.WARNING,
                       "Steuerübersicht: eingereichter − in Anspruch genommener ≠ verbleibender Freibetrag; Freibetragsstand nicht übernommen.",
                       evidence_id=rows["REMAINING"][1],nature=IssueNature.MISSING_INFORMATION))
 taxes=tuple(LossOffsetTax(key,0,MissingValue.UNKNOWN,MissingValue.UNKNOWN,rows[key][0],MissingValue.UNKNOWN,(rows[key][1],))
             for key in ("CAPITAL_GAINS_TAX","SOLIDARITY_SURCHARGE","CHURCH_TAX") if key in rows)
 depot_numbers={depot.depot_number.value for depot in result.depots if isinstance(getattr(depot.depot_number,"value",None),str)}
 statement=LossOffsetStatement(stable_id("loss-offset","comdirect-tax-overview",doc.document_id),doc.document_id,"comdirect",LossOffsetSource.TAX_NOTICE_STATE,
                               as_of.year,as_of,depot_number=depot_numbers.pop() if len(depot_numbers)==1 else MissingValue.UNKNOWN,
                               pots=tuple(pots),taxes=taxes,evidence_ids=tuple(dict.fromkeys(eid for _value,eid in rows.values())))
 return replace(result,evidence=tuple(evidence),issues=tuple(issues),loss_offsets=(*result.loss_offsets,statement))


class ComdirectFinanzreportPlugin(ComdirectPlugin):
 metadata=next(x for x in APPROVED_PLUGINS if x.plugin_id=="comdirect.finanzreport")
 def detect(self,doc):
  csv_detection=comdirect_depot_csv.detect(doc,self.metadata)  # 4.36: CSV-Depotübersicht
  if csv_detection: return csv_detection
  return (Detection(self.metadata.plugin_id,self.metadata.version,"finanzreport","comdirect Finanzreport",Decimal("0.99"),"Finanzreport header recognized"),) if re.search("comdirect",doc.text,re.I) and re.search(r"Finanzreport\s+Nr",doc.text,re.I) else ()
 def parse(self,doc,d):
  if d.handler_id==comdirect_depot_csv.HANDLER: return comdirect_depot_csv.parse(doc,self.metadata)
  return _with_tax_overview(self,doc,d,self._parse_report(doc,d))
 def _parse_report(self,doc,d):
  text=doc.text; ev,fv,evidence=evidence_recorder(doc,self.metadata.plugin_id,d.handler_id,self.metadata.version)
  deferred_evidence=[]
  header=re.search(r"Finanzreport\s+Nr\.?\s*(\S*)",text,re.I); ev("document_type",header)
  period=re.search(r"(?:Berichtszeitraum|Zeitraum)\s*:?[ \t]*("+D+r")\s*(?:bis|-)\s*("+D+r")",text,re.I)
  report_dates={hit.group(1) for hit in FR_REPORT_DATE.finditer(text)}
  report_date=report_dates.pop() if len(report_dates)==1 else None
  lines=_finanzreport_lines(doc)
  present_lines={line for _page,_offset,line in lines}
  split_layout=all(marker in present_lines for marker in FR_SPLIT_LAYOUT_MARKERS)
  if split_layout and report_date is None:
   # 4.72: Die Seitenfüße tragen das Druckdatum; Stichtag ist das Deckblattdatum, wenn der Gesamtsaldo es bestätigt.
   cover_dates={hit.group(1) for hit in FR_REPORT_DATE.finditer(text) if not re.match(r"\s*-\s*Seite\b",text[hit.end():])}
   total_dates={lines[at+1][2] for at in range(len(lines)-1) if lines[at][2]=="Gesamtsaldo" and FR_DATE_LINE.fullmatch(lines[at+1][2])}
   if len(cover_dates)==1 and cover_dates==total_dates:
    report_date=next(iter(cover_dates))
  if report_date is not None:
   report_match=next(hit for hit in FR_REPORT_DATE.finditer(text) if hit.group(1)==report_date)
   ev("report_date",report_match)
  legacy_result=_parse_legacy_finanzreport(self,doc,d,lines,report_date,evidence,ev,fv) if (FR_ACCOUNT_NUMBER.search(text) or re.search(r"Kontonummer\s*:?\s*\d+\s*/\s*BLZ", text, re.I)) and not any(FR_ACCOUNT_LINE.match(line[2]) for line in lines) else None
  if legacy_result is not None: return legacy_result
  issues=[]; accounts=[]; by_iban={}; names={}; overview={}; overview_evidence={}; depot_expected=None
  account_sections=[]; section_unconsumed_lines=[]; section_unconsumed_evidence_ids=[]
  events=[]; balances=[]; seen=set(); opened={}; closed={}; section_accounts=set()
  current=None; depot_mode=False; depot_done=False; card_account_ids=set(); active_unknown_section=None; card_overview={}
  pending=None
  positions=[]; pos=None; depot_values=[]; depot_total_excerpt=None; depot_total_offset=None
  depot_section_evidence=None; unrecognized_position_rows=[]

  def account_dto(name,iban,bic,excerpt,offset):
   if iban in by_iban: return by_iban[iban]
   aid=stable_id("account","comdirect",iban); at,function=_account_kind(name)
   ie=ev("account",excerpt,offset=offset)
   extra={"bic":fv(bic,ie)} if bic else {}
   account=Account(aid,bank_name=fv("comdirect",ie),account_name=fv(name,ie),account_type=fv(at,ie),iban=fv(iban,ie),currency=fv("EUR",ie),functions=(FieldValue.manual(function),),**extra)
   accounts.append(account); by_iban[iban]=aid; names.setdefault(name.lower(),iban)
   return aid

  def set_account_overview(aid,amount,evidence_id):
   account_index=next((index for index,item in enumerate(accounts) if item.account_id==aid),None)
   if account_index is None: return
   account=accounts[account_index]
   attributes=dict(account.attributes)
   attributes["overview_balance"]=fv(amount,evidence_id)
   accounts[account_index]=replace(account,attributes=attributes)

  def flush_booking():
   nonlocal pending
   if pending is None: return
   block,pending=pending,None
   if block["amount"] is None:
    incomplete_evidence=ev("incomplete_booking","\n".join(block["raw"]),offset=block["offset"])
    issues.append(Issue(stable_id("issue",doc.document_id,"incomplete",block["offset"]),"INCOMPLETE_BOOKING",IssueSeverity.WARNING,"Buchungsblock ohne Betrag; Buchung wurde nicht übernommen.",incomplete_evidence,nature=IssueNature.MISSING_INFORMATION)); return
   purpose=" ".join(block["body"]); key=(current,block["booked"],block["valuta"] or "",purpose,block["amount"])
   event_id=stable_id("event",*key)
   if key in seen:
    duplicate_ev=ev("duplicate_booking","\n".join(block["raw"]),offset=block["offset"])
    issues.append(Issue(stable_id("issue",event_id,"duplicate"),"DUPLICATE_BOOKING",IssueSeverity.WARNING,"Duplicate booking in Finanzreport.",evidence_id=duplicate_ev,event_id=event_id,nature=IssueNature.CONFIRMED_DEVIATION)); return
   seen.add(key)
   excerpt="\n".join(block["raw"])
   booking_evidence_ids=()
   if block.get("historical"):
    evidence_page_number=evidence_page(doc,excerpt,block["offset"])
    parts=[(evidence_page_number,excerpt)]
    if _squash(excerpt) not in _squash(next(page.text for page in doc.pages if page.number==evidence_page_number)):
     parts=_excerpt_page_parts(doc,excerpt,block["offset"]) or parts
    line_number=doc.text.count("\n",0,block["offset"])+1 if block.get("offset") is not None else None
    for part_index,(part_page,part) in enumerate(parts):
     part_id=stable_id("evidence",doc.document_id,part_page,"booking",part,event_id,*((part_index,) if part_index else ()))
     source_ref=f"page:{part_page}:{line_number}" if line_number and not part_index else f"page:{part_page}"
     deferred_evidence.append(Evidence(part_id,doc.document_id,part_page,"booking",part,source_ref,doc.source_hash,self.metadata.plugin_id,d.handler_id,self.metadata.version))
     booking_evidence_ids+=(part_id,)
    be=booking_evidence_ids[0]
   else:
    be=ev("booking",excerpt,offset=block["offset"])
    booking_evidence_ids=ev.with_continuations(be)
   interest=FR_INTEREST_HEAD.search(re.sub(r"\s+","",purpose))
   taxes=()
   if interest:
    comps=tuple(TaxComponent(k,dec(m.group(1)),"EUR") for k,p in TAX for m in [re.search(p,purpose,re.I)] if m)
    if comps:
     taxes=(TaxEvent(stable_id("tax",event_id),event_id,"WITHHOLDING",comps,evidence_ids=(be,),account_id=current,bank_id="comdirect"),)
    gross=sum((dec(m.group(3)) for m in FR_INTEREST_RATES.finditer(re.sub(r"\s+","",purpose))),Decimal())
    net=dec(FR_INTEREST_CLOSING.search(re.sub(r"\s+","",purpose)).group(1)) if FR_INTEREST_CLOSING.search(re.sub(r"\s+","",purpose)) else None
    withheld=sum((c.amount for c in comps),Decimal())
    if net is not None and abs(gross-withheld-net)>Decimal("0.01"):
     issues.append(Issue(stable_id("issue",event_id,"interest"),"INTEREST_RECONCILIATION",IssueSeverity.ERROR,"Zinsabschluss ist nicht abgestimmt (Brutto %.2f, Steuern %.2f, Netto %.2f)."%(gross,withheld,net),be,event_id,IssueNature.MATHEMATICAL_INCONSISTENCY))
    elif gross>0 and net is not None:
     # 4.45: Zinsabschluss abgestimmt → Bruttozins ist Ertrag und Grundlage (keine Teilfreistellung bei Zinsen).
     # Ohne Steuerzeile belegt die Abstimmung Brutto = Netto, dass nichts einbehalten wurde → KapSt/Soli 0
     # (comdirect druckt keine Nullzeilen). Nutzerentscheidung 20.11.2026: bei KapSt 0 gilt der Bruttozins als
     # verbrauchter Freistellungsauftrag (abgeleitet; ein späterer kumulierter Jahresstand der Bank hat Vorrang).
     if not comps:
      comps=(TaxComponent("CAPITAL_GAINS_TAX",Decimal("0"),"EUR",(be,)),TaxComponent("SOLIDARITY_SURCHARGE",Decimal("0"),"EUR",(be,)))
      taxes=(TaxEvent(stable_id("tax",event_id),event_id,"WITHHOLDING",comps,evidence_ids=(be,),account_id=current,bank_id="comdirect"),)
     zero_tax=any(c.kind=="CAPITAL_GAINS_TAX" and c.amount==0 for c in comps)
     booked_day=date(block["booked"])
     taxes=(replace(taxes[0],gross_income=gross,taxable_amount=gross,tax_year=booked_day.year,accrual_date=booked_day,
                    accrual_date_evidence_ids=(be,),tax_year_evidence_ids=(be,),
                    exemption_order_used=gross if zero_tax else MissingValue.UNKNOWN,
                    exemption_order_used_evidence_ids=(be,) if zero_tax else ()),)
   custody=bool(re.search(r"Verwahrentgelt",purpose,re.I)) and block["amount"]<0
   transfer=bool(re.search(r"Übertrag\s*/\s*Überweisung",purpose,re.I))
   expense=bool(re.search(r"^Entgelte\b",purpose,re.I))
   is_card=current in card_account_ids
   original_amount=MissingValue.UNKNOWN; original_currency=MissingValue.UNKNOWN; original_ev=None; exchange_rates=()
   if is_card:
    foreign=re.search(r"Betrag\s*:\s*([+-]?"+A+r")\s+([A-Z]{3})",purpose,re.I)
    if foreign:
     original_amount=dec(foreign.group(1)); original_currency=foreign.group(2).upper(); original_ev=ev("card_original_amount",foreign.group(0))
     rate_pair=EXPLICIT_FX_PAIR.search(purpose)
     if rate_pair:
      rate_ev=ev("exchange_rate",rate_pair.group(0))
      exchange_rates=(ExchangeRate(stable_id("exchange-rate",event_id),event_id,dec(rate_pair.group("rate")),rate_pair.group("base").upper(),rate_pair.group("quote").upper(),rate_date=date(rate_pair.group("date")) if rate_pair.group("date") else MissingValue.UNKNOWN,evidence_ids=(rate_ev,)),)
     else:
      rate_match=re.search(r"Kurs\s*:?\s*"+A,purpose,re.I)
      issue_ev=ev("card_exchange_rate_unoriented",rate_match.group(0)) if rate_match else original_ev
      issues.append(Issue(stable_id("issue",event_id,"card-fx-direction"),"COMDIRECT_CARD_FX_DIRECTION_UNKNOWN",IssueSeverity.WARNING,"Fremdwährungsbetrag erkannt, aber Kursrichtung ist im Beleg nicht eindeutig; kein gerichteter Wechselkurs ausgegeben.",evidence_id=issue_ev,event_id=event_id,nature=IssueNature.MISSING_INFORMATION))
   movement=CashMovement(stable_id("cash",event_id),event_id,block["amount"],"EUR",CashStatus.ACTUAL,account_id=current,evidence_ids=booking_evidence_ids,status_evidence_ids=booking_evidence_ids,movement_type=CashMovementType.CARD_PAYMENT if is_card else CashMovementType.INTEREST_CREDIT if interest else _finanzreport_booking_type(purpose,block["amount"]) or (CashMovementType.TRANSFER if transfer else CashMovementType.FEE_DEBIT if custody or expense else CashMovementType.OTHER),
                         original_amount=original_amount,original_currency=original_currency,original_amount_evidence_ids=(original_ev,) if original_ev else ())
   # Eine vorhandene Kontobelastung ist die einzige Cash-Bewegung; FeeEvent ist mit ihr verknüpft.
   fees=(FeeEvent(stable_id("fee",event_id),"custody","verwahrentgelt",abs(block["amount"]),"EUR",date(block["booked"]),FeeEffect.ACTUAL_BOOKED,doc.document_id,"comdirect",account_id=current,transaction_id=event_id,cash_movement_id=movement.movement_id,evidence_ids=(be,)),) if custody else ()
   # Die Reportreferenz steht nach der Vorgangsart; nur das belegte enge
   # Kennungsmuster wird übernommen. SEPA-Referenzen bleiben davon getrennt.
   body_lines=block["body"]
   reference=FR_DIRECT_DEBIT_REFERENCE.match("\n".join(body_lines))
   reference_value=re.sub(r"\s+","",reference.group(1)) if reference else None
   reference_lines=[line for line in body_lines if FR_BANK_BOOKING_REFERENCE.fullmatch(re.sub(r"\s+","",line))
                    and not FR_LEGACY_CREDITOR_ID.fullmatch(line.strip())]  # 4.51: Gläubiger-/Kundenkennung
   reference_pair=None
   for pair_index in range(len(body_lines)-1):
    first_ref=re.sub(r"\s+","",body_lines[pair_index]).upper()
    second_ref=re.sub(r"\s+","",body_lines[pair_index+1]).upper()
    if (re.fullmatch(r"(?=.*[A-Z])(?=.*\d)[A-Z0-9]{8,32}",first_ref)
        and re.fullmatch(r"[A-Z0-9]{2,8}/\d{1,8}",second_ref)):
     reference_lines_used=[body_lines[pair_index],body_lines[pair_index+1]]
     # 0.10.8: Spaltenumbruch – die letzten Ziffern der Nummer stehen allein in der Folgezeile ("WHOCT/12098" + "7").
     following=body_lines[pair_index+2].strip() if pair_index+2<len(body_lines) else ""
     if re.fullmatch(r"\d{1,3}",following) and len(second_ref.split("/",1)[1])+len(following)<=8:
      second_ref+=following; reference_lines_used.append(body_lines[pair_index+2])
     reference_pair=(*reference_lines_used[:2],first_ref+" "+second_ref,tuple(reference_lines_used))
     break
   transaction_header=next((i for i,line in enumerate(body_lines)
                            if re.search(r"Übertrag\s*/\s*Überweisung|^Entgelte\b",line,re.I)),None)
   if transaction_header is not None and not reference_lines:
    report_refs=[line for line in body_lines[transaction_header+1:]
                 if re.fullmatch(r"(?=.*[A-Z])(?=.*\d)[A-Z0-9]{8,32}",re.sub(r"\s+","",line),re.I)]
    if len(report_refs)==1:
     reference_lines=report_refs
   reference_line=reference_lines[0] if len(reference_lines)==1 else None
   if is_card and reference is None and reference_line is None and reference_pair is None:
    # 4.21: Kartenabschnitte 2012–2014 führen eine 15-stellige Kartenreferenz in eigener Zeile nach dem Vorgang.
    card_refs=[line for line in body_lines if re.fullmatch(r"\d{15}",line.strip())]
    if len(card_refs)==1:
     reference_lines=[card_refs[0]]; reference_line=card_refs[0]
   if reference is None and reference_line is not None:
    reference_value=re.sub(r"\s+","",reference_line)
   if reference is None and reference_pair is not None:
    reference_value=reference_pair[2]
   body_rows=block.get("body_rows",())
   def body_offset(line):
    return next((row_offset for row_line,row_offset in body_rows if row_line==line),block["offset"])
   reference_evidence=(ev("bank_reference","\n".join(reference_pair[3]),offset=body_offset(reference_pair[0]))
                      if reference_pair else ev("bank_reference",reference_line,offset=body_offset(reference_line)) if reference_line else be if reference else None)
   security_name=MissingValue.UNKNOWN; security_wkn=MissingValue.UNKNOWN; security_isin=MissingValue.UNKNOWN
   identity_evidence=[]
   invalid_reference_evidence=None
   marker_index=next((i for i,line in enumerate(body_lines) if line.casefold()=="wertpapiere"),None)
   label_index=next((i for i,line in enumerate(body_lines) if FR_SECURITY_LABEL.match(line)),None)
   if marker_index is not None and marker_index+1<len(body_lines):
    likely_reference=body_lines[marker_index+1].strip()
    if ("/" in likely_reference and not FR_BANK_BOOKING_REFERENCE.fullmatch(re.sub(r"\s+","",likely_reference))
        and not likely_reference.casefold().startswith(("wkn", "wpknr", "isin"))):
     invalid_reference_evidence=ev("bank_reference_invalid",likely_reference,offset=body_offset(body_lines[marker_index+1]))
     issues.append(Issue(stable_id("issue",event_id,"reference-invalid"),"COMDIRECT_BANK_REFERENCE_INVALID",IssueSeverity.WARNING,"Mögliche Buchungsreferenz im Finanzreport hat ein nicht eindeutiges Format.",invalid_reference_evidence,event_id,IssueNature.UNSECURED_ASSIGNMENT))
   if marker_index is not None and label_index is not None and label_index>marker_index:
    label=FR_SECURITY_LABEL.match(body_lines[label_index]); wkn=label.group("wkn").upper()
    reference_pair_lines=set(reference_pair[3]) if reference_pair else set()
    name_lines=[line.strip() for line in body_lines[marker_index+1:label_index]
                if line.strip() and not FR_BANK_BOOKING_REFERENCE.fullmatch(re.sub(r"\s+","",line))
                and line not in reference_pair_lines
                and not ("/" in line and line.strip()==(body_lines[marker_index+1].strip() if marker_index+1<len(body_lines) else ""))]
    if name_lines:
     security_name=" ".join(name_lines)
     identity_evidence.append(ev("security_identity_name","\n".join(name_lines),offset=body_offset(name_lines[0])))
    identity_evidence.append(ev("security_wkn",body_lines[label_index],offset=body_offset(body_lines[label_index])))
    security_wkn=wkn
    isin_text=label.group("isin") or ""
    isin_line_index=label_index
    if not isin_text.strip() and label_index+1<len(body_lines):
     isin_text=body_lines[label_index+1]
     isin_line_index=label_index+1
    isin_match=ISIN_CANDIDATE.search(isin_text.upper())
    if isin_match and _valid_isin(isin_match.group(0)):
     security_isin=isin_match.group(0).upper()
     identity_evidence.append(ev("security_isin",body_lines[isin_line_index],offset=body_offset(body_lines[isin_line_index])))
    elif isin_text.strip():
     invalid_ev=ev("security_isin_invalid",body_lines[isin_line_index],offset=body_offset(body_lines[isin_line_index]))
     issues.append(Issue(stable_id("issue",event_id,"security-isin"),"COMDIRECT_SECURITY_ISIN_INVALID",IssueSeverity.WARNING,"ISIN im Finanzreport ist ungültig und wurde nicht übernommen.",invalid_ev,event_id,IssueNature.MISSING_INFORMATION))
   status="MISSING"
   if len(reference_lines)>1 and reference_pair is None:
    status="AMBIGUOUS"; reference_value=None
    ref_ev=ev("bank_reference_ambiguous","\n".join(reference_lines),offset=body_offset(reference_lines[0]))
    issues.append(Issue(stable_id("issue",event_id,"reference"),"COMDIRECT_BANK_REFERENCE_AMBIGUOUS",IssueSeverity.WARNING,"Mehrere mögliche Buchungsreferenzen im Finanzreport.",ref_ev,event_id,IssueNature.UNSECURED_ASSIGNMENT))
    reference_evidence=ref_ev
   elif reference_value:
    status="RECOGNIZED"
   else:
    labelled_ref=re.search(r"(?:Referenz|Buchungsreferenz)\s*:\s*([^\n]+)","\n".join(body_lines),re.I)
    if invalid_reference_evidence:
     status="INVALID"; reference_value=None; reference_evidence=invalid_reference_evidence
    elif labelled_ref:
     status="INVALID"
     ref_ev=ev("bank_reference_invalid",labelled_ref.group(0),offset=body_offset(labelled_ref.group(0)))
     issues.append(Issue(stable_id("issue",event_id,"reference"),"COMDIRECT_BANK_REFERENCE_INVALID",IssueSeverity.WARNING,"Buchungsreferenz im Finanzreport hat ein nicht unterstütztes Format.",ref_ev,event_id,IssueNature.UNSECURED_ASSIGNMENT))
     reference_evidence=ref_ev
   structured_purpose=MissingValue.UNKNOWN; purpose_evidence=None
   structured_counterparty=MissingValue.UNKNOWN; counterparty_evidence=None
   if transfer or expense:
    header_line=next((line for line in body_lines if re.search(r"Übertrag\s*/\s*Überweisung|^Entgelte\b",line,re.I)),None)
    excluded={header_line, reference_line}
    if reference_pair:
     excluded.update(reference_pair[3])
    if reference_line is None and reference_lines:
     excluded.add(reference_lines[0])
    text_lines=[line.strip() for line in body_lines if line.strip() and line not in excluded
                and not re.search(r"End-to-End-Ref\.?:\s*nicht angegeben",line,re.I)]
    # Bei Überweisungen Empfänger nur aus ausdrücklich bezeichneten Feldern
    # übernehmen; IBAN/BIC oder bloße Nachbarzeilen sind keine Gegenpartei.
    if transfer:
     party_lines=[]
     purpose_lines=[]
     for line in text_lines:
      match=re.match(r"(?:Empfänger|Begünstigter|Zahlungsempfänger)\s*:\s*(.+)",line,re.I)
      if match:
       party_lines.append((line,match.group(1).strip()))
      elif re.match(r"(?:IBAN|BIC)\s*:",line,re.I):
       continue
      else:
       purpose_lines.append(line)
     if len(party_lines)==1:
      structured_counterparty=party_lines[0][1]
      counterparty_evidence=ev("counterparty",party_lines[0][0],offset=body_offset(party_lines[0][0]))
     text_lines=purpose_lines
    if text_lines:
     structured_purpose=" ".join(text_lines)
     purpose_evidence=ev("purpose","\n".join(text_lines),offset=body_offset(text_lines[0]))
   elif block.get("operation_text"):
    # Im historischen Typ-zuerst-Layout steht nur der Vorgang vor den Datumswerten;
    # nachfolgende Zeilen sind Buchungstext und dürfen nicht als Gegenpartei geraten werden.
    operation_text=block["operation_text"].strip()
    excluded_lines={operation_text,*(line.strip() for line in reference_lines),*((item.strip() for item in reference_pair[3]) if reference_pair else ())}
    text_lines=[line.strip() for line in block["body"] if line.strip() and line.strip() not in excluded_lines]
    if text_lines:
     structured_purpose=" ".join(text_lines)
     purpose_evidence=ev("purpose","\n".join(text_lines),offset=body_offset(text_lines[0]))
   elif is_card:
    # 4.21: Im Kartenabschnitt sind Vorgang (Textzeile vor der Referenz) und Referenz kein Buchungstext;
    # erkannte Fremdwährungs- und Kurszeilen sind strukturiert ausgegeben.
    operation_text=None
    if reference_line is not None:
     ref_index=next((i for i,line in enumerate(body_lines) if line==reference_line),None)
     if ref_index and re.fullmatch(r"[A-Za-zÄÖÜäöü][^\d]*",body_lines[ref_index-1].strip()):
      operation_text=body_lines[ref_index-1].strip()
    excluded_lines={*(line.strip() for line in reference_lines),*((operation_text,) if operation_text else ())}
    text_lines=[line.strip() for line in body_lines if line.strip() and line.strip() not in excluded_lines
                and not (foreign and re.match(r"(?:Betrag|Kurs)\s*:",line.strip(),re.I))]
    if text_lines:
     structured_purpose=" ".join(text_lines)
     purpose_evidence=ev("purpose","\n".join(text_lines),offset=body_offset(text_lines[0]))
   value_date=date(block["valuta"]) if block.get("valuta") else MissingValue.UNKNOWN
   events.append(FinancialEvent(event_id,doc.document_id,"CASH_BOOKING",date(block["booked"]),(movement,),tax_events=taxes,fee_events=fees,evidence_ids=booking_evidence_ids,exchange_rates=exchange_rates,
                                security_name=security_name,security_wkn=security_wkn,security_isin=security_isin,
                                security_identity_evidence_ids=tuple(identity_evidence),
                                bank_reference=reference_value or MissingValue.UNKNOWN,bank_reference_status=status,
                                bank_reference_evidence_ids=(reference_evidence,) if reference_evidence else (),
                                counterparty=structured_counterparty,
                                counterparty_evidence_ids=(counterparty_evidence,) if counterparty_evidence else (),
                                purpose=structured_purpose,
                                purpose_evidence_ids=(purpose_evidence,) if purpose_evidence else (),
                                event_date_type="value_date" if block.get("valuta") else "booking_date",
                                event_date_evidence_ids=(be,),value_date=value_date,
                                value_date_evidence_ids=(ev("value_date",block["valuta"]),) if block.get("valuta") else ()))
  def flush_position():
   nonlocal pos
   if pos is None: return
   block,pos=pos,None
   if block["value"] is None:
    unrecognized_position_rows.append(("\n".join(block["raw"]),block["offset"]))
    return
   if not block["name"] and block["require_name"]:
    raise ValueError("Finanzreport: Wertpapiername fehlt: "+block["wkn"])
   if re.search(r"(?:^|\s|[·|])(?:Vorgang|Verwendungszweck)\s*:",block["name"] or "",re.I):
    raise ValueError("Finanzreport: Buchungstext als Wertpapiername erkannt: "+block["wkn"])
   rest=[dec(value) for value,_,_ in block["rest"]]
   if len(rest)>=3: block["cost"],block["profit"]=rest[1],rest[2]
   elif len(rest)==2: block["cost"],block["profit"]=rest[0],rest[1]
   if block["cost"] is not None and block["profit"] is not None and abs(block["value"]-block["cost"]-block["profit"])>Decimal("0.02"):
    issues.append(Issue(stable_id("issue",doc.document_id,"position",block["wkn"]),"DEPOT_POSITION_MISMATCH",IssueSeverity.ERROR,"Kurswert, Kaufwert und Gewinn/Verlust der Position %s sind nicht abgestimmt."%block["wkn"],nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
   positions.append(block)

  # Namensbezogene IBANs aus dem historischen Hinweisblock; widersprüchliche Angaben gelten als nicht eindeutig.
  labelled={}; labelled_conflicts=set(); historical_sections=set(); historical_incomplete=set(); historical_incomplete_evidence={}; historical_unassigned=set(); historical_modes={}; historical_pending=None; historical_leading_dates=[]; historical_leading_start=[None]; historical_leading_body=[]; historical_unanchored=[]
  for _page,label_offset,label_line in lines:
   label=FR_LABELLED_IBAN.match(label_line)
   if not label: continue
   label_name=label.group(1).lower(); label_iban=re.sub(r"\s","",label.group(2))
   if label_name in labelled and labelled[label_name][0]!=label_iban: labelled_conflicts.add(label_name)
   labelled.setdefault(label_name,(label_iban,label_line,label_offset))
  for label_name in labelled_conflicts: del labelled[label_name]

  def flush_historical():
   nonlocal historical_pending,pending
   if historical_pending is None: return
   block,historical_pending=historical_pending,None
   if len(block["dates"])!=2 or not block["body"]:
    historical_incomplete.add(block["account"]); return
   pending={"booked":block["dates"][0],"valuta":block["dates"][1],"body":block["body"],"raw":block["raw"],"amount":block["amount"],"offset":block["offset"],"page":block["page"],"historical":True}
   if len(block["body"])>1 and re.fullmatch(r"[A-Za-zÄÖÜäöü][^\d]*",block["body"][0].strip()):
    # Spaltenlayout: erste Zeile nach dem Datumspaar ist der Vorgang, der Rest Buchungstext.
    pending["operation_text"]=block["body"][0]
   flush_booking()

  def starts_booking(at):
   return _starts_split_booking(lines,at) if split_layout else _starts_booking(lines,at)

  index=0
  while index<len(lines):
   page,offset,line=lines[index]
   index+=1
   if FR_SECTION_TURNOVER.fullmatch(line):
    continue
   if PAGE_FRAME_LINE.match(line):
    continue
   if line.startswith("Gesamtsaldo") and not re.search(A+r"\s*$",line) and index<len(lines) and FR_AMOUNT.fullmatch(lines[index][2]):
    index+=1; continue  # Gesamtsaldo der Kontoübersicht mit Betrag in eigener Zeile
   if (split_layout and line=="Gesamtsaldo" and index+1<len(lines) and FR_DATE_LINE.fullmatch(lines[index][2])
       and FR_AMOUNT.fullmatch(lines[index+1][2])):
    index+=2; continue  # 4.72: Gesamtsaldo, Datum und Betrag je in eigener Zeile
   # 4.72: Im Zellenlayout steht die Währung einer Depotposition als eigene Zeile "EUR".
   split_currency=split_layout and depot_mode and pos is not None and pos["value"] is None and len(pos.get("split",()))==2
   if line.startswith(("Finanzreport ","Kundennummer","comdirect","25449 Quickborn","USt-ID:","Gesamtsaldo","Depotgesamtwert ","Die Kaufwerte")) or (
       (line in FR_SKIP_EXACT or (split_layout and line in FR_SPLIT_SKIP_EXACT)) and not split_currency):
    continue
   depot_overview=re.fullmatch(r"Depot\s+([+-]?"+A+r")",line)
   if depot_overview:
    depot_expected=dec(depot_overview.group(1)); continue
   if line=="Depot":
    following=lines[index][2] if index<len(lines) else ""
    match=re.fullmatch(r"Depot\s+([+-]?"+A+r")",line)
    if match: depot_expected=dec(match.group(1)); continue
    if FR_AMOUNT.fullmatch(following): depot_expected=dec(following); index+=1; continue
    flush_booking(); current=None; depot_mode=True; depot_done=False
    depot_section_evidence=(line,offset); continue
   if (current is not None and pending is None and FR_BOOKING_AMOUNT.fullmatch(line) and
       (index == len(lines) or FR_SALDO.match(lines[index][2]) or FR_HEADING.match(lines[index][2]) or FR_ACCOUNT_LINE.match(lines[index][2]) or FR_VISA_HEADING.match(lines[index][2]))):
    amount_ev=ev("unconsumed_amount",line,offset=offset)
    section_unconsumed_lines.append((current,amount_ev))
   account=FR_ACCOUNT_LINE.match(line)
   account_excerpt=line
   if (account is None and split_layout and pending is None and line in FR_NAMES and index<len(lines)
       and FR_IBAN_ONLY.fullmatch(lines[index][2])):
    # 4.72: Kontoname und IBAN (optional BIC) in eigenen Zeilen; der Saldo folgt wie bisher als Betragszeile.
    parts=[line,lines[index][2]]; index+=1
    if index<len(lines) and FR_BIC_ONLY.fullmatch(lines[index][2]):
     parts.append(lines[index][2]); index+=1
    account=FR_ACCOUNT_LINE.match(" ".join(parts)); account_excerpt="\n".join(parts)
   if account:
    active_unknown_section=None
    name,iban=account.group(1),re.sub(r"\s","",account.group(2))
    aid=account_dto(name,iban,account.group(4),account_excerpt,offset)
    flush_historical(); historical_leading_dates.clear(); historical_leading_body.clear(); historical_unanchored.clear(); flush_booking(); current=aid; depot_mode=False
    if account.group(3):
     overview[iban]=dec(account.group(3))
     overview_evidence[iban]=ev("overview_balance",account.group(3),offset=offset+line.find(account.group(3)))
     set_account_overview(aid,overview[iban],overview_evidence[iban])
    elif index<len(lines) and FR_AMOUNT.fullmatch(lines[index][2]) and not FR_SALDO.match(lines[index][2]):
     _overview_page,overview_offset,overview_line=lines[index]
     index+=1  # Übersichtsbetrag der Kontozeile ist verbraucht, keine Abschnittsbuchung.
     overview[iban]=dec(overview_line)
     overview_evidence[iban]=ev("overview_balance",overview_line,offset=overview_offset)
     set_account_overview(aid,overview[iban],overview_evidence[iban])
    continue
   # 4.19/4.20: Eine Konto-/Kartenüberschrift beginnt nur am belegten Abschnittskopf
   # (optionale Limit-/Dispozeilen, dann "Umsätze …" bzw. Tabellenkopf). Innerhalb
   # eines Abschnitts ist sie Buchungstext und läuft unten in die laufende Buchung.
   visa_overview=FR_VISA_OVERVIEW.match(line)
   if visa_overview and not _section_has_table(lines,index-1) and (current is None or (
       (index<len(lines) and lines[index][2].startswith(("Visa-Karte","Gesamtsaldo"))) or
       (index>=2 and (FR_VISA_OVERVIEW.match(lines[index-2][2]) or FR_ACCOUNT_LINE.match(lines[index-2][2]) or re.fullmatch(r"Depot\s+[+-]?"+A,lines[index-2][2]))))):
    # Übersichtssaldo einer Karte; der Kartenabschnitt folgt später mit eigenem Kopf.
    card_overview.setdefault(visa_overview.group(1),(dec(visa_overview.group(2)),visa_overview.group(2),offset+line.rfind(visa_overview.group(2))))
    continue
   heading_is_text=current is not None and not _section_has_table(lines,index-1)
   visa=None if heading_is_text else FR_VISA_HEADING.match(line)
   if visa:
    active_unknown_section=None
    flush_historical(); historical_leading_dates.clear(); historical_leading_body.clear(); historical_unanchored.clear(); flush_booking(); flush_position()
    if _section_has_table(lines,index-1):
     tail=lines[index:index+20]
     name,card_number=_visa_account_details(line); account_ev=ev("account",line,offset=offset)
     # Übersichtssaldo nur aus dem Abschnittskopf (vor dem Tabellenkopf), nie aus Buchungen.
     head_rows=[]
     for item in tail:
      if FR_SECTION_TABLE.match(item[2]) or FR_SECTION_TURNOVER.fullmatch(item[2]): break
      head_rows.append(item)
     overview_match=next((item for item in head_rows if FR_AMOUNT.fullmatch(item[2]) and not FR_SALDO.match(item[2])),None)
     if card_number and card_number[-4:] in card_overview:
      _amount,overview_text,overview_offset=card_overview[card_number[-4:]]
      overview_match=(None,overview_offset,overview_text)
     if overview_match is not None:
      overview_ev=ev("overview_balance",overview_match[2],offset=overview_match[1])
     aid=stable_id("account","comdirect-card",card_number) if card_number else stable_id("account","comdirect-card-unidentified",doc.document_id,offset)
     attributes={"overview_balance":fv(dec(overview_match[2]),overview_ev)} if overview_match is not None else {}
     accounts.append(Account(aid,bank_name=fv("comdirect",account_ev),account_name=fv(name,account_ev),
                             account_type=fv(AccountType.CREDIT_CARD,account_ev),account_number=fv(card_number,account_ev) if card_number else FieldValue.unknown(),
                             currency=fv("EUR",account_ev),attributes=attributes,functions=(FieldValue.manual(AccountFunction.PAYMENT),)))
     current=aid; card_account_ids.add(aid); section_accounts.add(aid); depot_mode=False; depot_done=False
    else:
     section_ev=ev("account_section_unrecognized",line,offset=offset)
     issues.append(Issue(stable_id("issue",doc.document_id,"unrecognized-card",offset),"ACCOUNT_SECTION_UNRECOGNIZED",IssueSeverity.ERROR,"Kreditkartenabschnitt ist nicht erkannt; Buchungen oder Salden wurden nicht übernommen.",evidence_id=section_ev,nature=IssueNature.MISSING_INFORMATION))
     current=None
    continue
   if not heading_is_text and re.match(r"^(?:Visa-Karte|Kreditkarte|Kreditkartenkonto)\b",line,re.I):
    section_ev=ev("account_section_unrecognized",line,offset=offset)
    issues.append(Issue(stable_id("issue",doc.document_id,"unrecognized-card",offset),"ACCOUNT_SECTION_UNRECOGNIZED",IssueSeverity.ERROR,"Kreditkartenabschnitt ist nicht erkannt; Buchungen oder Salden wurden nicht übernommen.",evidence_id=section_ev,nature=IssueNature.MISSING_INFORMATION))
    current=None; continue
   heading=FR_HEADING.match(line)
   if heading and heading.group(1)=="Tagesgeld" and index<len(lines) and lines[index][2].startswith("PLUS-Konto") and _section_has_table(lines,index):
    line="Tagesgeld "+lines[index][2]; index+=1; heading=FR_HEADING.match(line); heading_is_text=False
   if heading and heading_is_text:
    heading=None
   if heading:
    table_start=index
    while table_start<len(lines) and FR_SECTION_PREAMBLE.match(lines[table_start][2]):
     table_start+=1
    if table_start<len(lines) and FR_SECTION_TABLE.match(lines[table_start][2]):
     name=heading.group(1)
     iban=names.get(name.lower())
     if iban is None and name in {"Tagesgeld PLUS","Tagesgeld PLUS-Konto"}:
      iban=names.get("tagesgeld plus-konto" if name=="Tagesgeld PLUS" else "tagesgeld plus")
     if iban is None:
      found=labelled.get(name.lower()) or (labelled.get("tagesgeld plus-konto") if name.lower()=="tagesgeld plus" else None) or (labelled.get("tagesgeld plus") if name.lower()=="tagesgeld plus-konto" else None)
      if found is not None:
       account_dto(name,found[0],None,found[1],found[2]); iban=found[0]
     if iban is None:
      # Keine IBAN im Dokument bzw. nicht eindeutig: Bereich nicht zuordnen, Verlust sichtbar melden.
      flush_historical(); historical_leading_dates.clear(); historical_leading_body.clear(); historical_unanchored.clear()
      flush_booking(); flush_position(); current=None; depot_mode=False; depot_done=False
      lost=0
      for _p,_o,later in lines[table_start:]:
       if later.startswith("Neuer Saldo") or FR_HEADING.match(later) or FR_ACCOUNT_LINE.match(later): break
       if (FR_ROW.match(later) and not FR_DATE_LINE.fullmatch(later)) or FR_ROW_TYPE_FIRST.match(later): lost+=1
      reason="mehrdeutig" if name.lower() in labelled_conflicts else "im Dokument nicht vorhanden"
      account_issue_evidence=ev("account_iban_unresolved",line,offset=offset)
      issues.append(Issue(stable_id("issue",doc.document_id,"account-iban-missing",name.lower(),offset),"ACCOUNT_IBAN_UNRESOLVED",IssueSeverity.ERROR if lost else IssueSeverity.WARNING,"Kontobereich %s ohne eindeutige IBAN (%s); %d Buchung(en) wurden nicht übernommen."%(heading.group(1),reason,lost),evidence_id=account_issue_evidence,nature=IssueNature.UNSECURED_ASSIGNMENT))
      continue
     flush_historical(); historical_leading_dates.clear(); historical_leading_body.clear(); historical_unanchored.clear(); flush_booking(); flush_position(); current=by_iban[iban]; section_accounts.add(current); depot_mode=False; depot_done=False
     continue
   # Unbekannter Kontoabschnitt beginnt nur mit einer eigenen Kopfzeile,
   # auf die unmittelbar ein tabellarischer Umsatzbereich folgt.
   if ((FR_ACCOUNT_MARKER.search(line) or re.search(r"^Sparkonto\b", line, re.I)) and len(line.split()) <= 5 and
       not FR_AMOUNT.fullmatch(line) and not FR_DATE_LINE.fullmatch(line) and not FR_HISTORICAL_AMOUNT.search(line) and
       _section_has_table(lines,index-1)):
    heading_ev=ev("account_section_heading",line,offset=offset)
    unknown_id=stable_id("account-section-unrecognized",doc.document_id,offset,line)
    line_number=doc.text.count("\n",0,offset)+1
    account_sections.append(AccountSection(section_id=unknown_id,account_id=None,heading=fv(line,heading_ev),
     page_start=page,page_end=page,line_start=line_number,line_end=line_number,
     heading_evidence_ids=(heading_ev,),evidence_ids=(heading_ev,)))
    issues.append(Issue(stable_id("issue",doc.document_id,"unknown-account-section",offset),"ACCOUNT_SECTION_UNRECOGNIZED",IssueSeverity.ERROR,
     "Kontobereich ist nicht erkannt; seine Buchungen und Salden wurden nicht übernommen.",evidence_id=heading_ev,
     nature=IssueNature.MISSING_INFORMATION,account_section_id=unknown_id))
    active_unknown_section=unknown_id; current=None; depot_mode=False; continue
   if depot_mode:
    if depot_done: continue
    if line.startswith(("Jahresdepotabstimmung","Stückzinsen gesamt","Gesamtwert","Gesamtkurswert")):
     flush_position()
     if line.startswith("Gesamtkurswert"):
      depot_total_excerpt=[line]; depot_total_offset=offset
      inline_total=re.match(r"Gesamtkurswert\s+("+A+r")",line)
      if inline_total: depot_values.append(dec(inline_total.group(1)))
      while index<len(lines) and (FR_AMOUNT.fullmatch(lines[index][2]) or lines[index][2] in FR_SKIP_EXACT or lines[index][2].startswith(("Stückzinsen gesamt","Gesamtwert"))):
       if FR_AMOUNT.fullmatch(lines[index][2]): depot_values.append(dec(lines[index][2]))
       elif not lines[index][2].startswith(("Stückzinsen gesamt","Gesamtwert")): depot_total_excerpt.append(lines[index][2])
       index+=1
     depot_done=True; continue
    if " über " in line and "AKV" in line: continue
    head=FR_POSITION_HEAD.match(line)
    if head:
     flush_position(); pos={"wkn":head.group(1),"custody_type":head.group(2),"page":page,"offset":offset,"raw":[line],"rows":[(line,offset)],"name":"","quantity":None,"price":None,"price_currency":None,"value":None,"cost":None,"profit":None,"rest":[],"require_name":True}; continue
    one_line=FR_POSITION_LINE.match(line)
    if one_line:
     flush_position(); pos=_one_line_position(one_line,page,offset,line); continue
    if FR_POSITION_WKN_ONLY.fullmatch(line):
     flush_position(); pos={"wkn":line,"custody_type":None,"page":page,"offset":offset,"raw":[line],"rows":[(line,offset)],"name":"","quantity":None,"price":None,"price_currency":None,"value":None,"cost":None,"profit":None,"rest":[],"require_name":True}; continue
    if pos is not None and split_layout:
     # 4.72: Zellenlayout – Stück, Kurs, Währung, Kurswert, Kaufwert, Gewinn/Verlust je in eigener Zeile;
     # danach Bezeichnung und Stückzinsen in wechselnder Reihenfolge.
     tokens=pos.setdefault("split",[])
     if pos["value"] is None:
      if FR_AMOUNT.fullmatch(line) or (len(tokens)==2 and re.fullmatch(r"[A-Z]{3}",line)):
       tokens.append((line,offset)); pos["raw"].append(line); pos["rows"].append((line,offset))
       texts=[token for token,_ in tokens]
       if len(texts)==4 and re.fullmatch(r"[A-Z]{3}",texts[2]) and all(FR_AMOUNT.fullmatch(token) for token in (texts[0],texts[1],texts[3])):
        pos.update(quantity=dec(texts[0]),price=dec(texts[1]),price_currency=texts[2],value=dec(texts[3]),
                   values_row=("\n".join(texts),tokens[0][1]))
       continue
     else:
      if FR_AMOUNT.fullmatch(line):
       # Reihenfolge Kaufwert, Gewinn/Verlust, Stückzinsen; "rest" erwartet Stückzinsen zuerst.
       extra=pos.setdefault("split_rest",[]); extra.append((line,line,offset)); pos["raw"].append(line); pos["rows"].append((line,offset))
       pos["rest"]=[extra[2],extra[0],extra[1],*extra[3:]] if len(extra)>=3 else list(extra)
       continue
      pos["name"]=(pos["name"]+" "+line).strip(); pos.setdefault("name_rows",[]).append((line,offset))
      pos["raw"].append(line); pos["rows"].append((line,offset)); continue
    if pos is not None:
     values=FR_POSITION_VALUES.match(line)
     if values and pos["value"] is None:
      pos.update(quantity=dec(values.group(1)),price=dec(values.group(2)),price_currency=values.group(3),value=dec(values.group(4))); pos["raw"].append(line); pos["rows"].append((line,offset)); continue
     rest=FR_POSITION_REST.match(line)
     if rest and pos["value"] is not None:
      pos["rest"].extend((value,line,offset) for value in rest.groups() if value); pos["raw"].append(line); pos["rows"].append((line,offset)); continue
     if pos.get("name_follows") and not re.search(A,line):
      pos["name"]=(pos["name"]+" "+line).strip(); pos["raw"].append(line); pos["rows"].append((line,offset)); continue
     if pos["value"] is None:
      if re.match(r"^[A-Z0-9]{6}(?: /| \d[\d.]*,)",line):
       raise ValueError("Finanzreport: nicht unterstützte Depotposition: "+line)
      pos["name"]=(pos["name"]+" "+line).strip(); pos["raw"].append(line); pos["rows"].append((line,offset)); continue
     continue
    row=FR_POSITION_ROW.match(line)
    if row:
     flush_position()
     pos={"wkn":row.group(1),"custody_type":None,"page":page,"offset":offset,"raw":[line],"rows":[(line,offset)],"name":None,"quantity":dec(row.group(2)),"price":dec(row.group(3)),"price_currency":"EUR","value":dec(row.group(4)),"cost":None,"profit":None,"rest":[],"require_name":False,"price_date":row.group(5)}
     flush_position(); continue
    continue
   row=FR_POSITION_ROW.match(line)
   if row and not depot_mode and current is None:
    flush_booking(); flush_position()
    pos={"wkn":row.group(1),"custody_type":None,"page":page,"offset":offset,"raw":[line],"rows":[(line,offset)],"name":None,"quantity":dec(row.group(2)),"price":dec(row.group(3)),"price_currency":"EUR","value":dec(row.group(4)),"cost":None,"profit":None,"rest":[],"require_name":False,"price_date":row.group(5)}
    flush_position(); continue
   if active_unknown_section is not None:
    if FR_AMOUNT.fullmatch(line) and not FR_SALDO.match(line):
     amount_ev=ev("unconsumed_amount",line,offset=offset)
     section_unconsumed_lines.append((active_unknown_section,amount_ev))
     section_unconsumed_evidence_ids.append(amount_ev)

     continue
    # Unknown section has no trusted movement parser. Keep collecting source
    # evidence through its ending balance so issues retain a precise span.
    if FR_SALDO.match(line) or line.startswith(("Buchungstag", "Umsätze")):
     last=account_sections[-1]
     line_number=doc.text.count("\n",0,offset)+1
     account_sections[-1]=replace(last,evidence_ids=tuple(dict.fromkeys((*last.evidence_ids,ev("account_section_line",line,offset=offset)))),page_end=page,line_end=line_number)
     if FR_SALDO.match(line) and line.startswith("Neuer Saldo"):
      active_unknown_section=None
     continue
    if FR_BOOKING_AMOUNT.fullmatch(line) or FR_BOOKING_AMOUNT_TAIL.fullmatch(line) or re.search(r"[+-]?"+A+r"\s*$", line):
     amount_ev=ev("unconsumed_amount",line,offset=offset)
     section_unconsumed_lines.append((active_unknown_section,amount_ev))
     section_unconsumed_evidence_ids.append(amount_ev)

    else:
     line_ev=ev("account_section_line",line,offset=offset)
     last=account_sections[-1]
     line_number=doc.text.count("\n",0,offset)+1
     account_sections[-1]=replace(last,evidence_ids=tuple(dict.fromkeys((*last.evidence_ids,line_ev))),page_end=page,line_end=line_number)
    continue
   if current is None: continue
   if line.startswith("Kto. / IBAN"):
    historical_sections.add(current); historical_unanchored.clear(); continue
   if split_layout and line in ("Alter Saldo","Neuer Saldo") and index<len(lines) and FR_DATE_LINE.fullmatch(lines[index][2]):
    line=line+" "+lines[index][2]; index+=1  # 4.72: Saldodatum in eigener Zeile
   saldo=FR_SALDO.match(line)
   if saldo:
    flush_historical()
    if historical_unanchored: historical_unassigned.add(current); historical_unanchored.clear()
    if historical_leading_dates or historical_leading_body: historical_incomplete.add(current); historical_leading_dates.clear(); historical_leading_body.clear()
    flush_booking()
    amount=saldo.group(3); excerpt=line
    if amount is None and index<len(lines) and FR_AMOUNT.fullmatch(lines[index][2]):
     amount=lines[index][2]; excerpt=line+" "+amount; index+=1
    if amount is None:
     saldo_evidence=ev("saldo_amount_missing",line,offset=offset)
     issues.append(Issue(stable_id("issue",current,"saldo",saldo.group(2)),"SALDO_AMOUNT_MISSING",IssueSeverity.WARNING,"Saldo ohne Betrag; Saldenprüfung entfällt.",evidence_id=saldo_evidence,nature=IssueNature.MISSING_INFORMATION)); continue
    se=ev(("opening_balance" if saldo.group(1)=="Alter" else "closing_balance"),excerpt,offset=offset)
    balances.append(AccountBalance(stable_id("balance",current,saldo.group(1).lower(),saldo.group(2)),current,fv(date(saldo.group(2)),se),fv(dec(amount),se),fv("EUR",se),FieldValue.manual("opening" if saldo.group(1)=="Alter" else "closing")))
    (opened if saldo.group(1)=="Alter" else closed)[current]=dec(amount)
    if saldo.group(1)=="Neuer": current=None
    continue
   if current in historical_sections:
    amounts=list(FR_HISTORICAL_AMOUNT.finditer(line))
    if len(amounts)==1:
     if historical_unanchored: historical_unassigned.add(current); historical_unanchored.clear()
     mode=historical_modes.get(current)
     if historical_pending is not None:
      if mode=="amount-first" and len(historical_pending["dates"])>=2: flush_historical()
      else: historical_pending["body"].append(line); historical_pending["raw"].append(line); continue
     if mode is None:
      if len(historical_leading_dates)==2: mode="dates-first"
      elif not historical_leading_dates: mode="amount-first"
      else: historical_incomplete.add(current); historical_leading_dates.clear(); historical_leading_body.clear(); continue
      historical_modes[current]=mode
     if mode=="dates-first" and len(historical_leading_dates)!=2:
      historical_unassigned.add(current); historical_leading_dates.clear(); historical_leading_body.clear(); continue
     amount=amounts[0]; purpose=(line[:amount.start()]+" "+line[amount.end():]).strip()
     historical_pending={"account":current,"dates":list(historical_leading_dates),"body":[*historical_leading_body,purpose],"raw":[*historical_leading_dates,*historical_leading_body,line],"amount":dec(amount.group(1)),"offset":offset,"page":page}
     historical_leading_dates.clear(); historical_leading_body.clear()
     continue
    if FR_DATE_LINE.fullmatch(line):
     if historical_unanchored: historical_unassigned.add(current); historical_unanchored.clear()
     mode=historical_modes.get(current)
     if mode=="dates-first" and historical_pending is not None and not historical_leading_dates and not _starts_booking(lines,index-1):
      historical_pending["body"].append(line); historical_pending["raw"].append(line); continue
     if (len(historical_leading_dates)==2 and historical_leading_body and
         index<len(lines) and FR_DATE_LINE.fullmatch(lines[index][2])):
      incomplete_excerpt="\n".join([*historical_leading_dates,*historical_leading_body])
      incomplete_ev=ev("incomplete_booking",incomplete_excerpt,offset=historical_leading_start[0])
      issues.append(Issue(stable_id("issue",current,"historical-incomplete",incomplete_ev),"INCOMPLETE_BOOKING",IssueSeverity.WARNING,"Historischer Buchungsblock ohne Betrag; Buchung wurde nicht übernommen.",incomplete_ev,nature=IssueNature.MISSING_INFORMATION))
      historical_incomplete_evidence[current]=incomplete_ev
      historical_incomplete.add(current)
      historical_leading_dates.clear(); historical_leading_body.clear()
     if mode=="dates-first":
      if historical_pending is not None: flush_historical()
      if not historical_leading_dates: historical_leading_start[0]=offset
      historical_leading_dates.append(line)
      if len(historical_leading_dates)>2: historical_incomplete.add(current)
     elif historical_pending is None:
      if not historical_leading_dates: historical_leading_start[0]=offset
      historical_leading_dates.append(line)
      if len(historical_leading_dates)>2: historical_incomplete.add(current)
     else:
      historical_pending["dates"].append(line); historical_pending["raw"].append(line)
     continue
    if historical_pending is None and historical_leading_dates: historical_leading_body.append(line)
    elif historical_pending is None: historical_unanchored.append(line)
    else: historical_pending["body"].append(line); historical_pending["raw"].append(line)
    continue
   row=FR_ROW.match(line)
   if row and not FR_DATE_LINE.fullmatch(line):
    flush_booking()
    pending={"booked":row.group(1),"valuta":row.group(2),"body":[row.group(3)],"body_rows":[(row.group(3),offset)],"raw":[line],"amount":dec(row.group(4)),"offset":offset,"page":page}
    continue
   row=FR_ROW_TYPE_FIRST.match(line)
   if row:
    # Historisches Layout: Vorgangsart zuerst, danach Buchungstag, Valuta und Betrag.
    flush_booking()
    pending={"booked":row.group(2),"valuta":row.group(3),"body":[row.group(1)],"body_rows":[(row.group(1),offset)],"raw":[line],"amount":dec(row.group(4)),"offset":offset,"page":page,"operation_text":row.group(1)}
    continue
   if FR_DATE_LINE.fullmatch(line):
    if split_layout and pending is not None and pending.get("amount_first") and pending["valuta"] is None:
     pending["valuta"]=line; pending["raw"].append(line); continue  # 4.72: Valuta nach dem Betrag
    if pending is not None and pending["valuta"] is not None and pending["body"] and not starts_booking(index-1):
     pending["body"].append(line); pending["body_rows"].append((line,offset)); pending["raw"].append(line); continue
    if pending is None or pending["amount"] is not None:
     flush_booking(); pending={"booked":line,"valuta":None,"body":[],"body_rows":[],"raw":[line],"amount":None,"offset":offset,"page":page}
    elif pending["valuta"] is None and not pending["body"]:
     pending["valuta"]=line; pending["raw"].append(line)
    elif pending["valuta"] is not None and pending["body"] and index<len(lines) and FR_DATE_LINE.fullmatch(lines[index][2]):
     # Zwei Datumszeilen nach einem bereits begonnenen Zwecktext sind der
     # nächste Buchungsblock. Den alten unvollständigen Block nicht vermischen.
     flush_booking()
     pending={"booked":line,"valuta":None,"body":[],"body_rows":[],"raw":[line],"amount":None,"offset":offset,"page":page}
    else:
     pending["body"].append(line); pending["body_rows"].append((line,offset)); pending["raw"].append(line)
    continue
   if (split_layout and pending is not None and pending["amount"] is None and pending["valuta"] is None and not pending["body"]
       and FR_BOOKING_AMOUNT.fullmatch(line) and index<len(lines) and FR_DATE_LINE.fullmatch(lines[index][2])):
    # 4.72: Betrag zwischen Buchungstag und Valuta; Buchungstext folgt bis zum nächsten Buchungsbeginn.
    pending["amount"]=dec(line); pending["amount_first"]=True; pending["raw"].append(line); continue
   lead_amount=FR_BOOKING_AMOUNT_LEAD.match(line)
   if lead_amount and pending is not None and pending["amount"] is None and pending["valuta"] is not None and pending["body"]:
    # Führender Betrag in der ersten Textzeile nach Vorgang/Referenz; der Rest und
    # die Folgezeilen bis zum nächsten Datumspaar bleiben Buchungstext.
    pending["amount"]=dec(lead_amount.group("amount")); pending["body"].append(lead_amount.group("purpose").strip())
    pending["body_rows"].append((lead_amount.group("purpose").strip(),offset)); pending["raw"].append(line); continue
   if FR_BOOKING_AMOUNT.fullmatch(line) and pending is not None and pending["amount"] is None:
    pending["amount"]=dec(line); pending["raw"].append(line); flush_booking(); continue
   tail_amount=FR_BOOKING_AMOUNT_TAIL.fullmatch(line)
   if current in card_account_ids and pending is not None and re.search(r"(?:Betrag|Kurs)\s*:",line,re.I):
    pending["body"].append(line); pending["body_rows"].append((line,offset)); pending["raw"].append(line); continue
   if tail_amount and pending is not None and pending["amount"] is None and pending["valuta"] is not None:
    purpose_text=tail_amount.group("purpose").strip()
    if purpose_text:
     pending["body"].append(purpose_text); pending["body_rows"].append((line,offset))
    pending["amount"]=dec(tail_amount.group("amount")); pending["raw"].append(line); flush_booking(); continue
   if pending is not None:
    pending["body"].append(line); pending["body_rows"].append((line,offset)); pending["raw"].append(line)
  flush_historical(); flush_booking(); flush_position()

  unsupported_historical=set()
  for aid in sorted(historical_sections):
   account_events=[event for event in events if event.cash_movements and event.cash_movements[0].account_id==aid]
   total=sum((event.cash_movements[0].amount for event in account_events),Decimal())
   complete=aid not in historical_incomplete and aid not in historical_unassigned and aid in opened and aid in closed and opened[aid]+total==closed[aid]
   if complete: continue
   unsupported_historical.add(aid)
   reasons=[]
   if aid in historical_incomplete: reasons.append("unvollständiger oder mehrdeutiger Buchungsblock")
   if aid in historical_unassigned: reasons.append("nicht zuordenbare Tabellenzeile")
   if aid not in opened or aid not in closed: reasons.append("Anfangs- oder Endsaldo fehlt")
   elif opened[aid]+total!=closed[aid]: reasons.append("Saldenabweichung")
   report_ev=_account_balance_evidence_id(balances,aid)
   if not report_ev:
    report_ev=historical_incomplete_evidence.get(aid)
   issues.append(Issue(stable_id("issue",doc.document_id,"historical-bookings",aid),"HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED",IssueSeverity.ERROR,"Historisches Buchungslayout nicht vollständig erkannt (%s); %d erkannte Buchungskandidaten wurden wegen des fehlenden Saldenabgleichs nicht als Kontobewegungen ausgegeben."%(", ".join(reasons),len(account_events)),evidence_id=report_ev,nature=IssueNature.MISSING_INFORMATION))
  if unsupported_historical:
   events=[event for event in events if not event.cash_movements or event.cash_movements[0].account_id not in unsupported_historical]
  for aid in (section_accounts|{event.cash_movements[0].account_id for event in events if event.cash_movements and event.cash_movements[0].account_id})-unsupported_historical:
   total=sum((event.cash_movements[0].amount for event in events if event.cash_movements and event.cash_movements[0].account_id==aid),Decimal())
   if aid not in opened or aid not in closed:
    account=next((item for item in accounts if item.account_id==aid),None)
    saldo_evidence=(account.iban.evidence_ids[0] if account and account.iban.evidence_ids else None)
    issues.append(Issue(stable_id("issue",aid,"saldo-missing"),"SALDO_MISSING",IssueSeverity.WARNING,"Anfangs- oder Endsaldo fehlt; Saldenprüfung entfällt.",evidence_id=saldo_evidence,nature=IssueNature.MISSING_INFORMATION)); continue
   if opened[aid]+total!=closed[aid]:
    mismatch_evidence=_account_balance_evidence_id(balances,aid)
    issues.append(Issue(stable_id("issue",aid,"balance"),"BALANCE_MISMATCH",IssueSeverity.ERROR,"Finanzreport balance is inconsistent.",evidence_id=mismatch_evidence,nature=IssueNature.MATHEMATICAL_INCONSISTENCY))
   iban=next((key for key,value in by_iban.items() if value==aid),None)
   if iban is not None and iban in overview and overview[iban]!=closed[aid]:
    account=next((item for item in accounts if item.account_id==aid),None)
    overview_source=overview_evidence.get(iban)
    issues.append(Issue(stable_id("issue",aid,"overview"),"OVERVIEW_BALANCE_MISMATCH",IssueSeverity.ERROR,"Kontoübersicht und Endsaldo widersprechen sich.",evidence_id=overview_source,nature=IssueNature.MATHEMATICAL_INCONSISTENCY))

  depots,snapshots=_finanzreport_depot_snapshot(doc,text,report_date,positions,depot_expected,depot_section_evidence,depot_values,depot_total_excerpt,depot_total_offset,unrecognized_position_rows,ev,fv,issues)
  links=[]; seen_links=set()
  if depots and accounts:
   for match in re.finditer(r"(?:Abrechnungs|Verrechnungs|Settlement)konto\s*:?[ \t]*(DE(?:\s*\d){20})",text,re.I):
    iban=re.sub(r"\s","",match.group(1)); account=next((x for x in accounts if x.iban.value==iban),None)
    if account:
     link_key=(depots[0].depot_id,account.account_id)
     if link_key in seen_links: continue
     seen_links.add(link_key)
     le=ev("depot_account_link",match); links.append(DepotAccountLink(stable_id("depot-account",depots[0].depot_id,account.account_id,doc.document_id),depots[0].depot_id,account.account_id,fv("SETTLEMENT",le),valid_from=fv(date(period.group(1)),le) if period else FieldValue.unknown(),is_default=FieldValue.manual(False)))
  attrs={"document_number":header.group(1) or MissingValue.NOT_FOUND,"period_start":period.group(1) if period else MissingValue.NOT_FOUND,"period_end":period.group(2) if period else MissingValue.NOT_FOUND,"report_date":report_date or MissingValue.NOT_FOUND,"layout_path":"core" if re.search(r"IBAN|Depotgesamtwert",text,re.I) else "legacy"}
  return ParsedDocument(stable_id("result",doc.document_id,self.metadata.version),doc.document_id,self.metadata.plugin_id,self.metadata.version,"finanzreport",events=tuple(events),evidence=tuple(evidence+deferred_evidence),issues=tuple(issues),attributes=attrs,accounts=tuple(accounts),account_balances=tuple(balances),depots=tuple(depots),depot_snapshots=tuple(snapshots),depot_account_links=tuple(links),account_sections=tuple(account_sections),section_unconsumed_lines=tuple(section_unconsumed_lines))
