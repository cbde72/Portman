"""Lesender FinTS-Abruf der Miles-&-More-Kreditkarte (Deutsche Bank, V10-457).

Die Karte hat eine eigene FinTS-Adresse und keine IBAN; statt HKKAZ/HKSAL gibt es den Kreditkartenauftrag HKKKU. Die
Freigabe erfolgt in der App der Bank (Decoupled), dafür verlangt die Bank den Namen des Geräts. Die vollständige
Kartennummer verlässt dieses Modul nicht: Quelle, Kennung, Texte und Meldungen tragen nur die letzten vier Ziffern."""
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import re
from time import monotonic, sleep

from fints.fields import DataElementField, DataElementGroupField
from fints.formals import KTI1
from fints.segments.base import FinTS3Segment

from .online_banking_models import ALL_HISTORY_START, Balance, BankTransaction, ImportBatch, OnlineAccountSource, digest
from .online_ing_banking import (BankingError, Cancelled, create_client as create_fints_client, reset_diagnostic, safe_diagnostic,
                                 translate_error)

ENDPOINT = 'https://fints.miles-and-more-kreditkarte.com/'
BANK_CODE = '50070439'
BANK = 'Miles & More'
PREFIX = 'milesandmore'
STORAGE_DAYS = 775       # so lange hält die Bank Kartenumsätze vor
APPROVAL_SECONDS = 180
MAX_PAGES = 50
FIELDS = 25              # Bestandteile je Umsatz in HIKKU Version 1
CARD_LIKE = re.compile(r'(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)')


class HKKKU1(FinTS3Segment):
    """Kreditkartenumsätze anfordern, Version 1 (in python-fints nicht enthalten)."""
    account = DataElementGroupField(type=KTI1, _d='Kontoverbindung international')
    credit_card_number = DataElementField(type='an', _d='Kreditkartennummer')
    subaccount = DataElementField(type='an', required=False, _d='Unterkontomerkmal')
    date_start = DataElementField(type='dat', required=False, _d='Von Datum')
    date_end = DataElementField(type='dat', required=False, _d='Bis Datum')
    max_number_responses = DataElementField(type='num', max_length=4, required=False, _d='Maximale Anzahl Einträge')
    touchdown_point = DataElementField(type='an', max_length=35, required=False, _d='Aufsetzpunkt')


def create_client(user, pin, product_id, cancelled, *, tan_medium=''):
    from fints.client import NeedTANResponse

    def customize(base):
        class CardClient(base):
            def is_tan_media_required(self):
                return bool(self.selected_tan_medium)

            def _process_response(self, dialog, segment, response):
                super()._process_response(dialog, segment, response)
                if response.code == '3920' and not self._standing_dialog:
                    # Die Freigabe in der App hat Vorrang vor Verfahren mit TAN-Eingabe.
                    for function, parameter in self.get_tan_mechanisms().items():
                        if str(getattr(parameter, 'zka_id', '') or '').casefold().startswith('decoupled'):
                            self.set_tan_mechanism(function)
                            break

            def card_permissions(self):
                """Konten mit erlaubtem HKKKU aus den Benutzerparameterdaten: (Kontonummer, Unterkonto, Währung)."""
                result = []
                for segment in self.upd.find_segments('HIUPD'):
                    information = getattr(segment, 'account_information', None)
                    allowed = {str(item.transaction) for item in getattr(segment, 'allowed_transactions', None) or () if item.transaction}
                    if information is not None and information.account_number and 'HKKKU' in allowed:
                        result.append((str(information.account_number), str(information.subaccount_number or ''),
                                       str(segment.account_currency or 'EUR')))
                return result

            def card_page(self, number, subaccount, start, end, touchdown=None):
                command = HKKKU1(account=KTI1(account_number=number, subaccount_number=subaccount or None, bank_identifier=self.bank_identifier),
                                 credit_card_number=number, subaccount=subaccount or None, date_start=start, date_end=end,
                                 touchdown_point=touchdown)
                return self._send_with_possible_retry(self._get_dialog(), command, self._card_response)

            def _card_response(self, command_seg, response):
                return response

            def poll_approval(self, challenge):
                """Eine Statusabfrage: dieselbe NeedTANResponse, solange die Freigabe aussteht, sonst die Antwort des Auftrags."""
                with self._get_dialog() as dialog:
                    status = self._get_tan_segment(challenge.command_seg, 'S', challenge.tan_request)
                    response = dialog.send(status)
                codes = [str(item.code) for item in response.responses(status)] or response_codes(response)
                if any(code.startswith('9') for code in response_codes(response)):
                    raise BankingError('Die Freigabe wurde abgelehnt oder ist abgelaufen.')
                # Die Kartenadresse meldet „noch offen“ mit 3956 oder nur mit Warnungen ohne Erfolgscode.
                if '3956' in codes or not any(code.startswith('0') for code in codes):
                    return challenge
                return getattr(self, challenge.resume_method)(challenge.command_seg, response)

            def approval_wait(self):
                parameter = self.get_tan_mechanisms().get(self.get_current_tan_mechanism())
                first, following = (getattr(parameter, name, None) for name in ('wait_before_first_poll', 'wait_before_next_poll'))
                return min(30, max(1, int(first or 3))), min(30, max(1, int(following or 3)))

        return CardClient
    client = create_fints_client(user, pin, product_id, cancelled, endpoint=ENDPOINT, bank_code=BANK_CODE, bank=BANK, customize=customize)
    client.selected_tan_medium = tan_medium
    client.is_pending = lambda value: isinstance(value, NeedTANResponse)
    return client


