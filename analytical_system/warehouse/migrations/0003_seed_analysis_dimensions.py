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


def seed_and_normalize(apps, schema_editor):
    """Validate existing codes; preserve valid codes; map optional blanks to NULL."""
    alias = schema_editor.connection.alias
    result_codes = [row[0] for row in RESULTS]
    condition_codes = [row[0] for row in CONDITIONS]
    fields = (
        ("DimAsset", "current_condition_code", condition_codes, True),
        ("FactWorkOrder", "completion_result", result_codes, True),
        ("FactWorkOrder", "asset_condition_after", condition_codes, True),
        ("FactAssetCondition", "completion_result", result_codes, True),
        ("FactAssetCondition", "condition_after", condition_codes, False),
    )
    # Abort before converting any source values when an unexpected code exists.
    for model_name, field_name, valid_codes, optional in fields:
        model = apps.get_model("warehouse", model_name)
        invalid = model.objects.using(alias).exclude(**{f"{field_name}__in": valid_codes})
        if optional:
            invalid = invalid.exclude(**{field_name: ""}).exclude(**{f"{field_name}__isnull": True})
        if invalid.exists():
            sample_ids = list(invalid.values_list("pk", flat=True)[:5])
            raise ValueError(
                f"Unexpected codes in {model_name}.{field_name}; "
                f"sample row IDs: {sample_ids}. Correct these source values before migrating."
            )

    for model_name, rows in (("DimCompletionResult", RESULTS), ("DimAssetCondition", CONDITIONS)):
        model = apps.get_model("warehouse", model_name)
        for code, name_ar, sort_order in rows:
            model.objects.using(alias).update_or_create(
                code=code, defaults={"name_ar": name_ar, "sort_order": sort_order},
            )

    for model_name, field_name, valid_codes, optional in fields:
        if optional:
            model = apps.get_model("warehouse", model_name)
            model.objects.using(alias).filter(**{field_name: ""}).update(**{field_name: None})


def restore_blanks(apps, schema_editor):
    # During reversal these are nullable character fields again, before NOT NULL.
    alias = schema_editor.connection.alias
    for model_name, field_name in (
        ("DimAsset", "current_condition_code"),
        ("FactWorkOrder", "completion_result"),
        ("FactWorkOrder", "asset_condition_after"),
        ("FactAssetCondition", "completion_result"),
    ):
        model = apps.get_model("warehouse", model_name)
        model.objects.using(alias).filter(**{f"{field_name}__isnull": True}).update(**{field_name: ""})


class Migration(migrations.Migration):
    atomic = True
    dependencies = [("warehouse", "0002_add_analysis_dimensions")]

    operations = [
        migrations.RunPython(seed_and_normalize, restore_blanks),
    ]
