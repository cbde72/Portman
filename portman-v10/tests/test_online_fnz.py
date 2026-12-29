"""V10-458: FNZ-Portalabruf gegen ein nachgestelltes Portal; frei erfundene Nummern, kein Netzwerk."""
import base64
from datetime import date
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests
from requests.structures import CaseInsensitiveDict

from portman_v10.application.contracts import AccountIdentifier, AccountInput
from portman_v10.infrastructure import online_fnz_banking as fnz
from portman_v10.infrastructure.online_ing_banking import BankingError, Cancelled
from portman_v10.infrastructure.online_jobs import source_key
import test_online_banking as core

TODAY = date(2026, 3, 31)
DEPOT, CASH = '90000000001', '90000000002'
DEPOT_SOURCE, CASH_SOURCE = f'FNZ Bank Depot {DEPOT}', f'FNZ Bank Konto {CASH}'
PDF = b'%PDF-1.4\nBeispiel\n%%EOF'
LOGIN = ('<form method="get"><input type="text" name="suche"></form><form method="post" action="login?x=1&amp;y=2">'
         '<input type="hidden" name="__EVENTTARGET" value=""><input type="hidden" name="__VIEWSTATE" value="stand">'
         '<input type="text" name="ctl$txtPbzZugangsId"><input type="password" name="ctl$pin">'
         '<a href="javascript:__doPostBack(&#39;ctl$LOGIN_PBZ&#39;,&#39;&#39;)">Anmelden</a></form>')


def money(value, currency='EUR', **more):
    return {'value': value, 'currencyId': {'id': currency}, **more}


def holding(isin='IE00B4L5Y983', pieces='10.5', value='100.00', name='Beispielfonds'):
    return {'pieces': {'value': pieces}, 'inventory': money(value), 'fund': {'isin': isin, 'wkn': 'A0RPWH', 'fundName': name},
            'currentFundPrice': money('9.52', fundPriceDate='2026-03-30')}


def booking(number='1', amount='25.00', day='2026-03-10', transaction=True, **more):
    identity = {'belegNummer': number, 'belegLfdNummer': '1', 'einzelgegenbuchung': ''} if transaction else None
    return {'cashAccountId': {'id': 'k1'}, 'orderOrTransactionId': {'transactionId': identity, 'orderId': {'orderNumber': number}},
            'bookingDate': day, 'valutaDate': day, 'amount': money(amount), 'transactionType': 'Gutschrift', 'reasonForPayment': f'Zweck {number}', **more}


def document(identity='d1', day='2026-03-05T08:00:00', number=DEPOT, subject='Umsatzabrechnung'):
    return {'id': identity, 'receivedDate': day, 'subject': subject, 'depot': {'externalDepotNumber': {'externalDepotNumber': number}}}


