from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    atomic = True
    dependencies = [("warehouse", "0003_seed_analysis_dimensions")]

    operations = [
        migrations.RenameField(model_name="dimasset", old_name="current_condition_code", new_name="current_condition"),
        migrations.AlterField(
            model_name='dimasset',
            name='current_condition',
            field=models.ForeignKey(blank=True, db_column='current_condition_code', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='current_assets', to='warehouse.dimassetcondition'),
        ),
        migrations.AlterField(
            model_name='factassetcondition',
            name='condition_after',
            field=models.ForeignKey(db_column='condition_after', on_delete=django.db.models.deletion.PROTECT, related_name='condition_observations', to='warehouse.dimassetcondition'),
        ),
        migrations.AlterField(
            model_name='factworkorder',
            name='asset_condition_after',
            field=models.ForeignKey(blank=True, db_column='asset_condition_after', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='work_orders', to='warehouse.dimassetcondition'),
        ),
        migrations.AlterField(
            model_name='factassetcondition',
            name='completion_result',
            field=models.ForeignKey(blank=True, db_column='completion_result', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='condition_observations', to='warehouse.dimcompletionresult'),
        ),
        migrations.AlterField(
            model_name='factworkorder',
            name='completion_result',
            field=models.ForeignKey(blank=True, db_column='completion_result', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='work_orders', to='warehouse.dimcompletionresult'),
        ),
        migrations.AddField(
            model_name='factassetcondition',
            name='team',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='condition_observations', to='warehouse.dimmaintenanceteam'),
        ),
        migrations.AddField(
            model_name='factworkorder',
            name='team',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='work_orders', to='warehouse.dimmaintenanceteam'),
        ),
    ]
