"""Pure planning/validation for an explicitly synthetic history import."""
from datetime import datetime,timedelta,timezone
import hashlib,json

ACTIVE={'assigned','accepted','in_progress'}
TERMINAL={'repaired_unrated','resolved_rated','closed_rated','partially_repaired','not_repaired','cancelled'}
PROFILES={
 'submitted':('submitted',None), 'review':('under_review',None),
 'waiting':('under_review',None),'rejected':('rejected',None),
 'assigned':('assigned','assigned'),'accepted':('assigned','accepted'),
 'in_progress':('in_progress','in_progress'),
 'repaired_unrated':('resolved','completed'),'resolved_rated':('resolved','completed'),
 'closed_rated':('closed','completed'),'partially_repaired':('under_review','completed'),
 'not_repaired':('under_review','completed'),'cancelled':('under_review','cancelled')}

def stamp(value):
    if isinstance(value,datetime): return value
    return datetime.fromisoformat(value.replace('Z','+00:00'))

def hash_json(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
        separators=(',',':'),default=lambda x:x.isoformat()).encode('utf-8')).hexdigest()

def fraction(key): return int(hashlib.sha256(key.encode()).hexdigest()[:8],16)/0xffffffff

def overlap(start,end,a,b): return start<b and a<end

def find_slot(intervals,desired,duration,latest):
    start=desired
    for a,b,*_ in sorted(intervals,key=lambda x:x[0]):
        if overlap(start,start+duration,a,b): start=b+timedelta(minutes=15)
    if start+duration>latest: raise ValueError('لا توجد فسحة تاريخية متاحة للفريق قبل الحد المحدد.')
    return start

def work_duration(row):
    service=row['service_code'];issue=row['issue_code'];f=fraction(row['id']+'duration')
    if row['profile']=='cancelled': return timedelta(hours=2+f*4)
    if row.get('completion_result')=='not_repaired': return timedelta(hours=1+f*3)
    if row.get('completion_result')=='partially_repaired': return timedelta(hours=3+f*8)
    if service=='roads': return timedelta(hours=(20+f*25 if issue in {'utility_trench','paving','surface_ruts'} else 3+f*7))
    if service=='water': return timedelta(hours=2+f*9)
    if service=='lighting': return timedelta(hours=(6+f*14 if issue in {'pole_foundation','pole_lean','lamp_arm'} else 1+f*5))
    return timedelta(hours=.75+f*4)

def build_times(row,assigned,end,anchor):
    profile=row['effective_profile'];t={}
    if assigned is not None:
        # Lower ratings refer to delay/communication even where repair itself succeeded.
        rating=(row.get('feedback') or {}).get('rating',4)
        wait=timedelta(days=8+fraction(row['id'])*8) if rating<=2 else timedelta(hours=2+fraction(row['id'])*46)
        t['submitted']=assigned-wait-timedelta(hours=1)
        t['reviewed']=t['submitted']+timedelta(minutes=20+fraction(row['id']+'review')*40)
        if row.get('processed_queue_example'):
            t['queued']=assigned-timedelta(minutes=1)
        t['assigned']=assigned
        accept_base=assigned
        if row.get('reassigned_example'):
            t['reassigned']=assigned+timedelta(hours=1)
            accept_base=t['reassigned']
        if profile=='cancelled': t['cancelled']=end
        elif profile in {'accepted','in_progress'} or row.get('completion_result'):
            t['accepted']=accept_base+timedelta(minutes=15)
            if profile=='in_progress' or row.get('completion_result'):
                t['started']=t['accepted']+timedelta(minutes=30)
            if row.get('completion_result'):
                t['completed']=end
                if row.get('feedback'):
                    t['feedback']=end+timedelta(hours=2+fraction(row['id']+'feedback')*30)
                if profile=='closed_rated': t['closed']=t['feedback']+timedelta(hours=12)
    else:
        t['submitted']=anchor-timedelta(days=.2+fraction(row['id'])*5)
        if profile!='submitted':
            t['reviewed']=t['submitted']+timedelta(hours=1)
        if profile=='rejected': t['rejected']=t['reviewed']+timedelta(minutes=15)
        if row.get('queue_cancelled_example'):
            t['queued']=t['reviewed']+timedelta(minutes=20)
            t['queue_cancelled']=min(anchor-timedelta(minutes=15),t['queued']+timedelta(hours=3))
    return t

