"""Begrenzte Abrufjobs, Abbruch, Fristen und sitzungsgebundene Ergebnisse."""
from copy import deepcopy
from datetime import date, timedelta
import re
from threading import Condition, Thread
from time import monotonic
from uuid import uuid4
import warnings

from portman_v10.application.online_banking import PROVIDERS, OnlineBankingError, credential_fields


DEFAULT_HISTORY_DAYS = 90


class OnlineBankingJobs:
    def __init__(self, *, clock=monotonic, ttl=900, timeout=1800):
        self._condition = Condition()
        self._jobs = {}
        self._active = set()
        self._clock, self.ttl, self.timeout = clock, ttl, timeout
        self._closed = False
        self._maintenance_thread = None

    def start(self, owner, values, *, on_success=None):
        provider = values.get('provider','')
        connections = values.get('_connections') if provider == 'all' else [(provider,values)]
        if not connections:
            raise OnlineBankingError('Keine gespeicherten Bankzugänge vorhanden.')
        normalized = []
        for bank, entry in connections:
            if bank not in PROVIDERS:
                raise OnlineBankingError('Bitte eine unterstützte Bank auswählen.')
            entry = dict(entry)
            if bank == 'comdirect':
                entry['username'] = entry.get('username') or entry.get('comdirect_username','')
                entry['pin'] = entry.get('pin') or entry.get('comdirect_pin','')
            else:
                entry['username'] = entry.get('username') or entry.get('fints_username','')
                entry['pin'] = entry.get('pin') or entry.get('fints_pin','')
            if any(not entry.get(key,'').strip() for key in credential_fields(bank)):
                raise OnlineBankingError('Bitte alle Zugangsdaten für die ausgewählte Bank eingeben.')
            normalized.append((bank,entry))
        automatic = values.get('history_auto') in ('1',True)
        if automatic:
            # V10-353: Startdatum je Bankkonto; Konten ohne Plan erhalten den Standardzeitraum.
            values = {**values,'history_start':(date.today()-timedelta(days=DEFAULT_HISTORY_DAYS)).isoformat(),'history_end':''}
        starts = dict(values.get('_history_starts') or {}) if automatic else {}
        try:
            start = date.fromisoformat(values['history_start']) if values.get('history_start') else None
            end = date.fromisoformat(values['history_end']) if values.get('history_end') else date.today()
        except ValueError:
            raise OnlineBankingError('Bitte einen gültigen Umsatzzeitraum auswählen.') from None
        if end > date.today() or (start and (start > end or start < end-timedelta(days=3660))):
            raise OnlineBankingError('Ungültiger Zeitraum; höchstens zehn Jahre bis heute sind erlaubt.')
        with self._condition:
            self._prune()
            if self._closed or len(self._active) >= 4:
                raise OnlineBankingError('Alle Abrufplätze sind belegt. Bitte laufende Abfragen beenden.')
            if any(self._jobs[key]['owner'] == owner for key in self._active):
                raise OnlineBankingError('In dieser Sitzung läuft bereits ein Abruf.')
            identity = uuid4().hex
            self._jobs[identity] = dict(owner=owner,state='running',progress='Abruf wird vorbereitet …',challenge=None,
                result=None,batches=[],error=None,started=self._clock(),finished=None,tan=None,cancelled=False,import_job=None)
            self._active.add(identity)
            if self._maintenance_thread is None or not self._maintenance_thread.is_alive():
                self._maintenance_thread = Thread(target=self._maintain,daemon=True,name='portman-online-fristen')
                self._maintenance_thread.start()
        Thread(target=self._run,args=(identity,normalized,start,end,values.get('fetch_documents') in ('1',True),on_success,starts),
               daemon=True,name='portman-onlineabruf').start()
        return identity

    def _prune(self):
        now = self._clock()
        for identity, job in tuple(self._jobs.items()):
            if identity in self._active and now-job['started'] >= self.timeout:
                job['cancelled'] = True
                job['challenge'],job['tan'] = None,''
                job['progress'] = 'Zeitlimit erreicht; laufende Bankantwort wird beendet …'
                self._condition.notify_all()
            elif identity not in self._active and job['finished'] is not None and now-job['finished'] >= self.ttl:
                job['batches'].clear()
                job['result'] = None
                self._jobs.pop(identity,None)

    def _maintain(self):
        with self._condition:
            while not self._closed:
                self._prune()
                self._condition.wait(min(5,max(.02,self.ttl),max(.02,self.timeout)))

    def close(self):
        with self._condition:
            self._closed = True
            for job in self._jobs.values():
                job.update(cancelled=True,tan='',result=None,batches=[])
            self._condition.notify_all()

    def _owned(self, owner, identity):
        self._prune()
        job = self._jobs.get(identity)
        if job is None or job['owner'] != owner:
            raise OnlineBankingError('Der Online-Abruf ist abgelaufen oder gehört nicht zu dieser Sitzung.')
        return job

    def status(self, owner, identity, *, page=1, query='', limit=100):
        with self._condition:
            job = self._owned(owner,identity)
            result = {key:job[key] for key in ('state','progress','challenge','error')}
            data = job['result']
            result['result'] = None
            if data is not None:
                limit = min(250,max(1,int(limit)))
                search = (query or '').strip().casefold()[:200]
                rows = data['transactions']
                filtered = [row for row in rows if search in ' '.join(str(v) for v in row.values()).casefold()] if search else rows
                pages = max(1,(len(filtered)+limit-1)//limit)
                page = min(pages,max(1,int(page)))
                result['result'] = {**data,'transactions':filtered[(page-1)*limit:page*limit],
                    'transaction_count':len(rows),'filtered_count':len(filtered),'page':page,'pages':pages,'query':search}
            result['import_job'] = job['import_job']
            return deepcopy(result)

    def batches(self, owner, identity):
        with self._condition:
            job = self._owned(owner,identity)
            if job['state'] != 'completed':
                raise OnlineBankingError('Nur abgeschlossene Abrufe können in eine Vorschau übernommen werden.')
            return deepcopy(job['batches'])

    def submit_tan(self, owner, identity, tan):
        if not re.fullmatch(r'[A-Za-z0-9]{4,12}',tan or ''):
            raise OnlineBankingError('Bitte die TAN so eingeben, wie sie von der Bank vorgegeben wurde.')
        with self._condition:
            job = self._owned(owner,identity)
            if job['state'] != 'running' or not job['challenge'] or job['tan'] is not None:
                raise OnlineBankingError('Für diesen Abruf wird gerade keine TAN erwartet.')
            job.update(tan=tan,challenge=None)
            self._condition.notify_all()

    def cancel(self, owner, identity):
        with self._condition:
            job = self._owned(owner,identity)
            if job['state'] == 'running':
                job.update(cancelled=True,tan='',challenge=None,progress='Abbruch angefordert …')
                self._condition.notify_all()

    def _run(self, identity, connections, start, end, documents, on_success=None, starts=None):
        from .online_banking import _display_batches
        with self._condition:
            job = self._jobs[identity]
        def cancelled():
            with self._condition:
                return job['cancelled'] or self._closed or self._clock()-job['started'] >= self.timeout
        def progress(message):
            with self._condition:
                job['progress'] = str(message)[:240]
        def challenge(message):
            with self._condition:
                if cancelled():
                    raise OnlineBankingError('Online-Abruf abgebrochen.')
                if isinstance(message,dict):
                    message = 'comdirect: Bitte die TAN für die Sitzungsfreigabe eingeben.'
                job.update(challenge=str(message or 'Bitte TAN eingeben.')[:240],tan=None)
                deadline = self._clock()+180
                while job['tan'] is None and not cancelled():
                    remaining = min(deadline-self._clock(),self.timeout-(self._clock()-job['started']))
                    if remaining <= 0:
                        raise OnlineBankingError('Die TAN-Freigabe ist abgelaufen.')
                    self._condition.wait(remaining)
                tan = job['tan']
                job.update(tan=None,challenge=None)
                if cancelled() or not tan:
                    raise OnlineBankingError('Online-Abruf abgebrochen.')
                return tan
        entries, errors = [], []
        try:
            for provider, values in connections:
                if cancelled():
                    raise OnlineBankingError('Online-Abruf abgebrochen.')
                progress(PROVIDERS[provider]+': Verbindung wird hergestellt …')
                try:
                    from fints.parser import FinTSParserWarning
                    with warnings.catch_warnings(record=True) as caught:
                        warnings.simplefilter('always',FinTSParserWarning)
                        batches = fetch_provider(provider,values,cancelled,progress,challenge,start,end,documents,**({'starts':starts} if starts else {}))
                    if caught:
                        for batch in batches:
                            batch.warnings.append('FinTS-Antwort mit Parserwarnung; Vollständigkeit bitte prüfen.')
                    if on_success is not None and not cancelled() and any(not batch.errors for batch in batches):
                        try:
                            on_success(provider, values)
                        except OnlineBankingError as error:
                            for batch in batches:
                                batch.notices.append(str(error))
                    entries.extend((provider,batch) for batch in batches)
                except Exception as error:
                    if cancelled() or len(connections) == 1:
                        raise
                    from .online_ing_banking import BankingError
                    message = str(error) if isinstance(error,(BankingError,OnlineBankingError)) else 'Abruf konnte nicht sicher verarbeitet werden.'
                    errors.append(PROVIDERS[provider]+': '+message)
            if cancelled():
                raise OnlineBankingError('Online-Abruf abgebrochen.')
            if not entries and errors:
                raise OnlineBankingError('Keine Bank konnte erfolgreich abgefragt werden. '+ ' | '.join(errors))
            result = _display_batches([batch for _,batch in entries])
            result['errors'].extend(errors)
            result['documents'] = []
            result['sources'] = []
            seen = {}
            identities = {}
            for provider,batch in entries:
                for source in batch.account_names:
                    key = source_key(provider,source)
                    if key not in seen:
                        seen[key] = {'key':key,'name':source,'provider':provider}
                        result['sources'].append(seen[key])
                    details = batch.source_details.get(source)
                    if details is not None:
                        from dataclasses import asdict
                        previous = identities.get(key)
                        if previous is not None and previous != details:
                            seen[key]["identity_conflict"] = True
                        else:
                            identities[key] = details
                            seen[key].update(asdict(details))
                    elif "kind" not in seen[key]:
                        if any(row.account == source for row in batch.snapshots):
                            seen[key]["kind"] = "position"
                        elif any(row.account == source for row in (*batch.balances, *batch.transactions)):
                            seen[key].update(kind="cash", currency="EUR")
                for balance in batch.balances:
                    day = re.search(r'\d{4}-\d{2}-\d{2}',balance.sheet)
                    key = source_key(provider,balance.account)
                    if day and key in seen:
                        seen[key].update(bank_balance=balance.value,balance_date=day.group())
                for document in batch.documents:
                    result['documents'].append({'id':source_key(provider,document.external_id+document.account),
                        'title':document.title,'date':document.date,'account':document.account})
            with self._condition:
                if cancelled():
                    raise OnlineBankingError('Online-Abruf abgebrochen.')
                job.update(result=result,batches=entries,state='completed',
                    progress=f"Abruf abgeschlossen: {len(result['accounts'])} Konten/Depots, {len(result['transactions'])} Buchungen. Noch nicht gespeichert.")
        except Exception as error:
            from .online_ing_banking import BankingError
            message = str(error) if isinstance(error,(BankingError,OnlineBankingError)) else 'Online-Abruf fehlgeschlagen; technische Verarbeitung prüfen.'
            with self._condition:
                job.update(error=message[:500],state='cancelled' if cancelled() else 'failed',progress='Abruf beendet.',result=None,batches=[])
        finally:
            for _,values in connections:
                values.clear()
            with self._condition:
                job.update(challenge=None,tan=None,finished=self._clock())
                self._active.discard(identity)
                self._condition.notify_all()


def source_key(provider, source):
    from hashlib import sha256
    return sha256((provider+'\0'+source).encode('utf-8')).hexdigest()


def fetch_provider(provider, values, cancelled, progress, challenge, start, end, documents, starts=None):
    from tempfile import gettempdir
    options = dict(source_root=gettempdir(),cancelled=cancelled,progress=progress,challenge=challenge,
                   history_start=start,history_end=end,history_starts=starts)
    if provider == 'comdirect':
        from .online_comdirect_banking import fetch_comdirect
        return fetch_comdirect(values['username'],values['pin'],values['client_id'],values['client_secret'],fetch_documents=documents,
                               known_documents=frozenset(values.get('_known_documents') or ()),**options)
    if provider == 'fnz':
        from .online_fnz_banking import fetch_fnz
        return fetch_fnz(values['username'],values['pin'],fetch_documents=documents,**options)
    if provider == 'milesandmore':
        from .online_milesandmore_banking import fetch_milesandmore
        return fetch_milesandmore(values['username'],values['pin'],values['product_id'],values['tan_medium'],**options)
    if provider == 'ing':
        from .online_ing_banking import fetch_ing as fetch
    elif provider == 'baader':
        from .online_baader_banking import fetch_baader as fetch
    elif provider == 'renault':
        from .online_renault_banking import fetch_renault as fetch
    else:
        raise OnlineBankingError('Bitte eine unterstützte Bank auswählen.')
    return fetch(values['username'],values['pin'],values['product_id'],fetch_documents=documents and provider=='ing',**options)
