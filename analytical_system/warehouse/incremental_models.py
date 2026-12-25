import uuid
from django.db import models

class ETLIncrementalState(models.Model):
    pipeline_name = models.CharField(max_length=100, primary_key=True, default='cityvoice_to_dw')
    consumer_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    source_identity = models.CharField(max_length=64)
    tracker_epoch = models.UUIDField()
    scope_district_id = models.PositiveBigIntegerField(null=True, blank=True)
    last_successful_run = models.ForeignKey('warehouse.ETLRun', on_delete=models.PROTECT)
    last_successful_cutoff = models.DateTimeField()

    class Meta:
        db_table = 'dw_etl_incremental_state'
        verbose_name = 'حالة التحميل التدريجي'
