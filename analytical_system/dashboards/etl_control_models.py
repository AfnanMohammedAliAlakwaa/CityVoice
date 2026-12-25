import uuid
from django.db import models
from django.db.models import Q
from django.utils import timezone

class ETLAutomationSettings(models.Model):
    pipeline_name=models.CharField(max_length=100,primary_key=True,default='cityvoice_to_dw')
    enabled=models.BooleanField(default=True)
    interval_minutes=models.PositiveSmallIntegerField(default=5,choices=[(5,'5 دقائق'),(15,'15 دقيقة'),(30,'30 دقيقة'),(60,'ساعة')])
    next_run_at=models.DateTimeField(null=True,blank=True)
    updated_at=models.DateTimeField(default=timezone.now)
    updated_by_id=models.PositiveBigIntegerField(null=True,blank=True)
    class Meta:
        db_table='dw_etl_automation_settings'
        permissions=[('manage_warehouse_etl_schedule','Can manage warehouse ETL scheduling')]
        constraints=[models.CheckConstraint(condition=Q(interval_minutes__in=[5,15,30,60]),name='dw_etl_auto_interval_valid')]

class ETLWebJob(models.Model):
    id=models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    pipeline_name=models.CharField(max_length=100,default='cityvoice_to_dw')
    origin=models.CharField(max_length=12,default='manual',choices=[('manual','يدوي'),('scheduled','تلقائي')])
    status=models.CharField(max_length=12,default='queued',choices=[('queued','في الانتظار'),('running','جارٍ التحديث'),('succeeded','اكتمل'),('failed','تعذر التحديث')],db_index=True)
    phase=models.CharField(max_length=20,default='queued')
    created_at=models.DateTimeField(default=timezone.now)
    started_at=models.DateTimeField(null=True,blank=True)
    finished_at=models.DateTimeField(null=True,blank=True)
    heartbeat_at=models.DateTimeField(null=True,blank=True)
    requested_by_id=models.PositiveBigIntegerField(null=True,blank=True)
    etl_run=models.ForeignKey('warehouse.ETLRun',null=True,blank=True,on_delete=models.SET_NULL)
    result=models.JSONField(default=dict,blank=True)
    error_code=models.CharField(max_length=40,blank=True)
    class Meta:
        db_table='dw_etl_web_job'
        ordering=['-created_at']
        permissions=[('run_warehouse_etl','Can run warehouse ETL from the interface')]
        constraints=[models.UniqueConstraint(fields=['pipeline_name'],condition=Q(status__in=['queued','running']),name='dw_etl_web_one_active_job')]

class ETLWorkerRuntime(models.Model):
    pipeline_name=models.CharField(max_length=100,primary_key=True,default='cityvoice_to_dw')
    worker_token=models.UUIDField(null=True,blank=True)
    worker_seen_at=models.DateTimeField(null=True,blank=True)
    web_seen_at=models.DateTimeField(null=True,blank=True)
    launch_requested_at=models.DateTimeField(null=True,blank=True)
    class Meta:
        db_table='dw_etl_worker_runtime'
