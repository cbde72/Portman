"""Online-Anbindung ausschließlich mit synthetischen Antworten und ohne Banknetzwerk."""
from datetime import date
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from portman_v10.application.contracts import AccountInput, CommitImport, ConflictDecision, DocumentUpload, ExecuteRollback, ImportDocumentResult, ImportStart, RollbackSelection, Search
from portman_v10.application.online_banking import OnlineBankingError
from portman_v10.infrastructure.online_jobs import OnlineBankingJobs, source_key
from portman_v10.infrastructure.online_banking_models import ImportBatch, BankTransaction, Snapshot, Position, BankDocument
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
                if provider!='comdirect':
                    self.assertEqual(fetch.call_args.kwargs['fetch_documents'],provider=='ing')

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

    def test_credentials_migration_does_not_replace_existing_profile_credentials(self):
        _jobs,_store=self.workflow._online_runtime()
        target=Mock()
        target.has.side_effect=lambda provider:provider=='ing'
        target.load_v09.return_value={'username':'synthetic-u','pin':'synthetic-p','product_id':'synthetic-id'}
        self.workflow._online_credentials=target
        self.assertEqual(self.workflow.migrate_online_credentials('synthetic-v09-directory'),3)
        self.assertEqual({call.args[0] for call in target.save.call_args_list},{'baader','comdirect','renault'})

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
            [Position('security','Testpapier',isin='DE000BASF111',quantity='2',value='20')])])
        job,preview=self.preview(value)
        item=preview.items[0]
        preview=self.workflow.resolve_import_item(job.import_id,ConflictDecision(item.candidate_id,'accept',candidate_revision=item.revision),preview.revision)
        self.workflow.commit_import(CommitImport(job.import_id,preview.revision,'position-snapshot'))
        self.assertTrue(self.workflow.get_depot_holdings(date(2026,1,2)).items)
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
