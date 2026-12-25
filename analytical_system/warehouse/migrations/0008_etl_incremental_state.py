import uuid
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [('warehouse','0007_data_quality_contract')]
    operations = [migrations.CreateModel(name='ETLIncrementalState', fields=[
        ('pipeline_name',models.CharField(default='cityvoice_to_dw',max_length=100,primary_key=True,serialize=False)),
        ('consumer_id',models.UUIDField(default=uuid.uuid4,editable=False,unique=True)),
        ('source_identity',models.CharField(max_length=64)),
        ('tracker_epoch',models.UUIDField()),
        ('scope_district_id',models.PositiveBigIntegerField(blank=True,null=True)),
        ('last_successful_cutoff',models.DateTimeField()),
        ('last_successful_run',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,to='warehouse.etlrun')),
    ],options={'db_table':'dw_etl_incremental_state','verbose_name':'حالة التحميل التدريجي'})]
