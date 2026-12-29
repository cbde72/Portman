"""Lesender Abruf aus dem Kundenportal der FNZ Bank (ebase/finvesto, V10-458).

Die FNZ Bank bietet weder FinTS noch eine veröffentlichte Schnittstelle; genutzt werden die Leseabfragen, mit denen das
Portal selbst arbeitet. Ändert die Bank ihr Portal, bricht der Abruf mit einer Meldung ab, statt zu raten. Die Anmeldung
wird genau einmal gesendet und in der FNZsecure-App freigegeben. Zugangsdaten, Cookies und Sitzung gehen nur an
portal.fnz.de und werden nicht gespeichert oder protokolliert."""
import base64
from dataclasses import asdict
from datetime import date
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from time import monotonic, sleep
from urllib.parse import quote, urljoin, urlsplit
from uuid import uuid4

import requests

from .online_banking_models import Balance, BankDocument, BankTransaction, ImportBatch, OnlineAccountSource, Position, Snapshot, digest
from .online_ing_banking import BankingError, Cancelled

HOST = 'portal.fnz.de'
ENTRY = f'https://{HOST}/'
BANK = 'FNZ Bank'
SHEET = f'Online {BANK}'
CLIENT_VERSION = '26.4.02'     # Portalstand, für den die Abfragen beschrieben sind
APPROVAL_SECONDS = 180
FIRST_WAIT, NEXT_WAIT = 3, 5   # Takt des Portals; frühere Abfragen lehnt es ab
PAGE = 100
MAX_ROWS = 20_000
MAX_DOCUMENTS = 100
MAX_ANSWER = 20 * 1024 * 1024
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024
CHANGED = 'Das FNZ-Portal hat unerwartet geantwortet; wahrscheinlich wurde es geändert. Es wurden keine Daten übernommen.'
ENDED = 'Die Anmeldung bei der FNZ Bank ist nicht mehr gültig. Bitte den Abruf erneut starten.'
OTHER_DEPOTS = ('managedDepots', 'stockDepots', 'preciousMetalDepots')


def _get(value, *path):
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _text(value, *path):
    found = _get(value, *path)
    if not isinstance(found, str) or not found.strip():
        raise BankingError(CHANGED)
    return found.strip()


def _optional(value, *path):
    found = _get(value, *path)
    return ' '.join(found.split()) if isinstance(found, str) else ''


def _number(value):
    """Exakter Dezimalwert aus {"value": …}; geschätzte Werte gelten als unbekannt."""
    raw = _get(value, 'value')
    if _get(value, 'estimatedValueFlag') is True or isinstance(raw, bool) or not isinstance(raw, (str, int, Decimal)):
        raise BankingError('Die FNZ Bank hat einen fehlenden oder geschätzten Zahlenwert geliefert; keine Übernahme.')
    try:
        result = Decimal(raw)
    except InvalidOperation:
        raise BankingError(CHANGED) from None
    if not result.is_finite():
        raise BankingError(CHANGED)
    return result


def _euro(value):
    if _get(value, 'currencyId', 'id') != 'EUR':
        raise BankingError('Die FNZ Bank führt dieses Konto oder diese Position nicht in EUR; keine Übernahme.')
    return _number(value)


def _date(value, *path):
    try:
        return date.fromisoformat(_text(value, *path)[:10])
    except ValueError:
        raise BankingError(CHANGED) from None


