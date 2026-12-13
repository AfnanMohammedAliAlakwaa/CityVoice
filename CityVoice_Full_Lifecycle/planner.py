from collections import Counter,defaultdict
from datetime import datetime,timedelta,timezone
from pathlib import Path
import hashlib,json
from lifecycle_rules import (ACTIVE,TERMINAL,PROFILES,hash_json,fraction,find_slot,
    work_duration,build_times,validate_timeline,validate_capacity,asset_keywords,preferred_team,overlap)
from geo_support import normalize_name,spatial_candidates,propose_point

def models():
    from django.apps import apps
    from django.contrib.auth import get_user_model
    pairs={'Complaint':('complaints','Complaint'),'History':('complaints','ComplaintHistory'),
     'Service':('municipal_services','MunicipalService'),'Category':('municipal_services','ServiceCategory'),
     'District':('locations','District'),'Neighborhood':('locations','Neighborhood'),
     'Asset':('assets','MunicipalAsset'),'Team':('maintenance','MaintenanceTeam'),
     'Member':('maintenance','MaintenanceTeamMember'),'Order':('maintenance','WorkOrder'),
     'Assignment':('maintenance','WorkOrderAssignmentHistory'),'Queue':('maintenance','WorkOrderQueueEntry'),
     'Feedback':('feedback','ComplaintFeedback')}
    return {**{key:apps.get_model(*pair) for key,pair in pairs.items()},'User':get_user_model()}

def read_state(m):
    from django.db import connection
    if connection.vendor!='postgresql': raise ValueError('يلزم PostgreSQL/PostGIS للنظام التشغيلي.')
    state={'database':str(connection.settings_dict['NAME'])}
    state['services']=list(m['Service'].objects.order_by('pk').values('id','name_ar','is_active'))
    state['categories']=list(m['Category'].objects.order_by('pk').values('id','service_id','name_ar','is_active'))
    state['teams']=list(m['Team'].objects.order_by('pk').values('id','name','service_id','is_active'))
    state['members']=list(m['Member'].objects.order_by('pk').values('id','team_id','worker_id','role',
        'worker__role','worker__is_active','worker__worker_service_id'))
    state['actors']=list(m['User'].objects.filter(role__in=['municipal_employee','municipal_manager']).order_by('pk').values('id','role','is_active'))
    state['orders']=list(m['Order'].objects.order_by('pk').values('id','team_id','assigned_to_id','status','created_at','updated_at','accepted_at','started_at','completed_at','complaint_id'))
    state['waiting']=list(m['Queue'].objects.filter(status='waiting').order_by('created_at','pk').values('id','service_id','created_at'))
    state['boundaries']=[{'id':n.pk,'district_id':n.district_id,'is_active':n.is_active,
        'boundary':hashlib.sha256(bytes(n.boundary.wkb)).hexdigest() if n.boundary else None}
        for n in m['Neighborhood'].objects.order_by('pk')]
    state['districts']=[{'id':d.pk,'name':d.name_ar,'active':d.is_active,
        'boundary':hashlib.sha256(bytes(d.boundary.wkb)).hexdigest() if d.boundary else None}
        for d in m['District'].objects.order_by('pk')]
    state['assets']=list(m['Asset'].objects.order_by('pk').values('id','asset_type_id','asset_type__service_id',
       'asset_type__name_ar','asset_type__is_active','status','condition','last_maintenance_date','updated_at'))
    return state

def eligible_teams(state):
    services={s['id'] for s in state['services'] if s['is_active']}
    result=[]
    for t in state['teams']:
        leaders=[x for x in state['members'] if x['team_id']==t['id'] and x['role']=='leader'
            and x['worker__role']=='field_worker' and x['worker__is_active']
            and x['worker__worker_service_id']==t['service_id']]
        if t['is_active'] and t['service_id'] in services and len(leaders)==1:
            result.append({**t,'leader_id':leaders[0]['worker_id']})
    return result

def occupied_intervals(state,anchor):
    busy=defaultdict(list)
    far=anchor+timedelta(days=3650)
    for o in state['orders']:
        if o['team_id']:
            teams=[o['team_id']]
        else:
            teams=[x['team_id'] for x in state['members'] if x['worker_id']==o['assigned_to_id']]
        end=far if o['status'] in ACTIVE else (o['completed_at'] or o['updated_at'])
        if end<o['created_at']: raise ValueError('أمر قائم بتسلسل تواريخ غير صالح: '+str(o['id']))
        for team in teams: busy[team].append((o['created_at'],end,'existing:'+str(o['id'])))
    return busy