class Bank:
    def __init__(self, **changes):
        self.headers, self.cookies, self.sent, self.closed = {}, requests.cookies.RequestsCookieJar(), [], False
        self.pending, self.state, self.refuse_first_poll, self.wrong_pin = 0, 'SUCCESS', False, False
        self.holdings, self.bookings, self.documents = [holding()], [booking()], [document()]
        self.total, self.redirect, self.factors, self.not_ready, self.redeemed = '100.00', '/(s1)/portal.fnz.de/login', None, 0, False
        self.row, self.other, self.pdf = {}, [], PDF
        self.__dict__.update(changes)

    def close(self):
        self.closed = True

    def request(self, method, url, **options):
        assert options['allow_redirects'] is False and urlsplit(url).netloc == fnz.HOST
        self.sent.append((method, url, options))
        status, kind, body = self.reply(method, urlsplit(url), options)
        response = requests.Response()
        response.status_code, response.url = status, url
        response.headers = CaseInsensitiveDict({'Location': body} if status == 302 else {'Content-Type': kind})
        response._content_consumed = True
        response._content = b'' if status == 302 else body if isinstance(body, bytes) else body.encode() if isinstance(body, str) else json.dumps(body).encode()
        return response

    def reply(self, method, url, options):
        path, page, data = url.path, 'text/html; charset=utf-8', 'application/json'
        if path == '/':
            return 302, '', self.redirect
        if path == '/(s1)/portal.fnz.de/login':
            if method == 'GET' or self.wrong_pin:
                return 200, page, LOGIN
            return 302, '', '/(s2)/portal.fnz.de/EOY/home/redirect.aspx'
        if path.endswith('redirect.aspx'):
            return 200, page, '<p>Willkommen</p>'
        if path == '/(s2)/eo/login':
            assert parse_qs(url.query) == {'lct': ['to/ken']}
            self.redeemed = True
            return 200, page, '<p>fertig</p>'
        if path == '/(s2)/portal.fnz.de/p/postkorb.aspx':
            return 200, 'application/pdf', self.pdf
        call = path.removeprefix('/(s2)/portal.fnz.de/EOY/home/eox/rest/')
        assert options['headers']['X-EOX-Session'] == '(s2)', path
        body = json.loads(options['data']) if options.get('data') else None
        if call == 'login/startSecurityFactorLogin':
            factors = [('SMS', 's', '2026'), ('APP', 'alt', '2020'), ('APP', 'neu', '2025')]
            return 200, data, {'orderApprovalPayload': {'orderPayload': 'start'}, 'activeSecurityFactors': self.factors if self.factors is not None else [
                {'securityFactorType': kind, 'securityFactorStatus': 'ACTIVATED', 'securityFactorId': {'id': name}, 'activationDate': day}
                for kind, name, day in factors]}
        if call == 'login/sendSecurityFactorLoginApproval':
            assert body == {'orderApprovalPayload': {'orderPayload': 'start'}, 'securityFactorId': {'id': 'neu'}}
            return 200, data, {'orderApprovalPayload': {'orderPayload': 'gesendet'}}
        if call == 'login/checkSecurityFactorLoginOneClick':
            if self.refuse_first_poll and body['orderApprovalPayload']['orderPayload'] == 'gesendet':
                return 400, data, {}
            if self.pending:
                self.pending -= 1
                return 200, data, {'orderApprovalOneClickCheckResponseType': 'PENDING'}
            return 200, data, {'orderApprovalOneClickCheckResponseType': self.state, 'orderApprovalSubmissionResult': {'informationText': 'to/ken'}}
        assert self.redeemed
        if call == 'depot/getDepotOverviewDataForEndCustomer':
            if self.not_ready:
                self.not_ready -= 1
                return 401, page, ''
            row = lambda number, total, identity: {'depotOrCashAccount': {'externalDepotNumber': {'externalDepotNumber': number}, 'closedFlag': False,
                                                                          'depotOrCashAccountId': identity}, 'depotInventorySumAccountCurrency': money(total)}
            depot = {**row(DEPOT, self.total, {'depotId': {'id': 'x/1'}}), **self.row}
            closed = {'depotOrCashAccount': {'closedFlag': True}}
            group = {'investmentDepots': [depot, closed], 'cashAccounts': [row(CASH, '25.00', {'subDepotId': {'id': 'k1'}})],
                     'managedDepots': self.other, 'stockDepots': [], 'preciousMetalDepots': []}
            return 200, data, {'ownerGroups': [group, group]}
        if call == 'depot-inventory/getEndCustomerDepotInventory/depotId/x%2F1':
            return 200, data, {'depot': {'externalDepotNumber': {'externalDepotNumber': DEPOT}}, 'investmentDepotInventories': self.holdings,
                               'totalInventoryValueAccountCurrency': money(self.total)}
        if call == 'cash-account-transaction/getCashAccountTransactionOverviewForEndCustomer':
            assert body['cashAccountId'] == CASH
            start = int(body['pagination']['page']) * 100
            return 200, data, {'cashAccountTransactions': self.bookings[start:start + 100], 'totalCashAccountTransactions': len(self.bookings)}
        if call == 'postbox/getCustomerPostboxForCustomer':
            rows = [] if body['postboxCategoryAndStateFilter']['archived'] else self.documents
            return 200, data, {'documents': rows[int(body['indexFrom']):int(body['indexTo'])], 'totalMessages': len(rows)}
        raise AssertionError(call)


class Clock:
    now = 0

    def __call__(self):
        return self.now

    def wait(self, seconds):
        self.now += seconds


