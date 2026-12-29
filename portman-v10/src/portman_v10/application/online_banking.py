"""Anwendungsschnittstelle der Online-Kontoanbindung."""
from typing import Protocol
import re
PROVIDERS = {'ing':'ING', 'baader':'Baader / ZERO', 'comdirect':'comdirect', 'renault':'Renault Bank direkt', 'milesandmore':'Miles & More', 'fnz':'FNZ Bank'}
# Bankkontext der Konto-/Depotkennungen im Kontenstamm
IDENTIFIER_CONTEXTS = {'ing':'ing', 'baader':'baader bank', 'comdirect':'comdirect', 'renault':'renault bank direkt', 'milesandmore':'miles & more',
                       'fnz':'fnz bank'}


def credential_fields(provider) -> tuple[str, ...]:
    if provider == 'comdirect':
        return ('username', 'pin', 'client_id', 'client_secret')
    if provider == 'fnz':
        return ('username', 'pin')
    return ('username', 'pin', 'product_id') + (('tan_medium',) if provider == 'milesandmore' else ())


def online_bank_reference(value) -> str:
    """Platzhalter bleiben Quelleninformation und besitzen keine Buchungsidentität."""
    reference = str(value or "").strip()
    if reference.casefold() in {"nonref", "notprovided", "not provided", "nicht angegeben"} or (
            reference and set(reference) == {"0"}):
        return ""
    return reference


def ing_security_movement(text: str):
    """Eindeutig bezeichnete ING-Wertpapierbewegung mit eigener ISIN im Buchungstext."""
    match = re.search(r"WP\.ABRECHNUNG\s+\d+\s*(Kauf|Verkauf)\s*ISIN\s*([A-Z]{2}[A-Z0-9]{9}\d)",
                      text or "", re.IGNORECASE)
    if match:
        return ("SECURITY_BUY" if match[1].casefold() == "kauf" else "SECURITY_SELL", match[2].upper())
    match = re.search(r"Zins/Dividende\s*ISIN\s*([A-Z]{2}[A-Z0-9]{9}\d)", text or "", re.IGNORECASE)
    return ("DIVIDEND_CREDIT", match[1].upper()) if match else (None, None)


class OnlineBankingError(ValueError):
    pass


class OnlineBankingService(Protocol):
    def online_credentials_status(self) -> dict: ...
    def reveal_online_credentials(self, provider: str) -> dict: ...
    def online_credential_metadata(self, provider: str) -> dict: ...
    def save_online_credentials(self, provider: str, values: dict) -> dict: ...
    def save_online_assignments(self, owner: str, identity: str, assignments: dict) -> None: ...
    def delete_online_credentials(self, provider: str) -> None: ...
    def start_online_fetch(self, owner: str, values: dict) -> str: ...
    def online_status(self, owner: str, identity: str, *, page: int = 1, query: str = '') -> dict: ...
    def submit_online_tan(self, owner: str, identity: str, tan: str) -> None: ...
    def cancel_online_fetch(self, owner: str, identity: str) -> None: ...
    def get_online_document(self, owner: str, identity: str, document_id: str) -> tuple[str, bytes]: ...
    def start_online_import(self, owner: str, identity: str, assignments: dict, *, include_documents: bool = False): ...
    def automatically_commit_online_import(self, job): ...
    def online_history_plan(self) -> list[dict]: ...
    def confirm_online_balances(self, owner: str, identity: str) -> list[str]: ...
    def migrate_online_credentials(self, legacy_directory: str | None = None) -> int: ...


class OfflineOnlineService:
    """Explizit offline bleibender Ersatz für die synthetische Testanwendung."""
    def online_credentials_status(self):
        return {'available':False,'windows':False,'providers':{}}

    def _online_disabled(self, *args, **kwargs):
        raise OnlineBankingError('Onlinebanking ist in dieser Testanwendung nicht aktiviert.')

    reveal_online_credentials = _online_disabled
    online_credential_metadata = _online_disabled
    save_online_credentials = _online_disabled
    save_online_assignments = _online_disabled
    delete_online_credentials = _online_disabled
    start_online_fetch = _online_disabled
    online_status = _online_disabled
    submit_online_tan = _online_disabled
    cancel_online_fetch = _online_disabled
    get_online_document = _online_disabled
    start_online_import = _online_disabled
    automatically_commit_online_import = _online_disabled
    confirm_online_balances = _online_disabled

    def online_history_plan(self):
        return []
    migrate_online_credentials = _online_disabled
