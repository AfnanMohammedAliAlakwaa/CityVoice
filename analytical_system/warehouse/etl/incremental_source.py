"""Read pending committed source events and the affected dependency closure.

Events are acknowledged individually after destination commit. Sequence IDs are
not used as a commit watermark: a lower ID committing late remains pending.
"""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from django.db import connections, transaction
from .. import models as m
from .source import QUERIES, SOURCE_ALIAS
from .change_contract import TABLES, CONTRACT_VERSION

ACK_ALIAS = 'cityvoice_etl_ack_writer'

def source_identity(config):
    # Credentials deliberately excluded; rotating a password does not reset CDC.
    return hashlib.sha256(json.dumps({k:str(config.get(k,'')) for k in ('HOST','PORT','NAME')},sort_keys=True).encode()).hexdigest()

def dict_rows(cursor):
    names=[c[0] for c in cursor.description]
    return [dict(zip(names,row)) for row in cursor.fetchall()]

def tracking_contract(cursor):
    cursor.execute('SELECT epoch,contract_version FROM public.cv_etl_tracking_meta WHERE id=1')
    row=cursor.fetchone()
    if not row or row[1]!=CONTRACT_VERSION:
        raise ValueError('Incremental source tracking contract is missing or incompatible; apply operational migrations.')
    cursor.execute("SELECT tgname,tgenabled FROM pg_trigger WHERE NOT tgisinternal AND (tgname LIKE 'cv_etl_row_%' OR tgname LIKE 'cv_etl_truncate_%')")
    enabled={name for name,mode in cursor.fetchall() if mode in ('O','A')}
    expected={f'cv_etl_{kind}_{entity}' for entity in TABLES for kind in ('row','truncate')}
    if not expected.issubset(enabled):
        raise ValueError('A source change-capture trigger is missing or disabled; incremental ETL stopped.')
    epoch = str(row[0])
    cursor.execute("SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=ANY(%s::text[])",[[table for table,_ in TABLES.values()]])
    available={}
    for table,column in cursor.fetchall():available.setdefault(table,set()).add(column)
    if any(not set(watched.split(',')).issubset(available.get(table,set())) for table,watched in TABLES.values()):
        raise ValueError('The operational schema no longer matches the CDC contract; review source migrations before continuing.')
    return epoch

def pending_events(cursor,consumer_id,limit=None):
    query='''SELECT e.id,e.entity,e.record_id,e.operation,e.changed_fields,e.old_links,e.new_links
      FROM public.cv_etl_change_log e
      WHERE NOT EXISTS (SELECT 1 FROM public.cv_etl_delivery_ack a
        WHERE a.consumer_id=%s::uuid AND a.event_id=e.id)
      ORDER BY e.id'''
    params=[str(consumer_id)]
    if limit is not None:query+=' LIMIT %s';params.append(limit)
    cursor.execute(query,params)
    rows=dict_rows(cursor)
    for row in rows:
        if row['entity'] not in TABLES:raise ValueError('Unknown source change entity; tracking contract must be reviewed.')
        for field in ('old_links','new_links'):
            if isinstance(row[field],str):row[field]=json.loads(row[field])
    return rows

def acknowledge_events(config,consumer_id,event_ids,epoch):
    if not event_ids:return
    target=deepcopy(connections['default'].settings_dict)
    target.update(deepcopy(config));target['ENGINE']='django.db.backends.postgresql'
    target['ATOMIC_REQUESTS']=False;target['AUTOCOMMIT']=True;target['CONN_MAX_AGE']=0
    target.setdefault('OPTIONS',{}).pop('pool',None)
    # The regular extraction connection stays read-only. This connection writes
    # only the private delivery acknowledgement table, never business records.
    options=target['OPTIONS'].get('options','')
    target['OPTIONS']['options']=(options+' -c default_transaction_read_only=off').strip()
    connections.databases[ACK_ALIAS]=target
    try:
        with transaction.atomic(using=ACK_ALIAS):
            with connections[ACK_ALIAS].cursor() as cursor:
                cursor.execute('SELECT epoch FROM public.cv_etl_tracking_meta WHERE id=1')
                if str(cursor.fetchone()[0])!=str(epoch):raise ValueError('Source tracker changed during publication; acknowledgement withheld.')
                for offset in range(0,len(event_ids),2000):
                    cursor.execute('''INSERT INTO public.cv_etl_delivery_ack(consumer_id,event_id)
                      SELECT %s::uuid,id FROM public.cv_etl_change_log WHERE id=ANY(%s::bigint[])
                      ON CONFLICT DO NOTHING''',[str(consumer_id),event_ids[offset:offset+2000]])
    finally:
        connections[ACK_ALIAS].close()

