"""Native Bank-API-Daten in die vorhandene V10-Importvorschau übersetzen."""
from datetime import date
from decimal import Decimal
import json

from portman_v10.application.contracts import (
    ApplicationError, ErrorCode, ImportDocumentResult, PreviewDate, PreviewEvidence, PreviewIssue,
    PreviewItem, PreviewMovement, PreviewReportPosition, PreviewReportSnapshot,
)
from portman_v10.application.online_banking import PROVIDERS, online_bank_reference, ing_security_movement
from portman_v10.domain.values import ExactValue, canonical_decimal
from .sqlite_store import _valid_isin

FORMAT = 'portman-online-1'


def exact(value):
    if not isinstance(value,str):
        raise ApplicationError(ErrorCode.INVALID_DOCUMENT,'Online-Beträge müssen exakte Dezimalstrings sein.')
    try:
        # Banken liefern „1234.50“; die Übernahme verlangt Dezimaltext ohne überflüssige Nullen (V10-05).
        return ExactValue(canonical_decimal(format(Decimal(value),'f')))
    except (ValueError,ArithmeticError):
        raise ApplicationError(ErrorCode.INVALID_DOCUMENT,'Ungültiger Online-Zahlenwert.') from None


def load_dataset(content):
    try:
        data = json.loads(content)
        if data['format'] != FORMAT or data['provider'] not in PROVIDERS or not isinstance(data['account_id'],str):
            raise ValueError
        if not isinstance(data['source'],str) or not isinstance(data['batch'],dict):
            raise ValueError
        return data
    except (ValueError,TypeError,KeyError):
        raise ApplicationError(ErrorCode.INVALID_DOCUMENT,'Ungültiger gespeicherter Onlineabruf.') from None


