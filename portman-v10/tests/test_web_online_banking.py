"""Webabläufe mit isolierter SQLite-Datei und synthetischen Bank-/Credential-Daten."""
from copy import deepcopy
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from portman_v10.application.contracts import AccountInput
from portman_v10.infrastructure.import_workflow import ImportWorkflow
from portman_v10.infrastructure.sqlite_store import SQLiteStore
from portman_v10.infrastructure.online_jobs import source_key
from portman_v10.web.server import create_app
from test_online_banking import batch

BASE='http://127.0.0.1:8765'
HEADERS={'Origin':BASE,'Referer':BASE+'/neu/onlineabruf'}


class Credentials:
    available=True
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
        self.assertIn('Importvorschau erstellen',html)
        self.assertNotIn('tx.slice(0,250)',html)
        if shutil.which('node'):
            for script in re.findall(r'<script[^>]*>(.*?)</script>',html,re.S):
                if script.strip():
                    result=subprocess.run(['node','--check','-'],input=script,text=True,capture_output=True)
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
        self.assertEqual(self.workflow.get_job(job_id).state,'needs_review')
        self.assertEqual(self.workflow.online_status(owner,identity)['result']['sources'][0]['account_id'],self.account.account_id)
        duplicate=self.client.post('/neu/onlineabruf/import',base_url=BASE,headers=HEADERS,
            data={'_csrf_token':token,'account_'+key:self.account.account_id})
        self.assertEqual(duplicate.headers['Location'],response.headers['Location'])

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
