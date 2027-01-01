"""PDF hat Vorrang vor Online-Umsätzen; Quellenwechsel bleibt rücknehmbar."""
from dataclasses import replace
from datetime import datetime
import json
from uuid import uuid4

from portman_v10.application.contracts import ApplicationError, Conflict, ErrorCode, STATEMENT_CASH_HANDLERS
from portman_v10.application.online_banking import online_bank_reference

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
        'WHERE ed.event_id=? AND d.media_type=? '
        # V10-496: Ein Beleglink, den nur noch zurückgenommene Importe tragen, ist kein Nachweis.
        "AND (NOT EXISTS (SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id AND i.status='rolled_back' "
        'WHERE c.event_id=ed.event_id AND c.document_id=ed.document_id) '
        'OR EXISTS (SELECT 1 FROM import_contributions c LEFT JOIN imports i ON i.import_id=c.import_id '
        "WHERE c.event_id=ed.event_id AND c.document_id=ed.document_id AND (c.import_id IS NULL OR i.status<>'rolled_back'))) "
        'LIMIT 1',(event_id,MEDIA)).fetchone() is not None


def replaceable(connection, row):
    """Geldbuchung des Onlineabrufs, auch wenn Portman sie schon selbst zum Kauf ergänzt hat (V10-456, V10-474)."""
    if row['kind']=='CASH_BOOKING':
        return True
    return row['kind']=='BUY' and connection.execute(
        "SELECT 1 FROM positions p JOIN import_contributions c ON c.event_id=p.event_id AND c.field_name='position:'||p.position_id "
        "AND c.action='create' JOIN documents d ON d.document_id=c.document_id AND d.media_type=? "
        "WHERE p.event_id=? AND p.instrument_id IS NOT NULL LIMIT 1",(MEDIA,row['event_id'])).fetchone() is not None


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
    ref=online_bank_reference(dict(item.references).get('bank_reference'))
    other_ref=online_bank_reference(row['bank_reference'])
    if ref and other_ref:
        return ref == other_ref
    normalize=lambda value:' '.join((value or '').split()).casefold()
    return bool(normalize(item.purpose) and normalize(item.purpose)==normalize(row['purpose'])
                and (not item.counterparty or not row['counterparty'] or normalize(item.counterparty)==normalize(row['counterparty'])))


def other_online_payment(connection,item,row):
    """V10-447: Beide Bankreferenzen stammen aus dem Onlineabruf und sind verschieden – zwei echte Zahlungen."""
    ref=online_bank_reference(dict(item.references).get('bank_reference'))
    stored=online_bank_reference(row['bank_reference'])
    return bool(ref and stored and ref!=stored and has_online(connection,row['event_id']))


def returning_target(connection,item):
    """V10-493: Buchung derselben Bankzeile, die nach der Rücknahme ihres Abrufs ohne Beleg stehen geblieben ist (von Hand eingeordnet)."""
    external_id=dict(item.references).get('online_external_id')
    if not online(item) or not external_id:
        return None
    # Ältere und von Hand angelegte Beiträge enthalten einfachen Text statt JSON.
    candidate="json_extract(CASE WHEN json_valid(c.value_text) THEN c.value_text END,'$.candidate_id')"
    found=[row['event_id'] for row in matches(connection,item) if connection.execute(
        "SELECT 1 FROM import_contributions c JOIN imports i ON i.import_id=c.import_id AND i.status='rolled_back' "
        "JOIN documents d ON d.document_id=c.document_id AND d.media_type=? AND d.original_name=? "
        "WHERE c.event_id=? AND c.field_name='event' AND c.action='create' "
        f"AND substr({candidate},instr({candidate},':')+1)=? "
        "AND NOT EXISTS (SELECT 1 FROM import_contributions o JOIN imports r ON r.import_id=o.import_id "
        "WHERE o.event_id=c.event_id AND r.status='committed') LIMIT 1",(MEDIA,item.document_name,row['event_id'],external_id)).fetchone()]
    return found[0] if len(found)==1 else None


def evidence_since(connection,event_id,import_id,moment):
    """V10-506: Ein anderer übernommener Import hat diese Buchung nach ``moment`` belegt oder verändert."""
    return any(datetime.fromisoformat(row[0])>=datetime.fromisoformat(moment) for row in connection.execute(
        "SELECT c.created_at FROM import_contributions c JOIN imports i ON i.import_id=c.import_id AND i.status='committed' "
        "WHERE c.event_id=? AND c.import_id<>?",(event_id,import_id)))


