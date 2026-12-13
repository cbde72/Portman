"""Anwendungsschnittstelle der Online-Kontoanbindung."""
from typing import Protocol
PROVIDERS = {'ing':'ING', 'baader':'Baader / ZERO', 'comdirect':'comdirect', 'renault':'Renault Bank direkt'}


class OnlineBankingError(ValueError):
    pass


class OnlineBankingService(Protocol):
    def online_credentials_status(self) -> dict: ...
    def reveal_online_credentials(self, provider: str) -> dict: ...
    def delete_online_credentials(self, provider: str) -> None: ...
    def start_online_fetch(self, owner: str, values: dict) -> str: ...
    def online_status(self, owner: str, identity: str, *, page: int = 1, query: str = '') -> dict: ...
    def submit_online_tan(self, owner: str, identity: str, tan: str) -> None: ...
    def cancel_online_fetch(self, owner: str, identity: str) -> None: ...
    def get_online_document(self, owner: str, identity: str, document_id: str) -> tuple[str, bytes]: ...
    def start_online_import(self, owner: str, identity: str, assignments: dict, *, include_documents: bool = False): ...
    def migrate_online_credentials(self, legacy_directory: str | None = None) -> int: ...


class OfflineOnlineService:
    """Explizit offline bleibender Ersatz für die synthetische Testanwendung."""
    def online_credentials_status(self):
        return {'available':False,'providers':{}}

    def _online_disabled(self, *args, **kwargs):
        raise OnlineBankingError('Onlinebanking ist in dieser Testanwendung nicht aktiviert.')

    reveal_online_credentials = _online_disabled
    delete_online_credentials = _online_disabled
    start_online_fetch = _online_disabled
    online_status = _online_disabled
    submit_online_tan = _online_disabled
    cancel_online_fetch = _online_disabled
    get_online_document = _online_disabled
    start_online_import = _online_disabled
    migrate_online_credentials = _online_disabled
