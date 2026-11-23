"""Historische comdirect-Finanzreports: IBAN-Zuordnung ohne Kontoübersicht mit IBAN.

Alle Daten sind synthetisch (keine echten IBANs, Namen oder Beträge).
"""
from decimal import Decimal
import json

import pytest

from portman_parsers.api import AccountType, CashMovementType, PdfDocument, PdfPage, normalize_result_payload
from portman_parsers.plugins import ComdirectFinanzreportPlugin

IBAN_GIRO = "DE00 0000 0000 0000 0000 01"
IBAN_TG = "DE00 0000 0000 0000 0000 02"
IBAN_VK = "DE00 0000 0000 0000 0000 03"
IBAN_TGK = "DE00 0000 0000 0000 0000 04"
HINWEIS = """Für Ihre Überweisungen zugunsten Ihrer comdirect-Konten verwenden Sie bitte folgende Kontonummern:
BIC/SWIFT-Code: COBADEHD001
{zeilen}"""


def _parse(text, pages=None):
    source = PdfDocument("hist", "c" * 64, tuple(PdfPage(i + 1, page) for i, page in enumerate(pages or [text])))
    plugin = ComdirectFinanzreportPlugin()
    return plugin.parse(source, plugin.detect(source)[0])


def _hinweis(**ibans):
    return HINWEIS.format(zeilen="\n".join("- %s: Konto 123456789 IBAN %s" % (name.replace("_", " "), iban) for name, iban in ibans.items()))


def _by_name(result):
    return {account.account_name.value: account for account in result.accounts}


def test_historisches_tagesgeld_plus_mit_hinweisblock_wird_zugeordnet_und_abgestimmt():
    text = """comdirect\nFinanzreport Nr. 5 per 01.11.2009
Kontoübersicht
Girokonto +100,00
Tagesgeld PLUS +500,00
Tagesgeld PLUS
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo 01.10.2009 +400,00
Kontoübertrag 05.10.2009 05.10.2009 +150,00
ÜBERTRAG AUF TAGESGELD PLUS
Übertrag/Überweisung 20.10.2009 20.10.2009 -50,00
ÜBERTRAG AUF GIROKONTO
Neuer Saldo 31.10.2009 +500,00
""" + _hinweis(Girokonto=IBAN_GIRO, Tagesgeld_PLUS=IBAN_TG)
    result = _parse(text)
    assert [a.account_name.value for a in result.accounts] == ["Tagesgeld PLUS"]
    assert result.accounts[0].iban.value == IBAN_TG.replace(" ", "")
    assert [e.cash_movements[0].amount for e in result.events] == [Decimal("150.00"), Decimal("-50.00")]
    assert {e.cash_movements[0].account_id for e in result.events} == {result.accounts[0].account_id}
    assert not [i for i in result.issues if i.severity.value in {"ERROR", "WARNING"}]
    assert len(result.account_balances) == 2


def test_historisches_girokonto_verrechnungskonto_und_tagesgeldkonto_je_eigene_iban():
    text = """comdirect\nFinanzreport Nr. 5 per 01.11.2009
Girokonto
Buchungstag Valuta Soll / Haben
Alter Saldo 01.10.2009 +100,00
Lastschrift Einzug 02.10.2009 02.10.2009 -10,00
Neuer Saldo 31.10.2009 +90,00
Verrechnungskonto
Buchungstag Valuta Soll / Haben
Alter Saldo 01.10.2009 +1,00
Neuer Saldo 31.10.2009 +1,00
Tagesgeldkonto
Buchungstag Valuta Soll / Haben
Alter Saldo 01.10.2009 +20,00
Gutschrift 15.10.2009 15.10.2009 +5,00
Neuer Saldo 31.10.2009 +25,00
""" + _hinweis(Girokonto=IBAN_GIRO, Verrechnungskonto=IBAN_VK, Tagesgeldkonto=IBAN_TGK)
    result = _parse(text)
    accounts = _by_name(result)
    assert set(accounts) == {"Girokonto", "Verrechnungskonto", "Tagesgeldkonto"}
    assert accounts["Girokonto"].iban.value == IBAN_GIRO.replace(" ", "")
    assert accounts["Verrechnungskonto"].iban.value == IBAN_VK.replace(" ", "")
    assert accounts["Tagesgeldkonto"].iban.value == IBAN_TGK.replace(" ", "")
    by_account = {}
    for event in result.events:
        by_account.setdefault(event.cash_movements[0].account_id, []).append(event.cash_movements[0].amount)
    assert by_account[accounts["Girokonto"].account_id] == [Decimal("-10.00")]
    assert by_account[accounts["Tagesgeldkonto"].account_id] == [Decimal("5.00")]
    assert accounts["Verrechnungskonto"].account_id not in by_account
    assert not result.issues


def test_iban_mit_abweichender_zeilenstruktur_und_leerzeichen_wird_erkannt():
    text = """comdirect\nFinanzreport Nr. 5 per 01.11.2009
Tagesgeld PLUS
Buchungstag Valuta Soll / Haben
Alter Saldo 01.10.2009 +1,00
Neuer Saldo 31.10.2009 +1,00
- Tagesgeld PLUS:   Konto 123456789   IBAN DE00 0000 0000 0000 0000 02
"""
    result = _parse(text)
    assert result.accounts[0].iban.value == IBAN_TG.replace(" ", "")