def ignored_before(connection,item,event_ids):
    """V10-505: Diese Bankzeile wurde bei einem früheren Abruf wegen dieser Buchungen schon ignoriert.

    V10-506: Alle damals genannten Buchungen müssen noch passen, und keine darf seither einen weiteren Beleg bekommen haben;
    sonst kann sie inzwischen eine andere Zahlung sein, und Portman fragt erneut."""
    external_id=dict(item.references).get('online_external_id')
    movement=cash(item)
    if not online(item) or not external_id or movement is None:
        return False
    wanted=set(event_ids)
    latest={}
    for row in connection.execute(
            "SELECT r.import_id,r.candidate_id,r.decision_json,r.created_at FROM import_review_decisions r JOIN imports i ON i.import_id=r.import_id "
            "AND i.status='committed' WHERE substr(r.candidate_id,instr(r.candidate_id,':')+1)=? ORDER BY r.preview_revision",(external_id,)):
        latest[row['import_id'],row['candidate_id']]=json.loads(row['decision_json']).get('decision'),row['created_at']
    for (import_id,candidate_id),(decision,moment) in latest.items():
        if decision!='ignore':
            continue
        stored=connection.execute('SELECT normalized_preview_json FROM import_previews WHERE import_id=?',(import_id,)).fetchone()
        for value in json.loads(stored[0])['items'] if stored else ():
            if value['candidate_id']!=candidate_id or value.get('document_name')!=item.document_name:
                continue
            moved=[entry for entry in value.get('movements') or () if entry.get('movement_type')=='cash']
            if (len(moved)==1 and (moved[0].get('account_id'),moved[0].get('currency'),moved[0].get('date'))
                    ==(movement.account_id,movement.currency,movement.date.isoformat())):
                named={entry.get('related_event_id') for entry in value.get('conflicts') or ()}-{None}
                if named and named<=wanted and not any(evidence_since(connection,event_id,import_id,moment) for event_id in named):
                    return True
    return False


def skip_ignored(item):
    return replace(item,review_status='information',disposition='existing',conflicts=(),
        description='Online-Umsatz übersprungen: bei einem früheren Abruf als vorhandene Buchung ignoriert.')


def orphaned_purchase(connection,event_id):
    """V10-504: Kauf, der nach der Rücknahme aller seiner Belege stehen geblieben ist, weil er von Hand eingeordnet war."""
    return connection.execute(
        "SELECT 1 FROM events e WHERE e.event_id=? AND e.kind='BUY' AND EXISTS (SELECT 1 FROM import_contributions c "
        "JOIN imports i ON i.import_id=c.import_id AND i.status='rolled_back' WHERE c.event_id=e.event_id AND c.field_name='event' AND c.action='create') "
        "AND NOT EXISTS (SELECT 1 FROM import_contributions o JOIN imports r ON r.import_id=o.import_id "
        "WHERE o.event_id=e.event_id AND r.status='committed')",(event_id,)).fetchone() is not None


def adopt_purchase(connection,event_id,import_id,document_id,now):
    """V10-496: Der neue Abruf trägt auch die Stücke eines Kaufs, dessen früherer Abruf zurückgenommen wurde; sonst griffen
    weder Storno noch Rücknahme."""
    shares=connection.execute("SELECT p.position_id,p.account_id,p.instrument_id,p.quantity_decimal,p.effective_date FROM positions p "
        "WHERE p.event_id=? AND p.instrument_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM import_contributions c "
        "LEFT JOIN imports i ON i.import_id=c.import_id WHERE c.event_id=p.event_id AND c.field_name='position:'||p.position_id "
        "AND (i.status IS NULL OR i.status<>'rolled_back'))",(event_id,)).fetchall()
    if not shares:
        return
    fields=[(f"position:{row['position_id']}",'create',None,json.dumps({'account_id':row['account_id'],'currency':None,'amount':None,
        'instrument_id':row['instrument_id'],'quantity':row['quantity_decimal'],'effective_date':row['effective_date']},sort_keys=True)) for row in shares]
    if connection.execute("SELECT 1 FROM import_contributions WHERE event_id=? AND field_name='kind'",(event_id,)).fetchone() is None:
        fields.append(('kind','set','CASH_BOOKING','BUY'))
    for field,action,previous,value in fields:
        connection.execute("INSERT INTO import_contributions(contribution_id,import_id,event_id,document_id,source_kind,target_type,field_name,action,"
            "previous_value_text,value_text,created_at) VALUES(?,?,?,?,'import','event',?,?,?,?,?)",
            (uuid4().hex,import_id,event_id,document_id,field,action,previous,value,now))
    for row in shares:
        connection.execute("INSERT OR IGNORE INTO event_instrument_attributions(event_id,import_id,depot_account_id,instrument_id) VALUES(?,?,?,?)",
            (event_id,import_id,row['account_id'],row['instrument_id']))