def fetch(bank, *, cancelled=lambda: False, **options):
    clock, messages = Clock(), []
    options = {'history_start': date(2026, 1, 1), **options}
    batches = fnz.fetch_fnz('tester', 'geheim', source_root='.', today=TODAY, cancelled=cancelled, progress=messages.append,
                            portal_factory=lambda stop: fnz.Portal(stop, bank, clock.wait, clock), **options)
    return {batch.account_names[0]: batch for batch in batches}, messages


class FetchTests(unittest.TestCase):
    def test_login_approval_holdings_bookings_and_balance(self):
        bank = Bank(pending=2, not_ready=1, holdings=[holding(pieces='1.25', value='40.00'), holding(pieces='2.5', value='60.00'), holding(pieces='0', value='0.00')],
                    bookings=[booking(), booking('2', '-3.10', '2026-03-12'), booking('3', transaction=False)])
        found, messages = fetch(bank)
        depot, cash = found[DEPOT_SOURCE], found[CASH_SOURCE]
        position, = depot.snapshots[0].positions
        self.assertEqual((position.isin, position.quantity, position.value, position.quote_date), ('IE00B4L5Y983', '3.75', '100.00', '2026-03-30'))
        self.assertEqual([(row.date, row.amount, row.purpose) for row in cash.transactions], [('2026-03-10', '25.00', 'Zweck 1'), ('2026-03-12', '-3.10', 'Zweck 2')])
        self.assertEqual(cash.balances[0].value, '25.00')
        self.assertIn('1 Aufträge', ' '.join(cash.notices))
        self.assertTrue(any('FNZsecure' in text for text in messages))
        fields = next(options['data'] for method, url, options in bank.sent if method == 'POST' and 'login?x=1&y=2' in url)
        self.assertEqual(fields, {})      # nach dem Senden geleert
        self.assertTrue(bank.closed)
        self.assertNotIn('geheim', repr(found) + repr(messages))

    def test_login_is_sent_once_as_the_form_demands(self):
        bank, seen = Bank(wrong_pin=True), []
        original = bank.request
        bank.request = lambda method, url, **options: (seen.append(dict(options['data'])) if isinstance(options.get('data'), dict) else None, original(method, url, **options))[1]
        with self.assertRaisesRegex(BankingError, 'Zugangsnummer oder PIN'):
            fetch(bank)
        self.assertEqual(seen, [{'__EVENTTARGET': 'ctl$LOGIN_PBZ', '__EVENTARGUMENT': '', '__VIEWSTATE': 'stand', 'ctl$txtPbzZugangsId': 'tester', 'ctl$pin': 'geheim'}])

    def test_nothing_is_sent_to_a_foreign_address(self):
        for target in ('https://beispiel.invalid/login', 'http://portal.fnz.de/login', 'https://portal.fnz.de@beispiel.invalid/', 'https://portal.fnz.de:444/'):
            bank = Bank(redirect=target)
            with self.assertRaisesRegex(BankingError, 'fremde Adresse'):
                fetch(bank)
            self.assertEqual(len(bank.sent), 1)

    def test_approval_fallback_refusal_timeout_cancel_and_missing_device(self):
        fetch(Bank(refuse_first_poll=True))
        for changes, message in (({'state': 'REJECTED'}, 'abgelehnt oder ist abgelaufen'), ({'pending': 999}, 'nicht rechtzeitig'), ({'factors': []}, 'kein FNZsecure-Gerät')):
            with self.subTest(message), self.assertRaisesRegex(BankingError, message):
                fetch(Bank(**changes))
        bank = Bank(pending=999)
        with self.assertRaises(Cancelled):
            fetch(bank, cancelled=lambda: len(bank.sent) > 6)

    def test_unclear_holdings_are_refused_but_the_account_is_kept(self):
        for changes, message in (({'total': '100.01'}, 'nicht den Depotwert'), ({'holdings': [holding(isin='')]}, 'unerwartet'),
                                 ({'holdings': [holding(value='100.00', pieces='0')]}, 'ohne Stückzahl'), ({'row': {'inventoryMightBeOutdatedFlag': True}}, 'veraltet'),
                                 ({'holdings': [{**holding(), 'pieces': {'value': '1', 'estimatedValueFlag': True}}]}, 'geschätzten')):
            with self.subTest(message):
                found, _messages = fetch(Bank(**changes))
                self.assertRegex(' '.join(found[DEPOT_SOURCE].errors), message)
                self.assertEqual(found[DEPOT_SOURCE].snapshots, [])
                self.assertEqual((found[CASH_SOURCE].errors, len(found[CASH_SOURCE].transactions)), ([], 1))

    def test_paging_repeated_row_and_foreign_account(self):
        rows = [booking(str(index)) for index in range(230)]
        self.assertEqual(len(fetch(Bank(bookings=rows))[0][CASH_SOURCE].transactions), 230)
        for bad in (rows[:150] + rows[:1], [booking(cashAccountId={'id': 'fremd'})]):
            found = fetch(Bank(bookings=bad))[0][CASH_SOURCE]
            self.assertTrue(found.errors)
            self.assertEqual(found.transactions, [])

    def test_documents_of_the_period_and_a_broken_one_does_not_stop_the_fetch(self):
        documents = [document(), document('d2', '2025-12-31T08:00:00'), document('d3', number='fremd')]
        found, _messages = fetch(Bank(documents=documents), fetch_documents=True)
        value, = found[DEPOT_SOURCE].documents
        self.assertEqual((value.title, value.date, base64.b64decode(value.content_b64)), ('Umsatzabrechnung', '2026-03-05', PDF))
        found, _messages = fetch(Bank(pdf=b'kein pdf'), fetch_documents=True)
        self.assertEqual((found[DEPOT_SOURCE].documents, len(found[DEPOT_SOURCE].snapshots)), ([], 1))
        self.assertIn('konnten nicht geladen', ' '.join(found[DEPOT_SOURCE].notices))
        self.assertFalse(fetch(Bank())[0][DEPOT_SOURCE].documents)


