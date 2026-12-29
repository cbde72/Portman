"""V10-457: Kartenabruf über FinTS mit nachgestellter Bank; öffentliche Testkartennummer, kein Netzwerk."""
import base64
from datetime import date
from decimal import Decimal
import json
import re
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, Search
from portman_v10.infrastructure.online_banking_models import ImportBatch
from portman_v10.infrastructure.online_ing_banking import BankingError, Cancelled
from portman_v10.infrastructure import online_milesandmore_banking as card
from portman_v10.infrastructure.online_jobs import OnlineBankingJobs, source_key
import test_online_banking as core

CARD = '5555555555554444'
TODAY = date(2026, 3, 31)
SOURCE = 'Miles & More Karte ••4444'


def booking(day='20260310', amount='12,50', mark='D', lines=('MUSTERLADEN BERLIN',), merchant='Musterladen', original=('', '', '', ''),
            currency='EUR', reference='REF1'):
    values = [CARD, day, day, '20260327', day, *original, amount, currency, mark, *lines, *[''] * (8 - len(lines)), 'DE', merchant, '', 'N', reference]
    return ':'.join(value.replace('?', '??').replace(':', '?:').replace('+', '?+').replace("'", "?'") for value in values)


class Bank:
    """Antwortet je Nachricht mit dem nächsten Schritt; merkt sich die gesendeten Nachrichten im Klartext."""

    PARAMETERS = ("HIBPA:3:3+1+280:50070439+Testbank+1+1+300'"
                  "HIPINS:4:1:3+1+1+0+5:20:6:Kennung::HKKKU:J'"
                  "HITANS:5:7:3+1+1+1+N:N:0"
                  ":910:2:SMS:mobileTAN:1:mobileTAN:6:1:SMS:999:N:1:N:0:0:N:N:00:0:N:1:::::"
                  ":920:2:BestSign:Decoupled:1:BestSign:6:1:App:999:N:1:N:0:0:N:N:00:2:N:1:60:1:1:N:J'")
    ACCOUNT = (f"HIUPA:6:4:4+tester+1+0'HIUPD:7:6:4+{CARD}::280:50070439++tester+50+EUR+Erika Muster++Kreditkarte++HKKKU:1+HKTAN:1'")

    def __init__(self, pages, *, init_approval=0, card_approval=0, pending="HIRMG:2:2+3060::Bitte beachten'", refused=None):
        self.pages, self.sent = list(pages), []
        self.waiting = {'init': init_approval, 'card': card_approval}
        self.pending, self.refused, self.task = pending, refused, None

    def __call__(self, url, data=None, **options):
        text = base64.b64decode(data).decode('iso-8859-1')
        self.sent.append(text)
        assert url == card.ENDPOINT and options['allow_redirects'] is False
        return NS(status_code=200, content=base64.b64encode(self.message(self.answer(text)).encode('iso-8859-1')))

    def number(self, text, kind):
        found = re.search(rf"{kind}:(\d+):", text)
        return found and found.group(1)

    def message(self, body):
        return f"HNHBK:1:3+000000000300+300+dialog1+{len(self.sent)}+dialog1:{len(self.sent)}'{body}HNHBS:9:1+{len(self.sent)}'"

    def challenge(self, number):
        return (f"HIRMG:2:2+3060::Hinweise'HIRMS:3:2:{number}+3955::Freigabe erforderlich'"
                f"HITAN:4:7:{number}+4++auftrag1+Bitte freigeben'")

    def page(self):
        if self.refused:
            return self.refused
        return self.pages.pop(0)

    def answer(self, text):
        if 'HKSYN' in text:
            return ("HIRMG:2:2+0010::OK'HIRMS:8:2:4+3920::Verfahren:910:920'" + self.PARAMETERS + "HISYN:9:4:5+system1'" + self.ACCOUNT)
        tan = self.number(text, 'HKTAN')
        if 'HKEND' in text:
            return "HIRMG:2:2+0100::Dialog beendet'"
        if 'HKIDN' in text:
            if self.waiting['init']:
                self.task = 'init'
                return self.challenge(tan)
            return f"HIRMG:2:2+0010::OK'HIRMS:3:2:{tan}+3076::Keine starke Authentifizierung'" + self.ACCOUNT
        if f'HKTAN:{tan}:7+S' in text:
            self.waiting[self.task] -= 1
            if self.waiting[self.task] > 0:
                return self.pending
            body = f"HIRMG:2:2+0010::OK'HIRMS:3:2:{tan}+0020::Freigegeben'HITAN:4:7:{tan}+S++auftrag1'"
            return body + (self.ACCOUNT if self.task == 'init' else self.page())
        if 'HKKKU' in text:
            if self.waiting['card']:
                self.task = 'card'
                return self.challenge(tan)
            return "HIRMG:2:2+0010::OK'" + self.page()
        raise AssertionError('unerwartete Nachricht')


