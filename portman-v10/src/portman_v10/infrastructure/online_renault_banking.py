"""Lesender FinTS-Abruf für Renault Bank direkt."""
from .online_ing_banking import create_client as create_fints_client, fetch_ing

ENDPOINT = 'https://fints2.atruvia.de/cgi-bin/hbciservlet'
BANK_CODE = '30520037'
BIC = 'RCIDDE3NPAY'


def create_client(user, pin, product_id, cancelled):
    return create_fints_client(user, pin, product_id, cancelled,
        endpoint=ENDPOINT, bank_code=BANK_CODE, bank='Renault Bank direkt')


def fetch_renault(user, pin, product_id, *, source_root, challenge=None, client_factory=create_client, **options):
    options['fetch_documents'] = False
    return fetch_ing(user, pin, product_id, source_root=source_root, challenge=challenge,
        client_factory=client_factory, bank='Renault Bank direkt', bank_code=BANK_CODE,
        bank_bic=BIC, source_prefix='renault', **options)
