"""Web-server-only watchdog; migrations, tests and ETL commands do not spawn workers."""
import os,sys,threading,time
from django.apps import apps
from django.conf import settings
from django.db import close_old_connections,DatabaseError
from .etl_control_models import ETLAutomationSettings,ETLWebJob
from .etl_control import PIPELINE,ensure_worker

_started=False

def web_server_process():
    if os.environ.get('CITYVOICE_ETL_WEB_WORKER')=='1':return False
    if 'runserver' in sys.argv:
        return os.environ.get('RUN_MAIN')=='true' or '--noreload' in sys.argv
    name=os.path.basename(sys.argv[0]).lower()
    return any(server in name for server in ('gunicorn','uwsgi','uvicorn','daphne','waitress'))

def watchdog():
    while not apps.ready:time.sleep(.05)
    while True:
        try:
            close_old_connections()
            config=ETLAutomationSettings.objects.filter(pk=PIPELINE).first()
            if config and (config.enabled or ETLWebJob.objects.filter(pipeline_name=PIPELINE,status__in=['queued','running']).exists()):
                ensure_worker(web_pulse=True)
        except (DatabaseError,OSError,ValueError):pass
        finally:close_old_connections()
        time.sleep(10)

def start_web_watchdog():
    global _started
    if _started or not getattr(settings,'CITYVOICE_ETL_WEB_LAUNCH',True) or not web_server_process():return
    _started=True
    threading.Thread(target=watchdog,name='cityvoice-etl-watchdog',daemon=True).start()
