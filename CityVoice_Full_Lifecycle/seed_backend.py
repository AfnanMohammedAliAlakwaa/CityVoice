from datetime import timedelta
from pathlib import Path
import uuid
from lifecycle_rules import ACTIVE,stamp,hash_json

def timestamp_model(cls,obj,created,updated=None):
    cls.objects.filter(pk=obj.pk).update(created_at=created,updated_at=updated or created)
    obj.created_at=created;obj.updated_at=updated or created

def existing_markers(m,batch):
    markers=list(m['History'].objects.filter(changes__demo_seed=batch,action='submitted').values('complaint_id','changes'))
    result={}
    for marker in markers:
        key=marker['changes'].get('photo_id')
        if not key or key in result: raise ValueError('سجل دفعة مكرر أو غير صالح؛ أوقفي إعادة الإدخال.')
        result[key]=marker
    return result

def import_plan(plan,catalog,m,folder):
    from django.contrib.gis.geos import Point
    from django.core.files.base import ContentFile
    from django.db import transaction,connection
    from maintenance.team_availability import ensure_team_available
    from planner import read_state
    stored=[]
    body_completed=False
    counts={'complaints':0,'orders':0,'feedback':0,'assignment_histories':0,'queue_entries':0,'history':0,'new_citizens':0}
    try:
      with transaction.atomic():
        lock=int(hash_json(plan['batch_id'])[:15],16)
        with connection.cursor() as cursor: cursor.execute('SELECT pg_advisory_xact_lock(%s)',[lock])
        list(m['Service'].objects.select_for_update().order_by('pk'))
        list(m['Team'].objects.select_for_update().order_by('pk'))
        list(m['Member'].objects.select_for_update().order_by('pk'))
        list(m['User'].objects.select_for_update().filter(role__in=['field_worker','municipal_employee','municipal_manager']).order_by('pk'))
        asset_ids=[r['location']['asset_id'] for r in plan['rows'] if r['location']['asset_id']]
        list(m['Asset'].objects.select_for_update().filter(pk__in=asset_ids).order_by('pk'))
        list(m['District'].objects.select_for_update().order_by('pk'))
        list(m['Neighborhood'].objects.select_for_update().order_by('pk'))
        markers=existing_markers(m,plan['batch_id'])
        selected={r['id']:r for r in plan['rows']}
        if markers:
            if set(markers)!=set(selected): raise ValueError('الدفعة موجودة جزئيًا أو حُذف جزء منها. لن تُنشأ نسخ بديلة تلقائيًا.')
            if any(markers[k]['changes'].get('catalog_sha256')!=plan['catalog_sha256'] for k in markers):
                raise ValueError('الحزمة تغيرت بعد إدخالها. لن تُستبدل السجلات الموجودة تلقائيًا.')
            return {'status':'already_imported','database_changed':False,'complaints':len(markers)}
        if hash_json(catalog)!=plan['catalog_sha256']: raise ValueError('تغيرت الحزمة بعد الفحص. أعيدي --check.')
        if hash_json(read_state(m))!=plan['resource_fingerprint']: raise ValueError('تغيرت بيانات الفرق أو الأوامر أو الحدود أو الأصول بعد الفحص. أعيدي --check.')
        slots=sorted({r['demo_citizen_slot'] for r in plan['rows']})
        users={}
        for slot in slots:
            username=f'cv_lifecycle_demo_{slot:02d}'
            user=m['User'].objects.filter(username=username).first()
            if user is not None:
                if user.role!='citizen' or not user.is_active or user.has_usable_password():
                    raise ValueError('اسم حساب الاختبار مستخدم بحساب غير متوقع: '+username)
            else:
                user=m['User'](username=username,role='citizen',is_active=True,
                    first_name='مواطن تجريبي',last_name=str(slot),
                    date_joined=min(stamp(r['times']['submitted']) for r in plan['rows'] if r['demo_citizen_slot']==slot)-timedelta(days=7))
                user.set_unusable_password();user.full_clean();user.save();counts['new_citizens']+=1
            users[slot]=user
        actor_ids={r['actor_id'] for r in plan['rows']}|{r.get('leader_id') for r in plan['rows']}|{r.get('previous_leader_id') for r in plan['rows']}
        actors={u.pk:u for u in m['User'].objects.filter(pk__in=[x for x in actor_ids if x])}
        records={}

        def store_photo(field,path,name):
            field.save(name,ContentFile(path.read_bytes()),save=False)
            stored.append((field.storage,field.name))

        def history(c,actor,action,note,time,changes=None):
            h=m['History'](complaint=c,actor=actor,action=action,
                notes='[محاكاة تدريبية] '+note,changes=changes or {})
            h.full_clean();h.save()
            m['History'].objects.filter(pk=h.pk).update(created_at=time)
            counts['history']+=1
            return h

        def change(key,label,old,new):
            labels={'submitted':'مقدم','under_review':'قيد المراجعة','assigned':'تم الإسناد',
                'accepted':'تم قبول المهمة','in_progress':'قيد التنفيذ','completed':'مكتمل',
                'resolved':'تم الحل','closed':'مغلق','rejected':'مرفوض','cancelled':'ملغي',
                'repaired':'تم الإصلاح بالكامل','partially_repaired':'تم الإصلاح جزئيًا',
                'not_repaired':'تعذر الإصلاح','waiting':'بانتظار توفر فريق',
                'low':'منخفضة','medium':'متوسطة','high':'عالية','urgent':'عاجلة',
                'good':'جيدة','fair':'مقبولة','poor':'سيئة','critical':'حرجة'}
            return {key:{'label':label,'old_value':old,'new_value':new,'old':labels.get(old,str(old or '')),'new':labels.get(new,str(new or ''))}}

        for row in plan['rows']:
            times={k:stamp(v) for k,v in row['times'].items()}
            loc=row['location'];citizen=users[row['demo_citizen_slot']]
            # Asset selection is recorded as a staff review; do not auto-bind any different asset.
            c=m['Complaint'](citizen=citizen,service_id=row['service_id'],category_id=row['category_id'],
                description='بلاغ تجريبي: '+row['description'],priority=row['citizen_priority'],
                location=Point(loc['longitude'],loc['latitude'],srid=4326),
                address='موقع محاكاة داخل مديرية معين — '+loc['neighborhood_name'],
                asset_id=loc['asset_id'],status='submitted',
                reference_number=f"CV-{times['submitted'].year}-{uuid.uuid4().hex[:8].upper()}")
            store_photo(c.photo,folder/row['photo'],'CVLC_'+row['id']+'_before.jpg')
            c.full_clean();c.save()
            if c.neighborhood_id!=loc['neighborhood_id'] or c.asset_id!=loc['asset_id']:
                raise ValueError('تغير تحديد الأصل أو الحي أثناء الحفظ: '+row['id'])
            timestamp_model(m['Complaint'],c,times['submitted'])
            marker={'demo_seed':plan['batch_id'],'photo_id':row['id'],'catalog_sha256':plan['catalog_sha256'],
              'source_sha256':row['source_sha256'],'payload_sha256':row['payload_sha256'],
              'synthetic_complaint':True,'location_is_simulated':True,'initial_asset_id':loc['asset_id']}
            history(c,citizen,'submitted','تقديم بلاغ اختبار بالصورة المرفقة.',times['submitted'],marker)
            issuer=actors[row['actor_id']]
            if 'reviewed' in times:
                review_changes={**change('status','الحالة','submitted','under_review'),
                    **change('priority','الأولوية',row['citizen_priority'],row['priority'])}
                c.status='under_review';c.priority=row['priority'];c.save(update_fields=['status','priority','updated_at'])
                history(c,issuer,'reviewed','مراجعة التصنيف والأولوية والموقع والأصل المناسب في سيناريو الاختبار.',times['reviewed'],review_changes)
            if row['effective_profile']=='rejected':
                history(c,issuer,'status_changed',row['rejection_reason'],times['rejected'],change('status','الحالة','under_review','rejected'))
            records[row['id']]={'complaint':c,'row':row,'times':times,'issuer':issuer,'citizen':citizen}
            counts['complaints']+=1

        # Historical terminal snapshots are scheduled in non-overlapping past intervals.
        # Normal current availability is additionally checked for every current active assignment.
        order_records=[v for v in records.values() if v['row']['work_order_status']]
        order_records.sort(key=lambda v:v['times']['assigned'])
        for rec in order_records:
            c,row,times,issuer=rec['complaint'],rec['row'],rec['times'],rec['issuer']
            if row['work_order_status'] in ACTIVE: ensure_team_available(row['team_id'])
            leader=actors[row['leader_id']]
            instructions=('محاكاة تدريبية: تأمين موضع البلاغ ومعاينة '+row['title']+' وتنفيذ المعالجة المناسبة، '
                          'وتوثيق النتيجة والصورة وأي عوائق تمنع الإنجاز الكامل.')
            order=m['Order'](complaint=c,team_id=row['team_id'],assigned_to=leader,assigned_by=issuer,
                status=row['work_order_status'],instructions=instructions,
                scheduled_for=times.get('started'),accepted_at=times.get('accepted'),
                started_at=times.get('started'),completed_at=times.get('completed'),
                completion_result=row.get('completion_result',''),
                asset_condition_after=row.get('asset_condition_after',''),
                completion_notes=row.get('completion_notes',''))
            if row.get('completion_photo'):
                store_photo(order.completion_photo,folder/row['completion_photo'],'CVLC_'+row['id']+'_after.jpg')
            order.full_clean();order.save()
            last=times.get('completed') or times.get('cancelled') or times.get('started') or times.get('accepted') or times['assigned']
            timestamp_model(m['Order'],order,times['assigned'],last)
            rec['order']=order;counts['orders']+=1
            initial_team=row.get('previous_team_id',row['team_id'])
            initial_leader=row.get('previous_leader_id',row['leader_id'])
            assign_changes={**change('status','الحالة','under_review','assigned'),
              **change('team','فريق الصيانة',None,initial_team),
              **change('assigned_to','قائد الفريق',None,initial_leader),
              **change('work_order','رقم أمر العمل',None,order.pk)}
            assign_changes['team']['new']=row.get('previous_team_name',row['team_name'])
            initial_actor=actors[initial_leader]
            assign_changes['assigned_to']['new']=initial_actor.get_full_name().strip() or initial_actor.username
            history(c,issuer,'assigned','إسناد أمر العمل إلى الفريق وقائده في محاكاة التدريب.',times['assigned'],assign_changes)
            if row.get('reassigned_example'):
                reason='أُعيد الإسناد قبل قبول المهمة إلى فريق آخر من الخدمة نفسها لملاءمة نوع المعالجة وجدول التنفيذ في سيناريو الاختبار.'
                ah=m['Assignment'](work_order=order,previous_assigned_to_id=row['previous_leader_id'],
                    new_assigned_to=leader,reassigned_by=issuer,reason=reason)
                ah.full_clean();ah.save();m['Assignment'].objects.filter(pk=ah.pk).update(created_at=times['reassigned'])
                counts['assignment_histories']+=1
                history(c,issuer,'updated',reason,times['reassigned'],{
                    **change('team','فريق الصيانة',row['previous_team_id'],row['team_id']),
                    **change('assigned_to','قائد الفريق',row['previous_leader_id'],row['leader_id'])})
            if 'accepted' in times:
                history(c,leader,'updated','قبول قائد الفريق للمهمة.',times['accepted'],change('work_order_status','حالة أمر العمل','assigned','accepted'))
            if 'started' in times:
                history(c,leader,'status_changed','بدء تنفيذ المعالجة وتوثيق حالة الموقع.',times['started'],{
                    **change('status','الحالة','assigned','in_progress'),
                    **change('work_order_status','حالة أمر العمل','accepted','in_progress')})
            if 'completed' in times:
                result_status='resolved' if row['completion_result']=='repaired' else 'under_review'
                history(c,leader,'status_changed',row['completion_notes'],times['completed'],{
                    **change('status','الحالة','in_progress',result_status),
                    **change('completion_result','نتيجة الصيانة','',row['completion_result']),
                    **change('asset_condition_after','الحالة الفنية بعد المعالجة','',row['asset_condition_after'])})
            if 'cancelled' in times:
                history(c,issuer,'status_changed',row['cancellation_reason'],times['cancelled'],{
                    **change('status','الحالة','assigned','under_review'),
                    **change('work_order_status','حالة أمر العمل','assigned','cancelled')})
            if row['work_order_status']=='in_progress' and row['location']['asset_id']:
                # A current active task changes current asset status. Historical jobs do not overwrite
                # a potentially newer condition/state of an existing asset.
                from django.utils import timezone
                m['Asset'].objects.filter(pk=row['location']['asset_id']).update(status='under_maintenance',updated_at=timezone.now())

        for rec in records.values():
            c,row,times,issuer=rec['complaint'],rec['row'],rec['times'],rec['issuer']
            status=row['final_status']
            if row.get('feedback'):
                c.status='resolved';c.save(update_fields=['status','updated_at'])
                feedback=m['Feedback'](complaint=c,rating=row['feedback']['rating'],comment=row['feedback']['comment'])
                feedback.full_clean();feedback.save()
                timestamp_model(m['Feedback'],feedback,times['feedback'])
                counts['feedback']+=1
                history(c,rec['citizen'],'updated','تقييم صاحب البلاغ لتجربة المعالجة في محاكاة التدريب.',times['feedback'],
                        change('citizen_rating','تقييم المواطن',None,feedback.rating))
            if 'closed' in times:
                history(c,issuer,'status_changed','إغلاق البلاغ بعد اكتمال المعالجة وتسجيل تقييم المواطن.',times['closed'],change('status','الحالة','resolved','closed'))
            last=max(times.values())
            # Feedback doesn't normally change Complaint.updated_at; it has its own timestamp.
            state_last=max(v for k,v in times.items() if k!='feedback')
            m['Complaint'].objects.filter(pk=c.pk).update(status=status,priority=row['priority'] if 'reviewed' in times else row['citizen_priority'],updated_at=state_last)
            c.status=status
            queue_status=('assigned' if row.get('processed_queue_example') else 'cancelled' if row.get('queue_cancelled_example') else 'waiting' if row['effective_profile']=='waiting' else None)
            if queue_status:
                processed=times['assigned'] if queue_status=='assigned' else times.get('queue_cancelled')
                entry=m['Queue'](complaint=c,service_id=row['service_id'],requested_by=issuer,
                    instructions='طلب إسناد تجريبي وفق أقدمية الانتظار وتوفر الفريق.',
                    status=queue_status,work_order=rec.get('order') if queue_status=='assigned' else None,
                    processed_at=processed,status_note='سجل انتظار محاكاة تدريبية.')
                entry.full_clean();entry.save();timestamp_model(m['Queue'],entry,times['queued'],processed or times['queued'])
                counts['queue_entries']+=1
                history(c,issuer,'updated','تسجيل طلب الإسناد في قائمة الانتظار.',times['queued'],{
                    'assignment_queue':{'label':'طلب الإسناد التلقائي','old_value':None,'new_value':entry.pk,'old':'لا يوجد','new':'بانتظار توفر فريق'}})
                if processed:
                    history(c,issuer,'updated','معالجة طلب الانتظار: '+queue_status,processed,change('assignment_queue','طلب الإسناد','waiting',queue_status))
        audit=audit_import(plan,m)
        if not audit['passed']: raise ValueError('فشل فحص ما بعد الحفظ؛ أُلغيت المعاملة: '+str(audit['errors']))
        body_completed=True
      return {'status':'imported','database_changed':True,'counts':counts,'audit':audit,
       'batch_id':plan['batch_id'],'new_citizen_usernames':[u.username for u in users.values()],
       'asset_baselines':plan['existing_asset_baselines'],
       'note':'حسابات المواطنين التجريبية بلا كلمات مرور قابلة للاستخدام؛ يمكن ضبطها محليًا للاختبار عند الحاجة.'}
    except BaseException:
      if body_completed:
        # A connection failure during COMMIT can have an uncertain result. Preserve images,
        # then let --audit determine whether records were committed before any cleanup.
        print('نتيجة إنهاء المعاملة غير مؤكدة. احتُفظ بالصور؛ شغلي --audit قبل أي إعادة إدخال.')
        raise
      for storage,name in reversed(stored):
        try: storage.delete(name)
        except Exception as error: print('تنبيه تنظيف ملف محاولة ملغاة:',name,str(error))
      raise