def response_codes(response):
    return [str(item.code) for segment in response.find_segments(['HIRMG', 'HIRMS']) for item in segment.responses]


def next_page(response):
    """Aufsetzpunkt aus Rückmeldung 3040; None, wenn alle Umsätze geliefert sind."""
    for segment in response.find_segments(['HIRMG', 'HIRMS']):
        for item in segment.responses:
            if str(item.code) == '3040':
                values = [str(value) for value in item.parameters or () if value]
                if not values:
                    raise BankingError('Die Bank meldet weitere Umsätze ohne Aufsetzpunkt; der Abruf wäre unvollständig.')
                return values[0]
    return None


def _texts(value):
    if value is None:
        return []
    if isinstance(value, bytes):
        value = value.decode('iso-8859-1')
        return [re.sub(r'\?(.)', r'\1', part) for part in re.findall(r'((?:\?.|[^:?])*)(?::|$)', value, re.S)[:-1] or [value]]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in (_texts(item) or [''])]
    return [str(value)]


def _day(text):
    try:
        return datetime.strptime(text, '%Y%m%d').date() if re.fullmatch(r'\d{8}', text) else None
    except ValueError:
        return None


def _amount(text, mark):
    """Deutsche Schreibweise: Punkt gruppiert, Komma trennt; D = Belastung."""
    if not re.fullmatch(r'(?:\d+|\d{1,3}(?:\.\d{3})+),\d*', text) or mark not in ('C', 'D'):
        raise BankingError('Die Bank hat einen fehlenden oder ungültigen Betrag geliefert; keine Übernahme der Umsätze.')
    value = Decimal(text.replace('.', '').replace(',', '.') + ('0' if text.endswith(',') else ''))
    return format((-value if mark == 'D' else value) + 0, 'f')


def _luhn(digits):
    return sum(sum(divmod(int(digit) * (1 + position % 2), 10)) for position, digit in enumerate(reversed(digits))) % 10 == 0


def mask_numbers(text, known=()):
    """Eigene Karten-/Kontonummern und alles, was wie eine Kartennummer aussieht, auf die letzten vier Ziffern kürzen."""
    def shorten(match):
        digits = re.sub(r'\D', '', match.group())
        return '••' + digits[-4:] if digits in known or _luhn(digits) else match.group()
    for number in known:
        text = text.replace(number, '••' + number[-4:]) if len(number) > 4 else text
    return CARD_LIKE.sub(shorten, text)


