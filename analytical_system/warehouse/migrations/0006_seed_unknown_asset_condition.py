from django.db import migrations


def forwards(apps, schema_editor):
    condition = apps.get_model("warehouse", "DimAssetCondition")
    condition.objects.using(schema_editor.connection.alias).update_or_create(
        code="unknown", defaults={"name_ar": "غير محددة", "sort_order": 0},
    )


def backwards(apps, schema_editor):
    alias = schema_editor.connection.alias
    asset = apps.get_model("warehouse", "DimAsset")
    condition = apps.get_model("warehouse", "DimAssetCondition")
    asset.objects.using(alias).filter(current_condition_id="unknown").update(current_condition_id=None)
    condition.objects.using(alias).filter(code="unknown").delete()


class Migration(migrations.Migration):
    dependencies = [("warehouse", "0005_etl_feedback_queue_and_provenance")]
    operations = [migrations.RunPython(forwards, backwards)]