def audit_import(plan,m):
    markers=existing_markers(m,plan['batch_id']);errors=[]
    if set(markers)!={r['id'] for r in plan['rows']}: errors.append('عدد أو رموز بلاغات الدفعة غير مطابق.')
    ids=[v['complaint_id'] for v in markers.values()]
    actual={'complaints':len(ids),'work_orders':m['Order'].objects.filter(complaint_id__in=ids).count(),
      'feedback':m['Feedback'].objects.filter(complaint_id__in=ids).count(),
      'assignment_histories':m['Assignment'].objects.filter(work_order__complaint_id__in=ids).count(),
      'waiting_requests':m['Queue'].objects.filter(complaint_id__in=ids,status='waiting').count(),
      'processed_requests':m['Queue'].objects.filter(complaint_id__in=ids,status='assigned').count(),
      'cancelled_queue_requests':m['Queue'].objects.filter(complaint_id__in=ids,status='cancelled').count()}
    for key,value in actual.items():
        if value!=plan['summary'][key]: errors.append('عدم تطابق '+key)
    byid={r['id']:r for r in plan['rows']}
    for key,marker in markers.items():
        row=byid.get(key)
        if row is None: continue
        c=m['Complaint'].objects.get(pk=marker['complaint_id'])
        if c.status!=row['final_status'] or c.service_id!=row['service_id'] or c.category_id!=row['category_id']:
            errors.append(key+': حالة أو خدمة أو تصنيف غير مطابق')
        if c.neighborhood_id!=row['location']['neighborhood_id'] or c.asset_id!=row['location']['asset_id']:
            errors.append(key+': ارتباط جغرافي غير مطابق')
        if not c.photo or not c.photo.storage.exists(c.photo.name): errors.append(key+': صورة قبل مفقودة')
        order=m['Order'].objects.filter(complaint=c).first()
        if order:
            if order.status!=row['work_order_status'] or order.assigned_to_id!=row['leader_id'] or order.team_id!=row['team_id']:
                errors.append(key+': إسناد أو حالة أمر العمل غير مطابقة')
            if order.status=='completed':
                if not order.completion_photo or not order.completion_photo.storage.exists(order.completion_photo.name): errors.append(key+': صورة إنجاز مفقودة')
                if not (c.created_at<=order.created_at<=order.accepted_at<=order.started_at<=order.completed_at): errors.append(key+': تواريخ تنفيذ غير متسقة')
            if m['Feedback'].objects.filter(complaint=c).exists():
                feedback=m['Feedback'].objects.get(complaint=c)
                if c.status not in {'resolved','closed'} or not order.completed_at or feedback.created_at<order.completed_at:
                    errors.append(key+': تقييم غير صالح')
    # Existing orders must remain byte-for-byte equivalent in their recorded fields.
    if plan['existing_order_baselines']:
        keys=list(plan['existing_order_baselines'][0])
        old_ids=[o['id'] for o in plan['existing_order_baselines']]
        now=list(m['Order'].objects.filter(pk__in=old_ids).order_by('pk').values(*keys))
        if hash_json(now)!=hash_json(plan['existing_order_baselines']): errors.append('تغير أمر عمل سابق.')
    from maintenance.team_availability import active_orders_for_team
    for team_id in {r.get('team_id') for r in plan['rows'] if r.get('team_id')}:
        if active_orders_for_team(team_id).count()>1: errors.append('تجاوز سعة الفريق '+str(team_id))
    return {'passed':not errors,'errors':errors,'actual':actual}