def classify(connection,item,items=()):
    from .duplicate_evidence import NEEDS_DECISION, OWN_BOOKING, covering_opening, mark
    if online(item):
        if item.plugin_id == 'online.milesandmore':
            # V10-457: Zahlung an die Karte, die der Kartenausgleich schon als Gutschrift gebucht hat.
            from .card_settlement import settlement_credit_targets
            settled=settlement_credit_targets(connection,item,{(item.plugin_id,item.handler_id)})
            if len(settled)==1:
                return replace(item,review_status='information',disposition='existing',conflicts=(),
                    description='Online-Umsatz übersprungen: Gutschrift ist durch den Kartenausgleich schon gebucht.')
            if settled:
                return replace(item,disposition='conflict',review_status='needs_review',conflicts=tuple(Conflict(ErrorCode.POSSIBLE_DUPLICATE,
                    'Mehrere Gutschriften aus dem Kartenausgleich passen; bitte prüfen.',item.candidate_id,row['event_id']) for row in settled))
        same_day=[row for row in matches(connection,item) if not other_online_payment(connection,item,row)]
        targets=[row for row in same_day if has_pdf(connection,row['event_id'])]
        if targets:
            if len(targets) == 1 and strong_match(item, targets[0]):
                movement = cash(item)
                same_pdf_candidates = [other for other in items if online(other) and cash(other)
                    and (cash(other).account_id, cash(other).currency, cash(other).amount.text, cash(other).date)
                        == (movement.account_id, movement.currency, movement.amount.text, movement.date)
                    and strong_match(other, targets[0])]
                if len(same_pdf_candidates) <= 1:
                    return replace(item, review_status='information', disposition='existing', conflicts=(),
                        description='Online-Umsatz übersprungen: PDF-Buchung ist bereits vorhanden und bleibt unverändert.')
            return replace(item,disposition='conflict',references=mark(item.references,OWN_BOOKING),conflicts=(Conflict(ErrorCode.SOURCE_CONFLICT,
                'Mögliche PDF-Buchung vorhanden. PDF ist führend; Online-Umsatz prüfen und ignorieren.',item.candidate_id),),
                missing_fields=('PDF-/Online-Zuordnung ist nicht eindeutig',),missing_codes=('SOURCE_CONFLICT',),review_status='needs_review')
        online_targets = [row for row in same_day if has_online(connection, row["event_id"])]
        if online_targets:
            reference = online_bank_reference(dict(item.references).get("bank_reference"))
            external_id = dict(item.references).get("online_external_id")
            exact_targets = []
            for row in online_targets:
                same_external_id = external_id and connection.execute(
                    "SELECT 1 FROM event_documents ed JOIN documents d ON d.document_id=ed.document_id "
                    "WHERE ed.event_id=? AND d.media_type=? AND d.original_name=? "
                    "AND substr(ed.page_or_entry,instr(ed.page_or_entry,':')+1)=? LIMIT 1",
                    (row["event_id"], MEDIA, item.document_name, external_id)).fetchone()
                stored_reference = online_bank_reference(row["bank_reference"])
                if (same_external_id and not (reference and stored_reference and reference != stored_reference)) or (reference and reference == stored_reference):
                    exact_targets.append(row)
            if len(exact_targets) == 1:
                return replace(item, review_status="information", disposition="existing", conflicts=(),
                               description="Online-Umsatz übersprungen: identische Bankbuchung bereits vorhanden.")
            if ignored_before(connection, item, [row["event_id"] for row in online_targets]):
                return skip_ignored(item)
            # Derselbe Betrag am selben Tag kann bei zwei tatsächlichen Zahlungen vorkommen.
            return replace(item, disposition="conflict", review_status="needs_review", references=mark(item.references, OWN_BOOKING),
                           conflicts=tuple(Conflict(ErrorCode.POSSIBLE_DUPLICATE,
                               "Ähnliche Online-Buchung vorhanden; Bankreferenz oder Buchungsidentität unklar.",
                               item.candidate_id, row["event_id"]) for row in online_targets))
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
        targets=[row for row in matches(connection,item) if replaceable(connection,row) and has_online(connection,row['event_id']) and not has_pdf(connection,row['event_id'])]
        opening=covering_opening(item,items)
        # Stimmt der Alte Saldo desselben Tages schon mit der Online-Buchung überein, kann die Zeile eine weitere Zahlung sein.
        ask=bool(targets) and opening is not None and opening==cash(item).date
        if targets:
            return replace(item,references=mark(item.references,OWN_BOOKING,*((NEEDS_DECISION,) if ask else ())),
                disposition='complement' if len(targets)==1 and not ask else 'conflict',
                conflicts=tuple(Conflict(ErrorCode.POSSIBLE_DUPLICATE,
                    'Passende vorläufige Online-Buchung gefunden. PDF als führende Quelle zuordnen; keine zweite Geldbewegung.',item.candidate_id,row['event_id']) for row in targets))
    return None


def pair(connection,item,event_id):
    if not (item.kind=='CASH_BOOKING' and (item.plugin_id,item.handler_id) in STATEMENT_CASH_HANDLERS and pdf(connection,item.document_id)):
        return False
    if not has_online(connection,event_id):
        return False
    target=next((row for row in matches(connection,item) if row['event_id']==event_id and replaceable(connection,row)),None)
    if target is None:
        return False
    ref=online_bank_reference(dict(item.references).get('bank_reference'))
    online_ref=online_bank_reference(target['bank_reference'])
    return not (ref and online_ref and ref!=online_ref)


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