def answer(*rows, balance='D:112,50:EUR:20260331', more=''):
    head = f"HIRMS:5:2:3+3040::Weitere:{more}'" if more else "HIRMS:5:2:3+0020::OK'"
    return head + f"HIKKU:6:1:3+{CARD}+{CARD}+{balance}+20260227+20260327" + ''.join('+' + row for row in rows) + "'"


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now

    def wait(self, seconds):
        self.now += seconds


def fetch(bank, clock=None, **options):
    clock, messages = clock or Clock(), []
    options = {'history_start': date(2026, 1, 1), 'today': TODAY, 'progress': messages.append, **options}
    with patch('requests.Session.post', side_effect=bank):
        result = card.fetch_milesandmore('tester', '12345', 'PRODUKT', 'Testgerät', source_root='x', wait=clock.wait, clock=clock, **options)
    return result, messages


class FetchTests(unittest.TestCase):
    def test_bookings_balance_and_masking_through_the_real_library(self):
        bank = Bank([answer(booking(), booking(), booking(amount='1.234,00', mark='C', lines=(f'Gutschrift {CARD}',), merchant=''),
                            booking(amount='9,20', merchant='Shop', lines=('SHOP NY',), original=('10,00', 'USD', 'D', '1,087')),
                            booking(lines=('Vorgemerkt Kiosk',)), booking(day='20251215'))])
        (batch,), messages = fetch(bank)
        self.assertEqual((batch.errors, batch.account_names), ([], [SOURCE]))
        self.assertEqual((batch.balances[0].value, batch.balances[0].sheet), ('-112.50', 'Online Miles & More · 2026-03-31'))
        amounts = sorted(Decimal(row.amount) for row in batch.transactions)
        self.assertEqual(amounts, [Decimal('-12.50'), Decimal('-12.50'), Decimal('-9.20'), Decimal('1234.00')], 'älter als der Zeitraum und vorgemerkt fehlen')
        self.assertEqual(len({row.external_id for row in batch.transactions}), 4, 'gleiche Umsätze bleiben zwei')
        foreign = next(row for row in batch.transactions if row.amount == '-9.20')
        self.assertEqual((foreign.counterparty, foreign.purpose), ('Shop', 'Shop SHOP NY 10,00 USD, Kurs 1,087'))
        self.assertIn('1 vorgemerkte', ' '.join(batch.notices))
        self.assertNotIn(CARD, repr(batch) + ' '.join(messages))
        self.assertIn('••4444', next(row for row in batch.transactions if row.amount == '1234.00').purpose)
        request = next(text for text in bank.sent if 'HKKKU' in text)
        self.assertRegex(request, rf"HKKKU:\d+:1\+::{CARD}::280:50070439\+{CARD}\+\+20260101\+20260331'")
        self.assertRegex(request, r"HKTAN:\d+:7\+4\+HKKKU\+*Testger")

    def test_pages_are_followed_and_a_repeated_page_is_refused(self):
        (batch,), _messages = fetch(Bank([answer(booking(), more='seite2'), answer(booking(day='20260311'))]))
        self.assertEqual([row.date for row in batch.transactions], ['2026-03-10', '2026-03-11'])
        (batch,), _messages = fetch(Bank([answer(booking(), more='a'), answer(booking(), more='a')]))
        self.assertEqual(batch.transactions, [])
        self.assertIn('dieselbe Umsatzseite', batch.errors[0])

    def test_approval_in_the_app_for_login_and_card(self):
        clock = Clock()
        for pending in ("HIRMG:2:2+3060::Bitte beachten'", "HIRMG:2:2+3060::Hinweis'HIRMS:3:2:3+3956::Freigabe steht aus'"):
            with self.subTest(pending=pending):
                (batch,), messages = fetch(Bank([answer(booking())], init_approval=3, card_approval=2, pending=pending), clock)
                self.assertEqual((batch.errors, len(batch.transactions)), ([], 1))
                self.assertEqual(sum('freigeben' in text for text in messages), 2)

    def test_approval_times_out_and_can_be_cancelled(self):
        clock = Clock()
        with self.assertRaisesRegex(BankingError, 'nicht rechtzeitig'):
            fetch(Bank([], init_approval=9999), clock)
        self.assertLess(clock.now, card.APPROVAL_SECONDS + 5)
        bank, clock = Bank([], init_approval=9999), Clock()
        with self.assertRaises(Cancelled):
            fetch(bank, clock, cancelled=lambda: clock.now > 10)

    def test_unknown_layout_missing_account_and_missing_device_are_explained(self):
        for row, text in ((booking(currency='USD'), 'keinen Betrag in EUR'), (booking(amount='12.5'), 'ungültigen Betrag'),
                          (booking(day='20260230'), 'kein lesbares Buchungsdatum'), ('nur:drei:Felder', 'unbekannten Aufbau')):
            with self.subTest(text=text):
                (batch,), _messages = fetch(Bank([answer(booking(), row)]))
                self.assertEqual((batch.transactions, batch.balances), ([], []), 'nichts teilweise übernehmen')
                self.assertIn(text, batch.errors[0])
                self.assertNotIn(CARD, batch.errors[0])
        with self.assertRaisesRegex(BankingError, 'Gerätename'):
            card.fetch_milesandmore('u', '12345', 'p', ' ', source_root='x')
        with patch.object(Bank, 'ACCOUNT', Bank.ACCOUNT.replace('HKKKU', 'HKXXX')), self.assertRaisesRegex(BankingError, 'HKKKU'):
            fetch(Bank([]))
        refused = "HIRMS:5:2:3+9210::Name des TAN-Medium erforderlich'"
        (batch,), _messages = fetch(Bank([], refused=refused))
        self.assertIn('9210', batch.errors[0])

    def test_start_is_limited_to_what_the_bank_keeps(self):
        bank = Bank([answer()])
        (batch,), _messages = fetch(bank, history_starts={source_key('milesandmore', SOURCE): date(2020, 1, 1)})
        self.assertIn('+20240215+20260331', next(text for text in bank.sent if 'HKKKU' in text))
        self.assertIn('775 Tage', ' '.join(batch.notices))

    def test_same_content_keeps_its_identity_even_if_the_bank_reference_changes(self):
        ids = [[row.external_id for row in fetch(Bank([answer(booking(reference=reference))]))[0][0].transactions] for reference in ('A', 'B')]
        self.assertEqual(*ids)