def select_location(row,m,district,neighborhoods,assets,used_assets,used_points,used_existing):
    keys=[normalize_name(x) for x in asset_keywords(row)]
    if keys and row['effective_profile'] not in {'rejected','submitted'}:
        probe=m['Complaint']()
        for a in assets:
            if a.pk in used_assets or a.pk in used_existing or a.asset_type.service_id!=row['service_id']: continue
            name=normalize_name(a.asset_type.name_ar)
            if not any(k in name for k in keys): continue
            p=a.location
            if p is None or p.empty or p.srid!=4326 or not district.boundary.contains(p): continue
            n_id=probe.detect_neighborhood_id(p,using='default')
            match=next((n for n,region in neighborhoods if n.pk==n_id and n.boundary.covers(p)),None)
            if match is None: continue
            used_assets.add(a.pk);used_points.add((round(p.x,12),round(p.y,12)))
            return {'longitude':p.x,'latitude':p.y,'srid':4326,'neighborhood_id':n_id,
              'neighborhood_name':match.name_ar,'asset_id':a.pk,'asset_code':a.asset_code,
              'asset_type':a.asset_type.name_ar,'location_source':'نقطة أصل مناسب داخل الحدود، مختارة لمحاكاة البلاغ فقط.'}
    index=int(hashlib.sha256(row['id'].encode()).hexdigest()[:8],16)%len(neighborhoods)
    n,region=neighborhoods[index]
    p=propose_point(row,n,region,district,m,'default',used_points)
    return {'longitude':p.x,'latitude':p.y,'srid':4326,'neighborhood_id':n.pk,
      'neighborhood_name':n.name_ar,'asset_id':None,'asset_code':None,'asset_type':None,
      'location_source':'نقطة اختبار داخل تقاطع حدود الحي والمديرية؛ لا موقع مستنتج من الصورة.'}

