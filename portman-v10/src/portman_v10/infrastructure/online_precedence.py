"""PDF hat Vorrang vor Online-Umsätzen; Quellenwechsel bleibt rücknehmbar."""
from dataclasses import replace
import json
from uuid import uuid4

from portman_v10.application.contracts import ApplicationError, Conflict, ErrorCode, STATEMENT_CASH_HANDLERS

MEDIA = 'application/vnd.portman.online+json'
FIELDS = ('counterparty','purpose','original_text','counterparty_evidence_ids_json','purpose_evidence_ids_json','value_date')


def online(item):
    return bool(item.plugin_id and item.plugin_id.startswith('online.') and item.kind == 'CASH_BOOKING')


def pdf(connection, document_id):
    row=connection.execute('SELECT media_type FROM documents WHERE document_id=?',(document_id,)).fetchone()
    return bool(row and row[0]=='application/pdf')


def has_pdf(connection, event_id, excluded=()):
    rows=connection.execute('SELECT DISTINCT ed.document_id,c.import_id FROM event_documents ed JOIN documents d ON d.document_id=ed.document_id '
        'JOIN import_contributions c ON c.event_id=ed.event_id AND c.document_id=ed.document_id '
        'JOIN imports i ON i.import_id=c.import_id WHERE ed.event_id=? AND d.media_type=\'application/pdf\' AND i.status IN (\'committed\',\'preview\')',(event_id,)).fetchall()
    return {row['document_id'] for row in rows if row['import_id'] not in excluded}


def has_online(connection, event_id):
    return connection.execute('SELECT 1 FROM event_documents ed JOIN documents d ON d.document_id=ed.document_id '
        'WHERE ed.event_id=? AND d.media_type=? LIMIT 1',(event_id,MEDIA)).fetchone() is not None


def cash(item):
    values=[m for m in item.movements if m.movement_type=='cash']
    return values[0] if len(values)==1 and values[0].account_id and values[0].amount and values[0].date else None


def matches(connection,item):
    movement=cash(item)
    if movement is None:
        return ()
    return connection.execute('SELECT DISTINCT e.* FROM events e JOIN positions p ON p.event_id=e.event_id '
        'WHERE p.account_id=? AND p.currency=? AND p.amount_decimal=? COLLATE PORTMAN_DECIMAL AND e.booking_date=? '
        'AND p.instrument_id IS NULL ORDER BY e.event_id',
        (movement.account_id,movement.currency,movement.amount.text,movement.date.isoformat())).fetchall()


def strong_match(item,row):
    ref=dict(item.references).get('bank_reference')
    if ref and row['bank_reference'] and ref==row['bank_reference']:
        return True
    normalize=lambda value:' '.join((value or '').split()).casefold()
    return bool(normalize(item.purpose) and normalize(item.purpose)==normalize(row['purpose'])
                and (not item.counterparty or not row['counterparty'] or normalize(item.counterparty)==normalize(row['counterparty'])))


def classify(connection,item,items=()):
    if online(item):
        targets=[row for row in matches(connection,item) if has_pdf(connection,row['event_id'])]
        if targets:
            if len(targets)==1 and strong_match(item,targets[0]):
                return replace(item,review_status='information',disposition='existing',conflicts=(),
                    description='Online-Umsatz übersprungen: PDF-Buchung ist bereits vorhanden und bleibt unverändert.')
            return replace(item,disposition='conflict',conflicts=(Conflict(ErrorCode.SOURCE_CONFLICT,
                'Mögliche PDF-Buchung vorhanden. PDF ist führend; Online-Umsatz prüfen und ignorieren.',item.candidate_id),),
                missing_fields=('PDF-/Online-Zuordnung ist nicht eindeutig',),missing_codes=('SOURCE_CONFLICT',),review_status='needs_review')
        # PDF und Onlineabruf können gemeinsam in derselben Vorschau liegen.
        movement=cash(item)
        for other in items:
            other_cash=cash(other)
            if not other_cash or not movement or not pdf(connection,other.document_id):
                continue
            same=(movement.account_id,movement.currency,movement.amount.text,movement.date)==(other_cash.account_id,other_cash.currency,other_cash.amount.text,other_cash.date)
            if same:
                row={'bank_reference':dict(other.references).get('bank_reference'),'purpose':other.purpose,'counterparty':other.counterparty}
                if strong_match(item,row):
                    return replace(item,review_status='information',conflicts=(),description='Online-Umsatz übersprungen: PDF-Buchung derselben Vorschau ist führend.')
                return replace(item,disposition='conflict',review_status='needs_review',missing_fields=('PDF-/Online-Zuordnung prüfen',),
                    missing_codes=('SOURCE_CONFLICT',),conflicts=(Conflict(ErrorCode.SOURCE_CONFLICT,'Mögliche PDF-Buchung in derselben Vorschau; Online-Umsatz nicht zusätzlich buchen.',item.candidate_id),))
    elif item.kind=='CASH_BOOKING' and (item.plugin_id,item.handler_id) in STATEMENT_CASH_HANDLERS and pdf(connection,item.document_id):
        targets=[row for row in matches(connection,item) if row['kind']=='CASH_BOOKING' and has_online(connection,row['event_id']) and not has_pdf(connection,row['event_id'])]
        if targets:
            return replace(item,disposition='complement' if len(targets)==1 else 'conflict',
                conflicts=tuple(Conflict(ErrorCode.POSSIBLE_DUPLICATE,
                    'Passende vorläufige Online-Buchung gefunden. PDF als führende Quelle zuordnen; keine zweite Geldbewegung.',item.candidate_id,row['event_id']) for row in targets))
    return None


