"""Webabläufe mit isolierter SQLite-Datei und synthetischen Bank-/Credential-Daten."""
from copy import deepcopy
from datetime import date
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountIdentifier, AccountInput, OpeningBalanceInput
from portman_v10.domain.values import ExactValue
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.online_jobs import source_key
from portman_v10.infrastructure.online_banking_models import Balance, OnlineAccountSource
from portman_v10.web.server import create_app
from test_online_banking import batch

BASE='http://127.0.0.1:8765'
HEADERS={'Origin':BASE,'Referer':BASE+'/neu/onlineabruf'}


class Credentials:
    available=can_reveal=True
    def __init__(self):
        self.values={}
    def has(self,provider):
        return provider in self.values
    def load(self,provider):
        return deepcopy(self.values.get(provider,{}))
    def save(self,provider,values):
        self.values[provider]=deepcopy(values)
    def delete(self,provider):
        self.values.pop(provider,None)


class OnlineWebTests(unittest.TestCase):
    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root=Path(temporary.name)
        self.workflow=ImportWorkflow(SQLiteStore(root/'v10.sqlite'),root)
        self.addCleanup(self.workflow.close)
        self.jobs,_=self.workflow._online_runtime()
        self.workflow._online_credentials=Credentials()
        self.client=create_app(self.workflow,profile='synthetic-online-test').test_client()
        self.account=self.workflow.save_account(AccountInput('Testkonto','cash','checking','ING','EUR'))
        def link(source,target):
            with Path(target).open('xb') as stream:
                stream.write(Path(source).read_bytes())
        mocked=patch('portman_v10.infrastructure.document_storage.os.link',side_effect=link)
        mocked.start()
        self.addCleanup(mocked.stop)

    def token(self):
        html=self.client.get('/neu/onlineabruf',base_url=BASE).get_data(as_text=True)
        self.assertIn('Renault Bank direkt',html)
        return re.search(r'name="_csrf_token" value="([^"]+)"',html).group(1)

    def start(self,count=350,provider='ing'):
        token=self.token()
        with patch('portman_v10.infrastructure.online_jobs.fetch_provider',return_value=[batch(count)]):
            response=self.client.post('/neu/onlineabruf',base_url=BASE,headers=HEADERS,data=dict(
                _csrf_token=token,provider=provider,fints_username='synthetic-user',fints_pin='synthetic-pin',product_id='synthetic-id',history_start='2026-01-01'))
            self.assertEqual(response.status_code,303)
            self.assertNotIn('?error=',response.headers['Location'])
            with self.client.session_transaction(base_url=BASE) as session:
                identity=session['v10_online_job']
                owner=session['v10_online_owner']
            with self.jobs._condition:
                while identity in self.jobs._active:
                    self.jobs._condition.wait(.02)
        return identity,owner,token

    def test_paged_status_search_csrf_owner_and_rendered_script_syntax(self):
        identity,owner,token=self.start()
        data=self.client.get('/neu/onlineabruf/status?page=4',base_url=BASE).get_json()
        self.assertEqual(len(data['result']['transactions']),50)
        self.assertEqual(data['result']['transaction_count'],350)
        filtered=self.client.get('/neu/onlineabruf/status?q=Testbuchung+349',base_url=BASE).get_json()
        self.assertEqual(filtered['result']['filtered_count'],1)
        self.assertEqual(self.client.post('/neu/onlineabruf/import',base_url=BASE,headers=HEADERS).status_code,403)
        other=create_app(self.workflow).test_client()
        self.assertEqual(other.get('/neu/onlineabruf/status',base_url=BASE).status_code,404)
        response=self.client.get('/neu/onlineabruf',base_url=BASE)
        self.assertEqual(response.headers['Cache-Control'],'no-store')
        html=response.get_data(as_text=True)
        self.assertNotIn('synthetic-pin',html)
        self.assertIn('Eindeutige Buchungen übernehmen',html)
        self.assertNotIn('tx.slice(0,250)',html)
        if shutil.which('node'):
            for script in re.findall(r'<script[^>]*>(.*?)</script>',html,re.S):
                if script.strip():
                    with TemporaryDirectory() as directory:
                        rendered = Path(directory) / "rendered.js"
                        rendered.write_text(script, encoding="utf-8")
                        result=subprocess.run(['node','--check',str(rendered)],text=True,capture_output=True,timeout=15)
                    self.assertEqual(result.returncode,0,result.stderr)

    def test_native_import_redirects_to_existing_review_and_remembers_assignment(self):
        identity,owner,token=self.start(count=1)
        key=source_key('ing','ING Konto Test')
        response=self.client.post('/neu/onlineabruf/import',base_url=BASE,headers=HEADERS,
            data={'_csrf_token':token,'account_'+key:self.account.account_id})
        self.assertEqual(response.status_code,303)
        self.assertIn('/jobs/',response.headers['Location'])
        job_id=response.headers['Location'].rsplit('/',1)[1]
        self.workflow.wait(job_id,5)
        self.assertEqual(self.workflow.get_job(job_id).state,'completed')
        self.assertIn('1 Buchungen automatisch übernommen', self.client.get(response.headers['Location'],base_url=BASE).get_data(as_text=True))
        self.assertEqual(self.workflow.online_status(owner,identity)['result']['sources'][0]['account_id'],self.account.account_id)
        duplicate=self.client.post('/neu/onlineabruf/import',base_url=BASE,headers=HEADERS,
            data={'_csrf_token':token,'account_'+key:self.account.account_id})
        self.assertEqual(duplicate.headers['Location'],response.headers['Location'])

    def test_balance_difference_is_shown_on_review_page_and_form_offers_automatic_start(self):
        self.workflow.store.record_opening(OpeningBalanceInput('online-opening',self.account.account_id,date(2025,12,31),'EUR',ExactValue('100')))
        value=batch(1)
        value.balances=[Balance('2026-01','Liquidität','ING Konto Test','5','Online ING · 2026-01-31',0)]
        with patch(__name__+'.batch',return_value=value):
            identity,owner,token=self.start(count=1)
        html=self.client.get('/neu/onlineabruf',base_url=BASE).get_data(as_text=True)
        self.assertRegex(html,r'name="history_auto" value="1" checked')
        response=self.client.post('/neu/onlineabruf/import',base_url=BASE,headers=HEADERS,
            data={'_csrf_token':token,'account_'+source_key('ing','ING Konto Test'):self.account.account_id})
        review=self.client.get(response.headers['Location'],base_url=BASE).get_data(as_text=True)
        self.assertIn('Saldo weicht ab: Testkonto am 31.01.2026',review)
        self.assertIn('Geplante Startdaten',self.client.get('/neu/onlineabruf',base_url=BASE).get_data(as_text=True))

    def test_page_styles_are_loaded_and_every_scripted_element_exists_once(self):
        """V10-366: Formatierung im geladenen Stylesheet; Skript und Vorlage passen zusammen."""
        html=self.client.get('/neu/onlineabruf?oberflaeche=klassisch',base_url=BASE).get_data(as_text=True)
        sheets=[self.client.get(path,base_url=BASE) for path in re.findall(r'<link rel="stylesheet" href="([^"]+)"',html)]
        css=''.join(sheet.get_data(as_text=True) for sheet in sheets)
        for sheet in sheets:
            sheet.close()
        for selector in ('.online-steps {','.online-field {','#onlineabruf [hidden]'):
            self.assertIn(selector,css)
        for identity in set(re.findall(r"getElementById\('(online[^']*)'\)",html)):
            self.assertEqual(html.count(f'id="{identity}"'),1,identity)
        for name in ('provider','fints_username','fints_pin','product_id','comdirect_username','comdirect_pin','client_id','client_secret',
                     'history_auto','history_start','history_end','fetch_documents','remember_credentials','include_documents'):
            self.assertEqual(html.count(f'name="{name}"'),1 if name!='fetch_documents' and name!='remember_credentials' else 2,name)
        self.assertRegex(html,r'name="fetch_documents" value="1" checked')
        self.assertRegex(html,r'name="include_documents" value="1" checked')
        self.assertLess(html.index('id="online-step-bank"'),html.index('id="online-step-range"'))

    def test_credentials_save_metadata_load_bank_isolation_and_changed_username(self):
        token = self.token()
        base = {"_csrf_token":token}
        for bank in ("ing", "renault"):
            response = self.client.post("/neu/onlineabruf/credentials/save",base_url=BASE,headers=HEADERS,
                data={**base,"provider":bank,"fints_username":bank+"-user","fints_pin":bank+"-pin","product_id":"test-product"})
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.json["stored"])
            self.assertNotIn("pin",response.json)
        response = self.client.post("/neu/onlineabruf/credentials/save",base_url=BASE,headers=HEADERS,
            data={**base,"provider":"comdirect","comdirect_username":"cd-user","comdirect_pin":"cd-pin",
                  "client_id":"test-client","client_secret":"cd-secret","fints_pin":"wrong-bank"})
        self.assertEqual(response.status_code,200)
        for bank in ("ing","renault","comdirect"):
            metadata=self.client.post("/neu/onlineabruf/credentials/metadata",base_url=BASE,headers=HEADERS,
                data={**base,"provider":bank})
            self.assertEqual(metadata.status_code,200)
            self.assertEqual(metadata.headers["Cache-Control"],"no-store")
            self.assertNotIn("pin",metadata.json)
            loaded=self.client.post("/neu/onlineabruf/credentials/reveal",base_url=BASE,headers=HEADERS,
                data={**base,"provider":bank})
            self.assertEqual(loaded.json["pin"],{"ing":"ing-pin","renault":"renault-pin","comdirect":"cd-pin"}[bank])
        self.assertEqual(self.client.post("/neu/onlineabruf/credentials/save",base_url=BASE,headers=HEADERS,
            data={**base,"provider":"ing","fints_username":"other-user"}).status_code,400)
        self.assertEqual(self.workflow._online_credentials.values["ing"]["username"],"ing-user")
        self.assertEqual(self.client.post("/neu/onlineabruf/credentials/save",base_url=BASE,headers=HEADERS,
            data={"provider":"ing"}).status_code,403)

    def test_card_login_needs_the_device_name_and_offers_its_field(self):
        token=self.token()
        html=self.client.get('/neu/onlineabruf',base_url=BASE).get_data(as_text=True)
        self.assertIn('<option value="milesandmore">Miles &amp; More Kreditkarte</option>',html)
        self.assertIn('name="tan_medium"',html)
        data=dict(_csrf_token=token,provider='milesandmore',fints_username='synthetic-user',fints_pin='synthetic-pin',product_id='synthetic-id')
        url='/neu/onlineabruf/credentials/save'
        self.assertEqual(self.client.post(url,base_url=BASE,headers=HEADERS,data=data).status_code,400)
        saved=self.client.post(url,base_url=BASE,headers=HEADERS,data=dict(data,tan_medium='Testgerät'))
        self.assertEqual(saved.status_code,200)
        self.assertEqual(saved.get_json()['tan_medium'],'Testgerät')
        self.assertNotIn('synthetic-pin',saved.get_data(as_text=True))

    def test_save_on_fetch_only_after_successful_bank_response(self):
        token=self.token()
        previous={"username":"test-user","pin":"old-pin","product_id":"test-product"}
        self.workflow._online_credentials.values["ing"]=previous.copy()
        incoming={"_csrf_token":token,"provider":"ing","fints_username":"test-user",
                  "fints_pin":"new-pin","product_id":"test-product","remember_credentials":"1"}
        from portman_v10.infrastructure.online_ing_banking import BankingError
        with patch("portman_v10.infrastructure.online_jobs.fetch_provider",side_effect=BankingError("Anmeldung abgelehnt")):
            response=self.client.post("/neu/onlineabruf",base_url=BASE,headers=HEADERS,data=incoming)
            self.assertEqual(response.status_code,303)
            with self.client.session_transaction(base_url=BASE) as session:
                identity=session["v10_online_job"]
            from time import monotonic
            deadline=monotonic()+3
            with self.jobs._condition:
                while identity in self.jobs._active and monotonic()<deadline:
                    self.jobs._condition.wait(.1)
                self.assertNotIn(identity,self.jobs._active)
            self.assertEqual(self.workflow._online_credentials.values["ing"],previous)
        with patch("portman_v10.infrastructure.online_jobs.fetch_provider",return_value=[batch()]):
            response=self.client.post("/neu/onlineabruf",base_url=BASE,headers=HEADERS,data=incoming)
            self.assertEqual(response.status_code,303)
            with self.client.session_transaction(base_url=BASE) as session:
                identity=session["v10_online_job"]
            deadline=monotonic()+3
            with self.jobs._condition:
                while identity in self.jobs._active and monotonic()<deadline:
                    self.jobs._condition.wait(.1)
                self.assertNotIn(identity,self.jobs._active)
            self.assertEqual(self.workflow._online_credentials.values["ing"]["pin"],"new-pin")

    def test_iban_suggestion_saved_assignment_and_wrong_iban_rejected(self):
        iban="DE89370400440532013000"
        cash=self.workflow.save_account(AccountInput("IBAN-Konto","cash","checking","ING","EUR",
            identifiers=(AccountIdentifier("iban","ing",iban),)))
        other=self.workflow.save_account(AccountInput("Anderes Konto","cash","checking","ING","EUR",
            identifiers=(AccountIdentifier("iban","ing","DE12500105170648489890"),)))
        source="ING Konto Test"
        value=batch()
        value.source_details[source]=OnlineAccountSource("cash","DE89 3704 0044 0532 0130 00",currency="EUR")
        with patch("test_web_online_banking.batch",return_value=value):
            identity,owner,token=self.start(count=1)
        key=source_key("ing",source)
        status=self.workflow.online_status(owner,identity)["result"]["sources"][0]
        self.assertEqual(status["account_id"],cash.account_id)
        self.assertIn("IBAN",status["assignment_reason"])
        self.assertNotIn(other.account_id,status["eligible_account_ids"])
        wrong=self.client.post("/neu/onlineabruf/assignments/save",base_url=BASE,headers=HEADERS,
            data={"_csrf_token":token,"account_"+key:other.account_id})
        self.assertEqual(wrong.status_code,400)
        saved=self.client.post("/neu/onlineabruf/assignments/save",base_url=BASE,headers=HEADERS,
            data={"_csrf_token":token,"account_"+key:cash.account_id})
        self.assertEqual(saved.status_code,200)
        self.assertEqual(self.workflow.online_status(owner,identity)["result"]["sources"][0]["assignment_reason"],"Gespeicherte Zuordnung")
        with patch("test_web_online_banking.batch",return_value=value):
            identity,owner,token=self.start(count=1)
        self.assertEqual(self.workflow.online_status(owner,identity)["result"]["sources"][0]["account_id"],cash.account_id)
        skipped=self.client.post("/neu/onlineabruf/assignments/save",base_url=BASE,headers=HEADERS,
            data={"_csrf_token":token,"account_"+key:""})
        self.assertEqual(skipped.status_code,200)
        with patch("test_web_online_banking.batch",return_value=value):
            identity,owner,token=self.start(count=1)
        self.assertEqual(self.workflow.online_status(owner,identity)["result"]["sources"][0]["assignment_reason"],"Gespeichert: nicht übernehmen")

    def test_server_store_is_offered_but_never_shows_the_pin(self):
        self.workflow._online_credentials.can_reveal=False
        self.workflow._online_credentials.save('ing',dict(username='test-user',pin='test-pin-77',product_id='test-id'))
        token=self.token()
        page=self.client.get('/neu/onlineabruf',base_url=BASE).get_data(as_text=True)
        self.assertIn('auf diesem Server speichern',page)
        self.assertIn('nicht verschlüsselt',page)
        for absent in ('test-pin-77','in Windows speichern','id="online-migrate"','nicht verfügbar'):
            self.assertNotIn(absent,page)
        data={'_csrf_token':token,'provider':'ing'}
        for path,status in (('reveal',400),('metadata',200)):
            response=self.client.post('/neu/onlineabruf/credentials/'+path,base_url=BASE,headers=HEADERS,data=data)
            self.assertEqual(response.status_code,status)
            self.assertNotIn('test-pin-77',response.get_data(as_text=True))

    def test_credentials_reveal_and_delete_require_csrf(self):
        token=self.token()
        self.workflow._online_credentials.values['renault']={'username':'synthetic-user','pin':'synthetic-pin','product_id':'synthetic-product'}
        self.assertEqual(self.client.post('/neu/onlineabruf/credentials/reveal',base_url=BASE,headers=HEADERS,data={'provider':'renault'}).status_code,403)
        response=self.client.post('/neu/onlineabruf/credentials/reveal',base_url=BASE,headers=HEADERS,data={'_csrf_token':token,'provider':'renault'})
        self.assertEqual(response.get_json()['username'],'synthetic-user')
        self.assertEqual(response.headers['Cache-Control'],'no-store')
        self.client.post('/neu/onlineabruf/credentials/delete',base_url=BASE,headers=HEADERS,data={'_csrf_token':token,'credential_provider':'renault'})
        self.assertFalse(self.workflow._online_credentials.has('renault'))


if __name__=='__main__':
    unittest.main()
