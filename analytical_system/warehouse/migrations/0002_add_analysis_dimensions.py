from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


RESULTS = (
    ("repaired", "تم الإصلاح بالكامل", 1),
    ("partially_repaired", "تم الإصلاح جزئيًا", 2),
    ("not_repaired", "تعذر الإصلاح", 3),
)
CONDITIONS = (
    ("good", "جيدة", 1),
    ("fair", "مقبولة", 2),
    ("poor", "سيئة", 3),
    ("critical", "حرجة", 4),
)


class Migration(migrations.Migration):
    atomic = True
    dependencies = [("warehouse", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name='DimMaintenanceTeam',
            fields=[
                ('id', models.BigAutoField(primary_key=True, serialize=False)),
                ('source_id', models.PositiveBigIntegerField(unique=True)),
                ('source_updated_at', models.DateTimeField(blank=True, null=True)),
                ('warehouse_updated_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('name_ar', models.CharField(max_length=150)),
                ('source_service_id', models.PositiveBigIntegerField(db_index=True)),
                ('is_active', models.BooleanField(default=True)),
            ],
            options={
                'verbose_name': 'بُعد فريق الصيانة',
                'db_table': 'dw_dim_maintenance_team',
            },
        ),
        migrations.CreateModel(
            name='DimAssetCondition',
            fields=[
                ('code', models.CharField(choices=[('good', 'جيدة'), ('fair', 'مقبولة'), ('poor', 'سيئة'), ('critical', 'حرجة')], max_length=20, primary_key=True, serialize=False)),
                ('name_ar', models.CharField(max_length=30)),
                ('sort_order', models.PositiveSmallIntegerField()),
            ],
            options={
                'verbose_name': 'بُعد الحالة الفنية للأصل',
                'db_table': 'dw_dim_asset_condition',
                'ordering': ['sort_order'],
                'constraints': [models.CheckConstraint(condition=models.Q(('code__in', ['good', 'fair', 'poor', 'critical'])), name='dw_dac_known_code')],
            },
        ),
        migrations.CreateModel(
            name='DimCompletionResult',
            fields=[
                ('code', models.CharField(choices=[('repaired', 'تم الإصلاح بالكامل'), ('partially_repaired', 'تم الإصلاح جزئيًا'), ('not_repaired', 'تعذر الإصلاح')], max_length=30, primary_key=True, serialize=False)),
                ('name_ar', models.CharField(max_length=50)),
                ('sort_order', models.PositiveSmallIntegerField()),
            ],
            options={
                'verbose_name': 'بُعد نتيجة الصيانة',
                'db_table': 'dw_dim_completion_result',
                'ordering': ['sort_order'],
                'constraints': [models.CheckConstraint(condition=models.Q(('code__in', ['repaired', 'partially_repaired', 'not_repaired'])), name='dw_dcr_known_code')],
            },
        ),
        migrations.AlterField(
            model_name="dimasset", name="current_condition_code",
            field=models.CharField(max_length=20, blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="factworkorder", name="completion_result",
            field=models.CharField(max_length=30, blank=True, null=True, choices=[(code, label) for code, label, _ in RESULTS]),
        ),
        migrations.AlterField(
            model_name="factworkorder", name="asset_condition_after",
            field=models.CharField(max_length=20, blank=True, null=True, choices=[(code, label) for code, label, _ in CONDITIONS]),
        ),
        migrations.AlterField(
            model_name="factassetcondition", name="completion_result",
            field=models.CharField(max_length=30, blank=True, null=True, choices=[(code, label) for code, label, _ in RESULTS]),
        ),
    ]