def test_alter_finanzreport_uses_stammnummer_for_depot_and_keeps_split_fx_booking():
    text = """comdirect
Ihre Kontonummer: 7654321
Finanzreport Nr. 9 per 04.10.2013
Girokonto DE89370400440532013000
Alter Saldo 01.09.2013 0,00
02.09.2013 02.09.2013 Lastschrift Einkauf -5,00
Neuer Saldo 30.09.2013 -5,00
Visa-Karte 4019 Visa Limit EUR 1.000/Woche
Buchungstag
Valuta
Alter Saldo 01.09.2013 0,00
02.09.2013
02.09.2013
Barauszahlung
Betrag: -151500,00
CRC Kurs: 653,4200
-231,86
03.09.2013
03.09.2013
Barauszahlung
Betrag: -201500,00 CRC Kurs: 653,4200
-308,38
Neuer Saldo 30.09.2013 -540,24
Depot +100,00
"""
    result = _parse(text)
    depot = result.depots[0]
    card = next(account for account in result.accounts if account.account_type.value == AccountType.CREDIT_CARD)
    card_events = [event for event in result.events if event.cash_movements[0].account_id == card.account_id]

    assert depot.depot_number.value == "7654321"
    assert card.account_name.value == "Visa-Karte"
    assert card.account_number.value == "4019"
    assert [event.cash_movements[0].amount for event in card_events] == [Decimal("-231.86"), Decimal("-308.38")]
    assert [(event.cash_movements[0].original_amount, event.cash_movements[0].original_currency)
            for event in card_events] == [(Decimal("-151500.00"), "CRC"), (Decimal("-201500.00"), "CRC")]
    assert any(event.cash_movements[0].amount == Decimal("-5.00") for event in result.events)
    assert not any(issue.code == "DEPOT_NUMBER_MISSING" for issue in result.issues)


def test_depot_without_any_number_is_reported_and_does_not_drop_account_bookings():
    text = """comdirect
Finanzreport Nr. 9 per 04.10.2013
Girokonto DE89370400440532013000
Alter Saldo 01.09.2013 0,00
02.09.2013 02.09.2013 Lastschrift Einkauf -5,00
Neuer Saldo 30.09.2013 -5,00
Depot +100,00
"""
    result = _parse(text)

    depot = result.depots[0]
    issue = next(issue for issue in result.issues if issue.code == "DEPOT_NUMBER_MISSING")
    assert depot.depot_number.value.value == "UNKNOWN"
    assert issue.severity.value == "ERROR"
    assert issue.evidence_id
    assert len(result.events) == 1
    assert result.events[0].cash_movements[0].amount == Decimal("-5.00")


def test_old_visa_heading_keeps_only_card_identifier_and_drops_limit_and_balance():
    text = """comdirect
Ihre Kontonummer: 7654321
Finanzreport Nr. 9 per 04.10.2013
Visa-Karte NR. 1234567890123456 +0,00 Visa Limit EUR 1.000/Woche
Buchungstag
Valuta
Alter Saldo 01.09.2013 0,00
Neuer Saldo 30.09.2013 0,00
Depot +100,00
"""
    result = _parse(text)
    card = next(account for account in result.accounts if account.account_type.value == AccountType.CREDIT_CARD)

    assert card.account_name.value == "Visa-Karte"
    assert card.account_number.value == "1234567890123456"


def test_fehlende_iban_wird_nicht_erfunden_und_als_issue_gemeldet():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2007
IBAN: DE00 0000 0000 0000 0000 01
Tagesgeld PLUS
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo 01.01.2007 +10,00
Gutschrift 15.01.2007 15.01.2007 +5,00
Neuer Saldo 31.01.2007 +15,00
"""
    result = _parse(text)
    assert not result.accounts and not result.events and not result.account_balances
    issue = [i for i in result.issues if i.code == "ACCOUNT_IBAN_UNRESOLVED"]
    assert len(issue) == 1 and issue[0].severity.value == "ERROR" and "1 Buchung" in issue[0].message


def test_fehlende_iban_ohne_buchungen_ist_nur_warnung():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2007
Tagesgeldkonto
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo 01.01.2007 0,00
Neuer Saldo 31.01.2007 0,00
"""
    result = _parse(text)
    assert not result.accounts
    assert [i.severity.value for i in result.issues] == ["WARNING"]


def test_historisches_girokonto_nach_mehrzeiligen_kartenlimits():
    text = """comdirect
Finanzreport Nr. 1 per 01.02.2010
Girokonto ec Tages-/Wochenlimit
EUR 100,-/EUR 200,-
Visa Tageslimit
EUR 300,-
Dispositionskredit
EUR 400,-
Buchungstag
Valuta
Kto. / IBAN BLZ / BIC
Alter Saldo 01.01.2010 +10,00
15.01.2010
15.01.2010
Gutschrift +5,00
Neuer Saldo 31.01.2010 +15,00
""" + _hinweis(Girokonto=IBAN_GIRO)
    result = _parse(text)
    assert [event.cash_movements[0].amount for event in result.events] == [Decimal("5.00")]
    assert len(result.account_balances) == 2
    assert not result.issues


