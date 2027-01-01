"""Online-Anbindung ausschließlich mit synthetischen Antworten und ohne Banknetzwerk."""
from datetime import date, timedelta
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from portman_v10.application.contracts import AccountInput, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback, ImportDocumentResult, ImportStart, OpeningBalanceInput, RollbackSelection, Search
from portman_v10.domain.values import ExactValue
from portman_v10.application.online_banking import PROVIDERS, OnlineBankingError
from portman_v10.infrastructure.online_jobs import OnlineBankingJobs, source_key
from portman_v10.infrastructure.online_banking_models import Balance, ImportBatch, BankTransaction, Snapshot, Position, BankDocument
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.windows_credentials import WindowsBankCredentialStore

VALUES = dict(provider='ing',fints_username='synthetic-user',fints_pin='synthetic-pin',product_id='synthetic-product',history_start='2026-01-01')


def batch(count=1):
    return ImportBatch('synthetic.bank','synthetic',source_sheet='Online ING',account_names=['ING Konto Test'],
        transactions=[BankTransaction('ING Konto Test',f'synthetic-{i}','2026-01-02','BANK_BOOKING',str(i+1),
            bank_reference=f'reference-{i}',purpose=f'Testbuchung {i}') for i in range(count)])


def finished(jobs, identity):
    deadline=monotonic()+3
    with jobs._condition:
        while identity in jobs._active and monotonic() < deadline:
            jobs._condition.wait(.02)
    return jobs.status('owner',identity)


class JobTests(unittest.TestCase):
    def setUp(self):
        self.jobs=OnlineBankingJobs()
        self.addCleanup(self.jobs.close)

    def test_pagination_and_search_reach_all_350_rows(self):
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',return_value=[batch(350)]):
            identity=self.jobs.start('owner',VALUES)
            first=finished(self.jobs,identity)['result']
        self.assertEqual((first['transaction_count'],len(first['transactions']),first['pages']),(350,100,4))
        last=self.jobs.status('owner',identity,page=4)['result']
        self.assertEqual(len(last['transactions']),50)
        found=self.jobs.status('owner',identity,query='Testbuchung 349')['result']
        self.assertEqual(found['filtered_count'],1)
        with self.assertRaises(OnlineBankingError):
            self.jobs.status('other',identity)

    def test_abbruch_reaches_adapter_and_blocks_result(self):
        entered=Event()
        def fake(provider,values,cancelled,*args):
            entered.set()
            deadline=monotonic()+2
            while not cancelled() and monotonic()<deadline:
                entered.wait(.01)
            self.assertTrue(cancelled())
            return [batch()]
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',side_effect=fake):
            identity=self.jobs.start('owner',VALUES)
            self.assertTrue(entered.wait(1))
            with self.assertRaises(OnlineBankingError):
                self.jobs.start('owner',VALUES)
            self.jobs.cancel('owner',identity)
            status=finished(self.jobs,identity)
        self.assertEqual(status['state'],'cancelled')
        self.assertIsNone(status['result'])

    def test_cleanup_without_new_request_and_deadline(self):
        self.jobs.close()
        self.jobs=OnlineBankingJobs(ttl=.2,timeout=.2)
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',return_value=[batch()]):
            identity=self.jobs.start('owner',VALUES)
            self.assertEqual(finished(self.jobs,identity)['state'],'completed')
            deadline=monotonic()+1
            with self.jobs._condition:
                while identity in self.jobs._jobs and monotonic()<deadline:
                    self.jobs._condition.wait(.02)
            self.assertNotIn(identity,self.jobs._jobs)
        entered=Event()
        def blocking(provider,values,cancelled,*args):
            entered.set()
            deadline=monotonic()+1
            while not cancelled() and monotonic()<deadline:
                Event().wait(.01)
            self.assertTrue(cancelled())
            return []
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',side_effect=blocking):
            identity=self.jobs.start('owner',VALUES)
            self.assertTrue(entered.wait(1))
            self.assertEqual(finished(self.jobs,identity)['state'],'cancelled')
        self.jobs.close()

    def test_shared_sync_continues_after_one_failed_bank(self):
        def fake(provider,*args):
            if provider=='ing':
                raise OnlineBankingError('Synthetischer Bankfehler')
            return [batch()]
        values={**VALUES,'provider':'all','_connections':[
            ('ing',dict(username='u',pin='p',product_id='id')),('renault',dict(username='u',pin='p',product_id='id'))]}
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',side_effect=fake) as fetch:
            identity=self.jobs.start('owner',values)
            result=finished(self.jobs,identity)
        self.assertEqual(result['state'],'completed')
        self.assertEqual(fetch.call_count,2)
        self.assertIn('ING',result['result']['errors'][0])

    def test_all_provider_callbacks_and_ing_document_option_are_forwarded(self):
        from portman_v10.infrastructure.online_jobs import fetch_provider
        for provider,module,function in [('ing','online_ing_banking','fetch_ing'),('baader','online_baader_banking','fetch_baader'),
                ('comdirect','online_comdirect_banking','fetch_comdirect'),('renault','online_renault_banking','fetch_renault')]:
            with self.subTest(provider=provider),patch('portman_v10.infrastructure.'+module+'.'+function,return_value=[]) as fetch:
                cancelled=lambda:False
                fetch_provider(provider,dict(username='u',pin='p',product_id='id',client_id='id',client_secret='secret'),
                    cancelled,lambda x:None,lambda x:'123456',None,date.today(),True)
                self.assertIs(fetch.call_args.kwargs['cancelled'],cancelled)
                self.assertEqual(fetch.call_args.kwargs['fetch_documents'],provider in {'ing','comdirect'})

    def test_credentials_are_scoped_by_profile_and_do_not_read_windows_for_comparison(self):
        one=WindowsBankCredentialStore(Path('synthetic-profile-one'))
        two=WindowsBankCredentialStore(Path('synthetic-profile-two'))
        self.assertNotEqual(one._provider('ing')[0],two._provider('ing')[0])
        self.assertIn('renault',one.PROVIDERS)

    def test_manual_tan_completion_and_foreign_session_rejection(self):
        entered=Event()
        def fake(provider,values,cancelled,progress,challenge,*args):
            entered.set()
            self.assertEqual(challenge('Synthetische TAN-Freigabe'),'123456')
            return [batch()]
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',side_effect=fake):
            identity=self.jobs.start('owner',VALUES)
            self.assertTrue(entered.wait(1))
            with self.jobs._condition:
                deadline=monotonic()+1
                while self.jobs._jobs[identity]['challenge'] is None and monotonic()<deadline:
                    self.jobs._condition.wait(.01)
            with self.assertRaises(OnlineBankingError):
                self.jobs.submit_tan('other',identity,'123456')
            self.jobs.submit_tan('owner',identity,'123456')
            self.assertEqual(finished(self.jobs,identity)['state'],'completed')
        self.assertIsNone(self.jobs._jobs[identity]['tan'])

    def test_cache_expires_without_a_followup_read(self):
        from portman_v10.infrastructure.online_comdirect_cache import MemoryCache
        cache=MemoryCache(ttl=.03)
        self.addCleanup(cache.clear)
        cache.put('synthetic',['synthetic-bank-response'])
        deadline=monotonic()+1
        while cache.entries and monotonic()<deadline:
            Event().wait(.01)
        self.assertEqual(cache.entries,{})

    def test_all_failed_banks_report_failed_instead_of_completed(self):
        values={**VALUES,'provider':'all','_connections':[
            ('ing',dict(username='u',pin='p',product_id='id')),('renault',dict(username='u',pin='p',product_id='id'))]}
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',side_effect=OnlineBankingError('Synthetischer Fehler')):
            identity=self.jobs.start('owner',values)
            self.assertEqual(finished(self.jobs,identity)['state'],'failed')

    def test_v09_credential_mapping_uses_legacy_scope_without_reading_credentials(self):
        store=WindowsBankCredentialStore(Path('synthetic-v10-profile'))
        for provider,bank in [('ing','ING'),('baader','Baader'),('renault','Renault'),('comdirect','comdirect')]:
            with self.subTest(provider=provider),TemporaryDirectory() as directory,patch.object(store,'_load_target',return_value={'user':'synthetic-u','pin':'synthetic-p','product_id':'id'}) as read:
                values=store.load_v09(provider,directory)
            self.assertEqual(values['username'],'synthetic-u')
            self.assertTrue(read.call_args.args[0].startswith('Portman/'+bank+'/'))
            self.assertEqual(read.call_args.args[1],('user','pin','client_id','client_secret') if provider=='comdirect' else ('user','pin','product_id'))


