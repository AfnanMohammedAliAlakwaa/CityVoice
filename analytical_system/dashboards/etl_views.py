import uuid
from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils.cache import patch_cache_control
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET,require_POST
from .access import can_access
from .etl_control import can_run,can_schedule,control_status,queue_job,save_schedule,ensure_worker
from .etl_control_models import ETLWebJob,ETLAutomationSettings

class ScheduleForm(forms.Form):
    enabled=forms.BooleanField(required=False)
    interval_minutes=forms.TypedChoiceField(coerce=int,choices=[(5,'5 دقائق'),(15,'15 دقيقة'),(30,'30 دقيقة'),(60,'ساعة')])

def response(data,status=200):
    result=JsonResponse(data,status=status,json_dumps_params={'ensure_ascii':False})
    patch_cache_control(result,no_store=True,private=True);result['X-Content-Type-Options']='nosniff'
    return result

def ajax(request):return request.headers.get('X-Requested-With')=='XMLHttpRequest'

@login_required
@require_GET
def status(request):
    if not can_access(request.user,'view_etlrun'):raise PermissionDenied
    try:return response(control_status(request.user))
    except (DatabaseError,ETLAutomationSettings.DoesNotExist):return response({'available':False,'message':'إعداد التحديث غير مكتمل؛ يلزم إكمال تثبيت التحديث.'},503)

@login_required
@require_POST
@csrf_protect
def run(request):
    if not can_run(request.user):raise PermissionDenied
    try:request_id=uuid.UUID(request.POST.get('request_id',''))
    except (ValueError,TypeError,AttributeError):return response({'message':'طلب التحديث غير صالح؛ أعيدي تحميل الصفحة.'},400)
    try:
        job,created=queue_job(request_id,request.user.pk)
        try:ensure_worker(web_pulse=True)
        except (OSError,DatabaseError):
            if created:ETLWebJob.objects.filter(pk=job.pk,status='queued').update(status='failed',phase='finished',error_code='worker_start')
            return response({'message':'تعذر بدء التحديث؛ أعيدي المحاولة أو راجعي مسؤول النظام.'},503)
        if ajax(request):return response({'job_id':str(job.pk),'created':created},202)
        return redirect('analytical_auth:warehouse')
    except DatabaseError:return response({'message':'تعذر تسجيل طلب التحديث؛ أعيدي المحاولة.'},503)

@login_required
@require_POST
@csrf_protect
def schedule(request):
    if not can_schedule(request.user):raise PermissionDenied
    form=ScheduleForm(request.POST)
    if not form.is_valid():return response({'message':'اختاري فترة تحديث صالحة.'},400)
    try:
        config=save_schedule(form.cleaned_data['enabled'],form.cleaned_data['interval_minutes'],request.user.pk)
        if config.enabled:ensure_worker(web_pulse=True)
        if ajax(request):return response({'saved':True})
        return redirect('analytical_auth:warehouse')
    except (DatabaseError,OSError):return response({'message':'تعذر حفظ أو بدء التحديث التلقائي؛ راجعي مسؤول النظام.'},503)