def test_legacy_booking_keeps_following_lines_as_searchable_purpose_across_page_break():
    pages = [
        """comdirect
Finanzreport Nr. 1 per 31.12.2008
""" + _hinweis(Girokonto=IBAN_GIRO) + """
Girokonto ec Tages-/Wochenlimit
EUR 100,-/EUR 200,-
Dispositionskredit
EUR 400,-
Buchungstag
Valuta
Alter Saldo 01.12.2008 0,00
Übertrag/Überweisung 02.12.2008 02.12.2008 -1.300,00
""",
        """comdirect
Finanzreport Nr. 1 per 31.12.2008
MAX MUSTER
ÜBERTRAG AUF TAGESGELD PLUS
Neuer Saldo 31.12.2008 -1.300,00
""",
    ]
    result = _parse("", pages=pages)
    event = result.events[0]
    assert event.purpose == "MAX MUSTER ÜBERTRAG AUF TAGESGELD PLUS"
    assert event.counterparty.value == "UNKNOWN"
    assert event.cash_movements[0].movement_type.value == "TRANSFER"
    assert event.value_date.isoformat() == "2008-12-02"
    purpose_evidence = [item for item in result.evidence if item.evidence_id in event.purpose_evidence_ids]
    assert [item.excerpt for item in purpose_evidence] == ["MAX MUSTER\nÜBERTRAG AUF TAGESGELD PLUS"]
    # 4.20 Punkt 1: Der Buchungsausschnitt über den Seitenwechsel ist je Seite getrennt,
    # der Seitenkopf gehört nicht dazu.
    booking_evidence = [item for item in result.evidence if item.evidence_id in event.evidence_ids]
    assert [item.page_number for item in booking_evidence] == [1, 2]
    assert booking_evidence[1].excerpt == "MAX MUSTER\nÜBERTRAG AUF TAGESGELD PLUS"
    assert all("Finanzreport Nr." not in item.excerpt for item in booking_evidence)
    assert not [issue for issue in result.issues if issue.severity.value == "ERROR"]


def test_legacy_booking_without_followup_keeps_its_existing_purpose():
    text = """comdirect
Finanzreport Nr. 1 per 31.12.2008
""" + _hinweis(Girokonto=IBAN_GIRO) + """
Girokonto
Buchungstag
Valuta
Alter Saldo 01.12.2008 0,00
Gutschrift 02.12.2008 02.12.2008 +1,50
Neuer Saldo 31.12.2008 +1,50
"""
    result = _parse(text)
    assert result.events[0].purpose.value == "UNKNOWN"
    assert not result.events[0].purpose_evidence_ids


def test_type_first_followups_are_kept_for_giro_and_both_savings_account_layouts():
    text = """comdirect
Finanzreport Nr. 1 per 31.12.2008
""" + _hinweis(Girokonto=IBAN_GIRO, Tagesgeld_PLUS=IBAN_TG, Tagesgeldkonto=IBAN_TGK) + """
Girokonto ec Tages-/Wochenlimit
EUR 100,-/EUR 200,-
Dispositionskredit
EUR 400,-
Buchungstag
Valuta
Alter Saldo 01.12.2008 100,00
Übertrag/Überweisung 02.12.2008 02.12.2008 -10,00
MAX MUSTER
AN TAGESGELD PLUS
Neuer Saldo 31.12.2008 90,00
Tagesgeld PLUS
Buchungstag
Valuta
Alter Saldo 01.12.2008 20,00
Übertrag/Überweisung 02.12.2008 02.12.2008 +10,00
VON GIROKONTO
GUTSCHRIFT ÜBERTRAG
Neuer Saldo 31.12.2008 30,00
Tagesgeldkonto
Buchungstag
Valuta
Alter Saldo 01.12.2008 5,00
Gutschrift 03.12.2008 03.12.2008 +1,00
KONTOZINSEN
Neuer Saldo 31.12.2008 6,00
"""
    result = _parse(text)
    assert len(result.accounts) == 3
    assert len(result.account_balances) == 6
    assert [event.purpose for event in result.events] == [
        "MAX MUSTER AN TAGESGELD PLUS", "VON GIROKONTO GUTSCHRIFT ÜBERTRAG", "KONTOZINSEN"]
    assert not [issue for issue in result.issues if issue.severity.value == "ERROR"]
    assert not result.issues


def test_finanzreport_419_heading_words_in_giro_booking_text_do_not_start_sections():
    pages = [
        """comdirect
Ihre Kontonummer: 7654321
Finanzreport Nr. 12 per 31.12.2009
Girokonto ec Tages-/Wochenlimit
EUR 100,-/EUR 200,-
Visa Tageslimit
EUR 300,-
Dispositionskredit
EUR 400,-
Buchungstag
Valuta
Alter Saldo 01.12.2009 +0,00
02.12.2009
02.12.2009
Übertrag/Überweisung
VISA-Lastschrift ****1234
+1,00
03.12.2009
03.12.2009
Übertrag/Überweisung
Monatliche Gutschrift fuer Ihr
Girokonto
+5,00
""",
        """comdirect
Umsätze (Fortsetzung)
04.12.2009
04.12.2009
Lastschrift Einzug
EINKAUF ****9876
-2,00
Neuer Saldo 31.12.2009 +4,00
Tagesgeldkonto
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo 01.12.2009 +20,00
Gutschrift 05.12.2009 05.12.2009 +3,00
Neuer Saldo 31.12.2009 +23,00
Tagesgeld PLUS
Umsätze
Buchungstag Valuta Soll / Haben
Alter Saldo 01.12.2009 +50,00
Gutschrift 06.12.2009 06.12.2009 +7,00
Neuer Saldo 31.12.2009 +57,00
""",
    ]
    result = _parse("", pages=pages)

    accounts = _by_name(result)
    assert set(accounts) == {"Girokonto", "Tagesgeldkonto", "Tagesgeld PLUS"}
    assert not [account for account in result.accounts if account.account_type.value == AccountType.CREDIT_CARD]
    assert len(result.events) == 5
    assert {event.cash_movements[0].account_id for event in result.events[:3]} == {accounts["Girokonto"].account_id}
    assert {event.cash_movements[0].account_id for event in result.events[3:4]} == {accounts["Tagesgeldkonto"].account_id}
    assert {event.cash_movements[0].account_id for event in result.events[4:]} == {accounts["Tagesgeld PLUS"].account_id}
    assert "VISA-Lastschrift ****1234" in result.events[0].purpose
    assert "Monatliche Gutschrift fuer Ihr Girokonto" in result.events[1].purpose
    assert not [issue for issue in result.issues if issue.code == "ACCOUNT_SECTION_UNRECOGNIZED"]
    assert {balance.amount.value for balance in result.account_balances if balance.balance_type.value == "closing"} == {
        Decimal("4.00"), Decimal("23.00"), Decimal("57.00")}
    normalized = normalize_result_payload(result.to_dict())
    assert normalized["events"] == result.to_dict()["events"]


