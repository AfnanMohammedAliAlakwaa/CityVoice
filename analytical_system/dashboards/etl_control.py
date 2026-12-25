"""Durable ETL control plane. No credentials, commands or raw process logs in API output."""
from datetime import timedelta
from pathlib import Path
import os,subprocess,sys,uuid
from django.conf import settings
from django.db import IntegrityError,transaction
from django.utils import timezone
from .access import can_access,is_manager
from .etl_control_models import ETLAutomationSettings,ETLWebJob,ETLWorkerRuntime

PIPELINE='cityvoice_to_dw'
PROJECT_ROOT=Path(__file__).resolve().parents[2]
COUNTS=('DimServiceCategory','DimLocation','DimAsset','DimFieldWorker','DimMaintenanceTeam','FactComplaint','FactWorkOrder','FactAssetCondition')

def can_run(user):
    return can_access(user,'view_etlrun') and (is_manager(user) or user.has_perm('dashboards.run_warehouse_etl'))

def can_schedule(user):
    return can_access(user,'view_etlrun') and (is_manager(user) or user.has_perm('dashboards.manage_warehouse_etl_schedule'))

def clean_counts(value):
    return {k:v for k,v in (value.items() if isinstance(value,dict) else ()) if k in COUNTS and type(v) is int and v>=0}

def run_result(run):
    meta=run.watermarks_after if isinstance(run.watermarks_after,dict) else {}
    quality=meta.get('data_quality',{});severity=quality.get('issues_by_severity',{}) if isinstance(quality,dict) else {}
    no_changes=run.status=='succeeded' and meta.get('mode')=='incremental_cdc' and meta.get('source_event_count')==0 and run.rows_extracted==0 and run.rows_loaded==0
    warning=run.rows_rejected>0 or any(type(severity.get(k)) is int and severity[k]>0 for k in ('warning','error')) or meta.get('source_ack_status')!='complete'
    return {'run_id':run.pk,'mode':meta.get('mode') if meta.get('mode') in ('incremental_cdc','full_snapshot_upsert') else '',
        'read':run.rows_extracted,'loaded':run.rows_loaded,'rejected':run.rows_rejected,
        'no_changes':no_changes,'has_notes':warning,'current':clean_counts(meta.get('warehouse_current_counts',{}))}

def job_public(job):
    if job is None:return None
    result=job.result if isinstance(job.result,dict) else {}
    if job.status=='queued':message='طلب التحديث في الانتظار.'
    elif job.status=='running':message='جارٍ فحص التغييرات وتحميلها…' if job.phase=='publishing' else 'جارٍ قراءة التغييرات من نظام البلدية…'
    elif job.status=='succeeded':
        message='المستودع محدّث؛ لا توجد تغييرات جديدة.' if result.get('no_changes') else 'اكتمل تحديث بيانات المستودع.'
        if result.get('has_notes'):message+=' توجد ملاحظات تستلزم المراجعة في سجل التشغيل.'
    else:message={'worker_start':'تعذّر بدء التحديث. أعيدي المحاولة أو راجعي مسؤول النظام.',
        'interrupted':'تعذّر تأكيد نتيجة الطلب بعد انقطاع المتابعة؛ راجعي سجل التشغيل ثم أعيدي المحاولة.',
        'timeout':'استغرق التحديث وقتًا أطول من المسموح؛ راجعي سجل التشغيل قبل إعادة المحاولة.',
        'setup':'إعداد التحديث غير مكتمل؛ راجعي مسؤول النظام.'}.get(job.error_code,'تعذّر إكمال التحديث؛ بيانات آخر تشغيل ناجح محفوظة. راجعي سجل التشغيل.')
    return {'id':str(job.pk),'status':job.status,'phase':job.phase,'message':message,'origin':job.origin,
        'created_at':job.created_at.isoformat(),'finished_at':job.finished_at.isoformat() if job.finished_at else None,
        'run_id':job.etl_run_id,'no_changes':bool(result.get('no_changes')),
        'read':result.get('read') if type(result.get('read')) is int else None,
        'loaded':result.get('loaded') if type(result.get('loaded')) is int else None,
        'rejected':result.get('rejected') if type(result.get('rejected')) is int else None,
        'current':clean_counts(result.get('current',{}))}