class AdapterTests(unittest.TestCase):
    def test_all_fints_adapters_return_balance_without_dto_error_or_real_connection(self):
        from fints.client import FinTSOperations as Op
        from fints.models import SEPAAccount
        from mt940.models import Balance
        from portman_v10.infrastructure.online_ing_banking import fetch_ing
        from portman_v10.infrastructure.online_baader_banking import fetch_baader
        from portman_v10.infrastructure.online_renault_banking import fetch_renault
        class Fake:
            init_tan_response=None
            pin='synthetic-pin'
            connection=NS(session=NS(close=Mock()))
            def __enter__(self):
                return self
            def __exit__(self,*args):
                pass
            def get_sepa_accounts(self):
                return [SEPAAccount('DETEST',None,'0000000001','','50010517')]
            def get_information(self):
                return {'accounts':[{'account_number':'0000000001','supported_operations':{Op.GET_BALANCE:True}}]}
            def get_balance(self,account):
                return Balance('C','12.34',date(2026,1,2),currency='EUR')
        for fetch in (fetch_ing,fetch_baader,fetch_renault):
            with self.subTest(adapter=fetch.__name__):
                fake=Fake()
                result=fetch('u','synthetic-pin','product',source_root='synthetic',client_factory=lambda *args:fake)
                self.assertEqual(result[0].balances[0].value,'12.34')
                self.assertTrue(result[0].source_sheet)
                self.assertIsNone(fake.pin)

    def test_login_failure_names_the_real_cause_instead_of_the_library_wrapper(self):
        import socket
        from requests.exceptions import ConnectionError, ConnectTimeout, SSLError
        from urllib3.exceptions import MaxRetryError, NameResolutionError
        from portman_v10.infrastructure.online_ing_banking import BankingError, Cancelled, fetch_ing
        unresolved=ConnectionError(MaxRetryError(None,'/',NameResolutionError('bank.invalid',None,socket.gaierror(-3,'x'))))
        cases=((unresolved,'nicht aufgelöst werden (DNS)'),(ConnectionError('synthetic'),'konnte nicht hergestellt werden'),
               (ConnectTimeout(),'Zeitüberschreitung'),(SSLError(),'Zertifikatsfehler'),
               (NS(status_code=503,content=b''),'HTTP 503'),(NS(status_code=200,content=b'PGh0bWw+'),'Phase: FinTS-Anmeldung'))
        for outcome,expected in cases:
            with self.subTest(expected=expected), patch('requests.Session.post',side_effect=[outcome]) as post:
                with self.assertRaises(BankingError) as caught:
                    fetch_ing('synthetic-user','12345','product',source_root='synthetic')
                self.assertIn(expected,str(caught.exception))
                self.assertNotIn('FinTSDialogInitError',str(caught.exception))
                self.assertNotIn('synthetic-user',str(caught.exception))
                self.assertEqual(post.call_count,1)
        with patch('requests.Session.post') as post, self.assertRaises(Cancelled):
            fetch_ing('synthetic-user','12345','product',source_root='synthetic',cancelled=lambda:True)
        post.assert_not_called()

    def test_comdirect_fetch_returns_balance_and_empty_confirmed_depot(self):
        from portman_v10.infrastructure.online_comdirect_banking import fetch_comdirect
        class Fake:
            def __init__(self,*args):
                pass
            def login(self,*args):
                pass
            def check(self):
                pass
            def close(self):
                pass
            def collection(self,path,**options):
                if path.endswith('/balances'):
                    return [{'accountId':'synthetic-account','account':{'iban':'DETEST'},'balance':{'value':'12.34','unit':'EUR'}}]
                if path.endswith('/depots'):
                    return [{'depotId':'synthetic-depot','depotDisplayId':'0000000002'}]
                return []
        result=fetch_comdirect('u','pin','id','secret',source_root='synthetic',client_factory=Fake,cache=None)
        self.assertEqual(result[0].balances[0].value,'12.34')
        self.assertEqual(result[1].snapshots[0].positions,[])
        self.assertFalse(any(value.errors for value in result))