class DeltaReader:
    def __init__(self,cursor,database='default'):
        self.cursor=cursor;self.database=database

    def ids(self,entity,condition,params):
        table=TABLES[entity][0]  # Static contract names only.
        self.cursor.execute('SELECT id FROM public.'+table+' WHERE '+condition,params)
        return {r[0] for r in self.cursor.fetchall()}

    def fetch(self,entity,ids=None,parent_field=None,parent_ids=None):
        if ids is not None and not ids:return []
        if parent_ids is not None and not parent_ids:return []
        query='SELECT * FROM ('+QUERIES[entity]+') AS cv_source'
        if ids is not None:query+=' WHERE id=ANY(%s::bigint[])';params=[sorted(ids)]
        elif parent_ids is not None:
            if parent_field not in ('complaint_id','work_order_id'):raise ValueError('Unexpected dependency selector')
            query+=' WHERE '+parent_field+'=ANY(%s::bigint[])';params=[sorted(parent_ids)]
        else:params=[]
        self.cursor.execute(query,params)
        return dict_rows(self.cursor)

    def read(self,events):
        changed={e:set() for e in TABLES}
        for event in events:
            if event['record_id'] is not None:changed[event['entity']].add(event['record_id'])
        affected={e:set(ids) for e,ids in changed.items()}
        complaints=set(changed['complaints']);order_ids=set(changed['orders'])
        for event in events:
            if event['entity'] in ('history','feedback','orders','queue'):
                complaints.update(v.get('complaint_id') for v in (event['old_links'],event['new_links']) if v.get('complaint_id'))
            if event['entity']=='assignments':
                order_ids.update(v.get('work_order_id') for v in (event['old_links'],event['new_links']) if v.get('work_order_id'))
        # Dimensions can affect dependent labels, validation and spatial scope.
        if changed['services']:
            for entity in ('categories','asset_types','teams'):
                affected[entity]|=self.ids(entity,'service_id=ANY(%s::bigint[])',[sorted(changed['services'])])
        if affected['asset_types']:
            affected['assets']|=self.ids('assets','asset_type_id=ANY(%s::bigint[])',[sorted(affected['asset_types'])])
        if changed['districts']:
            affected['neighborhoods']|=self.ids('neighborhoods','district_id=ANY(%s::bigint[])',[sorted(changed['districts'])])
        for entity,field in [('services','service_id'),('categories','category_id'),('assets','asset_id'),('neighborhoods','neighborhood_id')]:
            if affected[entity]:complaints|=self.ids('complaints',field+'=ANY(%s::bigint[])',[sorted(affected[entity])])
        if affected['assets']:
            # An observation can refer to an earlier asset even after the
            # complaint was linked to a different current asset.
            complaints.update(m.FactAssetCondition.objects.using(self.database).filter(
                asset__source_id__in=affected['assets'],is_current_source_record=True
            ).values_list('source_complaint_id',flat=True))
        spatial_change=bool(changed['districts']) or any(
            e['entity']=='neighborhoods' and (e['operation'] in ('I','D') or bool(set(e['changed_fields'])&{'boundary','is_active','district_id'})) for e in events)
        if spatial_change:
            # A boundary change can reclassify any point. Read affected IDs here;
            # this deliberate dependency expansion is not a normal full reload.
            complaints|=self.ids('complaints','TRUE',[])
        if changed['workers']:
            workers=sorted(changed['workers'])
            order_ids|=self.ids('orders','assigned_to_id=ANY(%s::bigint[]) OR id IN (SELECT work_order_id FROM maintenance_workorderassignmenthistory WHERE previous_assigned_to_id=ANY(%s::bigint[]) OR new_assigned_to_id=ANY(%s::bigint[]))',[workers,workers,workers])
        if affected['teams']:order_ids|=self.ids('orders','team_id=ANY(%s::bigint[])',[sorted(affected['teams'])])
        if order_ids:
            self.cursor.execute('SELECT complaint_id FROM maintenance_workorder WHERE id=ANY(%s::bigint[])',[sorted(order_ids)])
            complaints.update(r[0] for r in self.cursor.fetchall())
            complaints.update(m.FactWorkOrder.objects.using(self.database).filter(source_id__in=order_ids).values_list('source_complaint_id',flat=True))
        affected['complaints']=complaints
        data={e:[] for e in TABLES}
        if complaints:
            data['complaints']=self.fetch('complaints',complaints)
            for e in ('history','feedback','orders','queue'):
                data[e]=self.fetch(e,parent_field='complaint_id',parent_ids=complaints)
            data['assignments']=self.fetch('assignments',parent_field='work_order_id',parent_ids={r['id'] for r in data['orders']})
        need={e:set(v) for e,v in affected.items()}
        def take(entity,field,rows):need[entity].update(r[field] for r in rows if r.get(field) is not None)
        take('categories','category_id',data['complaints']);take('assets','asset_id',data['complaints']);take('neighborhoods','neighborhood_id',data['complaints'])
        for c in data['complaints']:need['neighborhoods'].update(c.get('covering_neighborhood_ids') or [])
        take('teams','team_id',data['orders']);take('workers','assigned_to_id',data['orders'])
        for f in ('previous_assigned_to_id','new_assigned_to_id'):take('workers',f,data['assignments'])
        for h in data['history']:
            value=h['changes']
            try:
                if isinstance(value,str):value=json.loads(value)
                if isinstance(value,str):value=json.loads(value)
            except (ValueError,TypeError):continue
            if not isinstance(value,dict):continue
            entry=value.get('asset',{})
            if isinstance(entry,dict):
                need['assets'].update(v for k,v in entry.items() if k in ('old_value','new_value','old','new') and type(v) is int and v>0)
        for e in ('categories','assets','teams','workers','neighborhoods'):
            data[e]=self.fetch(e,need[e])
        take('asset_types','asset_type_id',data['assets']);data['asset_types']=self.fetch('asset_types',need['asset_types'])
        for e in ('categories','asset_types','teams'):take('services','service_id',data[e])
        take('services','service_id',data['complaints']);take('services','service_id',data['queue'])
        data['services']=self.fetch('services',need['services'])
        # Small geographic reference context is needed to preserve the original
        # district-selection and official-neighborhood correction policy.
        data['districts']=self.fetch('districts') if data['complaints'] or data['neighborhoods'] or changed['districts'] else []
        return data,affected

@contextmanager
def incremental_snapshot(consumer_id,initialized=False,event_limit=None,force_full=False,alias=SOURCE_ALIAS):
    with transaction.atomic(using=alias):
        with connections[alias].cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute('SELECT transaction_timestamp()');cutoff=cursor.fetchone()[0]
            epoch=tracking_contract(cursor)
            events=pending_events(cursor,consumer_id,None if not initialized or force_full else event_limit)
            full=not initialized or force_full or any(e['operation']=='T' for e in events)
            if full:
                # TRUNCATE requires reconciliation of the whole source state.
                if initialized and not force_full:events=pending_events(cursor,consumer_id,None)
                data={}
                for entity,query in QUERIES.items():cursor.execute(query);data[entity]=dict_rows(cursor)
                affected={e:{r['id'] for r in rows} for e,rows in data.items()}
            else:data,affected=DeltaReader(cursor).read(events)
            yield data,cutoff,epoch,events,affected,full