def test_finanzreport_419_real_visa_cards_in_continued_giro_section_are_booking_text():
    pages = [
        """comdirect
Ihre Kontonummer: 7654321
Finanzreport Nr. 11 per 01.12.2009
Girokonto ec Tages-/Wochenlimit
EUR 100,-/EUR 200,-
Visa Tageslimit
EUR 300,-
Dispositionskredit
EUR 400,-
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo 02.11.2009 +100,00
Lastschrift Einzug 03.11.2009 03.11.2009 -10,00
VISA-KARTE NR. 4263540103535000
Lastschrift Einzug 04.11.2009 04.11.2009 -20,00
VISA-KARTE NR. 4263540103535000
""",
        """comdirect
Umsätze (Fortsetzung) Buchungstag Valuta Soll / Haben
Lastschrift Einzug 05.11.2009 05.11.2009 -30,00
VISA-KARTE NR. 4263540103535000
Übertrag/Überweisung 27.11.2009 27.11.2009 +1,00
Monatliche Gutschrift fuer Ihr
Girokonto
Übertrag/Überweisung 30.11.2009 30.11.2009 +59,00
Neuer Saldo 01.12.2009 +100,00
Tagesgeldkonto
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo 02.11.2009 +20,00
Neuer Saldo 01.12.2009 +20,00
""",
    ]
    result = _parse("", pages=pages)
    accounts = _by_name(result)

    assert set(accounts) == {"Girokonto", "Tagesgeldkonto"}
    assert not [account for account in result.accounts if account.account_type.value == AccountType.CREDIT_CARD]
    assert len(result.events) == 5
    assert all(event.cash_movements[0].account_id == accounts["Girokonto"].account_id for event in result.events)
    assert sum((event.cash_movements[0].amount for event in result.events), Decimal()) == Decimal("0.00")
    assert not [issue for issue in result.issues if issue.code == "ACCOUNT_SECTION_UNRECOGNIZED"]


def test_finanzreport_visa_card_section_and_foreign_currency_are_structured():
    text = """comdirect
Ihre Kontonummer: 4764924
Bankleitzahl: 200 411 33
Finanzreport Nr. 9 per 04.10.2016
Visa-Karte **** 3756
Buchungstag
Valuta
Alter Saldo 01.09.2016 0,00
02.09.2016
02.09.2016
Barauszahlung
Betrag: -203,00 USD Kurs: 1 EUR = 1,1335 USD
-182,31
03.09.2016
03.09.2016
Auslandsentgelt -0,43
04.09.2016
04.09.2016
Visa-Umsatz
Betrag: -27,44 USD Kurs: 1 EUR = 1,1355 USD
-24,64
Neuer Saldo 30.09.2016 -207,38
"""
    result = _parse(text)
    card = next(account for account in result.accounts if account.account_type.value == AccountType.CREDIT_CARD)
    assert card.account_number.value == "**** 3756"
    assert card.iban.value.value == "UNKNOWN"
    card_events = [event for event in result.events if event.cash_movements[0].account_id == card.account_id]
    assert [event.cash_movements[0].amount for event in card_events] == [
        Decimal("-182.31"), Decimal("-0.43"), Decimal("-24.64")]
    first = card_events[0]
    assert first.event_date.isoformat() == "2016-09-02"
    assert first.value_date.isoformat() == "2016-09-02"
    movement = first.cash_movements[0]
    assert movement.movement_type == CashMovementType.CARD_PAYMENT
    assert movement.original_amount == Decimal("-203.00")
    assert movement.original_currency == "USD"
    assert movement.original_amount_evidence_ids
    assert first.exchange_rates[0].base_currency == "EUR"
    assert first.exchange_rates[0].quote_currency == "USD"
    assert first.exchange_rates[0].rate == Decimal("1.1335")
    assert len(result.account_balances) == 2
    payload = result.to_dict()
    serialized = next(item for event in payload["events"] for item in event["cash_movements"]
                      if item["original_currency"] == "USD")
    assert serialized["original_amount"] == "-203.00"
    assert serialized["original_amount_evidence_ids"]
    restored = normalize_result_payload(json.loads(result.to_json()))
    restored_event = next(event for event in restored["events"] if event["cash_movements"][0]["original_currency"] == "USD")
    assert restored_event["cash_movements"][0]["original_amount"] == "-203.00"
    assert restored_event["value_date"] == "2016-09-02"
    assert not result.issues