class ServiceTests(unittest.TestCase):
    setUp = core.ImportTests.setUp

    def _card(self, number=CARD):
        return self.workflow.save_account(AccountInput('Karte', 'cash', 'credit_card', 'Miles & More', 'EUR',
                                                       identifiers=(AccountIdentifier('card_number', 'Miles & More', number),)))

    def _start(self, bank):
        jobs, _store = self.workflow._online_runtime()
        value, = fetch(bank)[0]
        values = {'provider': 'milesandmore', 'fints_username': 'tester', 'fints_pin': '12345', 'product_id': 'p', 'tan_medium': 'Testgerät',
                  'history_start': '2026-01-01'}
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider', return_value=[value]):
            identity = jobs.start('owner', values)
            self.assertEqual(core.finished(jobs, identity)['state'], 'completed')
        return identity

    def _import(self, bank, account):
        identity = self._start(bank)
        job = self.workflow.start_online_import('owner', identity, {source_key('milesandmore', SOURCE): account.account_id})
        self.workflow.wait(job.job_id, 5)
        return self.workflow.get_import_preview(job.import_id), self.workflow.automatically_commit_online_import(job)

    def test_card_is_recognized_by_last_four_digits_only(self):
        own = self._card()
        other = self._card('5105105105105100')
        source, = self.workflow.online_status('owner', self._start(Bank([answer(booking())])))['result']['sources']
        self.assertEqual((source['account_id'], source['assignment_reason']), (own.account_id, 'Eindeutig anhand der letzten vier Ziffern der Kartennummer'))
        self.assertNotIn(other.account_id, source['eligible_account_ids'])
        self.assertNotIn(CARD, json.dumps(source))

    def test_import_repeat_and_payment_already_settled(self):
        own = self._card()
        self._import(Bank([answer(booking(), booking(day='20260311'))]), own)
        self.assertEqual(len(self.workflow.search_transactions(Search()).items), 2)
        _preview, (done, message) = self._import(Bank([answer(booking(), booking(day='20260311'))]), own)
        self.assertEqual((done.state, len(self.workflow.search_transactions(Search()).items)), ('completed', 2), message)
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO events(event_id,kind,booking_date,completeness,revision) VALUES('manual-cash-karte-x','CASH_BOOKING','2026-03-12','complete',1)")
            connection.execute("INSERT INTO positions(position_id,event_id,account_id,currency,amount_decimal,effective_date) "
                               "VALUES('x','manual-cash-karte-x',?,'EUR','25','2026-03-12')", (own.account_id,))
        from portman_v10.infrastructure.card_settlement import BOOKING_PREFIX, EVENT_PREFIX
        with self.store.transaction() as connection:
            connection.execute('PRAGMA defer_foreign_keys=ON')
            for table in ('events', 'positions'):
                connection.execute(f"UPDATE {table} SET event_id=? WHERE event_id='manual-cash-karte-x'", (EVENT_PREFIX + BOOKING_PREFIX + 'x',))
        preview, (done, message) = self._import(Bank([answer(booking(day='20260313', amount='25,00', mark='C', lines=('LASTSCHRIFT',), merchant=''))]), own)
        self.assertIn('Kartenausgleich', ' '.join(item.description for item in preview.items))
        self.assertEqual(len(self.workflow.search_transactions(Search()).items), 3, message)

    def test_two_equal_payments_of_one_day_stay_open_for_review(self):
        _preview, (done, message) = self._import(Bank([answer(booking(), booking())]), self._card())
        self.assertEqual((done.state, len(self.workflow.search_transactions(Search()).items)), ('needs_review', 0))
        self.assertIn('2 Vorgänge zur Prüfung', message)

    def test_statement_and_online_row_of_the_same_payment_are_booked_once(self):
        """Die Texte von Abrechnung und Onlineabruf unterscheiden sich; Konto, Betrag und Buchungstag genügen."""
        own = self._card()
        self._import(Bank([answer(booking())]), own)
        events = [item.event_id for item in self.workflow.search_transactions(Search()).items]
        with self.store.transaction() as connection:
            document = connection.execute("SELECT document_id FROM event_documents WHERE event_id=?", events).fetchone()[0]
            connection.execute("UPDATE documents SET media_type='application/pdf' WHERE document_id=?", (document,))
            connection.execute("UPDATE events SET purpose='Laden aus der Abrechnung',counterparty=NULL WHERE event_id=?", events)
        preview, (done, message) = self._import(Bank([answer(booking(), booking(day='20260312', amount='3,00'))]), own)
        self.assertIn('PDF ist führend', next(item for item in preview.items if item.conflicts).conflicts[0].message)
        self.assertEqual((done.state, len(self.workflow.search_transactions(Search()).items)), ('completed', 2), message)

    def test_device_name_is_required_stored_and_never_missing_from_old_providers(self):
        from portman_v10.application.online_banking import OnlineBankingError, credential_fields
        from portman_v10.infrastructure.windows_credentials import WindowsBankCredentialStore
        for provider, (_target, fields) in WindowsBankCredentialStore.PROVIDERS.items():
            self.assertEqual(credential_fields(provider), fields)
        self.assertEqual(WindowsBankCredentialStore().load_v09('milesandmore', '.'), {})
        jobs = OnlineBankingJobs()
        self.addCleanup(jobs.close)
        with self.assertRaises(OnlineBankingError):
            jobs.start('owner', {'provider': 'milesandmore', 'fints_username': 'u', 'fints_pin': 'p', 'product_id': 'p'})
        with patch.object(card, 'fetch_milesandmore', return_value=[ImportBatch('x', '')]) as called:
            from portman_v10.infrastructure.online_jobs import fetch_provider
            fetch_provider('milesandmore', dict(username='u', pin='p', product_id='i', tan_medium='g'), lambda: False, print, None, None, TODAY, True)
        self.assertEqual(called.call_args.args, ('u', 'p', 'i', 'g'))


if __name__ == '__main__':
    unittest.main()