def validate_timeline(row,anchor):
    times={k:stamp(v) for k,v in row['times'].items()}
    if not times or any(v.tzinfo is None for v in times.values()): raise ValueError('تواريخ غير صالحة.')
    if any(v>anchor for v in times.values()): raise ValueError('حدث منفذ بتاريخ مستقبلي.')
    chain=['submitted','reviewed','queued','assigned','reassigned','accepted','started','completed','feedback','closed']
    used=[times[k] for k in chain if k in times]
    if used!=sorted(used): raise ValueError('تسلسل مراحل غير صحيح: '+row['id'])
    if row.get('feedback') and row['final_status'] not in {'resolved','closed'}: raise ValueError('تقييم قبل الحل.')
    if row.get('completion_result') in {'partially_repaired','not_repaired'} and row['final_status']!='under_review': raise ValueError('نتيجة غير كاملة دون عودة للمراجعة.')
    if row.get('completion_result') and not row.get('completion_photo'): raise ValueError('صورة الإنجاز إلزامية.')
    if row['work_order_status']=='cancelled' and any(k in times for k in ['accepted','started','completed']): raise ValueError('أمر ملغى له إنجاز غير صحيح.')
    if row.get('queue_cancelled_example') and not (times['reviewed']<=times['queued']<=times['queue_cancelled']): raise ValueError('ترتيب إلغاء الانتظار غير صحيح.')

def validate_capacity(intervals):
    for team,items in intervals.items():
        ordered=sorted(items,key=lambda x:x[0])
        for a,b in zip(ordered,ordered[1:]):
            if overlap(a[0],a[1],b[0],b[1]):
                raise ValueError(f'تداخل أوامر عمل للفريق {team}: {a[2]} / {b[2]}')

def asset_keywords(row):
    issue=row['issue_code'];service=row['service_code']
    if service=='lighting': return ['عمود','كشاف','انار','اضاء']
    if service=='waste' and issue in {'bin_lid','bin_body','bin_burnt','bin_wheel','overflowing_bin','overturned_bin'}: return ['حاوي','صندوق']
    if service=='roads' and issue in {'paving','curb'}: return ['رصيف','بردور']
    if service=='roads' and issue not in {'rubble','gravel','major_collapse'}: return ['طريق','شارع']
    if service=='water' and issue in {'pipe_leak','broken_pipe'}: return ['انبوب','شبك','وصله','خط']
    if service=='water' and issue in {'missing_cover','broken_cover','cover_edge','manhole_shifted','collapsed_chamber','manhole_settlement','sewer_overflow'}: return ['منهول','تفتيش','بالوع','صرف']
    if service=='water' and issue in {'storm_blockage','channel_blockage','open_drain'}: return ['تصريف','امطار','مصرف','مصفا']
    return []

def preferred_team(row,teams):
    issue=row['issue_code'];service=row['service_code']
    words=[]
    if service=='roads': words=['ارصف'] if issue in {'paving','curb'} else ['حفر','هبوط']
    if service=='water': words=['شبكات المياه'] if issue in {'pipe_leak','broken_pipe'} else ['الصرف']
    if service=='lighting': words=['اعمد'] if issue in {'pole_lean','pole_foundation','pole_corrosion','lamp_arm','fallen_pole'} else ['الاول']
    if service=='waste': words=['تنظيف'] if issue in {'scattered_litter','sharp_waste','bulky_waste','dumped_waste'} else ['جمع']
    def simple(s): return s.replace('أ','ا').replace('إ','ا').replace('آ','ا')
    return sorted(teams,key=lambda t:(not any(simple(w) in simple(t['name']) for w in words),t['id']))