def test_visa_card_rate_without_direction_is_not_guessed():
    text = """comdirect
Ihre Kontonummer: 4764924
Bankleitzahl: 200 411 33
Finanzreport Nr. 9 per 04.10.2016
Visa-Karte **** 3756
Buchungstag
Valuta
Alter Saldo 01.09.2016 0,00
02.09.2016
02.09.2016
Barauszahlung
Betrag: -203,00 USD Kurs: 1,1335
-182,31
Neuer Saldo 30.09.2016 -182,31
"""
    result = _parse(text)
    event = result.events[0]
    assert event.cash_movements[0].original_amount == Decimal("-203.00")
    assert event.cash_movements[0].original_currency == "USD"
    assert not event.exchange_rates
    assert any(issue.code == "COMDIRECT_CARD_FX_DIRECTION_UNKNOWN" for issue in result.issues)


def test_unknown_credit_card_section_is_reported_instead_of_silently_dropped():
    text = """comdirect
Ihre Kontonummer: 4764924
Bankleitzahl: 200 411 33
Finanzreport Nr. 9 per 04.10.2016
Kreditkartenkonto **** 3756
Buchungstag Valuta
Alter Saldo 01.09.2016 0,00
Neuer Saldo 30.09.2016 -1,00
"""
    result = _parse(text)
    issue = next(issue for issue in result.issues if issue.code == "ACCOUNT_SECTION_UNRECOGNIZED")
    assert issue.severity.value == "ERROR"
    assert issue.evidence_id
    assert not result.events


def test_unbekannter_abschnitt_bleibt_neben_bekanntem_konto_sichtbar():
    text = f"""comdirect
Ihre Kontonummer: 4764924
Bankleitzahl: 200 411 33
Finanzreport Nr. 17 per 30.09.2019
Girokonto {IBAN_GIRO} +10,00
Girokonto
Buchungstag
Valuta
Alter Saldo 01.09.2019 +5,00
15.09.2019 15.09.2019 Gutschrift +5,00
Neuer Saldo 30.09.2019 +10,00
Sparkonto Sonder
Umsätze EUR
Buchungstag
Alter Saldo 01.09.2019 +3,00
unbekannte Position 88,00
Neuer Saldo 30.09.2019 +3,00
"""
    result = _parse(text)
    assert len(result.events) == 1
    unknown_issue = next(issue for issue in result.issues if issue.code == "ACCOUNT_SECTION_UNRECOGNIZED")
    unknown_section = next(section for section in result.account_sections if section.section_id == unknown_issue.account_section_id)
    assert unknown_section.account_id is None
    assert unknown_section.heading.value == "Sparkonto Sonder"
    assert any(issue.code == "SECTION_UNCONSUMED_AMOUNT" and issue.account_section_id == unknown_section.section_id
               for issue in result.issues)
    assert result.events[0].cash_movements[0].account_section_id == result.account_sections[0].section_id


def test_zwei_visa_abschnitte_mit_uebersicht_sind_je_ein_konto_und_limit_bleibt_aussen_vor():
    text = """comdirect
Ihre Kontonummer: 4764924
Bankleitzahl: 200 411 33
Finanzreport Nr. 20 per 01.06.2019
Visa-Karte **** 1234 Visa Tageslimit EUR 500
-10,00
Visa-Karte **** 5678 Visa Tageslimit EUR 600
-20,00
Visa-Karte **** 1234
Buchungstag Valuta
Alter Saldo 01.05.2019 0,00
15.05.2019 15.05.2019 Kartenzahlung -10,00
Neuer Saldo 31.05.2019 -10,00
Visa-Karte **** 5678
Buchungstag Valuta
Alter Saldo 01.05.2019 0,00
15.05.2019 15.05.2019 Kartenzahlung -20,00
Neuer Saldo 31.05.2019 -20,00
"""
    result = _parse(text)
    cards = [account for account in result.accounts if account.account_type.value == AccountType.CREDIT_CARD]
    assert len(cards) == 2
    assert {account.account_number.value for account in cards} == {"**** 1234", "**** 5678"}
    assert {section.card_last_four.value for section in result.account_sections if section.account_id in {a.account_id for a in cards}} == {"1234", "5678"}
    assert len([event for event in result.events if event.cash_movements[0].account_id in {a.account_id for a in cards}]) == 2
    assert not any(issue.code == "ACCOUNT_SECTION_UNRECOGNIZED" for issue in result.issues)


def test_kompakter_dispositionskredit_beginnt_eigenen_giroabschnitt():
    text = f"""comdirect
Finanzreport Nr. 11 per 01.12.2017
Kontoübersicht
Girokonto {IBAN_GIRO} +15,00
Verrechnungskonto {IBAN_VK} +1,00
Girokonto DispositionskreditEUR 100 girocard Tages-/WochenlimitEUR 200
Buchungstag
Valuta
Alter Saldo 01.11.2017 +10,00
15.11.2017 15.11.2017 Gutschrift +5,00
Neuer Saldo 01.12.2017 +15,00
Verrechnungskonto
Buchungstag
Valuta
Alter Saldo 01.11.2017 +1,00
Neuer Saldo 01.12.2017 +1,00
"""
    result = _parse(text)
    accounts = _by_name(result)
    assert [event.cash_movements[0].account_id for event in result.events] == [accounts["Girokonto"].account_id]
    assert len(result.account_balances) == 4
    assert not result.issues