def make_plan(catalog,m,anchor=None):
    anchor=anchor or datetime.now(timezone.utc).replace(microsecond=0)
    state=read_state(m)
    selected=[dict(r) for r in catalog['complaints'] if r['include']]
    cats={c['id']:c for c in state['categories'] if c['is_active']}
    active_services={s['id'] for s in state['services'] if s['is_active']}
    for row in selected:
        cat=cats.get(row['category_id'])
        if not cat or cat['service_id']!=row['service_id'] or row['service_id'] not in active_services:
            raise ValueError('تغيرت الخدمة أو التصنيف الفعلي: '+row['id'])
        row['category_name_ar']=cat['name_ar']
    staff=[a for a in state['actors'] if a['is_active']]
    if not staff: raise ValueError('لا يوجد موظف أو مدير نشط لتسجيل المراجعة والإسناد.')
    leaders=eligible_teams(state)
    for service in {r['service_id'] for r in selected}:
        if len([t for t in leaders if t['service_id']==service])<2:
            raise ValueError('تتطلب أمثلة إعادة الإسناد فريقين نشطين بقائدين مختلفين لكل خدمة.')
    occupied=occupied_intervals(state,anchor)
    original_intervals={k:list(v) for k,v in occupied.items()}
    for row in selected:
        row['effective_profile']=row['profile']
        row['actor_id']=staff[int(fraction(row['id']+'actor')*len(staff))%len(staff)]['id']
    byservice=defaultdict(list)
    for row in selected:
        if row['profile'] in TERMINAL: byservice[row['service_id']].append(row)
    for sid,items in byservice.items():
        teams=[t for t in leaders if t['service_id']==sid]
        for index,row in enumerate(sorted(items,key=lambda x:x['id'])):
            desired=anchor-timedelta(days=90)+timedelta(days=index*4)
            duration=work_duration(row)+timedelta(hours=3)
            latest=anchor-timedelta(days=7)
            placed=False
            for team in preferred_team(row,teams):
                try: start=find_slot(occupied[team['id']],desired,duration,latest)
                except ValueError: continue
                previous=None
                if row.get('reassigned_example'):
                    previous=next((t for t in teams if t['id']!=team['id'] and t['leader_id']!=team['leader_id']
                      and not any(overlap(start,start+timedelta(hours=1),a,b) for a,b,*_ in occupied[t['id']])),None)
                    if previous is None: continue
                row.update(team_id=team['id'],leader_id=team['leader_id'],team_name=team['name'])
                end=start+duration
                if previous:
                    row.update(previous_team_id=previous['id'],previous_leader_id=previous['leader_id'],previous_team_name=previous['name'])
                    occupied[previous['id']].append((start,start+timedelta(hours=1),row['id']+':before-reassignment'))
                occupied[team['id']].append((start+timedelta(hours=1) if previous else start,end,row['id']))
                row['times']=build_times(row,start,end,anchor)
                placed=True;break
            if not placed: raise ValueError('لا يمكن جدولة تاريخ محاكاة دون تعارض: '+row['id'])
    # Preserve all existing work and queue precedence. Slots that cannot be issued become waiting requests.
    for row in [r for r in selected if r['profile'] in ACTIVE]:
        teams=[t for t in leaders if t['service_id']==row['service_id']]
        placed=False
        if not any(q['service_id']==row['service_id'] for q in state['waiting']):
            for team in preferred_team(row,teams):
                if any(a<=anchor<b for a,b,*_ in occupied[team['id']]): continue
                start=anchor-timedelta(days=4)
                for a,b,*_ in sorted(occupied[team['id']],key=lambda x:x[0]):
                    if start<b<=anchor: start=max(start,b+timedelta(hours=1))
                if start+timedelta(hours=1)>=anchor: continue
                row.update(team_id=team['id'],leader_id=team['leader_id'],team_name=team['name'])
                row['times']=build_times(row,start,None,anchor)
                occupied[team['id']].append((start,anchor+timedelta(days=3650),row['id']))
                placed=True;break
        if not placed:
            row['effective_profile']='waiting'
            row['capacity_note']='حُوّل إلى انتظار لأن الفريق المناسب مشغول أو للانتظار القائم أولوية.'
    pending_by_service=defaultdict(list)
    for row in selected:
        profile=row['effective_profile']
        row['final_status'],row['work_order_status']=PROFILES[profile]
        if 'times' not in row: row['times']=build_times(row,None,None,anchor)
        if profile=='waiting': pending_by_service[row['service_id']].append(row)
    for sid,items in pending_by_service.items():
        starts=[r['times']['assigned'] for r in selected if r['service_id']==sid and r['work_order_status'] in ACTIVE]
        starts += [o['created_at'] for o in state['orders'] if o['status'] in ACTIVE
          and any(t['id']==o['team_id'] and t['service_id']==sid for t in leaders)]
        begin=max([anchor-timedelta(days=2)]+[x+timedelta(minutes=5) for x in starts])
        existing_queue_times=[q['created_at']+timedelta(seconds=1) for q in state['waiting'] if q['service_id']==sid]
        if existing_queue_times: begin=max([begin]+existing_queue_times)
        stop=anchor-timedelta(seconds=1)
        if begin>=stop: raise ValueError('لا توجد فسحة زمنية كافية لانتظار متسق؛ أعيدي الفحص بعد قليل.')
        for i,row in enumerate(sorted(items,key=lambda x:x['id'])):
            queued=begin+(stop-begin)*(i+1)/(len(items)+1)
            row['times']={'submitted':queued-timedelta(hours=8+fraction(row['id'])*16),
                          'reviewed':queued-timedelta(hours=1),'queued':queued}
    validate_capacity(occupied)
    # Build geographic links only after resource and temporal planning succeeds.
    district,neighborhoods,skipped=spatial_candidates(m,'default',{'district_name':'معين'})
    assets=list(m['Asset'].objects.filter(asset_type__is_active=True,asset_type__service__is_active=True)
                .select_related('asset_type').order_by('pk'))
    used_existing=set(m['Complaint'].objects.exclude(asset_id=None).values_list('asset_id',flat=True))
    used_assets=set();used_points=set()
    for row in selected:
        row['location']=select_location(row,m,district,neighborhoods,assets,used_assets,used_points,used_existing)
        validate_timeline(row,anchor)
        row['times']={k:v.isoformat() for k,v in row['times'].items()}
        row['payload_sha256']=hash_json({k:row.get(k) for k in ['id','description','profile','priority','citizen_priority','category_id','photo_sha256','completion_photo_sha256','completion_notes','feedback']})
    asset_ids={r['location']['asset_id'] for r in selected if r['location']['asset_id']}
    updates=[r for r in selected if r['work_order_status']=='in_progress' and r['location']['asset_id']]
    result={'schema_version':1,'batch_id':catalog['batch_id'],'catalog_sha256':hash_json(catalog),
      'anchor':anchor.isoformat(),'resource_fingerprint':hash_json(state),'database':state['database'],
      'status':'ready','database_changed':False,
      'summary':{'complaints':len(selected),'work_orders':sum(r['work_order_status'] is not None for r in selected),
       'completed_orders':sum(r['work_order_status']=='completed' for r in selected),
       'feedback':sum(bool(r.get('feedback')) for r in selected),
       'assignment_histories':sum(bool(r.get('reassigned_example')) for r in selected),
       'waiting_requests':sum(r['effective_profile']=='waiting' for r in selected),
       'processed_requests':sum(bool(r.get('processed_queue_example')) for r in selected),
       'cancelled_queue_requests':sum(bool(r.get('queue_cancelled_example')) for r in selected),
       'profiles':dict(Counter(r['effective_profile'] for r in selected)),
       'complaint_statuses':dict(Counter(r['final_status'] for r in selected)),
       'work_order_statuses':dict(Counter(r['work_order_status'] for r in selected if r['work_order_status'])),
       'ratings':dict(Counter(str(r['feedback']['rating']) for r in selected if r.get('feedback'))),
       'demo_citizens':len({r['demo_citizen_slot'] for r in selected}),
       'linked_assets':len(asset_ids),'current_asset_updates':len(updates)},
      'existing_asset_baselines':[a for a in state['assets'] if a['id'] in asset_ids],
      'existing_order_baselines':state['orders'],
      'skipped_neighborhoods':skipped,'district':{'id':district.pk,'name':district.name_ar},
      'location_notice':'المواضع محاكاة داخل الحدود أو نقاط أصول مناسبة، ولا تثبت مواقع الصور.',
      'historical_notice':'هذه تواريخ وسجلات تدريب مصطنعة مع الفرق والقادة الحاليين، وليست إثباتًا لعضويتهم أو لأعمالهم في الماضي.',
      'rows':selected}
    return result