def parse_card_segment(segment, source, start, end, known):
    """Ein HIKKU-Segment: (Saldo oder None, Umsätze, Anzahl vorgemerkter Umsätze).

    Nicht lesbare Zeilen brechen den Abruf ab, damit keine Lücke unbemerkt bleibt."""
    values = list(segment._additional_data)
    known = {re.sub(r'\D', '', number) for number in (*known, *_texts(values[0] if values else None)) if number}
    known = {number for number in known if len(number) > 4}
    balance = None
    parts = _texts(values[2]) if len(values) > 2 else []
    if any(parts):
        if len(parts) < 4 or parts[2] != 'EUR' or _day(parts[3]) is None:
            raise BankingError('Der gelieferte Kartensaldo ist nicht lesbar oder nicht in EUR.')
        balance = (_amount(parts[1], parts[0]), _day(parts[3]))
    bookings, pending = [], 0
    for value in values[5:]:
        row = [' '.join(text.split()) for text in _texts(value)]
        if not any(row):
            continue
        if len(row) < 12 or len(row) > FIELDS:
            raise BankingError('Ein Kartenumsatz hat einen unbekannten Aufbau; keine Übernahme der Umsätze.')
        row += [''] * (FIELDS - len(row))
        own = known | {re.sub(r'\D', '', row[0])} - {''}
        lines = [mask_numbers(text, own) for text in row[12:20] if text]
        if lines and lines[0].casefold().startswith('vorgemerkt'):
            pending += 1
            continue
        booked = _day(row[2])
        if booked is None:
            raise BankingError('Ein Kartenumsatz hat kein lesbares Buchungsdatum; keine Übernahme der Umsätze.')
        if not start <= booked <= end:
            continue
        original, original_currency, original_mark, rate = row[5:9]
        amount, currency, mark = row[9:12]
        if not amount and original_currency == 'EUR':
            amount, currency, mark = original, original_currency, original_mark
        if currency != 'EUR':
            raise BankingError('Ein Kartenumsatz nennt keinen Betrag in EUR; keine Übernahme der Umsätze.')
        merchant = mask_numbers(row[21], own) or (lines[0] if lines else '')
        texts = [merchant, *(line for line in lines if line.casefold() != merchant.casefold())]
        if original and original_currency and original_currency != 'EUR':
            texts.append(f'{original} {original_currency}' + (f', Kurs {rate}' if rate else ''))
        value_day = _day(row[4])
        purpose = ' '.join(text for text in texts if text) or 'Kartenumsatz'
        bookings.append(BankTransaction(source, '', booked.isoformat(), 'BANK_BOOKING', _amount(amount, mark), 'EUR',
            value_date=value_day.isoformat() if value_day else '', purpose=purpose, counterparty=merchant,
            operation='Kartenumsatz', booking_text=purpose, raw_text='\n'.join(text for text in texts if text)))
    return balance, bookings, pending


def number_bookings(bookings):
    """Stabile Kennung aus dem Inhalt; gleiche Umsätze desselben Tages werden durchgezählt.

    Die Buchungsreferenz der Bank dient nicht als Identität: Ob sie über mehrere Abrufe gleich bleibt, ist nicht belegt."""
    seen = Counter()
    for booking in bookings:
        identity = digest({key: value for key, value in asdict(booking).items() if key in
                           ('account', 'date', 'value_date', 'amount', 'currency', 'purpose', 'counterparty')})
        seen[identity] += 1
        booking.external_id = f'{PREFIX}-booking-{identity}-{seen[identity]}'
    return sorted(bookings, key=lambda item: (item.date, item.external_id))