def pair(connection,item,event_id):
    if not (item.kind=='CASH_BOOKING' and (item.plugin_id,item.handler_id) in STATEMENT_CASH_HANDLERS and pdf(connection,item.document_id)):
        return False
    if not has_online(connection,event_id):
        return False
    target=next((row for row in matches(connection,item) if row['event_id']==event_id and row['kind']=='CASH_BOOKING'),None)
    if target is None:
        return False
    ref=dict(item.references).get('bank_reference')
    return not (ref and target['bank_reference'] and ref!=target['bank_reference'])


def guard_online_link(connection,item,event_id):
    if online(item) and has_pdf(connection,event_id):
        raise ApplicationError(ErrorCode.SOURCE_CONFLICT,'Online-Umsätze dürfen keine vorhandene PDF-Buchung verändern.')


def capture(connection,event_id):
    event=connection.execute('SELECT * FROM events WHERE event_id=?',(event_id,)).fetchone()
    return {'fields':{key:event[key] for key in FIELDS},'roles':{row['document_id']:row['source_role'] for row in connection.execute(
        'SELECT document_id,source_role FROM event_documents WHERE event_id=?',(event_id,))}}


def manual_field(connection,event_id,field):
    field=field.removesuffix('_evidence_ids_json')
    return connection.execute("SELECT 1 FROM import_contributions WHERE event_id=? AND source_kind='manual' AND field_name=? LIMIT 1",
        (event_id,field)).fetchone() is not None


def promote(connection,item,event_id,import_id,now,before):
    if before is None:
        return
    values={key:getattr(item,key) for key in ('counterparty','purpose','original_text')}
    for key in ('counterparty','purpose'):
        values[key+'_evidence_ids_json']=json.dumps(getattr(item,key+'_evidence_ids'))
    value_days = {value.value for value in item.dates if value.meaning=='value_date' and value.value is not None}
    value_days.update(movement.value_date for movement in item.movements if movement.value_date is not None)
    if len(value_days)>1:
        raise ApplicationError(ErrorCode.SOURCE_CONFLICT,'PDF nennt widersprüchliche Valutadaten.')
    values['value_date'] = next(iter(value_days)).isoformat() if value_days else before['fields']['value_date']
    for key in FIELDS:
        if manual_field(connection,event_id,key):
            values[key]=before['fields'][key]
    connection.execute('UPDATE events SET counterparty=?,purpose=?,original_text=?,counterparty_evidence_ids_json=?,purpose_evidence_ids_json=?,value_date=?,counterparty_key=NULL,revision=revision+1 WHERE event_id=?',
        (*(values[key] for key in FIELDS),event_id))
    connection.execute("UPDATE event_documents SET source_role=CASE WHEN document_id=? THEN 'primary' ELSE 'complement' END WHERE event_id=?",
        (item.document_id,event_id))
    after=capture(connection,event_id)
    connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,previous_value_text,value_text,created_at) VALUES(?,?,?,?,'import','event','online_pdf_priority','set',?,?,?)",
        (uuid4().hex,import_id,event_id,item.document_id,json.dumps(before,sort_keys=True),json.dumps(after,sort_keys=True),now))


def restore(connection,contribution,excluded):
    event_id=contribution['event_id']
    if not connection.execute('SELECT 1 FROM events WHERE event_id=?',(event_id,)).fetchone():
        return
    remaining=has_pdf(connection,event_id,excluded)
    if remaining:
        chosen=sorted(remaining)[0]
        connection.execute("UPDATE event_documents SET source_role=CASE WHEN document_id=? THEN 'primary' ELSE 'complement' END WHERE event_id=?",(chosen,event_id))
        return
    before=json.loads(contribution['previous_value_text'])
    after=json.loads(contribution['value_text'])
    current=capture(connection,event_id)
    # Unabhängige spätere Änderungen bleiben erhalten.
    for field in FIELDS:
        if current['fields'][field]==after['fields'][field] and not manual_field(connection,event_id,field):
            connection.execute(f'UPDATE events SET {field}=?,revision=revision+1 WHERE event_id=?',(before['fields'][field],event_id))
    for document_id,role in before['roles'].items():
        connection.execute('UPDATE event_documents SET source_role=? WHERE event_id=? AND document_id=?',(role,event_id,document_id))