class ComdirectDocumentTests(unittest.TestCase):
    """V10-479: PDF-Belege aus der comdirect-PostBox (synthetische Antworten)."""
    PDF=b'%PDF-1.4\nsynthetic\n%%EOF'

    def fetch(self,rows,contents=None,failure=None,**options):
        from types import SimpleNamespace
        from portman_v10.infrastructure.online_comdirect_banking import DOCUMENTS, fetch_comdirect
        from portman_v10.infrastructure.online_ing_banking import BankingError
        self.requested=[]
        test=self
        class Fake:
            def __init__(self,*args):
                pass
            def login(self,*args):
                pass
            def check(self):
                pass
            def close(self):
                pass
            def request(self,method,path,headers=None):
                test.assertEqual((method,headers),('GET',{'Accept':'application/pdf'}))
                key=path.removeprefix('/api/messages/v2/documents/')
                test.requested.append(key)
                if key=='fehlt':
                    raise BankingError('synthetisch')
                return SimpleNamespace(content=(contents or {}).get(key,test.PDF))
            def collection(self,path,**_options):
                if path.endswith('/balances'):
                    return [{'accountId':'A','account':{'iban':'DETEST'},'balance':{'value':'1','unit':'EUR'}}]
                if path.endswith('/depots'):
                    return [{'depotId':'D','depotDisplayId':'0000000002'}]
                if path==DOCUMENTS:
                    if failure:
                        raise failure
                    return rows
                return []
        return fetch_comdirect('u','pin','id','secret',source_root='synthetic',client_factory=Fake,cache=options.pop('cache',None),today=date(2026,6,30),
            **{'history_start':date(2026,6,1),'fetch_documents':True,**options})

    @staticmethod
    def row(key,day='2026-06-10',**values):
        return {'documentId':key,'name':f'Beleg/{key}\n','dateCreation':day,'mimeType':'application/pdf','advertisement':False,**values}

    def test_only_pdf_receipts_of_the_period_are_loaded_newest_first(self):
        result=self.fetch([self.row('a'),self.row('b','2026-06-20'),self.row('alt','2026-05-31'),self.row('werbung',advertisement=True),
            self.row('html',mimeType='text/html'),self.row('fehlt'),self.row('kaputt')],{'kaputt':b'<html>'})
        self.assertEqual(self.requested,['b','a','fehlt','kaputt'])
        self.assertEqual([(value.title,value.date,value.whole_customer) for value in result[0].documents],
            [('Beleg b','2026-06-20',True),('Beleg a','2026-06-10',True)])
        self.assertFalse(any(value.errors for value in result),'fehlende PDFs halten die Buchungen nicht auf')
        self.assertTrue(any(value.startswith('2 PDF-Belege konnten nicht') for value in result[0].notices))

    def test_documents_follow_the_earliest_account_start_and_need_the_option(self):
        rows=[self.row('alt','2026-05-20')]
        self.fetch(rows,history_starts={source_key('comdirect','comdirect Konto DETEST'):date(2026,5,15)})
        self.assertEqual(self.requested,['alt'])
        self.fetch(rows,fetch_documents=False,history_start=date(2026,5,1))
        self.assertEqual(self.requested,[])
        self.fetch(rows,history_start=None)
        self.assertEqual(self.requested,[])

    def test_rolled_back_document_is_loaded_again_despite_the_cache(self):
        from portman_v10.infrastructure.online_comdirect_cache import MemoryCache
        cache=MemoryCache(ttl=60)
        self.addCleanup(cache.clear)
        rows=[self.row('a'),self.row('b')]
        known=frozenset({self.fetch([self.row('a')])[0].documents[0].external_id})
        self.assertEqual(len(self.fetch(rows,cache=cache,known_documents=known)[0].documents),1)
        self.assertEqual(len(self.fetch(rows,cache=cache)[0].documents),2,'V10-483: nach der Rücknahme gilt der Beleg nicht mehr als bekannt')

    def test_committed_document_keeps_the_cached_fetch(self):
        from portman_v10.infrastructure.online_comdirect_cache import MemoryCache
        cache=MemoryCache(ttl=60)
        self.addCleanup(cache.clear)
        rows=[self.row('a'),self.row('b')]
        document=self.fetch(rows,cache=cache)[0].documents[0].external_id
        self.requested.clear()
        again=self.fetch(rows,cache=cache,known_documents=frozenset({document}))
        self.assertTrue(any('Zwischenspeicher' in value for value in again[0].notices),'V10-492: eine Übernahme verwirft den Abruf nicht')
        self.assertEqual(self.requested,[])

    def test_limit_and_unreadable_postbox_keep_the_other_data(self):
        from portman_v10.infrastructure.online_ing_banking import BankingError
        result=self.fetch([self.row(str(number)) for number in range(45)])
        self.assertEqual(len(result[0].documents),40)
        self.assertTrue(any(value.startswith('5 ältere PDF-Belege') for value in result[0].notices))
        known=frozenset(value.external_id for value in result[0].documents)
        result=self.fetch([self.row(str(number)) for number in range(45)],known_documents=known)
        self.assertEqual((len(result[0].documents),len(self.requested)),(5,5),'V10-481: übernommene Belege werden nicht erneut geladen')
        self.assertTrue(any(value.startswith('40 bereits übernommene') for value in result[0].notices))
        result=self.fetch([],failure=BankingError('nicht freigegeben'))
        self.assertEqual(result[0].balances[0].value,'1')
        self.assertFalse(any(value.errors for value in result))


class ComdirectDocumentRetryTests(ComdirectDocumentTests):
    """V10-481: abgelaufene Sitzung und erneuter Versuch."""
    def test_expired_session_stops_and_a_retry_asks_the_bank_again(self):
        from portman_v10.infrastructure.online_comdirect_banking import FETCH_CACHE
        cache=type(FETCH_CACHE)()
        rows=[self.row('a','2026-06-30'),*(self.row('fehlt') for _ in range(20))]
        result=self.fetch(rows,cache=cache)
        self.assertEqual(self.requested,['a','fehlt','fehlt','fehlt'])
        self.assertTrue(any('nach drei Fehlern' in value and '20 PDF-Belege fehlen' in value for value in result[0].notices))
        self.fetch([self.row('a')],cache=cache)
        self.assertEqual(self.requested,['a'],'unvollständiger Abruf bleibt nicht im Zwischenspeicher')
        self.fetch([self.row('a')],cache=cache)
        self.assertEqual(self.requested,[],'vollständiger Abruf schon')