class ServiceTests(unittest.TestCase):
    setUp = core.ImportTests.setUp

    def _depot(self, number):
        return self.workflow.save_account(AccountInput('Fondsdepot ' + number, 'position', 'depot', 'FNZ Bank', None,
                                                       identifiers=(AccountIdentifier('depot_number', 'FNZ Bank', number),)))

    def _start(self, **options):
        jobs, _store = self.workflow._online_runtime()
        value = list(fetch(Bank(), **options)[0].values())
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider', return_value=value):
            identity = jobs.start('owner', {'provider': 'fnz', 'fints_username': 'tester', 'fints_pin': 'geheim', 'history_start': '2026-01-01'})
            self.assertEqual(core.finished(jobs, identity)['state'], 'completed')
        return identity

    def test_depot_is_assigned_by_number_only_when_equal(self):
        own, other = self._depot(DEPOT), self._depot('80000000001')
        sources = {row['key']: row for row in self.workflow.online_status('owner', self._start())['result']['sources']}
        source = sources[source_key('fnz', DEPOT_SOURCE)]
        self.assertEqual((source['account_id'], source['assignment_reason']), (own.account_id, 'Eindeutig anhand Depotnummer'))
        self.assertNotIn(other.account_id, source['eligible_account_ids'])

    def test_sub_depot_number_is_offered_but_not_assigned(self):
        own = self._depot(DEPOT + '-01')
        source = {row['key']: row for row in self.workflow.online_status('owner', self._start())['result']['sources']}[source_key('fnz', DEPOT_SOURCE)]
        self.assertEqual(source['account_id'], '')
        self.assertIn(own.account_id, source['eligible_account_ids'])

    def test_holdings_and_bookings_reach_the_preview(self):
        depot = self._depot(DEPOT)
        cash = self.workflow.save_account(AccountInput('Verrechnung', 'cash', 'settlement', 'FNZ Bank', 'EUR'))
        job = self.workflow.start_online_import('owner', self._start(), {source_key('fnz', DEPOT_SOURCE): depot.account_id, source_key('fnz', CASH_SOURCE): cash.account_id})
        self.workflow.wait(job.job_id, 5)
        items = self.workflow.get_import_preview(job.import_id).items
        self.assertEqual({item.plugin_id for item in items}, {'online.fnz'})
        report, = [item.report_snapshot for item in items if item.report_snapshot]
        self.assertEqual((report.depot_account_id, report.as_of, [row.quantity.text for row in report.positions]), (depot.account_id, TODAY, ['10.5']))
        self.assertEqual(sum(item.kind == 'CASH_BOOKING' for item in items), 1)


if __name__ == '__main__':
    unittest.main()
