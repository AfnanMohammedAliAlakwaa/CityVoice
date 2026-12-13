r"""Collect only the application code and limited resource metadata needed for demo lifecycles.

Put this file in CityVoice and run with the existing operational virtual environment:
    python .\collect_cityvoice_context.py

The database connection is used only for SELECT queries. No model is saved.
"""
from __future__ import annotations
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import sys
from zipfile import ZipFile, ZIP_DEFLATED

APP_DIRS = ('complaints','maintenance','feedback','municipal_portal','field_worker_portal')
EXTRA_FILES = ('accounts/models.py','assets/models.py','locations/models.py',
               'municipal_services/models.py')
OUTPUT_NAME = 'CityVoice_Lifecycle_Context.zip'


def selected_sources(root):
    root=Path(root).resolve()
    files=[]
    for name in APP_DIRS:
        directory=root/name
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob('*.py')):
            relative=path.relative_to(root)
            if any(part in {'migrations','__pycache__','.venv','venv','media','private_data'} for part in relative.parts):
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                continue
            files.append(path)
    for name in EXTRA_FILES:
        path=root/name
        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root): files.append(path)
    return sorted(set(files))


def read_resources(using='default'):
    from django.apps import apps
    from django.contrib.auth import get_user_model
    from django.db import connections
    from django.utils import timezone
    def model(app,name): return apps.get_model(app,name)
    Service=model('municipal_services','MunicipalService')
    Category=model('municipal_services','ServiceCategory')
    Team=model('maintenance','MaintenanceTeam')
    Member=model('maintenance','MaintenanceTeamMember')
    Order=model('maintenance','WorkOrder')
    User=get_user_model()
    # SQL-level protection as well as the absence of write operations in this script.
    connection=connections[using]
    if connection.vendor=='postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY')
    result={
      'collected_at':timezone.now().isoformat(),
      'database_alias':using,
      'database_name':str(connection.settings_dict.get('NAME','')),
      'services':list(Service.objects.using(using).order_by('pk').values('id','name_ar','is_active')),
      'categories':list(Category.objects.using(using).order_by('pk').values('id','service_id','name_ar','is_active')),
      'teams':list(Team.objects.using(using).order_by('pk').values('id','service_id','name','is_active')),
      'memberships':list(Member.objects.using(using).order_by('team_id','pk').values(
          'id','team_id','worker_id','role','worker__is_active','worker__role','worker__worker_service_id')),
      'workers':list(User.objects.using(using).filter(role='field_worker').order_by('pk').values(
          'id','worker_service_id','is_active')),
      'municipal_actors':list(User.objects.using(using).filter(role__in=['municipal_employee','municipal_manager'])
          .order_by('pk').values('id','role','is_active')),
      'citizen_count':User.objects.using(using).filter(role='citizen').count(),
      'order_status_counts':dict(Counter(Order.objects.using(using).values_list('status',flat=True))),
      'active_work_orders':list(Order.objects.using(using).filter(status__in=['assigned','accepted','in_progress'])
          .order_by('pk').values('id','complaint_id','complaint__service_id','team_id','assigned_to_id','status')),
      'model_fields':{},
      'model_choices':{},
      'database_changed':False,
    }
    for app,name in [('complaints','Complaint'),('complaints','ComplaintHistory'),
                     ('maintenance','WorkOrder'),('maintenance','WorkOrderAssignmentHistory'),
                     ('maintenance','WorkOrderQueueEntry'),('feedback','ComplaintFeedback')]:
        cls=model(app,name)
        result['model_fields'][app+'.'+name]=[
            {'name':f.name,'attname':getattr(f,'attname',f.name),'type':f.get_internal_type(),
             'null':getattr(f,'null',False),'blank':getattr(f,'blank',False)}
            for f in cls._meta.concrete_fields]
        result['model_choices'][app+'.'+name]={
            f.name:list(f.flatchoices) for f in cls._meta.concrete_fields if f.choices}
    try:
        Queue=model('maintenance','WorkOrderQueueEntry')
        result['waiting_queue_entries']=list(Queue.objects.using(using).filter(status='waiting')
            .order_by('pk').values('id','complaint_id','service_id'))
    except LookupError:
        result['waiting_queue_entries']=[]
    return result


def main():
    if hasattr(sys.stdout,'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    root=Path(__file__).resolve().parent
    operational=root/'operational_system'
    if not (operational/'manage.py').is_file():
        raise ValueError('ضعي collect_cityvoice_context.py في مجلد CityVoice بجوار operational_system ثم أعيدي الأمر.')
    files=selected_sources(operational)
    if not any(p.relative_to(operational).as_posix()=='maintenance/models.py' for p in files):
        raise ValueError('لم يُعثر على maintenance/models.py؛ تحققي من مكان الملف.')
    sys.path.insert(0,str(operational))
    os.environ.setdefault('DJANGO_SETTINGS_MODULE','operational_config.settings')
    import django
    django.setup()
    resources=read_resources()
    hashes={p.relative_to(operational).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    inventory={
        'source_sha256':hashes,'source_file_count':len(files),
        'scope':'كود Python للتطبيقات المحددة وملخص معرّفات الفرق والعضويات والأوامر الجارية.',
        'excluded':'لا يضم .env أو إعدادات قاعدة البيانات أو الصور أو مجلد البيئة الافتراضية أو بيانات الاتصال بالمواطنين.',
        'database_changed':False,
    }
    final=root/OUTPUT_NAME
    pending=root/(OUTPUT_NAME+'.partial')
    with ZipFile(pending,'w',ZIP_DEFLATED,compresslevel=6) as z:
        for path in files:
            z.write(path, 'operational_system/'+path.relative_to(operational).as_posix())
        z.writestr('resources.json',json.dumps(resources,ensure_ascii=False,indent=2,default=str))
        z.writestr('source_inventory.json',json.dumps(inventory,ensure_ascii=False,indent=2))
    with ZipFile(pending) as z:
        if z.testzip() is not None: raise ValueError('فشل فحص الملف الناتج.')
    pending.replace(final)
    print(json.dumps({'status':'collected','output':str(final),'size_bytes':final.stat().st_size,
                      'source_files':len(files),'teams':len(resources['teams']),
                      'active_orders':len(resources['active_work_orders']),
                      'database_changed':False},ensure_ascii=False,indent=2))
    print('ارفعي ملف CityVoice_Lifecycle_Context.zip الناتج في هذه المحادثة.')


if __name__=='__main__':
    try: main()
    except Exception as error:
        print('توقف جمع الملفات: '+str(error),file=sys.stderr)
        raise SystemExit(1)