def control_status(user):
    config=ETLAutomationSettings.objects.get(pk=PIPELINE)
    active=ETLWebJob.objects.filter(pipeline_name=PIPELINE,status__in=['queued','running']).first()
    latest=ETLWebJob.objects.filter(pipeline_name=PIPELINE).first()
    runtime=ETLWorkerRuntime.objects.filter(pk=PIPELINE).first()
    now=timezone.now()
    healthy=bool(runtime and runtime.worker_seen_at and runtime.worker_seen_at>now-timedelta(seconds=25))
    return {'available':True,'can_run':can_run(user),'can_schedule':can_schedule(user),
        'schedule':{'enabled':config.enabled,'interval_minutes':config.interval_minutes,'next_run_at':config.next_run_at.isoformat() if config.next_run_at else None},
        'worker_online':healthy,'active':job_public(active),'latest':job_public(latest)}

def queue_job(request_id,requested_by_id=None,origin='manual'):
    existing=ETLWebJob.objects.filter(pk=request_id).first()
    if existing:return existing,False
    # The partial unique index protects this even across multiple web processes.
    try:
        with transaction.atomic():
            active=ETLWebJob.objects.filter(pipeline_name=PIPELINE,status__in=['queued','running']).first()
            if active:return active,False
            return ETLWebJob.objects.create(id=request_id,pipeline_name=PIPELINE,origin=origin,requested_by_id=requested_by_id),True
    except IntegrityError:
        existing=ETLWebJob.objects.filter(pk=request_id).first() or ETLWebJob.objects.filter(pipeline_name=PIPELINE,status__in=['queued','running']).first()
        if existing:return existing,False
        raise

def save_schedule(enabled,interval,user_id):
    if type(enabled) is not bool or interval not in (5,15,30,60):raise ValueError('Invalid schedule')
    with transaction.atomic():
        row=ETLAutomationSettings.objects.select_for_update().get(pk=PIPELINE)
        row.enabled=enabled;row.interval_minutes=interval;row.updated_by_id=user_id;row.updated_at=timezone.now()
        row.next_run_at=row.updated_at+timedelta(minutes=interval) if enabled else None
        row.save()
    return row

def tick_schedule(now=None):
    now=now or timezone.now()
    with transaction.atomic():
        config=ETLAutomationSettings.objects.select_for_update().get(pk=PIPELINE)
        if not config.enabled:return None
        if config.next_run_at is None:
            config.next_run_at=now+timedelta(minutes=config.interval_minutes);config.save(update_fields=['next_run_at']);return None
        if config.next_run_at>now:return None
        config.next_run_at=now+timedelta(minutes=config.interval_minutes);config.save(update_fields=['next_run_at'])
        return queue_job(uuid.uuid4(),origin='scheduled')[0]

def ensure_worker(web_pulse=False):
    # Launcher accepts no shell arguments from the browser.
    if not getattr(settings,'CITYVOICE_ETL_WEB_LAUNCH',True):return False
    now=timezone.now()
    with transaction.atomic():
        ETLWorkerRuntime.objects.get_or_create(pk=PIPELINE)
        lease=ETLWorkerRuntime.objects.select_for_update().get(pk=PIPELINE)
        if web_pulse:lease.web_seen_at=now
        alive=lease.worker_seen_at and lease.worker_seen_at>now-timedelta(seconds=25)
        recent=lease.launch_requested_at and lease.launch_requested_at>now-timedelta(seconds=10)
        if alive or recent:
            if web_pulse:lease.save(update_fields=['web_seen_at'])
            return False
        lease.launch_requested_at=now
        if not lease.web_seen_at:lease.web_seen_at=now
        lease.save()
    env=os.environ.copy();env.pop('RUN_MAIN',None);env['DJANGO_SETTINGS_MODULE']=settings.SETTINGS_MODULE
    env['CITYVOICE_ETL_WEB_WORKER']='1';env['PYTHONIOENCODING']='utf-8'
    kwargs={'cwd':str(PROJECT_ROOT),'env':env,'stdin':subprocess.DEVNULL,'stdout':subprocess.DEVNULL,'stderr':subprocess.DEVNULL,'close_fds':True}
    if os.name=='nt':kwargs['creationflags']=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP
    else:kwargs['start_new_session']=True
    subprocess.Popen([sys.executable,str(PROJECT_ROOT/'analytical_system/manage.py'),'run_cityvoice_etl_worker'],**kwargs)
    return True