def test_undatierter_endsaldo_begrenzt_nicht_zuordenbaren_kontobereich():
    text = """comdirect
Finanzreport Nr. 12 per 31.12.2007
IBAN: DE00 0000 0000 0000 0000 01
Girokonto ec Tages-/WochenlimitEUR 100,-
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +10,00
Lastschrift Einzug 02.12.2007 02.12.2007 -5,00
Neuer Saldo +5,00
Tagesgeld PLUS
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +10,00
Gutschrift 15.12.2007 15.12.2007 +1,00
Gutschrift 17.12.2007 17.12.2007 +2,00
Neuer Saldo +13,00
"""
    result = _parse(text)
    assert not result.accounts and not result.events and not result.account_balances
    assert [issue.code for issue in result.issues] == ["ACCOUNT_IBAN_UNRESOLVED"] * 2
    assert "1 Buchung(en)" in result.issues[0].message
    assert "2 Buchung(en)" in result.issues[1].message


def test_mehrdeutige_iban_zuordnung_wird_nicht_geraten():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2007
Tagesgeld PLUS
Buchungstag Valuta Soll / Haben
Alter Saldo 01.01.2007 +10,00
Gutschrift 15.01.2007 15.01.2007 +5,00
Neuer Saldo 31.01.2007 +15,00
""" + _hinweis(Girokonto=IBAN_GIRO) + "\n- Tagesgeld PLUS: Konto 1 IBAN %s\n- Tagesgeld PLUS: Konto 2 IBAN %s\n" % (IBAN_TG, IBAN_TGK)
    result = _parse(text)
    assert not result.accounts and not result.events
    assert "mehrdeutig" in [i for i in result.issues if i.code == "ACCOUNT_IBAN_UNRESOLVED"][0].message


def test_saldenabgleich_meldet_abweichung_weiterhin():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2007
Tagesgeld PLUS
Buchungstag Valuta Soll / Haben
Alter Saldo 01.01.2007 +10,00
Gutschrift 15.01.2007 15.01.2007 +5,00
Neuer Saldo 31.01.2007 +99,00
""" + _hinweis(Tagesgeld_PLUS=IBAN_TG)
    result = _parse(text)
    assert [i.code for i in result.issues] == ["BALANCE_MISMATCH"]


def test_verwahrentgelt_im_historischen_layout_ohne_doppelbuchung():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2007
Verrechnungskonto
Buchungstag Valuta Soll / Haben
Alter Saldo 01.01.2007 +10,00
Entgelte Verwahrentgelt Xetra Gold WKN A0S9GB 06.01.2007 05.01.2007 -0,67
Neuer Saldo 31.01.2007 +9,33
""" + _hinweis(Verrechnungskonto=IBAN_VK)
    result = _parse(text)
    assert len(result.events) == 1 and len(result.events[0].cash_movements) == 1
    assert len(result.events[0].fee_events) == 1
    assert result.events[0].fee_events[0].cash_movement_id == result.events[0].cash_movements[0].movement_id
    assert not result.issues


def test_historische_tabellenspalten_uebernehmen_eindeutige_buchung_und_stimmen_saldo_ab():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2013
Girokonto
Buchungstag
Kto. / IBAN BLZ / BIC
Alter Saldo 01.01.2013 +100,00
-10,00Lastschrift Beispiel
01.01.2013
01.01.2013
Neuer Saldo 31.01.2013 +90,00
""" + _hinweis(Girokonto=IBAN_GIRO)
    result = _parse(text)
    assert len(result.accounts) == 1 and len(result.account_balances) == 2
    assert [event.cash_movements[0].amount for event in result.events] == [Decimal("-10.00")]
    assert not result.issues


def test_historische_tabellenspalten_text_vor_betrag_und_wiederholter_kopf():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2013
Girokonto
Buchungstag
Kto. / IBAN BLZ / BIC
Alter Saldo 01.01.2013 +100,00
Lastschrift Beispiel -10,00
Referenzzeile
01.01.2013
01.01.2013
Kto. / IBAN BLZ / BIC
Gutschrift Beispiel +5,00
02.01.2013
03.01.2013
Neuer Saldo 31.01.2013 +95,00
""" + _hinweis(Girokonto=IBAN_GIRO)
    result = _parse(text)
    assert [event.cash_movements[0].amount for event in result.events] == [Decimal("-10.00"), Decimal("5.00")]
    assert not result.issues


def test_historischer_seitenkopf_verwirft_nur_unverankerte_seitenrandzeilen():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2013
Girokonto
Buchungstag
Kto. / IBAN BLZ / BIC
Alter Saldo 01.01.2013 +100,00
Seitenfuß
Kontaktzeile
Kto. / IBAN BLZ / BIC
01.01.2013
02.01.2013
Lastschrift -10,00 Beispiel
Neuer Saldo 31.01.2013 +90,00
""" + _hinweis(Girokonto=IBAN_GIRO)
    result = _parse(text)
    assert [event.cash_movements[0].amount for event in result.events] == [Decimal("-10.00")]
    assert not result.issues