class _LoginPage(HTMLParser):
    """Formular mit dem Passwortfeld; Felder werden so gesendet, wie es der Browser täte."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.forms, self._form, self.targets = [], None, []
        self.feed(html)
        self.form = next((form for form in self.forms if form['pin']), None)

    def handle_starttag(self, tag, attrs):
        attrs = {key: value or '' for key, value in attrs}
        for value in attrs.values():
            self.targets += re.findall(r"__doPostBack\('([^']+)'", value)
        if tag == 'form':
            self._form = {'method': attrs.get('method', '').lower(), 'action': attrs.get('action', ''), 'hidden': {}, 'user': '', 'pin': ''}
            self.forms.append(self._form)
        elif tag == 'input' and self._form is not None and attrs.get('name') and 'disabled' not in attrs:
            name, kind = attrs['name'], attrs.get('type', 'text').lower()
            if kind == 'password':
                self._form['pin'] = self._form['pin'] or name
            elif kind == 'hidden':
                self._form['hidden'][name] = attrs.get('value', '')
            elif kind == 'text' and name.endswith('$txtPbzZugangsId'):
                self._form['user'] = name

    def handle_endtag(self, tag):
        if tag == 'form':
            self._form = None


class Portal:
    """Eine Anmeldung, eine Sitzung, nur Leseabfragen."""

    def __init__(self, cancelled=lambda: False, session=None, wait=sleep, clock=monotonic):
        self.http = session or requests.Session()
        self.http.headers['User-Agent'] = 'Portman'
        self.cancelled, self.wait, self.clock = cancelled, wait, clock
        self.context = str(uuid4())
        self.base = self.prefix = ''

    def close(self):
        self.http.cookies.clear()
        self.http.close()

    def _send(self, method, url, *, pages=False, **options):
        """Weiterleitungen folgen wir selbst und nur innerhalb des Portals, damit nichts an fremde Adressen geht."""
        for _step in range(12):
            parts = urlsplit(url)
            if parts.scheme != 'https' or parts.netloc != HOST:
                raise BankingError('Das FNZ-Portal leitet auf eine fremde Adresse weiter; der Abruf wurde abgebrochen.')
            if self.cancelled():
                raise Cancelled('Abruf abgebrochen.')
            try:
                response = self.http.request(method, url, timeout=(10, 60), allow_redirects=False, stream=True, **options)
                if response.is_redirect:
                    response.close()
                    if not pages or response.status_code in (307, 308) and method != 'GET':
                        raise BankingError(ENDED)
                    url, method, options = urljoin(url, response.headers['Location']), 'GET', {}
                    continue
                content = bytearray()
                for chunk in response.iter_content(65536):
                    content += chunk
                    if len(content) > MAX_ANSWER:
                        response.close()
                        raise BankingError('Die Antwort des FNZ-Portals ist zu groß.')
            except requests.RequestException:
                raise BankingError('Das FNZ-Portal ist nicht erreichbar oder hat nicht rechtzeitig geantwortet. '
                                   'Keine Aussage über die Zugangsdaten.') from None
            return response, url, bytes(content)
        raise BankingError(CHANGED)

    def _headers(self):
        return {'Accept': '*/*', 'Content-Type': 'application/json', 'X-EOX-Session': self.prefix,
                'X-EOX-CLIENT-VERSION': CLIENT_VERSION, 'X-Context-ID': self.context}

    def _call(self, method, path, body=None):
        response, _url, content = self._send(method, self.base + path, headers=self._headers(),
                                             data=None if body is None else json.dumps(body))
        return response.status_code, response.headers.get('Content-Type', ''), content

    @staticmethod
    def _json(content):
        try:
            value = json.loads(content, parse_float=Decimal)
        except ValueError:
            raise BankingError(CHANGED) from None
        if not isinstance(value, dict):
            raise BankingError(CHANGED)
        return value

    def read(self, method, path, body=None):
        status, kind, content = self._call(method, path, body)
        if status in (401, 403) or kind.startswith('text/html'):
            raise BankingError(ENDED)
        if status != 200:
            raise BankingError(f'Das FNZ-Portal hat eine Abfrage mit HTTP {status} abgelehnt.')
        value = self._json(content)
        if value.get('resourceIsUnavailable') is True:
            raise BankingError('Die Daten der FNZ Bank sind derzeit nicht verfügbar.')
        return value

    def login(self, user, pin, progress):
        _response, url, content = self._send('GET', ENTRY, pages=True)
        page = _LoginPage(content.decode('utf-8', 'replace'))
        form, target = page.form, next((name for name in page.targets if name.endswith('$LOGIN_PBZ')), None)
        if form is None or form['method'] != 'post' or not form['user'] or target is None:
            raise BankingError(CHANGED)
        fields = {**form['hidden'], '__EVENTTARGET': target, '__EVENTARGUMENT': '', form['user']: user, form['pin']: pin}
        try:
            response, reached, content = self._send('POST', urljoin(url, form['action']), pages=True, data=fields,
                                                    headers={'Referer': url, 'Origin': f'https://{HOST}'})
        finally:
            fields.clear()
        path = urlsplit(reached).path
        if response.status_code != 200:
            raise BankingError(f'Das FNZ-Portal hat die Anmeldung mit HTTP {response.status_code} beendet.')
        if '/login' in path or _LoginPage(content.decode('utf-8', 'replace')).form is not None:
            raise BankingError('Die FNZ Bank hat Zugangsnummer oder PIN nicht angenommen. Es erfolgt kein automatischer Neuversuch.')
        self.prefix = path.lstrip('/').split('/')[0]
        path = re.sub(r'(?:/[^/]*\.aspx|/login|/)+$', '', path)
        if not re.fullmatch(r'\([^()/]+\)', self.prefix) or '/EOY/' not in path + '/':
            raise BankingError(CHANGED)
        self.base = f'https://{HOST}{path}/eox/rest/'
        self._approve(progress)

    def _approve(self, progress):
        started = self.read('POST', 'login/startSecurityFactorLogin')
        first = started.get('orderApprovalPayload')
        factors = [item for item in started.get('activeSecurityFactors') or () if _get(item, 'securityFactorType') == 'APP'
                   and _get(item, 'securityFactorStatus') == 'ACTIVATED' and _get(item, 'securityFactorId', 'id')]
        if not isinstance(_get(first, 'orderPayload'), str):
            raise BankingError(CHANGED)
        if not factors:
            raise BankingError('Für den FNZ-Zugang ist kein FNZsecure-Gerät aktiviert; ohne die App ist kein Abruf möglich.')
        factor = max(factors, key=lambda item: str(item.get('activationDate') or ''))
        sent = self.read('POST', 'login/sendSecurityFactorLoginApproval',
                         {'orderApprovalPayload': first, 'securityFactorId': {'id': factor['securityFactorId']['id']}})
        payload = sent['orderApprovalPayload'] if isinstance(_get(sent, 'orderApprovalPayload', 'orderPayload'), str) else first
        progress(f'{BANK}: Bitte jetzt die Anmeldung in der FNZsecure-App freigeben (höchstens {APPROVAL_SECONDS // 60} Minuten) …')
        deadline, pause = self.clock() + APPROVAL_SECONDS, FIRST_WAIT
        while True:
            self._pause(pause)
            if self.clock() >= deadline:
                raise BankingError('Die Freigabe in der FNZsecure-App wurde nicht rechtzeitig erteilt. Bitte den Abruf erneut starten.')
            pause = NEXT_WAIT
            status, _kind, content = self._call('POST', 'login/checkSecurityFactorLoginOneClick', {'orderApprovalPayload': payload})
            if status == 400:      # diese Freigabe ist gerade nicht die aktive: mit der anderen weiterfragen
                payload, first = first, payload
                continue
            if status != 200:
                raise BankingError(f'Das FNZ-Portal hat die Freigabeabfrage mit HTTP {status} abgelehnt.')
            answer = self._json(content)
            if isinstance(_get(answer, 'orderApprovalPayload', 'orderPayload'), str):
                payload = answer['orderApprovalPayload']
            state = answer.get('orderApprovalOneClickCheckResponseType') or answer.get('responseType')
            if state == 'PENDING':
                continue
            if state not in ('SUCCESS', 'ACCEPTED'):
                raise BankingError('Die Freigabe wurde abgelehnt oder ist abgelaufen. Bitte den Abruf erneut starten.')
            token = _text(answer, 'orderApprovalSubmissionResult', 'informationText')
            response, _url, _content = self._send('GET', f'https://{HOST}/{self.prefix}/eo/login?lct={quote(token, safe="")}', pages=True)
            if response.status_code != 200:
                raise BankingError(f'Das FNZ-Portal hat den Abschluss der Anmeldung mit HTTP {response.status_code} beendet.')
            progress(f'{BANK}: Freigabe erhalten, Abruf läuft …')
            return

    def _pause(self, seconds):
        until = self.clock() + seconds
        while (left := until - self.clock()) > 0:
            if self.cancelled():
                raise Cancelled('Abruf abgebrochen.')
            self.wait(min(.5, left))

    def overview(self):
        """Kurz nach der Freigabe lehnt das Portal die erste Abfrage gelegentlich noch ab."""
        for attempt in range(4):
            try:
                value = self.read('GET', 'depot/getDepotOverviewDataForEndCustomer')
                break
            except BankingError as error:
                if str(error) != ENDED or attempt == 3:
                    raise
                self._pause(2)
        if not isinstance(value.get('ownerGroups'), list):
            raise BankingError(CHANGED)
        return value

    def pages(self, path, body, rows_key, total_key):
        rows, seen, total = [], set(), None
        while True:
            answer = self.read('POST', path, {**body, 'pagination': {'page': str(len(seen) // PAGE), 'pageSize': str(PAGE)}})
            found, count = answer.get(rows_key), answer.get(total_key)
            if not isinstance(found, list) or type(count) is not int or not 0 <= count <= MAX_ROWS or total not in (None, count):
                raise BankingError('Die Umsatzliste der FNZ Bank ist unvollständig; keine Übernahme.')
            total = count
            for row in found:
                key = json.dumps(_get(row, 'orderOrTransactionId'), sort_keys=True, default=str)
                if key == 'null' or key in seen:
                    raise BankingError('Die FNZ Bank liefert einen Umsatz ohne Kennung oder doppelt; keine Übernahme.')
                seen.add(key)
                rows.append(row)
            if len(rows) == total:
                return rows
            if len(found) != PAGE or len(rows) > total:
                raise BankingError('Die Umsatzliste der FNZ Bank ist unvollständig; keine Übernahme.')

    def document_list(self, start, end):
        result = {}
        for archived in (False, True):
            index = 0
            while True:
                answer = self.read('POST', 'postbox/getCustomerPostboxForCustomer', {
                    'postboxCategoryAndStateFilter': {'dateFrom': f'{start.isoformat()}T00:00:00', 'dateTo': f'{end.isoformat()}T23:59:59',
                                                      'category': None, 'onlyUnread': False, 'onlyFavoured': False, 'archived': archived},
                    'postboxDepotFilter': None, 'indexFrom': str(index), 'indexTo': str(index + PAGE)})
                found = answer.get('documents')
                if not isinstance(found, list):
                    raise BankingError(CHANGED)
                fresh = {_text(item, 'id'): item for item in found if _text(item, 'id') not in result}
                result.update(fresh)
                index += PAGE
                total = answer.get('totalMessages')
                if not found or (type(total) is int and index >= total) or (type(total) is not int and len(found) < PAGE):
                    break
                if not fresh or index > MAX_ROWS:
                    raise BankingError('Die Dokumentenliste der FNZ Bank ist unvollständig.')
        return list(result.values())

    def document(self, identity):
        base = self.base.split('/EOY/')[0]
        response, _url, content = self._send('GET', f'{base}/p/postkorb.aspx?docId={quote(identity, safe="")}&download=true')
        if response.status_code in (401, 403) or response.headers.get('Content-Type', '').startswith('text/html'):
            raise BankingError(ENDED)
        if response.status_code != 200 or not content.startswith(b'%PDF-') or b'%%EOF' not in content[-4096:]:
            raise BankingError('Ein Dokument der FNZ Bank ist kein vollständiges PDF.')
        return content


def parse_positions(inventory, number, expected):
    """Fondspositionen; dieselbe ISIN in mehreren Unterpositionen wird zusammengezählt. Die Summe muss zur Übersicht passen."""
    if _text(inventory, 'depot', 'externalDepotNumber', 'externalDepotNumber') != number:
        raise BankingError('Der gelieferte Bestand gehört zu einem anderen Depot.')
    rows = inventory.get('investmentDepotInventories')
    if not isinstance(rows, list):
        raise BankingError(CHANGED)
    found, total = {}, Decimal(0)
    for row in rows:
        quantity, value = _number(row.get('pieces')), _euro(row.get('inventory'))
        total += value
        if quantity < 0:
            raise BankingError('Die FNZ Bank meldet eine negative Stückzahl; keine Übernahme.')
        if quantity == 0:
            if value:
                raise BankingError('Die FNZ Bank meldet einen Wert ohne Stückzahl; keine Übernahme.')
            continue
        isin = _text(row, 'fund', 'isin').upper()
        if not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}\d', isin):
            raise BankingError('Eine Depotposition der FNZ Bank hat keine gültige ISIN; keine Übernahme.')
        entry = found.setdefault(isin, [_optional(row, 'fund', 'fundName') or isin, _optional(row, 'fund', 'wkn'), Decimal(0), Decimal(0),
                                        _optional(row, 'currentFundPrice', 'fundPriceDate')[:10] or None])
        entry[2] += quantity
        entry[3] += value
    if not total == expected == _euro(inventory.get('totalInventoryValueAccountCurrency')):
        raise BankingError('Die Depotpositionen der FNZ Bank ergeben nicht den Depotwert der Übersicht; keine Übernahme.')
    return [Position(isin, name, isin=isin, wkn=wkn, quantity=format(quantity, 'f'), value=format(value, 'f'), currency='EUR', quote_date=day)
            for isin, (name, wkn, quantity, value, day) in found.items()]


def parse_cash(rows, account_id, source, today):
    """Gebuchte Umsätze; reine Aufträge ohne Umsatzkennung sind noch keine Buchungen."""
    result, open_orders = [], 0
    for row in rows:
        if _get(row, 'cashAccountId') != account_id:
            raise BankingError('Ein Umsatz der FNZ Bank gehört zu einem anderen Konto; keine Übernahme.')
        identity = _get(row, 'orderOrTransactionId', 'transactionId')
        booked = _date(row, 'bookingDate')
        if identity is None or booked > today:
            open_orders += 1
            continue
        operation = _optional(row, 'transactionType')
        purpose = _optional(row, 'reasonForPayment') or operation
        value_day = _date(row, 'valutaDate') if _get(row, 'valutaDate') else None
        result.append(BankTransaction(source, 'fnz-booking-' + digest(identity), booked.isoformat(), 'BANK_BOOKING',
            format(_euro(row.get('amount')), 'f'), 'EUR', value_date=value_day.isoformat() if value_day else '', purpose=purpose,
            counterparty=_optional(row, 'countersideParticipant', 'accountHolder'),
            counterparty_iban=_optional(row, 'countersideParticipant', 'iban', 'iban'), operation=operation, booking_text=operation,
            raw_text='\n'.join(dict.fromkeys(text for text in (operation, purpose) if text))))
    return sorted(result, key=lambda item: (item.date, item.external_id)), open_orders


def fetch_fnz(user, pin, *, source_root, cancelled=lambda: False, progress=lambda message: None, challenge=None, today=None,
              history_start=None, history_end=None, history_starts=None, fetch_documents=False, portal_factory=Portal):
    """Liefert nur Vorschaudaten. ``challenge`` bleibt ungenutzt: Freigegeben wird in der FNZsecure-App."""
    from .online_jobs import source_key
    today = today or date.today()
    end = history_end or today
    if history_start is not None and not history_start <= end <= today:
        raise BankingError('Bitte einen gültigen Umsatzzeitraum bis spätestens heute wählen.')
    if not user.strip() or not pin.strip():
        raise BankingError('Bitte Zugangsnummer und PIN des FNZ-Portals eingeben.')
    portal = portal_factory(cancelled)
    try:
        progress(f'Verbindung zur {BANK} wird hergestellt …')
        portal.login(user.strip(), pin, progress)
        batches, by_number, unsupported = [], {}, 0
        for group in portal.overview()['ownerGroups']:
            unsupported += sum(1 for key in OTHER_DEPOTS for row in group.get(key) or () if _get(row, 'depotOrCashAccount', 'closedFlag') is not True)
            for key, kind in (('investmentDepots', 'Depot'), ('cashAccounts', 'Konto')):
                if not isinstance(group.get(key), list):
                    raise BankingError(CHANGED)
                for row in group[key]:
                    if _get(row, 'depotOrCashAccount', 'closedFlag') is True:
                        continue
                    number = _text(row, 'depotOrCashAccount', 'externalDepotNumber', 'externalDepotNumber')
                    if number in by_number:      # gemeinsames Konto steht bei jedem Inhaber
                        continue
                    source = f'{BANK} {kind} {number}'
                    batch = ImportBatch(str(Path(source_root) / f'fnz-{kind.lower()}-{digest(number)[:12]}.bank'), '', account_names=[source],
                                        source_sheet=SHEET, source_details={source: OnlineAccountSource(
                                            'position' if kind == 'Depot' else 'cash', '', number, '', None if kind == 'Depot' else 'EUR')})
                    by_number[number] = source
                    batches.append(batch)
                    progress(f'{kind} ••{number[-4:]} wird abgerufen …')
                    try:
                        if row.get('hideInventoryAndProfitAndLossFlag') is True or row.get('inventoryMightBeOutdatedFlag') is True:
                            raise BankingError('Die FNZ Bank kennzeichnet den Bestand als ausgeblendet oder veraltet; keine Übernahme.')
                        total = _euro(row.get('depotInventorySumAccountCurrency'))
                        if kind == 'Depot':
                            identity = _text(row, 'depotOrCashAccount', 'depotOrCashAccountId', 'depotId', 'id')
                            inventory = portal.read('GET', 'depot-inventory/getEndCustomerDepotInventory/depotId/' + quote(identity, safe=''))
                            batch.snapshots.append(Snapshot(source, today.strftime('%Y-%m'), today.isoformat(), SHEET,
                                                            parse_positions(inventory, number, total)))
                            batch.notices.append('Das Datum entspricht dem Abruftag. Käufe, Wiederanlagen und Verkäufe übernimmt Portman aus den '
                                                 'PDF-Belegen, nicht aus der Umsatzliste des Portals.')
                        else:
                            start = (history_starts or {}).get(source_key('fnz', source), history_start)
                            if start is not None:
                                rows = portal.pages('cash-account-transaction/getCashAccountTransactionOverviewForEndCustomer', {
                                    'dateFrom': start.isoformat(), 'dateTo': end.isoformat(), 'showIngoingTransactions': True,
                                    'showOutgoingTransactions': True, 'sortOrder': 'BOOKING_DATE_DESC', 'cashAccountId': number,
                                    'referenceFilter': ''}, 'cashAccountTransactions', 'totalCashAccountTransactions')
                                batch.transactions, waiting = parse_cash(
                                    rows, _get(row, 'depotOrCashAccount', 'depotOrCashAccountId', 'subDepotId'), source, today)
                                batch.history_end = end.isoformat()
                                if waiting:
                                    batch.notices.append(f'{waiting} Aufträge sind noch nicht gebucht und werden nicht übernommen.')
                            batch.balances.append(Balance(today.strftime('%Y-%m'), 'Liquidität', source, format(total, 'f'),
                                                          f'{SHEET} · {today.isoformat()}', 0))
                    except Cancelled:
                        raise
                    except BankingError as error:
                        if str(error) == ENDED:
                            raise
                        batch.snapshots, batch.transactions = [], []
                        batch.errors.append(str(error))
                    batch.file_hash = digest([asdict(item) for item in (*batch.snapshots, *batch.transactions, *batch.balances)])
        if not batches:
            raise BankingError('Die FNZ Bank meldet kein offenes Fondsdepot oder Konto für diesen Zugang.')
        if unsupported:
            batches[0].notices.append(f'{unsupported} weitere FNZ-Depots (Vermögensverwaltung, Aktien oder Edelmetall) werden nicht unterstützt.')
        if fetch_documents and history_start is not None:
            _fetch_documents(portal, batches, by_number, history_start, end, progress)
        return batches
    except BankingError:
        raise
    except Exception:
        # Weder Portalantwort noch Zugangsdaten dürfen in eine Meldung geraten.
        raise BankingError(CHANGED) from None
    finally:
        portal.close()


def _fetch_documents(portal, batches, by_number, start, end, progress):
    """PDF-Belege des Zeitraums; ein fehlerhaftes Dokument hält Bestand und Umsätze nicht auf."""
    owner = {batch.account_names[0]: batch for batch in batches}
    first = batches[0]
    progress(f'{BANK}: Postkorb wird gelesen …')
    try:
        entries = [item for item in portal.document_list(start, end)
                   if _get(item, 'depot', 'externalDepotNumber', 'externalDepotNumber') in by_number
                   and start.isoformat() <= _optional(item, 'receivedDate')[:10] <= end.isoformat()]
        entries.sort(key=lambda item: _optional(item, 'receivedDate'), reverse=True)
        size = failed = loaded = 0
        for item in entries[:MAX_DOCUMENTS]:
            if size > MAX_DOCUMENT_BYTES:
                break
            progress(f'{BANK}: Dokument {loaded + failed + 1} von {min(len(entries), MAX_DOCUMENTS)} wird geladen …')
            try:
                content = portal.document(_text(item, 'id'))
            except Cancelled:
                raise
            except BankingError as error:
                if str(error) == ENDED:
                    raise
                failed += 1
                continue
            size, loaded = size + len(content), loaded + 1
            source = by_number[item['depot']['externalDepotNumber']['externalDepotNumber']]
            title = re.sub(r'[\\/:*?"<>|]+', ' ', _optional(item, 'subject') or _optional(item, 'documentKindText') or 'FNZ Dokument')[:80].strip()
            owner[source].documents.append(BankDocument(source, digest(item['id'])[:24], title, _optional(item, 'receivedDate')[:10],
                                                        base64.b64encode(content).decode('ascii')))
        first.notices.append(f'{loaded} PDF-Belege aus dem Postkorb geladen.')
        if failed:
            first.notices.append(f'{failed} PDF-Belege konnten nicht geladen werden; bitte später erneut abrufen.')
        if len(entries) > loaded + failed:
            first.notices.append(f'{len(entries) - loaded - failed} ältere PDF-Belege wurden ausgelassen; dafür einen kürzeren Zeitraum wählen.')
    except Cancelled:
        raise
    except BankingError as error:
        first.notices.append(f'Postkorb nicht vollständig gelesen: {error}')