def fetch_milesandmore(user, pin, product_id, tan_medium, *, source_root, cancelled=lambda: False, progress=lambda message: None,
                       challenge=None, client_factory=create_client, today=None, history_start=None, history_end=None,
                       history_starts=None, fetch_documents=False, wait=sleep, clock=monotonic):
    """Liefert nur Vorschaudaten. ``challenge`` bleibt ungenutzt: Freigegeben wird in der App, nicht per TAN."""
    from .online_jobs import source_key
    today = today or date.today()
    history_end = history_end or today
    if history_start is not None and not history_start <= history_end <= today:
        raise BankingError('Bitte einen gültigen Umsatzzeitraum bis spätestens heute wählen.')
    if not all(value.strip() for value in (user, pin, product_id, tan_medium)):
        raise BankingError('Bitte Deutsche-Bank-ID, Passwort, FinTS-Produkt-ID und Gerätename eingeben.')
    client, phase = None, 'FinTS-Client vorbereiten'

    def approved(result):
        nonlocal phase
        if not client.is_pending(result):
            return result
        if not result.decoupled:
            raise BankingError('Die Bank verlangt eine TAN-Eingabe statt der Freigabe in der App; das wird für Miles & More nicht unterstützt.')
        previous, phase = phase, 'Freigabe in der Bank-App'
        progress(f'{BANK}: Bitte jetzt den Abruf in der Sicherheits-App der Bank freigeben (höchstens {APPROVAL_SECONDS // 60} Minuten) …')
        deadline = clock() + APPROVAL_SECONDS
        first, following = client.approval_wait()
        pause = first
        while client.is_pending(result):
            until = clock() + pause
            while (left := until - clock()) > 0:
                if cancelled():
                    raise Cancelled('Abruf abgebrochen.')
                wait(min(.5, left))
            if cancelled():
                raise Cancelled('Abruf abgebrochen.')
            if clock() >= deadline:
                raise BankingError('Die Freigabe in der App wurde nicht rechtzeitig erteilt. Bitte den Abruf erneut starten.')
            result, pause = client.poll_approval(result), following
        phase = previous
        progress(f'{BANK}: Freigabe erhalten, Abruf läuft …')
        return result

    try:
        client = client_factory(user.strip(), pin, product_id.strip(), cancelled, tan_medium=tan_medium.strip())
        phase = 'FinTS-Anmeldung'
        progress(f'Verbindung zu {BANK} wird hergestellt …')
        batches = []
        with client:
            approved(client.init_tan_response)
            phase = 'Kartenkonten auswerten'
            cards = client.card_permissions()
            if len({number[-4:] for number, *_rest in cards}) != len(cards):
                raise BankingError('Mehrere Karten enden auf dieselben vier Ziffern und lassen sich nicht unterscheiden.')
            for number, subaccount, currency in cards:
                if cancelled():
                    raise Cancelled('Abruf abgebrochen.')
                last = number[-4:]
                source = f'{BANK} Karte ••{last}'
                path = str(Path(source_root) / f'{PREFIX}-karte-{last}.bank')
                batch = ImportBatch(path, '', account_names=[source], source_sheet=f'Online {BANK}',
                                    source_details={source: OnlineAccountSource('cash', '', last, '', 'EUR')})
                batches.append(batch)
                start = (history_starts or {}).get(source_key(PREFIX, source), history_start)
                with_history = start is not None
                earliest = today - timedelta(days=STORAGE_DAYS)
                if with_history and start < earliest:
                    if start != ALL_HISTORY_START:
                        batch.notices.append(f'Die Bank hält Kartenumsätze {STORAGE_DAYS} Tage vor; abgefragt ab {earliest.isoformat()}.')
                    start = earliest
                start = min(start or history_end, history_end)
                progress(f'{source}: Saldo und Umsätze werden abgerufen …')
                phase = 'Kartenumsätze abrufen (HKKKU)'
                reset_diagnostic(client)
                try:
                    if currency != 'EUR':
                        raise BankingError('Das Kartenkonto wird nicht in EUR geführt.')
                    balance, bookings, pending, touchdown, points = None, [], 0, None, set()
                    for _page in range(MAX_PAGES):
                        response = approved(client.card_page(number, subaccount, start, history_end, touchdown))
                        codes = response_codes(response)
                        if any(code.startswith('9') for code in codes):
                            raise BankingError('Die Bank hat den Umsatzabruf abgelehnt; keine Übernahme.')
                        if '3997' in codes:
                            raise BankingError('Die Bank hat den Umsatzabruf nur teilweise ausgeführt; keine Übernahme.')
                        segments = list(response.find_segments('HIKKU'))
                        if not segments and '3010' not in codes and touchdown is None:
                            raise BankingError('Keine Umsatzantwort für die Karte erhalten.')
                        for segment in segments:
                            found, rows, held = parse_card_segment(segment, source, start, history_end, (number,))
                            balance, pending = balance or found, pending + held
                            bookings.extend(rows)
                        touchdown = next_page(response)
                        if touchdown is None:
                            break
                        if touchdown in points:
                            raise BankingError('Die Bank liefert dieselbe Umsatzseite erneut; keine Übernahme.')
                        points.add(touchdown)
                    else:
                        raise BankingError('Zu viele Umsatzseiten; bitte einen kürzeren Zeitraum wählen.')
                    if balance is not None:
                        if balance[1] > today:
                            raise BankingError('Kein gültiges Saldodatum von der Bank geliefert.')
                        batch.balances.append(Balance(balance[1].strftime('%Y-%m'), 'Liquidität', source, balance[0],
                                                      f'Online {BANK} · {balance[1].isoformat()}', 0))
                    else:
                        batch.notices.append('Die Bank hat keinen Kartensaldo geliefert; ein Saldoabgleich ist nicht möglich.')
                    if with_history:
                        batch.transactions, batch.history_end = number_bookings(bookings), history_end.isoformat()
                        batch.notices.append(f'Angefordert: {start.isoformat()} bis {history_end.isoformat()}, geliefert: {len(bookings)} gebuchte Umsätze.')
                    if pending:
                        batch.notices.append(f'{pending} vorgemerkte Umsätze sind noch nicht gebucht und werden nicht übernommen.')
                except BankingError as error:
                    if isinstance(error, Cancelled) or phase == 'Freigabe in der Bank-App':
                        raise
                    batch.errors.append(str(error) + ' ' + safe_diagnostic(client, phase, error))
                batch.file_hash = digest({'source': source, 'balances': [asdict(item) for item in batch.balances],
                                          'transactions': [asdict(item) for item in batch.transactions]})
        if not batches:
            raise BankingError('Die Bank meldet für diesen Zugang kein Kartenkonto mit freigegebenem Umsatzabruf (HKKKU).')
        return batches
    except Exception as error:
        translated = translate_error(BANK, client, phase, error)
        if '9210' in getattr(getattr(client, 'connection', None), 'response_codes', ()) and not isinstance(translated, Cancelled):
            translated = BankingError(str(translated) + ' Bei Miles & More steht 9210 meist für einen fehlenden oder falschen Gerätenamen.')
        raise translated from None
    finally:
        if client is not None:
            client.pin = None
            client.connection.session.close()