def test_historische_tabellenspalten_mehrdeutige_daten_bleiben_offen():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2013
Girokonto
Buchungstag
Kto. / IBAN BLZ / BIC
Alter Saldo 01.01.2013 +100,00
Lastschrift Beispiel -10,00
01.01.2013
02.01.2013
03.01.2013
Neuer Saldo 31.01.2013 +90,00
""" + _hinweis(Girokonto=IBAN_GIRO)
    result = _parse(text)
    assert not result.events
    assert [(issue.code, issue.severity.value) for issue in result.issues] == [("HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED", "ERROR")]


def test_historische_buchungskandidaten_ohne_saldenabgleich_werden_nicht_ausgegeben():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2013
Girokonto
Buchungstag
Kto. / IBAN BLZ / BIC
Alter Saldo 01.01.2013 +100,00
01.01.2013
02.01.2013
Lastschrift -10,00 Beispiel
Neuer Saldo 31.01.2013 +95,00
""" + _hinweis(Girokonto=IBAN_GIRO)
    result = _parse(text)
    assert not result.events
    issue = next(issue for issue in result.issues if issue.code == "HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED")
    assert issue.severity.value == "ERROR"
    assert "1 erkannte Buchungskandidaten" in issue.message
    assert "nicht als Kontobewegungen ausgegeben" in issue.message


def test_historische_tabellenspalten_daten_vor_buchung_und_betrag_im_text():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2013
Girokonto
Buchungstag
Kto. / IBAN BLZ / BIC
Alter Saldo 01.01.2013 +100,00
01.01.2013
02.01.2013
Empfänger Beispiel
Referenz Beispiel
Lastschrift -10,00 Beispiel
Referenzzeile
Neuer Saldo 31.01.2013 +90,00
""" + _hinweis(Girokonto=IBAN_GIRO)
    result = _parse(text)
    assert [event.cash_movements[0].amount for event in result.events] == [Decimal("-10.00")]
    assert not result.issues


def test_historisches_unvollstaendiges_buchungssegment_wird_vor_neuem_datumspaar_getrennt():
    text = """comdirect\nFinanzreport Nr. 1 per 01.02.2013
Girokonto
Buchungstag
Kto. / IBAN BLZ / BIC
Alter Saldo 01.01.2013 +100,00
01.01.2013
01.01.2013
Lastschrift ohne Betrag
02.01.2013
02.01.2013
Gutschrift -5,00
Neuer Saldo 31.01.2013 +95,00
""" + _hinweis(Girokonto=IBAN_GIRO)

    result = _parse(text)

    incomplete = next(issue for issue in result.issues if issue.code == "INCOMPLETE_BOOKING")
    evidence = next(item for item in result.evidence if item.evidence_id == incomplete.evidence_id)
    assert "Lastschrift ohne Betrag" in evidence.excerpt
    assert "02.01.2013" not in evidence.excerpt
    assert not result.events  # Der Saldenabgleich kann den unvollständigen Block nicht sicher retten.
    assert any(issue.code == "HISTORICAL_BOOKING_LAYOUT_UNSUPPORTED" for issue in result.issues)


def test_finanzreport_2007_getrennte_spalten_ohne_iban_erhaelt_buchungen_und_salden():
    text = """comdirect
Ihre Kontonummer:
1234567
Finanzreport Nr. 12 per 31.12.2007
Girokonto
Umsätze
EUR
Buchungstag
Valuta
Soll / Haben
Alter Saldo
+4.277,72
Lastschrift Einzug
04.12.2007
04.12.2007
-24,42
PLUS KLEINE PREISE
Übertrag/Überweisung
05.12.2007
05.12.2007
+1.019,45
Gutschrift Beispiel
Kontoabschluss
31.12.2007
31.12.2007
+3,19
Abschluss Zinsen Kto 123456700EUR
Habenzinsen
Abschlussrechnung 3,19 EUR
Neuer Saldo
+5.275,94
Tagesgeld PLUS
Umsätze
EUR
Buchungstag
Valuta
Soll / Haben
Alter Saldo
+5.001,00
Kontoabschluss
31.12.2007
31.12.2007
+136,88
Abschluss Zinsen Kto 123456705EUR
Habenzinsen
Abschlussrechnung 136,88 EUR
Neuer Saldo
+5.137,88
Tagesgeldkonto
Umsätze
EUR
Buchungstag
Valuta
Soll / Haben
Alter Saldo
0,00
Neuer Saldo
0,00
"""
    result = _parse(text)
    assert result.attributes["layout_path"] == "legacy"
    assert [account.account_name.value for account in result.accounts] == ["Girokonto", "Tagesgeld PLUS", "Tagesgeldkonto"]
    assert [account.account_number.value for account in result.accounts] == ["1234567"] * 3
    assert all(account.iban.value.value == "UNKNOWN" for account in result.accounts)
    assert [event.cash_movements[0].amount for event in result.events] == [Decimal("-24.42"), Decimal("1019.45"), Decimal("3.19"), Decimal("136.88")]
    assert len(result.account_balances) == 6
    assert not result.issues


def test_finanzreport_2007_kontozuordnung_aus_blz_kontonummer_und_kopf_iban():
    text = """comdirect
Ihre Kontonummer: 4764924
Bankleitzahl: 200 411 33
IBAN: DE84 2004 1133 0476 4924 00
Finanzreport Nr. 12 per 31.12.2007
Kontonummer 4764924 / BLZ 20041133
Girokonto
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +100,00
Neuer Saldo +100,00
Tagesgeld PLUS
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +50,00
Kontoabschluss 31.12.2007 31.12.2007 +1,00
Abschluss Zinsen Kto 476492405EUR
von 30.09.2007 bis 31.12.2007
Habenzinsen
Neuer Saldo +51,00
Tagesgeldkonto
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo 0,00
Neuer Saldo 0,00
"""
    result = _parse(text)
    accounts = _by_name(result)
    assert accounts["Girokonto"].iban.value == "DE84200411330476492400"
    assert accounts["Girokonto"].account_number.value == "4764924"
    assert accounts["Tagesgeld PLUS"].iban.value == "DE46200411330476492405"
    assert accounts["Tagesgeld PLUS"].account_number.value == "476492405"
    assert accounts["Tagesgeldkonto"].iban.value.value == "UNKNOWN"


def test_finanzreport_2007_widerspruechliche_kopf_iban_wird_nicht_zugeordnet():
    text = """comdirect