def parse_dataset(store, document_id, path, name):
    data = load_dataset(path.read_bytes())
    provider, source, target, batch = (data[key] for key in ('provider','source','account_id','batch'))
    account = store.get_account(target)
    if not account.active:
        raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT,'Das gewählte Online-Zielkonto ist deaktiviert.')
    plugin = 'online.'+provider
    items = []
    def proof(key, row):
        return PreviewEvidence(document_id+':'+key,1,key,json.dumps(row,ensure_ascii=False,sort_keys=True),'Bank-API')
    def common(key, row):
        evidence = proof(key,row)
        return dict(candidate_id=document_id+':'+key,disposition='unclassified',account_ids=(target,),instrument_ids=(),amounts=(),
            document_id=document_id,document_name=name,document_type=PROVIDERS[provider]+' Onlineabruf',
            plugin_id=plugin,plugin_version='1',handler_id='transactions',parser_schema_version=FORMAT,
            source_evidence=(evidence,),review_status='complete_candidate')
    for row in batch.get('transactions',[]):
        if row['account'] != source or account.kind != 'cash' or account.currency != row['currency']:
            raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT,'Online-Umsatz und Zielkonto passen nicht zusammen.')
        booked = date.fromisoformat(row['date'])
        if booked > date.today() or row.get('kind') != 'BANK_BOOKING':
            raise ApplicationError(ErrorCode.INVALID_DOCUMENT,'Online-Umsatz ist keine bestätigte vergangene Kontobuchung.')
        value_date = date.fromisoformat(row['value_date']) if row.get('value_date') else None
        amount = exact(row['amount'])
        evidence_id = document_id+':'+row['external_id']
        reported_reference = str(row.get('bank_reference') or '').strip()
        reference = online_bank_reference(reported_reference)
        refs = (('bank_reference',reference or None),('bank_reference_status','RECOGNIZED' if reference else 'UNKNOWN'),
                ('online_external_id',row['external_id']),('online_source',source))
        if reported_reference and not reference:
            refs += (('online_reported_bank_reference', reported_reference),)
        original = row.get('raw_text') or row.get('purpose') or row.get('booking_text') or ''
        common_values = common(row['external_id'], row)
        direction, isin = ing_security_movement(original) if provider == 'ing' else (None, None)
        if isin:
            instruments = store.match_instrument_identifier('ISIN', 'standard', isin)
            if len(instruments) == 1:
                common_values['instrument_ids'] = instruments
                refs += (('security_isin', isin),)
        items.append(PreviewItem(**common_values,kind='CASH_BOOKING',effective_dates=(booked,),
            description=row.get('purpose') or row.get('operation') or 'Online-Kontobuchung',
            movements=(PreviewMovement('cash',amount,row['currency'],account_id=target,account_reference=source,
                date=booked,date_meaning='booking_date',status='ACTUAL',status_evidence_ids=(evidence_id,),direction=direction,
                booking_date=booked,booking_date_evidence_ids=(evidence_id,),value_date=value_date,
                value_date_evidence_ids=(evidence_id,) if value_date else (),account_assignment='user_hint',account_context=provider),),
            dates=(PreviewDate(booked,'booking_date'),)+((PreviewDate(value_date,'value_date'),) if value_date else ()),references=refs,
            original_text=original,counterparty=row.get('counterparty') or None,purpose=row.get('purpose') or None))
    for index,row in enumerate(batch.get('snapshots',[])):
        if row['account'] != source or account.kind != 'position' or account.subtype != 'depot':
            raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT,'Online-Depot und Zielkonto passen nicht zusammen.')
        as_of = date.fromisoformat(row['as_of'])
        if as_of > date.today() or row.get('complete') is not True:
            raise ApplicationError(ErrorCode.INCOMPLETE_RESULT,'Online-Depotbestand ist nicht vollständig bestätigt.')
        positions = []
        for position in row['positions']:
            isin = position.get('isin')
            if not _valid_isin(isin) or position.get('currency') != 'EUR':
                raise ApplicationError(ErrorCode.INCOMPLETE_RESULT,'Online-Depotposition besitzt keine gültige ISIN oder EUR-Bewertung.')
            quantity = exact(position['quantity'])
            if Decimal(quantity.text) < 0:
                raise ApplicationError(ErrorCode.INCOMPLETE_RESULT,'Online-Depotposition hat eine negative Stückzahl.')
            matches = store.match_instrument_identifier('ISIN','standard',isin)
            if len(matches) > 1:
                raise ApplicationError(ErrorCode.INCOMPLETE_RESULT,'Online-Instrument ist mehrdeutig zugeordnet.')
            positions.append(PreviewReportPosition(matches[0] if matches else None,isin,position.get('name'),quantity,
                market_value=exact(position['value']) if position.get('value') is not None else None,
                market_value_currency='EUR',purchase_value=exact(position['cost']) if position.get('cost') is not None else None,
                purchase_value_currency='EUR' if position.get('cost') is not None else None,
                security_identifier_type='ISIN',security_wkn=position.get('wkn') or None,parser_position_id=isin))
        if len({p.security_id for p in positions}) != len(positions):
            raise ApplicationError(ErrorCode.INCOMPLETE_RESULT,'Doppelte ISIN im Online-Depotbestand.')
        common_values = common('snapshot-'+str(index),row)
        common_values.update(handler_id='holdings',review_status='needs_review')
        items.append(PreviewItem(**common_values,kind='DEPOT_REPORT_SNAPSHOT',effective_dates=(as_of,),
            description='Vollständiger Online-Depotbestand zum Abrufzeitpunkt',
            warnings=(PreviewIssue('ONLINE_RETRIEVAL_DATE','WARNING','Stichtag ist der Abruftag. Bestand ausdrücklich bestätigen.'),)
                     + tuple(PreviewIssue('ONLINE_SNAPSHOT_WARNING','WARNING',message) for message in row.get('warnings',[])),
            report_snapshot=PreviewReportSnapshot(document_id+':snapshot-'+str(index),target,None,as_of,tuple(positions),True)))
    # Salden sind Beobachtungen, keine zusätzlichen Geldbewegungen oder künstlichen Korrekturen.
    for index,row in enumerate(batch.get('balances',[])):
        if row['account'] != source or account.kind != 'cash':
            raise ApplicationError(ErrorCode.UNRESOLVED_ACCOUNT,'Online-Saldo und Zielkonto passen nicht zusammen.')
        values = common('balance-'+str(index),row)
        values.update(review_status='information',handler_id='balance')
        items.append(PreviewItem(**values,kind='ACCOUNT_SNAPSHOT',effective_dates=(),
            description=f"Banksaldo {row['value']} EUR · {row['sheet']} (Vergleichsinformation)",original_text=json.dumps(row,ensure_ascii=False)))
    result = ImportDocumentResult(document_id,name,'parsed' if items else 'information',PROVIDERS[provider]+' Onlineabruf',plugin,'1',
                                  'transactions',FORMAT,tuple(batch.get('warnings',[])))
    return result,tuple(items),()