class HistoryStartTests(unittest.TestCase):
    """V10-353: Startdatum je Bankkonto."""
    def test_automatic_start_ignores_form_dates_and_passes_plan(self):
        jobs=OnlineBankingJobs()
        self.addCleanup(jobs.close)
        plan={source_key('ing','ING Konto Test'):date(2026,1,5)}
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',return_value=[batch()]) as fetch:
            finished(jobs,jobs.start('owner',{**VALUES,'history_auto':'1','history_end':'2020-01-01','_history_starts':plan}))
            self.assertEqual(fetch.call_args.args[5:7],(date.today()-timedelta(days=90),date.today()))
            self.assertEqual(fetch.call_args.kwargs,{'starts':plan})
            finished(jobs,jobs.start('owner',{**VALUES,'_history_starts':plan}))
            self.assertEqual(fetch.call_args.args[5],date(2026,1,1))
            self.assertEqual(fetch.call_args.kwargs,{})

    def test_comdirect_requests_each_account_from_its_own_start(self):
        from portman_v10.infrastructure.online_comdirect_banking import fetch_comdirect
        requested={}
        class Fake:
            def __init__(self,*args):
                pass
            def login(self,*args):
                pass
            def check(self):
                pass
            def close(self):
                pass
            def collection(self,path,**options):
                if path.endswith('/balances'):
                    return [{'accountId':name,'account':{'iban':'DETEST'+name},'balance':{'value':'1','unit':'EUR'}} for name in ('A','B')]
                if path.endswith('/transactions'):
                    requested[path.split('/')[-2]]=options['params']['min-bookingDate']
                return []
        fetch_comdirect('u','pin','id','secret',source_root='synthetic',client_factory=Fake,cache=None,today=date(2026,6,30),
            history_start=date(2026,4,1),history_starts={source_key('comdirect','comdirect Konto DETESTA'):date(2025,12,30)})
        self.assertEqual(requested,{'A':'2025-12-30','B':'2026-04-01'})

    def test_ing_requests_each_account_from_its_own_start(self):
        from types import SimpleNamespace
        from fints.client import FinTSOperations as Op
        from fints.models import SEPAAccount
        from mt940.models import Balance
        from portman_v10.infrastructure.online_ing_banking import fetch_ing
        requested={}
        class Fake:
            init_tan_response=None
            pin='synthetic-pin'
            connection=SimpleNamespace(session=SimpleNamespace(close=lambda:None))
            def __enter__(self):
                return self
            def __exit__(self,*args):
                pass
            def get_sepa_accounts(self):
                return [SEPAAccount('DETEST',None,number,'','50010517') for number in ('0000000001','0000000002')]
            def get_information(self):
                return {'accounts':[{'account_number':number,'supported_operations':{Op.GET_BALANCE:True,Op.GET_TRANSACTIONS:True}}
                                    for number in ('0000000001','0000000002')]}
            def get_balance(self,account):
                return Balance('C','1',date(2026,6,1),currency='EUR')
            def get_transactions(self,account,start_date=None,end_date=None,include_pending=False):
                requested[account.accountnumber]=start_date
                return []
        fetch_ing('u','synthetic-pin','product',source_root='synthetic',client_factory=lambda *args:Fake(),today=date(2026,6,30),
            history_start=date(2026,4,1),history_starts={source_key('ing','ING Konto 0000000001'):date(2025,12,30)})
        self.assertEqual(requested,{'0000000001':date(2025,12,30),'0000000002':date(2026,4,1)})


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        def link(source,target):
            with Path(target).open('xb') as stream:
                stream.write(Path(source).read_bytes())
        linked=patch('portman_v10.infrastructure.document_storage.os.link',side_effect=link)
        linked.start()
        self.addCleanup(linked.stop)
        root=Path(self.temp.name)
        self.store=SQLiteStore(root/'v10.sqlite')
        self.workflow=ImportWorkflow(self.store,root)
        self.addCleanup(self.workflow.close)
        self.account=self.workflow.save_account(AccountInput('Testkonto','cash','checking','ING','EUR'))

    def preview(self, value, expected_state='needs_review'):
        jobs,_=self.workflow._online_runtime()
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',return_value=[value]):
            identity=jobs.start('owner',VALUES)
            self.assertEqual(finished(jobs,identity)['state'],'completed')
        job=self.workflow.start_online_import('owner',identity,{source_key('ing',value.account_names[0]):self.account.account_id})
        self.assertEqual(self.workflow.start_online_import('owner',identity,{}).job_id,job.job_id)
        self.workflow.wait(job.job_id,5)
        self.assertEqual(self.workflow.get_job(job.job_id).state,expected_state)
        return job,self.workflow.get_import_preview(job.import_id)

    def test_native_preview_commit_duplicate_and_rollback(self):
        job,preview=self.preview(batch())
        self.assertEqual(len(self.workflow.search_transactions(Search()).items),0)
        report=self.workflow.commit_import(CommitImport(job.import_id,preview.revision,'synthetic-commit'))
        self.assertEqual(len(report.created_event_ids),1)
        second,preview=self.preview(batch())
        result=self.workflow.commit_import(CommitImport(second.import_id,preview.revision,'synthetic-repeat'))
        self.assertEqual(result.created_event_ids,())
        self.assertEqual(len(self.workflow.search_transactions(Search()).items),1)
        plan=self.workflow.preview_rollback(RollbackSelection((second.import_id,job.import_id)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id,plan.revision,'synthetic-undo'))
        self.assertEqual(len(self.workflow.search_transactions(Search()).items),0)

    def fetched(self, balance, count=1):
        """Abruf mit Banksaldo zum heutigen Tag; Umsätze vom 02.01.2026."""
        value=batch(count)
        value.balances=[Balance(date.today().strftime('%Y-%m'),'Liquidität','ING Konto Test',balance,
            f'Online ING · {date.today().isoformat()}',0)]
        jobs,_=self.workflow._online_runtime()
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',return_value=[value]):
            identity=jobs.start('owner',VALUES)
            finished(jobs,identity)
        self.workflow._online_bindings({source_key('ing','ING Konto Test'):self.account.account_id})
        return identity

    def opening(self):
        self.store.record_opening(OpeningBalanceInput('online-opening',self.account.account_id,date(2025,12,31),'EUR',ExactValue('100')))

    def check(self, identity):
        return self.workflow.online_status('owner',identity)['result']['balance_checks'][0]

    def take_over(self, identity):
        job=self.workflow.start_online_import('owner',identity,{source_key('ing','ING Konto Test'):self.account.account_id})
        self.workflow.automatically_commit_online_import(job)
        return job

    def test_matching_bank_balance_is_confirmed_and_becomes_next_start(self):
        self.assertEqual(self.workflow.online_history_plan(),[])
        self.assertEqual(self.check(self.fetched('106',3))['state'],'unknown')
        self.opening()
        identity=self.fetched('106',3)
        self.assertEqual(self.check(identity)['state'],'pending')
        job=self.take_over(identity)
        self.assertEqual((self.check(identity)['state'],self.check(identity)['difference']),('ok','0,00 €'))
        self.assertEqual(self.workflow.online_history_plan()[0]['reason'],'letzter belegter Umsatz 31.12.2025, kein bestätigter Saldo')
        self.assertEqual(self.workflow.confirm_online_balances('owner',identity),[])
        plan=self.workflow.online_history_plan()[0]
        self.assertEqual(plan['start'],(date.today()-timedelta(days=5)).isoformat())
        self.assertIn('bestätigt',plan['reason'])
        # Nach Rücknahme stimmt der bestätigte Saldo nicht mehr: der Ausgangstag gilt nicht weiter.
        undo=self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(undo.plan_id,undo.revision,'undo'))
        self.assertEqual(self.workflow.online_history_plan()[0]['start'],'2025-12-26')

    def test_different_bank_balance_warns_after_import_without_correction(self):
        self.opening()
        self.take_over(self.fetched('101'))
        identity=self.fetched('110',3)
        self.assertEqual(self.check(identity)['state'],'pending')
        self.take_over(identity)
        self.assertEqual((self.check(identity)['state'],self.check(identity)['difference']),('different','-4,00 €'))
        warning,=self.workflow.confirm_online_balances('owner',identity)
        self.assertIn('Saldo weicht ab: Testkonto',warning)
        self.assertIn('Bank 110,00 €, V10 106,00 €, Differenz -4,00 €',warning)
        self.assertEqual(self.store.online_cash_balance(self.account.account_id,'EUR',date.today()),'106')
        self.assertIn('kein bestätigter Saldo',self.workflow.online_history_plan()[0]['reason'])

    def test_unreadable_confirmations_do_not_block_the_fetch(self):
        self.take_over(self.fetched('1'))
        (self.workflow.storage.root/'online-balance-confirmations.json').write_text('[1]',encoding='utf-8')
        self.assertEqual(self.workflow.online_history_plan()[0]['account'],'Testkonto')

    def test_automatic_online_import_mixed_and_repeat(self):
        first, _ = self.preview(batch())
        committed, message = self.workflow.automatically_commit_online_import(first)
        self.assertEqual(committed.state, "completed")
        self.assertIn("1 Buchungen automatisch übernommen", message)
        value = batch(3)
        value.transactions[1].amount = "1"
        value.transactions[1].bank_reference = ""
        job, _ = self.preview(value)
        pending, message = self.workflow.automatically_commit_online_import(job)
        self.assertEqual(pending.state, "needs_review")
        self.assertIn("1 Buchungen automatisch übernommen", message)
        self.assertIn("1 Dubletten übersprungen", message)
        remaining = self.workflow.get_import_preview(pending.import_id)
        self.assertEqual(len(remaining.items), 1)
        self.assertEqual(len(self.workflow.search_transactions(Search()).items), 2)
        again, _ = self.workflow.automatically_commit_online_import(job)
        self.assertEqual(again.job_id, pending.job_id)
        self.assertEqual(len(self.workflow.search_transactions(Search()).items), 2)
        plan = self.workflow.preview_rollback(RollbackSelection((job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "automatic-partial-undo"))
        self.assertEqual(len(self.workflow.search_transactions(Search()).items), 1)
        self.assertEqual(len(self.workflow.get_import_preview(pending.import_id).items), 1)

    def test_similar_online_booking_is_ignored_but_second_real_payment_stays_open(self):
        """V10-355: unklare Identität mit vorhandener Buchung wird ignoriert; eine zusätzliche gleiche Zeile nie."""
        first, _ = self.preview(batch())
        self.workflow.automatically_commit_online_import(first)
        similar = batch()
        similar.transactions[0].bank_reference = ""
        similar.transactions[0].external_id = "synthetic-other"
        job, preview = self.preview(similar)
        self.assertIn("Ähnliche Online-Buchung", preview.items[0].conflicts[0].message)
        done, message = self.workflow.automatically_commit_online_import(job)
        self.assertEqual(done.state, "completed")
        self.assertIn("1 Dubletten übersprungen", message)
        self.assertEqual(len(self.workflow.search_transactions(Search()).items), 1)

        both = batch(2)
        both.transactions[1].amount = "1"
        both.transactions[1].bank_reference = ""
        job, _ = self.preview(both)
        pending, _ = self.workflow.automatically_commit_online_import(job)
        self.assertEqual(pending.state, "needs_review")
        state, = self.workflow.get_import_review_state(pending.import_id).items
        self.assertIsNone(state.automatic_action, "auch im Rest nach der Teilübernahme")

    def test_ing_zero_reference_all_new_bookings_then_repeat(self):
        value = batch(3)
        for transaction in value.transactions:
            transaction.bank_reference = "0"
        job, preview = self.preview(value)
        self.assertTrue(all(dict(item.references)["bank_reference_status"] == "UNKNOWN" for item in preview.items))
        self.assertTrue(all(dict(item.references)["online_reported_bank_reference"] == "0" for item in preview.items))
        result, message = self.workflow.automatically_commit_online_import(job)
        self.assertEqual(result.state, "completed")
        self.assertIn("3 Buchungen automatisch übernommen", message)
        repeated, _ = self.preview(value)
        result, message = self.workflow.automatically_commit_online_import(repeated)
        self.assertEqual(result.state, "completed")
        self.assertIn("3 Dubletten übersprungen", message)
        self.assertEqual(len(self.workflow.search_transactions(Search()).items), 3)

    def test_old_zero_reference_preview_can_be_automatically_recovered(self):
        from portman_v10.infrastructure.preview_codec import encode_preview
        value = batch(2)
        job, preview = self.preview(value)
        items = []
        for item in preview.items:
            references = dict(item.references)
            references.update(bank_reference="0", bank_reference_status="RECOGNIZED")
            items.append(replace(item, references=tuple(references.items())))
        self.store.replace_import_preview_items(job.import_id, preview.revision,
                                                encode_preview(replace(preview, items=tuple(items))))
        result, message = self.workflow.automatically_commit_online_import(job)
        self.assertEqual(result.state, "completed")
        self.assertIn("2 Buchungen automatisch übernommen", message)

    def test_automatic_repeat_without_bank_reference_uses_native_identity(self):
        value = batch()
        value.transactions[0].bank_reference = ""
        job, _ = self.preview(value)
        committed, _ = self.workflow.automatically_commit_online_import(job)
        self.assertEqual(committed.state, "completed")
        second, _ = self.preview(value)
        completed, message = self.workflow.automatically_commit_online_import(second)
        self.assertEqual(completed.state, "completed")
        self.assertIn("1 Dubletten übersprungen", message)
        self.assertEqual(len(self.workflow.search_transactions(Search()).items), 1)

    def test_automatic_online_empty_snapshot(self):
        self.account = self.workflow.save_account(AccountInput("Testdepot", "position", "depot", "ING", None))
        value = ImportBatch("test.bank", "empty", account_names=["ING Depot Test"],
                            snapshots=[Snapshot("ING Depot Test", "2026-01", "2026-01-02", "Online ING", [])])
        job, _ = self.preview(value)
        result, message = self.workflow.automatically_commit_online_import(job)
        self.assertEqual(result.state, "completed")
        self.assertIn("1 Depotbestände übernommen", message)

    def test_native_snapshot_requires_explicit_confirmation_and_accepts_explicit_empty(self):
        from portman_v10.application.contracts import ConflictDecision
        depot=self.workflow.save_account(AccountInput('Testdepot','position','depot','ING',None))
        self.account=depot
        value=ImportBatch('test.bank','empty',account_names=['ING Depot Test'],snapshots=[Snapshot('ING Depot Test','2026-01','2026-01-02','Online ING',[])])
        job,preview=self.preview(value)
        state=self.workflow.get_import_review_state(job.import_id)
        self.assertIsNone(state.items[0].automatic_action)
        self.assertIn('accept',state.items[0].allowed_actions)
        item=preview.items[0]
        preview=self.workflow.resolve_import_item(job.import_id,ConflictDecision(item.candidate_id,'accept',candidate_revision=item.revision),preview.revision)
        report=self.workflow.commit_import(CommitImport(job.import_id,preview.revision,'empty-depot'))
        self.assertEqual(len(report.report_snapshot_ids),1)

    def test_malformed_snapshot_stays_unbooked(self):
        self.account=self.workflow.save_account(AccountInput('Depot','position','depot','ING',None))
        value=ImportBatch('test.bank','bad',account_names=['ING Depot Test'],snapshots=[Snapshot('ING Depot Test','2026-01','2026-01-02','Online ING',
            [Position('bad','Testpapier',isin='INVALID',quantity='1',value='10')])])
        _job,preview=self.preview(value,'failed')
        self.assertFalse(preview.items)
        self.assertEqual(preview.documents[0].status,'failed')
        self.assertEqual(len(self.workflow.search_transactions(Search()).items),0)

    def pdf_preview(self, template, purpose='PDF-Hauptquelle', value_date=None):
        uploaded=self.workflow.upload_document(DocumentUpload('synthetischer-finanzreport.pdf',b'%PDF-1.4\nsynthetic-finanzreport\n%%EOF'))
        document_id=uploaded.document.document_id
        item=replace(template,candidate_id=document_id+':pdf-booking',document_id=document_id,document_name='synthetischer-finanzreport.pdf',
            plugin_id='comdirect.finanzreport',handler_id='finanzreport',purpose=purpose,original_text='Originaltext des PDF-Finanzreports',
            disposition='unclassified',conflicts=(),review_status='complete_candidate')
        if value_date is not None:
            from portman_v10.application.contracts import PreviewDate
            item=replace(item,dates=tuple(d for d in item.dates if d.meaning!='value_date')+(PreviewDate(value_date,'value_date'),),
                movements=tuple(replace(m,value_date=value_date) for m in item.movements))
        result=ImportDocumentResult(document_id,'synthetischer-finanzreport.pdf','parsed','Finanzreport','comdirect.finanzreport','1','finanzreport','1')
        with patch.object(self.workflow.parser,'parse_path',return_value=(result,(item,),())):
            job=self.workflow.start_import(ImportStart((document_id,)))
            self.workflow.wait(job.job_id,5)
        return job,self.workflow.get_import_preview(job.import_id)

    def confirm(self,job,preview,key):
        review=self.workflow.get_import_review_state(job.import_id)
        for state in review.items:
            if state.automatic_action is None and 'link' in state.allowed_actions:
                item=next(i for i in preview.items if i.candidate_id==state.candidate_id)
                target=next(c.related_event_id for c in item.conflicts if c.related_event_id)
                preview=self.workflow.resolve_import_item(job.import_id,ConflictDecision(item.candidate_id,'link',target_id=target,candidate_revision=item.revision),preview.revision)
        return self.workflow.commit_import(CommitImport(job.import_id,preview.revision,key))

    def event_row(self,event_id):
        connection=self.store.connect()
        try:
            return dict(connection.execute('SELECT * FROM events WHERE event_id=?',(event_id,)).fetchone())
        finally:
            connection.close()

    def test_pdf_replaces_online_primary_without_second_booking_and_rollback_restores_online(self):
        value=batch()
        value.transactions[0].value_date='2026-01-03'
        online_job,preview=self.preview(value)
        original_item=preview.items[0]
        online_report=self.confirm(online_job,preview,'online-first')
        event_id=online_report.created_event_ids[0]
        old=self.event_row(event_id)
        self.assertEqual(old['value_date'],'2026-01-03')
        pdf_job,preview=self.pdf_preview(original_item,value_date=date(2026,1,4))
        result=self.confirm(pdf_job,preview,'pdf-after-online')
        self.assertEqual(result.created_event_ids,())
        self.assertEqual(result.linked_event_ids,(event_id,))
        self.assertEqual(len(self.workflow.search_transactions(Search()).items),1)
        self.assertEqual(self.event_row(event_id)['purpose'],'PDF-Hauptquelle')
        self.assertEqual(self.event_row(event_id)['original_text'],'Originaltext des PDF-Finanzreports')
        self.assertEqual(self.event_row(event_id)['value_date'],'2026-01-04')
        plan=self.workflow.preview_rollback(RollbackSelection((pdf_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id,plan.revision,'undo-pdf'))
        self.assertEqual(self.event_row(event_id)['purpose'],old['purpose'])
        self.assertEqual(self.event_row(event_id)['original_text'],old['original_text'])
        self.assertEqual(self.event_row(event_id)['value_date'],old['value_date'])

    def test_online_reinvestment_uses_report_difference_and_existing_debit(self):
        self._reinvestment()

    def test_repeated_fetch_restores_the_basis_of_a_reinvestment(self):
        """V10-504: von Hand eingeordnet, Abruf zurückgenommen und wiederholt."""
        self._reinvestment(repeat=True)

    def _reinvestment(self, repeat=False):
        from portman_v10.application.contracts import InstrumentInput
        cash = self.account
        depot = self.workflow.save_account(AccountInput("Testdepot", "position", "depot", "ING", None,
                                                        reference_account_id=cash.account_id))
        instrument = self.workflow.save_instrument(InstrumentInput("Testpapier", "stock", isin="DE000BASF111"))
        self.account = depot
        report = ImportBatch("test.bank", "before", account_names=["ING Depot Test"],
            snapshots=[Snapshot("ING Depot Test", "2026-01", "2026-01-02", "Online ING",
                [Position("security", "Testpapier", isin="DE000BASF111", quantity="2", value="100")])])
        first, _ = self.preview(report)
        self.workflow.automatically_commit_online_import(first)

        self.account = cash
        purpose = "WP.ABRECHNUNG 12345Kauf ISINDE000BASF111TESTPAPIER"
        value = ImportBatch("test.bank", "reinvestment", account_names=["ING Konto Test"], transactions=[
            BankTransaction("ING Konto Test", "dividend", "2026-01-03", "BANK_BOOKING", "5",
                            purpose="Zins/DividendeISIN DE000BASF111 TESTPAPIER"),
            BankTransaction("ING Konto Test", "purchase", "2026-01-04", "BANK_BOOKING", "-5", purpose=purpose)])
        cash_job, cash_preview = self.preview(value)
        purchase = next(item for item in cash_preview.items if item.description == purpose)
        self.workflow.automatically_commit_online_import(cash_job)
        with closing(self.store.connect()) as connection:
            event = connection.execute("SELECT event_id,kind FROM events WHERE purpose=?", (purpose,)).fetchone()
            self.assertEqual(event["kind"], "CASH_BOOKING")
            event_id = event["event_id"]

        self.account = depot
        report.snapshots[0].as_of = "2026-01-04"
        report.snapshots[0].positions[0].quantity = "2.05"
        following, _ = self.preview(report)
        self.workflow.automatically_commit_online_import(following)
        with closing(self.store.connect()) as connection:
            self.assertEqual(connection.execute("SELECT kind FROM events WHERE event_id=?", (event_id,)).fetchone()[0], "BUY")
            quantity = connection.execute("SELECT quantity_decimal FROM positions WHERE event_id=? AND instrument_id=?",
                                          (event_id, instrument.instrument_id)).fetchone()[0]
            lot = connection.execute("SELECT original_cost_decimal,cost_currency,fee_decimal FROM acquisition_lots WHERE instrument_id=?",
                                     (instrument.instrument_id,)).fetchone()
            self.assertEqual(quantity, "0.05")
            self.assertEqual(tuple(lot), ("5", "EUR", None))
            self.assertEqual(connection.execute("SELECT count(*) FROM positions WHERE event_id=? AND currency IS NOT NULL", (event_id,)).fetchone()[0], 1)
        self.account = cash
        repeated, _ = self.preview(value)
        _, message = self.workflow.automatically_commit_online_import(repeated)
        self.assertIn("2 Dubletten übersprungen", message)
        with closing(self.store.connect()) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM acquisition_lots WHERE instrument_id=?",
                                                (instrument.instrument_id,)).fetchone()[0], 1)
        from portman_v10.application.contracts import PreviewMovement
        from portman_v10.domain.values import ExactValue
        purchase_receipt = replace(purchase, plugin_id="user.ing-wertpapiere", handler_id="kauf", kind="BUY",
            movements=(replace(purchase.movements[0], status="EXPECTED"),
                       PreviewMovement("quantity", ExactValue("0.05"), None, account_id=depot.account_id,
                                       instrument_id=instrument.instrument_id, date=date(2026,1,4))),
            instrument_ids=(instrument.instrument_id,))
        self.assertIn(event_id, self.store.purchase_instrument_targets(purchase_receipt))
        with closing(self.store.connect()) as connection:
            self.assertTrue(self.store._can_link_finanzreport_evidence(connection, purchase_receipt, event_id, "BUY"))
        dependent = self.workflow.preview_rollback(RollbackSelection((following.import_id,)))
        self.assertTrue(any("Wiederanlage" in reason for reason in dependent.unresolved_dependencies))

        if repeat:
            from portman_v10.application.contracts import CashFlowClassificationInput
            with closing(self.store.connect()) as connection:
                revision, = connection.execute("SELECT data_revision FROM app_state").fetchone()
            self.workflow.classify_cash_flow(CashFlowClassificationInput(event_id, "expense", revision))
            plan = self.workflow.preview_rollback(RollbackSelection((cash_job.import_id, repeated.import_id)))
            self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "reinvestment-orphan"))
            self.assertNotIn(event_id, self.store.purchase_instrument_targets(purchase_receipt))
            self.workflow.automatically_commit_online_import(self.preview(value)[0])
            self.assertIn(event_id, self.store.purchase_instrument_targets(purchase_receipt))
            dependent = self.workflow.preview_rollback(RollbackSelection((following.import_id,)))
            self.assertTrue(any("Wiederanlage" in reason for reason in dependent.unresolved_dependencies))
            return
        plan = self.workflow.preview_rollback(RollbackSelection((cash_job.import_id, following.import_id)))
        self.assertFalse(plan.unresolved_dependencies)
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id, plan.revision, "reinvestment-rollback"))
        with closing(self.store.connect()) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM acquisition_lots WHERE instrument_id=?",
                                                (instrument.instrument_id,)).fetchone()[0], 0)

    def test_existing_pdf_is_never_changed_by_later_online(self):
        _job,preview=self.preview(batch())
        pdf_job,pdf_preview=self.pdf_preview(preview.items[0],purpose='Testbuchung 0')
        report=self.confirm(pdf_job,pdf_preview,'pdf-first')
        event_id=report.created_event_ids[0]
        before=self.event_row(event_id)
        online_job,preview=self.preview(batch())
        self.assertEqual(preview.items[0].review_status,'information')
        report=self.confirm(online_job,preview,'online-after-pdf')
        self.assertEqual(report.created_event_ids,())
        self.assertEqual(report.linked_event_ids,())
        self.assertEqual(self.event_row(event_id),before)

    def test_rolling_back_online_keeps_replacement_pdf_and_later_online_cannot_change_it(self):
        online_job,preview=self.preview(batch())
        original=preview.items[0]
        online_report=self.confirm(online_job,preview,'online-origin')
        event_id=online_report.created_event_ids[0]
        pdf_job,preview=self.pdf_preview(original)
        self.confirm(pdf_job,preview,'pdf-replacement')
        plan=self.workflow.preview_rollback(RollbackSelection((online_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id,plan.revision,'undo-online-only'))
        self.assertEqual(self.event_row(event_id)['purpose'],'PDF-Hauptquelle')
        self.assertEqual(len(self.workflow.search_transactions(Search()).items),1)
        new,preview=self.preview(batch())
        self.assertEqual(preview.items[0].review_status,'information')
        self.confirm(new,preview,'online-later')
        self.assertEqual(self.event_row(event_id)['purpose'],'PDF-Hauptquelle')

    def test_document_download_and_storage_require_owner_and_explicit_import(self):
        import base64
        value=batch()
        content=b'%PDF-1.4\nsynthetic-document\n%%EOF'
        value.documents=[BankDocument('ING Konto Test','synthetic-document','Kontoauszug','2026-01-02',base64.b64encode(content).decode('ascii'))]
        jobs,_=self.workflow._online_runtime()
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',return_value=[value]):
            identity=jobs.start('owner',VALUES)
            finished(jobs,identity)
        document_id=source_key('ing','synthetic-documentING Konto Test')
        self.assertEqual(self.workflow.get_online_document('owner',identity,document_id)[1],content)
        with self.assertRaises(OnlineBankingError):
            self.workflow.get_online_document('other',identity,document_id)
        self.assertEqual(len(tuple((self.workflow.storage.documents_dir).glob('*/*'))),0)
        job=self.workflow.start_online_import('owner',identity,{source_key('ing','ING Konto Test'):self.account.account_id},include_documents=True)
        self.workflow.wait(job.job_id,5)
        results=self.workflow.get_import_document_results(job.job_id)
        self.assertEqual(len(results),2)
        self.assertTrue(any(result.name.endswith('.pdf') for result in results))

    def test_known_pdf_is_not_offered_again_and_postbox_pdf_needs_any_assigned_account(self):
        import base64
        def documents(assignments,**values):
            value=batch()
            value.account_names=['ING Konto Test','ING Konto Zwei']
            value.documents=[BankDocument('ING Konto Zwei','synthetic-document','Beleg','2026-01-02',
                base64.b64encode(b'%PDF-1.4\nsynthetic-document\n%%EOF').decode('ascii'),**values)]
            jobs,_=self.workflow._online_runtime()
            with patch('portman_v10.infrastructure.online_jobs.fetch_provider',return_value=[value]):
                identity=jobs.start('owner',VALUES)
                finished(jobs,identity)
            job=self.workflow.start_online_import('owner',identity,assignments,include_documents=True)
            self.workflow.wait(job.job_id,5)
            job,_message=self.workflow.automatically_commit_online_import(job)
            return sum(row.name.endswith('.pdf') for row in self.workflow.get_import_document_results(job.job_id))
        first={source_key('ing','ING Konto Test'):self.account.account_id}
        self.assertEqual(documents(first),0,'Konto des Belegs ist nicht zugeordnet')
        self.assertEqual(documents(first,whole_customer=True),1)
        self.assertGreater(self.connection_count(),0,'Buchungen trotz unlesbarem PDF automatisch übernommen')
        self.assertEqual(self.workflow._known_online_documents('ing'),('synthetic-document',),'V10-481: beim nächsten Abruf überspringen')
        self.assertEqual(self.workflow._known_online_documents('comdirect'),())
        self.assertEqual(documents(first,whole_customer=True),0,'liegt schon zur Prüfung bereit')
        (self.workflow.storage.root/'online-documents.json').write_text('[]',encoding='utf-8')
        self.assertEqual(self.workflow._known_online_documents('ing'),(),'unlesbare Merkliste: nur erneut laden')

    def connection_count(self):
        connection=self.workflow.store.connect()
        try:
            return connection.execute("SELECT count(*) FROM events WHERE kind='CASH_BOOKING'").fetchone()[0]
        finally:
            connection.close()

    def test_credentials_migration_does_not_replace_existing_profile_credentials(self):
        _jobs,_store=self.workflow._online_runtime()
        target=Mock()
        target.has.side_effect=lambda provider:provider=='ing'
        target.load_v09.return_value={'username':'synthetic-u','pin':'synthetic-p','product_id':'synthetic-id'}
        self.workflow._online_credentials=target
        self.assertEqual(self.workflow.migrate_online_credentials('synthetic-v09-directory'),len(PROVIDERS)-1)
        self.assertEqual({call.args[0] for call in target.save.call_args_list},set(PROVIDERS)-{'ing'})

    def test_conflicting_online_amount_never_replaces_existing_pdf(self):
        from portman_v10.application.contracts import ApplicationError
        _job,preview=self.preview(batch())
        pdf_job,preview=self.pdf_preview(preview.items[0])
        pdf_report=self.confirm(pdf_job,preview,'pdf-original')
        event_id=pdf_report.created_event_ids[0]
        before=self.event_row(event_id)
        value=batch()
        value.transactions[0].amount='999'
        online_job,preview=self.preview(value)
        state=self.workflow.get_import_review_state(online_job.import_id)
        self.assertIsNone(state.items[0].automatic_action)
        self.assertNotIn('link',state.items[0].allowed_actions)
        with self.assertRaises(ApplicationError):
            self.workflow.commit_import(CommitImport(online_job.import_id,preview.revision,'online-conflict'))
        self.assertEqual(self.event_row(event_id),before)

    def test_nonempty_online_snapshot_then_explicit_empty_resets_report_holdings(self):
        self.account=self.workflow.save_account(AccountInput('Testdepot','position','depot','ING',None))
        value=ImportBatch('test.bank','positions',account_names=['ING Depot Test'],snapshots=[Snapshot('ING Depot Test','2026-01','2026-01-02','Online ING',
            [Position('security','Testpapier',isin='DE000BASF111',quantity='2.50',value='1234.50',cost='1000.00')])])
        job,preview=self.preview(value)
        item=preview.items[0]
        preview=self.workflow.resolve_import_item(job.import_id,ConflictDecision(item.candidate_id,'accept',candidate_revision=item.revision),preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id,preview.revision,'position-snapshot'))
        held=self.workflow.get_depot_holdings(date(2026,1,2)).items
        self.assertEqual([(row.current_quantity.numerator,row.current_quantity.denominator) for row in held],[(5,2)])
        value.snapshots[0].as_of='2026-01-03'
        value.snapshots[0].positions=[]
        job,preview=self.preview(value)
        item=preview.items[0]
        preview=self.workflow.resolve_import_item(job.import_id,ConflictDecision(item.candidate_id,'accept',candidate_revision=item.revision),preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id,preview.revision,'empty-following-snapshot'))
        rows=self.workflow.get_depot_holdings(date(2026,1,3)).items
        self.assertTrue(not rows or all(row.current_quantity is not None and row.current_quantity.numerator==0 for row in rows),rows)

    def test_pdf_rollback_preserves_independent_manual_confirmation_of_same_purpose(self):
        from uuid import uuid4
        online_job,preview=self.preview(batch())
        original=preview.items[0]
        result=self.confirm(online_job,preview,'online-with-manual')
        event_id=result.created_event_ids[0]
        pdf_job,preview=self.pdf_preview(original)
        self.confirm(pdf_job,preview,'pdf-with-manual')
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO import_contributions(contribution_id,event_id,source_kind,target_type,field_name,action,value_text,created_at) VALUES(?,?,'manual','event','purpose','set',?,'2026-12-13T00:00:00')",
                (uuid4().hex,event_id,'PDF-Hauptquelle'))
        plan=self.workflow.preview_rollback(RollbackSelection((pdf_job.import_id,)))
        self.workflow.execute_rollback(ExecuteRollback(plan.plan_id,plan.revision,'undo-pdf-preserve-manual'))
        self.assertEqual(self.event_row(event_id)['purpose'],'PDF-Hauptquelle')


if __name__=='__main__':
    unittest.main()