Ihre Kontonummer: 4764924
Bankleitzahl: 20041133
IBAN: DE00 2004 1133 0476 4924 00
Finanzreport Nr. 12 per 31.12.2007
Kontonummer 4764924 / BLZ 20041133
Girokonto
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +100,00
Neuer Saldo +100,00
"""
    result = _parse(text)
    assert _by_name(result)["Girokonto"].iban.value.value == "UNKNOWN"
    assert [issue.code for issue in result.issues] == ["ACCOUNT_IBAN_MISMATCH"]


def test_finanzreport_mit_iban_verwendet_unveraendert_core_parser():
    text = """comdirect
Finanzreport Nr. 7 per 01.02.2026
Girokonto DE00 0000 0000 0000 0000 01
Alter Saldo 01.01.2026 +100,00
02.01.2026 02.01.2026 Gutschrift +10,00
Neuer Saldo 31.01.2026 +110,00
"""
    result = _parse(text)
    assert result.accounts[0].iban.value == IBAN_GIRO.replace(" ", "")
    assert [event.cash_movements[0].amount for event in result.events] == [Decimal("10.00")]
    assert not result.issues


def test_historischer_parser_unterstuetzt_pypdf_kompaktierte_tabellenzeilen():
    text = """comdirect
Ihre Kontonummer: 1234567
Finanzreport Nr. 12 per 31.12.2007
Girokonto ec Tages-/Wochenlimit
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo +100,00
Gutschrift 02.12.2007 02.12.2007 +10,00
Neuer Saldo +110,00
Tagesgeldkonto
Umsätze EUR
Buchungstag Valuta Soll / Haben
Alter Saldo 0,00
Neuer Saldo 0,00
"""
    result = _parse(text)
    assert result.attributes["layout_path"] == "legacy"
    assert [account.account_name.value for account in result.accounts] == ["Girokonto", "Tagesgeldkonto"]
    assert [event.cash_movements[0].amount for event in result.events] == [Decimal("10.00")]
    assert len(result.account_balances) == 4
    assert not result.issues

@pytest.mark.parametrize(("year", "overview"), [(2008, False), (2014, True), (2019, True), (2026, True)])
def test_account_section_contract_is_present_across_finanzreport_layout_families(year, overview):
    if overview:
        identity = f"Girokonto {IBAN_GIRO} +5,00\n"
        header = f"Ihre Kontonummer: 4764924\nBankleitzahl: 200 411 33\nFinanzreport Nr. 7 per 31.12.{year}\n" + identity
        body = ("Girokonto\nBuchungstag Valuta\nAlter Saldo 01.12.%d +0,00\n"
                "15.12.%d 15.12.%d Gutschrift +5,00\nNeuer Saldo 31.12.%d +5,00\n" % (year, year, year, year))
        text = "comdirect\n" + header + body
    else:
        text = ("comdirect\nIhre Kontonummer: 4764924\nBankleitzahl: 200 411 33\n"
                "Finanzreport Nr. 7 per 31.12.2008\nGirokonto ec Tages-/Wochenlimit\n"
                "Umsätze EUR\nBuchungstag Valuta Soll / Haben\nAlter Saldo 01.12.2008 +0,00\n"
                "Gutschrift 15.12.2008 15.12.2008 +5,00\nNeuer Saldo 31.12.2008 +5,00\n")
    result = _parse(text)
    assert len(result.account_sections) == 1
    section = result.account_sections[0]
    movement = result.events[0].cash_movements[0]
    assert movement.account_section_id == section.section_id
    assert section.opening_balance.value == Decimal("0.00")
    assert section.closing_balance.value == Decimal("5.00")
    assert section.event_ids == (result.events[0].event_id,)
    assert not any(issue.code == "BALANCE_MISMATCH" for issue in result.issues)
    restored = normalize_result_payload(json.loads(result.to_json()))
    assert restored["account_sections"][0]["section_id"] == section.section_id


def test_legacy_direct_debit_creditor_id_is_purpose_not_bank_reference_4_51():
    """4.51: „ID <Nummer> / <Nummer>“ wiederholt sich jeden Monat (Gläubiger-/Kundenkennung) und ist keine Buchungsreferenz."""
    text = """comdirect
Finanzreport Nr. 1 per 31.12.2008
""" + _hinweis(Girokonto=IBAN_GIRO) + """
Girokonto
Buchungstag
Valuta
Alter Saldo 01.12.2008 100,00
Lastschrift Einzug 02.12.2008 02.12.2008 -17,00
MUSTER LOTTERIE DEZ 08
ID 123456789 / 1234567
LOS NR 111122223333
Neuer Saldo 31.12.2008 83,00
"""
    result = _parse(text)
    event = result.events[0]
    assert event.bank_reference_status == "MISSING"
    assert event.purpose == "MUSTER LOTTERIE DEZ 08 ID 123456789 / 1234567 LOS NR 111122223333"
    assert not [issue for issue in result.issues if issue.severity.value == "ERROR"]
