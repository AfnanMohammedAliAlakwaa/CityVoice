"""Single supervised background worker with durable jobs and PostgreSQL locks."""
from datetime import timedelta
import json,os,signal,subprocess,sys,time,uuid
from django.conf import settings
from django.db import connection,transaction
from django.db.models import Q
from django.utils import timezone
from warehouse.models import ETLRun
from .etl_control_models import ETLAutomationSettings,ETLWebJob,ETLWorkerRuntime
from .etl_control import PIPELINE,PROJECT_ROOT,tick_schedule,run_result

WORKER_LOCK=738130672106
PIPELINE_LOCK=738130672105

def pipeline_idle():
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_try_advisory_lock(%s)',[PIPELINE_LOCK]);free=cursor.fetchone()[0]
        if free:cursor.execute('SELECT pg_advisory_unlock(%s)',[PIPELINE_LOCK])
    return free

def resolve_run(job):
    return ETLRun.objects.filter(Q(watermarks_after__web_job_id=str(job.pk))|Q(watermarks_before__web_job_id=str(job.pk)),pipeline_name=PIPELINE).order_by('-pk').first()

def finish(job,run=None,error_code=''):
    values={'finished_at':timezone.now(),'heartbeat_at':timezone.now(),'phase':'finished'}
    if run is not None and run.status=='succeeded':
        values.update(status='succeeded',etl_run=run,result=run_result(run),error_code='')
    else:
        if run is not None and run.status=='running':
            ETLRun.objects.filter(pk=run.pk,status='running').update(status='failed',finished_at=timezone.now(),error_summary='Publication failed (worker_interrupted); previous committed checkpoint retained.')
        values.update(status='failed',etl_run=run,error_code=error_code or 'publication_failed')
    ETLWebJob.objects.filter(pk=job.pk,status='running').update(**values)

def stop_tree(process):
    if process.poll() is not None:return
    if os.name=='nt':
        subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,shell=False)
    else:
        try:os.killpg(process.pid,signal.SIGTERM)
        except ProcessLookupError:return
    try:process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        if os.name=='nt':process.kill()
        else:
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
        process.wait(timeout=10)

class Worker:
    def __init__(self):self.token=uuid.uuid4();self.last_heartbeat=0

    def pulse(self,job=None,phase=None,force=False):
        now=time.monotonic()
        if not force and now-self.last_heartbeat<4:return
        self.last_heartbeat=now;stamp=timezone.now()
        updated=ETLWorkerRuntime.objects.filter(pk=PIPELINE,worker_token=self.token).update(worker_seen_at=stamp)
        if not updated:raise RuntimeError('Worker lease lost')
        if job is not None:
            values={'heartbeat_at':stamp}
            if phase:values['phase']=phase
            ETLWebJob.objects.filter(pk=job.pk,status='running').update(**values)

    def recover(self):
        # A replacement worker allows a briefly orphaned launcher to acquire the pipeline lock.
        stale=timezone.now()-timedelta(seconds=90)
        rows=list(ETLWebJob.objects.filter(pipeline_name=PIPELINE,status='running').filter(Q(heartbeat_at__lt=stale)|Q(heartbeat_at__isnull=True)))
        if not rows:return
        if not pipeline_idle():return
        for job in rows:
            run=resolve_run(job)
            finish(job,run,error_code='interrupted')

    def run_job(self,job):
        script=PROJECT_ROOT/'run_cityvoice_etl.py'
        if not script.is_file():finish(job,error_code='setup');return
        env=os.environ.copy();env['CITYVOICE_ETL_WEB_JOB_ID']=str(job.pk);env['PYTHONIOENCODING']='utf-8'
        kwargs={'cwd':str(PROJECT_ROOT),'env':env,'stdin':subprocess.DEVNULL,'stdout':subprocess.PIPE,'stderr':subprocess.PIPE,'text':True,'encoding':'utf-8','errors':'replace','shell':False}
        if os.name=='nt':kwargs['creationflags']=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP
        else:kwargs['start_new_session']=True
        process=None
        try:
            process=subprocess.Popen([sys.executable,str(script)],**kwargs)
            started=time.monotonic();limit=max(60,int(getattr(settings,'CITYVOICE_ETL_JOB_TIMEOUT',1800)))
            phase='reading'
            while True:
                self.pulse(job,phase)
                try:
                    stdout,stderr=process.communicate(timeout=2)
                    break
                except subprocess.TimeoutExpired as pending:
                    raw=pending.output or ''
                    if isinstance(raw,bytes):raw=raw.decode('utf-8',errors='replace')
                    for line in raw.splitlines():
                        try:value=json.loads(line)
                        except ValueError:continue
                        if isinstance(value,dict) and isinstance(value.get('source_rows'),dict):phase='publishing'
                    if time.monotonic()-started>limit:
                        stop_tree(process);finish(job,resolve_run(job),error_code='timeout');return
            # Store only the linked, committed ETLRun's allowlisted counters.
            # Never persist raw process output, stack traces or settings.
            run=resolve_run(job)
            finish(job,run,error_code='publication_failed' if process.returncode else 'interrupted')
        except Exception:
            if process is not None:stop_tree(process)
            finish(job,resolve_run(job),error_code='worker_start')

    def serve(self):
        if connection.vendor!='postgresql':raise RuntimeError('ETL worker requires PostgreSQL')
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_try_advisory_lock(%s)',[WORKER_LOCK]);acquired=cursor.fetchone()[0]
        if not acquired:return
        ETLWorkerRuntime.objects.get_or_create(pk=PIPELINE)
        ETLWorkerRuntime.objects.filter(pk=PIPELINE).update(worker_token=self.token,worker_seen_at=timezone.now())
        last_activity=time.monotonic()
        try:
            while True:
                self.pulse();self.recover()
                runtime=ETLWorkerRuntime.objects.get(pk=PIPELINE)
                web_alive=runtime.web_seen_at and runtime.web_seen_at>timezone.now()-timedelta(seconds=45)
                if not web_alive:return
                tick_schedule()
                job=ETLWebJob.objects.filter(pipeline_name=PIPELINE,status='queued').order_by('created_at').first()
                if job is not None and pipeline_idle():
                    with transaction.atomic():
                        job=ETLWebJob.objects.select_for_update().filter(pk=job.pk,status='queued').first()
                        if job is not None:
                            job.status='running';job.phase='reading';job.started_at=timezone.now();job.heartbeat_at=job.started_at;job.save()
                    if job is not None:self.run_job(job);last_activity=time.monotonic()
                config=ETLAutomationSettings.objects.get(pk=PIPELINE)
                if not config.enabled and not ETLWebJob.objects.filter(status__in=['queued','running'],pipeline_name=PIPELINE).exists() and time.monotonic()-last_activity>20:return
                time.sleep(2)
        finally:
            ETLWorkerRuntime.objects.filter(pk=PIPELINE,worker_token=self.token).update(worker_token=None,worker_seen_at=None)
            with connection.cursor() as cursor:cursor.execute('SELECT pg_advisory_unlock(%s)',[WORKER_LOCK])
