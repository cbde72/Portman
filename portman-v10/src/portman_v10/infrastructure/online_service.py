"""Online-Anwendungsfälle; Weboberflächen greifen nur auf diese Workflow-Methoden zu."""
import base64
from dataclasses import asdict
import json
import os
from uuid import uuid4

from portman_v10.application.contracts import DocumentUpload, ImportStart
from portman_v10.application.online_banking import PROVIDERS, OnlineBankingError
from .online_jobs import OnlineBankingJobs, source_key
from .windows_credentials import WindowsBankCredentialStore, CredentialStoreError


class OnlineServiceMixin:
    def _online_runtime(self):
        with self._lock:
            if not hasattr(self,'_online_jobs'):
                self._online_jobs = OnlineBankingJobs()
                self._online_credentials = WindowsBankCredentialStore(self.storage.root)
            return self._online_jobs,self._online_credentials

    def online_credentials_status(self):
        _,store = self._online_runtime()
        try:
            return {'available':store.available,'providers':{provider:store.has(provider) for provider in PROVIDERS}}
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None

    def reveal_online_credentials(self, provider):
        _,store = self._online_runtime()
        try:
            return store.load(provider)
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None

    def delete_online_credentials(self, provider):
        _,store = self._online_runtime()
        try:
            store.delete(provider)
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None

    def start_online_fetch(self, owner, values):
        jobs,store = self._online_runtime()
        values = dict(values)
        provider = values.get('provider','')
        try:
            if provider == 'all':
                values['_connections'] = [(bank,store.load(bank)) for bank in PROVIDERS if store.has(bank)]
            elif provider in PROVIDERS:
                resolved = store.load(provider) if store.available else {}
                fields = ('username','pin','client_id','client_secret') if provider == 'comdirect' else ('username','pin','product_id')
                for key in fields:
                    typed_key = ('comdirect_' if provider == 'comdirect' else 'fints_')+key if key in {'username','pin'} else key
                    value = values.get(typed_key,'')
                    if value.strip():
                        resolved[key] = value.strip() if key in {'username','product_id','client_id'} else value
                if values.get('remember_credentials') == '1':
                    store.save(provider,resolved)
                values.update(resolved)
            return jobs.start(owner,values)
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None
        finally:
            values.clear()

    def online_status(self, owner, identity, *, page=1, query=''):
        status = self._online_runtime()[0].status(owner,identity,page=page,query=query)
        if status['result']:
            bindings = self._online_bindings()
            for source in status['result'].get('sources',[]):
                source['account_id'] = bindings.get(source['key'],'')
        return status

    def _online_bindings(self, assignments=None):
        path = self.storage.root/'online-account-assignments.json'
        with self._lock:
            try:
                values = json.loads(path.read_text(encoding='utf-8'))
                if not isinstance(values,dict):
                    values = {}
            except (OSError,ValueError):
                values = {}
            if assignments is not None:
                values.update(assignments)
                temporary = path.with_name('.online-assignments-'+uuid4().hex+'.tmp')
                try:
                    with temporary.open('x',encoding='utf-8') as stream:
                        json.dump(values,stream,sort_keys=True)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary,path)
                finally:
                    temporary.unlink(missing_ok=True)
            return values

    def migrate_online_credentials(self, legacy_directory=None):
        _,store = self._online_runtime()
        copied = 0
        try:
            for provider in PROVIDERS:
                if store.has(provider):
                    continue
                values = store.load_v09(provider,legacy_directory) if legacy_directory else WindowsBankCredentialStore().load(provider)
                if values:
                    store.save(provider,values)
                    copied += 1
            return copied
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None

    def submit_online_tan(self, owner, identity, tan):
        return self._online_runtime()[0].submit_tan(owner,identity,tan)

    def cancel_online_fetch(self, owner, identity):
        return self._online_runtime()[0].cancel(owner,identity)

    def get_online_document(self, owner, identity, document_id):
        for provider,batch in self._online_runtime()[0].batches(owner,identity):
            for document in batch.documents:
                if source_key(provider,document.external_id+document.account) == document_id:
                    content = base64.b64decode(document.content_b64,validate=True)
                    if not content.startswith(b'%PDF-') or b'%%EOF' not in content[-4096:]:
                        raise OnlineBankingError('Das gelieferte Dokument ist kein vollständiges PDF.')
                    return document.title,content
        raise OnlineBankingError('Dokument nicht gefunden oder Abruf abgelaufen.')

    def start_online_import(self, owner, identity, assignments, *, include_documents=False):
        jobs,_ = self._online_runtime()
        # Derselbe Abruf kann nicht durch Doppelklick zwei Vorschauen anlegen.
        with self._lock, jobs._condition:
            job = jobs._owned(owner,identity)
            if job['import_job']:
                return self.get_job(job['import_job'])
            entries = jobs.batches(owner,identity)
            documents = []
            targets = {}
            for provider,batch in entries:
                if batch.errors:
                    continue
                for source in batch.account_names:
                    key = source_key(provider,source)
                    target = assignments.get(key)
                    if not target:
                        continue
                    if target in targets and targets[target] != key:
                        raise OnlineBankingError('Mehrere Bankkonten dürfen nicht demselben V10-Konto zugeordnet werden.')
                    targets[target] = key
                    account = self.get_account(target)
                    if not account.active:
                        raise OnlineBankingError('Bitte ein aktives V10-Zielkonto wählen.')
                    if batch.snapshots and (account.kind != 'position' or account.subtype != 'depot'):
                        raise OnlineBankingError('Depotbestände benötigen ein V10-Depot.')
                    if (batch.transactions or batch.balances) and account.kind != 'cash':
                        raise OnlineBankingError('Kontoumsätze und Salden benötigen ein V10-Geldkonto.')
                    payload = {'format':'portman-online-1','provider':provider,'source':source,'account_id':target,
                        'batch':{key:asdict(batch)[key] for key in ('transactions','balances','snapshots','warnings')}}
                    content = json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')
                    if batch.transactions or batch.balances or batch.snapshots:
                        document,_ = self.storage.add(DocumentUpload(PROVIDERS[provider]+'-Onlineabruf.bank.json',content),online=True)
                        documents.append(document.document_id)
                    if include_documents:
                        for item in batch.documents:
                            _,content = self.get_online_document(owner,identity,source_key(provider,item.external_id+item.account))
                            result = self.upload_document(DocumentUpload(item.title+'.pdf',content))
                            documents.append(result.document.document_id)
            if not documents:
                raise OnlineBankingError('Bitte mindestens eine fehlerfreie Bankquelle einem V10-Konto zuordnen.')
            imported = self.start_import(ImportStart(tuple(dict.fromkeys(documents))))
            job['import_job'] = imported.job_id
            self._online_bindings({key:target for target,key in targets.items()})
            return imported
