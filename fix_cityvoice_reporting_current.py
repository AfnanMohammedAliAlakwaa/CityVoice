"""Fix CityVoice analytical reports to use current source records.

Place beside analytical_system in CityVoice. --apply runs isolated SQLite tests,
backs up reporting.py, installs the query fix plus a standalone regression test,
then verifies the live dashboard with SELECT-only queries.
This does not run ETL or remove any archived records.
"""
from pathlib import Path
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
BUILD = "CURRENT-RECORDS-V1"
REPORT_PATH = "analytical_system/dashboards/reporting.py"
TEST_PATH = "verify_cityvoice_reporting.py"
ORIGINAL_HASH = 'e2f178aa68d43eb5e1a85a88c9ae1a4ccaf018d3d31f6e8b814165848796ed59'
PATCH = r'''from datetime import date, timedelta

from django import forms
from django.db.models import Avg, Count, Q
from django.utils import timezone

from warehouse.models import (
    DimLocation, DimServiceCategory, ETLRun, FactAssetCondition,
    FactComplaint, FactWorkOrder,
)


TYPES = (
    ('maintenance', 'الصيانة'), ('complaints', 'البلاغات'),
    ('services', 'الخدمات'), ('assets', 'الأصول'),
    ('areas', 'التوزيع الجغرافي'), ('trends', 'الاتجاهات والأداء'),
)
PERIODS = (
    ('1', 'اليوم'), ('7', 'آخر 7 أيام'), ('30', 'آخر 30 يومًا'),
    ('90', 'آخر 90 يومًا'), ('365', 'آخر 365 يومًا'),
    ('1095', 'آخر 3 سنوات تقريبًا'), ('custom', 'فترة مخصصة'),
)
CONDITIONS = dict(FactWorkOrder.AssetConditionAfter.choices)
REPAIRS = dict(FactWorkOrder.CompletionResult.choices)


def current_records(model):
    """Rows accepted in the latest source snapshot; archive stays available for audit."""
    return model.objects.filter(is_current_source_record=True)


class ReportFilters(forms.Form):
    kind = forms.ChoiceField(label='نوع التحليل', choices=TYPES, required=False)
    period = forms.ChoiceField(label='الفترة', choices=PERIODS, required=False)
    service = forms.ChoiceField(label='الخدمة', required=False)
    area = forms.ChoiceField(label='الحي', required=False)
    start = forms.DateField(label='من', required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    end = forms.DateField(label='إلى', required=False, widget=forms.DateInput(attrs={'type': 'date'}))

    def __init__(self, *args, use_warehouse=True, **kwargs):
        super().__init__(*args, **kwargs)
        services = ()
        areas = ()
        if use_warehouse:
            services = current_records(DimServiceCategory).order_by('service_name_ar').values_list(
                'source_service_id', 'service_name_ar',
            ).distinct()
            areas = current_records(DimLocation).order_by('neighborhood_name_ar').values_list(
                'id', 'neighborhood_name_ar', 'district_name_ar',
            )
        self.fields['service'].choices = [('', 'جميع الخدمات'), *services]
        self.fields['area'].choices = [
            ('', 'جميع الأحياء'), *((pk, f'{name} — {district}') for pk, name, district in areas)
        ]

    def clean(self):
        values = super().clean()
        if values.get('period') == 'custom':
            start, end = values.get('start'), values.get('end')
            if not start or not end:
                raise forms.ValidationError('حددي تاريخ البداية والنهاية للفترة المخصصة.')
            if start < date(1900, 1, 1) or end > timezone.localdate():
                raise forms.ValidationError('اختاري فترة بين عام 1900 واليوم.')
            if (end - start).days > 3652:
                raise forms.ValidationError('الفترة المخصصة لا تتجاوز عشر سنوات.')
            if start > end:
                raise forms.ValidationError('تاريخ البداية يجب أن يسبق تاريخ النهاية.')
        return values


def latest_load():
    return ETLRun.objects.filter(status=ETLRun.Status.SUCCEEDED).order_by(
        '-finished_at', '-started_at', '-pk',
    ).first()


def date_range(filters, default_days=30):
    period = filters.get('period')
    if period == 'custom':
        return filters['start'], filters['end']
    end = timezone.localdate()
    return end - timedelta(days=int(period or default_days) - 1), end


def filtered_facts(model, filters):
    records = current_records(model)
    if filters.get('service'):
        records = records.filter(service_category__source_service_id=filters['service'])
    if filters.get('area'):
        records = records.filter(location_id=filters['area'])
    return records


def during(records, field, start, end):
    return records.filter(**{f'{field}__full_date__range': (start, end)})


def metric(label, value, unit='', note=''):
    return {'label': label, 'value': value, 'unit': unit, 'note': note}


def hours(minutes):
    return round(minutes / 60, 1) if minutes is not None else None


def groups(records, field, labels=None):
    buckets = records.values(field).annotate(total=Count('pk')).order_by('-total', field)[:12]
    labels = labels or {}
    return [(labels.get(row[field], row[field]) or 'غير محدد', row['total']) for row in buckets]


def trend(complaints, orders, start, end):
    bucket = 'full_date' if (end - start).days < 32 else 'year_month'
    rows = {}
    for index, (records, date_field) in enumerate((
        (complaints, 'submitted_date'), (orders, 'completed_date'),
    )):
        path = f'{date_field}__{bucket}'
        for row in records.values(path).annotate(total=Count('pk')).order_by(path):
            rows.setdefault(str(row[path]), [0, 0])[index] = row['total']
    cursor = start
    while cursor <= end:
        label = cursor.isoformat() if bucket == 'full_date' else cursor.strftime('%Y-%m')
        rows.setdefault(label, [0, 0])
        cursor = cursor + timedelta(days=1) if bucket == 'full_date' else (
            cursor.replace(day=28) + timedelta(days=4)
        ).replace(day=1)
    return [(label, *counts) for label, counts in sorted(rows.items())]


def overview(filters):
    start, end = date_range(filters, 7)
    complaints = during(filtered_facts(FactComplaint, filters), 'submitted_date', start, end)
    orders = filtered_facts(FactWorkOrder, filters)
    created = during(orders, 'created_date', start, end)
    completed = during(orders.filter(status_id='completed'), 'completed_date', start, end)
    created_count = created.count()
    cohort_completed = created.filter(status_id='completed', completed_date__full_date__lte=end).count()
    complaint_count = complaints.count()
    completed_count = completed.count()
    return {
        'has_data': bool(complaint_count or created_count or completed_count),
        'metrics': (
            metric('البلاغات الواردة', complaint_count),
            metric('أوامر العمل المكتملة', completed_count, note='حسب تاريخ الإكمال'),
            metric('نسبة إنجاز أوامر العمل', round(cohort_completed * 100 / created_count, 1)
                   if created_count else None, '%', 'من أوامر الفترة التي اكتملت بحلول نهايتها'),
            metric('متوسط زمن حل البلاغ', hours(complaints.aggregate(
                value=Avg('first_resolution_minutes'),
            )['value']), 'ساعة'),
        ),
        'series': trend(complaints, completed, start, end),
    }


def report(filters):
    start, end = date_range(filters)
    kind = filters.get('kind') or 'maintenance'
    complaints = during(filtered_facts(FactComplaint, filters), 'submitted_date', start, end)
    orders = filtered_facts(FactWorkOrder, filters)
    created = during(orders, 'created_date', start, end)
    completed = during(orders.filter(status_id='completed'), 'completed_date', start, end)
    result = {'panels': [], 'metrics': [], 'series': []}
    if kind == 'maintenance':
        result['metrics'] = [
            metric('أوامر العمل الجديدة', created.count()),
            metric('أوامر العمل المكتملة', completed.count()),
            metric('متوسط دورة أمر العمل', hours(completed.aggregate(
                value=Avg('work_order_cycle_minutes'),
            )['value']), 'ساعة'),
        ]
        result['panels'] = [
            ('الحالة المسجلة للأوامر المنشأة في الفترة', groups(created, 'status__name_ar')),
            ('نتائج الأوامر المكتملة في الفترة', groups(completed, 'completion_result', REPAIRS)),
            ('الإنجاز حسب العامل المسند إليه', groups(completed, 'worker__worker_label')),
        ]
    elif kind == 'complaints':
        result['metrics'] = [
            metric('البلاغات الواردة', complaints.count()),
            metric('متوسط زمن أول مراجعة', hours(complaints.aggregate(
                value=Avg('first_response_minutes'),
            )['value']), 'ساعة'),
            metric('متوسط زمن أول حل', hours(complaints.aggregate(
                value=Avg('first_resolution_minutes'),
            )['value']), 'ساعة'),
        ]
        result['panels'] = [('الحالة المسجلة للبلاغات', groups(complaints, 'status__name_ar'))]
    elif kind == 'services':
        result['panels'] = [
            ('البلاغات حسب الخدمة', groups(complaints, 'service_category__service_name_ar')),
            ('الأوامر المكتملة حسب الخدمة', groups(completed, 'service_category__service_name_ar')),
        ]
    elif kind == 'assets':
        observations = during(filtered_facts(FactAssetCondition, filters), 'observed_date', start, end)
        result['panels'] = [
            ('ملاحظات حالة الأصول بعد الصيانة', groups(observations, 'condition_after', CONDITIONS)),
            ('أكثر الأصول تكرارًا في أوامر الصيانة المكتملة', groups(
                completed.filter(asset__isnull=False), 'asset__asset_code',
            )),
            ('أكثر الأصول ورودًا في البلاغات', groups(
                complaints.filter(asset__isnull=False), 'asset__asset_code',
            )),
        ]
    elif kind == 'areas':
        result['panels'] = [
            ('البلاغات حسب الحي', groups(complaints, 'location__neighborhood_name_ar')),
            ('الأوامر المكتملة حسب الحي', groups(completed, 'location__neighborhood_name_ar')),
        ]
    else:
        if complaints.exists() or completed.exists():
            result['series'] = trend(complaints, completed, start, end)
    result['has_data'] = bool(result['series'] or any(rows for _, rows in result['panels']))
    return result


def findings(filters):
    start, end = date_range(filters, 30)
    duration = end - start + timedelta(days=1)
    complaints = filtered_facts(FactComplaint, filters)
    orders = filtered_facts(FactWorkOrder, filters)
    results = []
    specs = (
        (complaints, 'submitted_date', 'first_resolution_minutes',
         'ارتفاع متوسط زمن أول حل للبلاغ', 'ساعة',
         'راجعي توزيع البلاغات المتأخرة حسب الخدمة والحي.'),
        (orders.filter(status_id='completed'), 'completed_date', 'work_order_cycle_minutes',
         'زيادة متوسط دورة أمر العمل', 'ساعة',
         'راجعي مراحل الانتظار والإسناد والتنفيذ في أوامر العمل المكتملة.'),
        (complaints, 'submitted_date', None,
         'زيادة عدد البلاغات الواردة', 'بلاغ',
         'حددي الخدمات والأحياء التي ساهمت في الزيادة قبل توزيع الموارد.'),
    )
    for records, field, duration_field, title, unit, recommendation in specs:
        previous = during(records, field, start - duration, start - timedelta(days=1))
        current = during(records, field, start, end)
        if duration_field:
            sample = {'total': Count(duration_field), 'average': Avg(duration_field)}
            before, after = previous.aggregate(**sample), current.aggregate(**sample)
            previous_count, current_count = before['total'], after['total']
            earlier, later = hours(before['average']), hours(after['average'])
        else:
            previous_count, current_count = previous.count(), current.count()
            earlier, later = previous_count, current_count
        if min(previous_count, current_count) >= 5 and later > earlier:
            results.append({
                'title': title, 'unit': unit, 'recommendation': recommendation,
                'earlier': earlier, 'later': later,
                'before_count': previous_count, 'after_count': current_count,
            })
    return {'items': results, 'start': start, 'end': end}
'''
TESTS = r'''"""Reporting queries on an isolated SQLite warehouse, including retained rows."""
from pathlib import Path
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import verify_cityvoice_etl as base
from dashboards import reporting


def clone(instance, source_id, **overrides):
    values = {field.attname: getattr(instance, field.attname)
              for field in instance._meta.concrete_fields if not field.primary_key}
    values["source_id"] = source_id
    if isinstance(instance, base.m.FactComplaint):
        values.update(reference_number=f"CV-TEST-{source_id}", feedback_source_id=None,
                      active_queue_source_id=None)
    if isinstance(instance, base.m.FactWorkOrder):
        values.update(source_complaint_id=source_id, complaint_reference=f"CV-TEST-{source_id}")
    values.update(overrides)
    return type(instance).objects.create(**values)


class CurrentReportingTests(base.TestCase):
    def setUp(self):
        base.m.DimAssetCondition.objects.update_or_create(
            code="unknown", defaults={"name_ar": "غير محددة", "sort_order": 0})
        self.data = base.dataset()
        base.Publisher(self.data, base.at(180)).publish()
        self.complaint = base.m.FactComplaint.objects.get(source_id=9)
        self.order = base.m.FactWorkOrder.objects.get(source_id=10)
        self.observation = base.m.FactAssetCondition.objects.get(source_id=10)
        self.old_complaint = clone(self.complaint, 21, is_current_source_record=False,
                                   first_resolution_minutes=Decimal("60000.00"))
        self.old_order = clone(self.order, 13, is_current_source_record=False,
                              source_complaint_id=21, complaint_reference=self.old_complaint.reference_number)
        self.old_observation = clone(self.observation, 13, is_current_source_record=False,
                                    source_complaint_id=21)
        self.day = base.NOW.date()
        self.clock = patch.object(reporting.timezone, "localdate", return_value=self.day)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.filters = {"period": "1095"}

    def report(self, kind, **filters):
        return reporting.report(dict(self.filters, kind=kind, **filters))

    def test_overview_counts_only_current(self):
        result = reporting.overview(self.filters)
        self.assertEqual([m["value"] for m in result["metrics"][:3]], [2, 1, 100.0])

    def test_archived_resolution_does_not_distort_average(self):
        result = reporting.overview(self.filters)
        self.assertEqual(result["metrics"][3]["value"], Decimal("1.0"))

    def test_overview_trend_excludes_retained_rows(self):
        series = reporting.overview(self.filters)["series"]
        self.assertEqual((sum(row[1] for row in series), sum(row[2] for row in series)), (2, 1))

    def test_maintenance_report_excludes_archived_order(self):
        result = self.report("maintenance")
        self.assertEqual([m["value"] for m in result["metrics"][:2]], [1, 1])
        self.assertTrue(all(sum(count for label, count in rows) == 1 for title, rows in result["panels"]))

    def test_complaint_report_excludes_archive(self):
        result = self.report("complaints")
        self.assertEqual(result["metrics"][0]["value"], 2)
        self.assertEqual(sum(count for label, count in result["panels"][0][1]), 2)

    def test_service_panels_exclude_archive(self):
        result = self.report("services")
        self.assertEqual([sum(count for label, count in rows) for title, rows in result["panels"]], [2, 1])

    def test_area_panels_exclude_archive(self):
        result = self.report("areas")
        self.assertEqual([sum(count for label, count in rows) for title, rows in result["panels"]], [2, 1])

    def test_asset_panels_exclude_archive(self):
        result = self.report("assets")
        self.assertEqual([sum(count for label, count in rows) for title, rows in result["panels"]], [1, 1, 1])

    def test_trend_report_excludes_archive(self):
        result = self.report("trends")
        self.assertEqual((sum(row[1] for row in result["series"]), sum(row[2] for row in result["series"])), (2, 1))

    def test_filters_preserve_service_selection(self):
        self.assertEqual(reporting.filtered_facts(base.m.FactComplaint, {"service": 1}).count(), 2)
        self.assertEqual(reporting.filtered_facts(base.m.FactComplaint, {"service": 999}).count(), 0)

    def test_filters_preserve_area_selection(self):
        location_id = self.complaint.location_id
        self.assertEqual(reporting.filtered_facts(base.m.FactComplaint, {"area": location_id}).count(), 1)

    def test_retained_dimensions_not_offered_as_current_filters(self):
        category = self.complaint.service_category
        old_service = clone(category, 9999, is_current_source_record=False,
                            source_service_id=9999, service_name_ar="خدمة مؤرشفة")
        old_area = clone(self.complaint.location, 9999, is_current_source_record=False,
                         neighborhood_name_ar="حي مؤرشف")
        form = reporting.ReportFilters()
        self.assertNotIn(9999, {value for value, label in form.fields["service"].choices})
        self.assertNotIn(old_area.pk, {value for value, label in form.fields["area"].choices})
        self.assertTrue(base.m.DimServiceCategory.objects.filter(pk=old_service.pk).exists())

    def test_current_inactive_dimension_remains_available_for_history(self):
        category = self.complaint.service_category
        category.is_active = False
        category.save(update_fields=["is_active"])
        form = reporting.ReportFilters()
        self.assertIn(1, {value for value, label in form.fields["service"].choices})

    def test_archive_is_not_deleted_or_updated(self):
        before = (base.m.FactComplaint.objects.count(), base.m.FactWorkOrder.objects.count(),
                  base.m.FactAssetCondition.objects.count())
        reporting.overview(self.filters)
        for kind, label in reporting.TYPES:
            self.report(kind)
        after = (base.m.FactComplaint.objects.count(), base.m.FactWorkOrder.objects.count(),
                 base.m.FactAssetCondition.objects.count())
        self.assertEqual(before, after)
        self.assertFalse(base.m.FactComplaint.objects.get(pk=self.old_complaint.pk).is_current_source_record)

    def test_no_current_data_is_empty_even_with_archive(self):
        for model in (base.m.FactComplaint, base.m.FactWorkOrder, base.m.FactAssetCondition):
            model.objects.update(is_current_source_record=False)
        result = reporting.overview(self.filters)
        self.assertFalse(result["has_data"])
        self.assertEqual([m["value"] for m in result["metrics"]], [0, 0, None, None])

    def test_date_window_still_applies(self):
        filters = {"period": "custom", "start": self.day - timedelta(days=10), "end": self.day - timedelta(days=5)}
        self.assertFalse(reporting.overview(filters)["has_data"])

    def test_completed_status_required_even_with_retained_timestamp(self):
        clone(self.order, 99, status_id="cancelled", source_complaint_id=19)
        result = reporting.overview(self.filters)
        self.assertEqual(result["metrics"][1]["value"], 1)
        self.assertEqual(result["metrics"][2]["value"], 50.0)

    def test_in_progress_order_with_date_is_not_completed(self):
        clone(self.order, 99, status_id="in_progress", source_complaint_id=19)
        result = self.report("maintenance")
        self.assertEqual([m["value"] for m in result["metrics"][:2]], [2, 1])

    def test_findings_ignore_archived_averages(self):
        day_before = self.day - timedelta(days=1)
        date_row = base.m.DimDate.objects.get(full_date=day_before)
        for index in range(5):
            clone(self.complaint, 500 + index, submitted_date_id=date_row.pk,
                  submitted_at=self.complaint.submitted_at - timedelta(days=1),
                  first_resolution_minutes=Decimal("120.00"))
        result = reporting.findings({"period": "1"})
        self.assertNotIn("ارتفاع متوسط زمن أول حل للبلاغ", [row["title"] for row in result["items"]])

    def test_latest_load_audit_query_unchanged(self):
        failed = base.m.ETLRun.objects.create(status="failed")
        latest = reporting.latest_load()
        self.assertEqual(latest.status, "succeeded")
        self.assertTrue(base.m.ETLRun.objects.filter(pk=failed.pk).exists())

    def test_filtered_asset_observations_are_current_only(self):
        self.assertEqual(reporting.filtered_facts(base.m.FactAssetCondition, {}).count(), 1)

    def test_exact_268_84_64_case_with_four_retained_rows(self):
        for index in range(266):
            clone(self.complaint, 1000 + index)
        for source_id in (22, 23, 24):
            clone(base.m.FactComplaint.objects.get(source_id=19), source_id, is_current_source_record=False)
        for index in range(63):
            clone(self.order, 2000 + index, source_complaint_id=1000 + index)
        for index in range(20):
            clone(self.order, 3000 + index, source_complaint_id=1063 + index, status_id="assigned", completed_at=None, completed_date_id=None,
                  started_at=None, started_date_id=None, accepted_at=None, accepted_date_id=None,
                  completion_result_id=None, asset_condition_after_id=None, execution_minutes=None, work_order_cycle_minutes=None)
        for source_id in (14, 15, 16):
            clone(self.order, source_id, is_current_source_record=False, status_id="assigned",
                  source_complaint_id=source_id + 8, completed_at=None, completed_date_id=None)
        self.assertEqual((base.m.FactComplaint.objects.count(), base.m.FactWorkOrder.objects.count()), (272, 88))
        result = reporting.overview(self.filters)
        self.assertEqual([m["value"] for m in result["metrics"][:3]], [268, 64, 76.2])


if __name__ == "__main__":
    unittest.main(verbosity=2)
'''


VERIFY = r"""
from pathlib import Path
import json, os, sys
root = Path(sys.argv[1])
sys.path.insert(0, str(root / 'analytical_system'))
os.environ['DJANGO_SETTINGS_MODULE'] = 'analytical_config.settings'
import django
django.setup()
from django.db import connection, transaction
from dashboards import reporting
from warehouse.models import FactComplaint, FactWorkOrder
with transaction.atomic():
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
    view = reporting.overview({'period': '1095'})
    values = {m['label']: m['value'] for m in view['metrics']}
    result = {'metrics': values, 'current_complaints': FactComplaint.objects.filter(is_current_source_record=True).count(),
              'current_work_orders': FactWorkOrder.objects.filter(is_current_source_record=True).count(),
              'archived_complaints_kept': FactComplaint.objects.filter(is_current_source_record=False).count(),
              'archived_work_orders_kept': FactWorkOrder.objects.filter(is_current_source_record=False).count(),
              'database_changed': False}
print(json.dumps(result, ensure_ascii=False, default=str))
"""


def normalized_hash(path):
    return hashlib.sha256(Path(path).read_text(encoding="utf-8-sig").encode("utf-8")).hexdigest()


def write_bytes(path, data):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def inspect():
    target = HERE / REPORT_PATH
    if not target.is_file():
        raise ValueError("ضعي الأداة داخل CityVoice بجوار analytical_system.")
    current = normalized_hash(target)
    desired = hashlib.sha256(PATCH.encode("utf-8")).hexdigest()
    if current not in {ORIGINAL_HASH, desired}:
        raise ValueError("تغير ملف reporting.py عن النسخة المرفقة؛ لم أستبدله. أرسلي الرسالة للمراجعة.")
    test = HERE / TEST_PATH
    if test.exists() and normalized_hash(test) != hashlib.sha256(TESTS.encode("utf-8")).hexdigest():
        raise ValueError("يوجد ملف اختبارات مختلف بالاسم نفسه؛ لن أستبدله تلقائيًا.")
    if not (HERE / "verify_cityvoice_etl.py").is_file():
        raise ValueError("ملف verify_cityvoice_etl.py غير موجود بجوار الأداة؛ يلزم إعداد الفحوص المعزولة.")
    return {"reporting": "already_fixed" if current == desired else "needs_fix",
            "regression_tests": "already_present" if test.exists() else "will_add"}


def run_tests():
    with tempfile.TemporaryDirectory(prefix="cityvoice_reporting_current_") as temporary:
        stage = Path(temporary)
        shutil.copytree(HERE / "analytical_system/warehouse", stage / "analytical_system/warehouse",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        dashboard = stage / "analytical_system/dashboards"
        dashboard.mkdir()
        (dashboard / "__init__.py").write_text("", encoding="utf-8")
        (dashboard / "reporting.py").write_text(PATCH, encoding="utf-8")
        (stage / TEST_PATH).write_text(TESTS, encoding="utf-8")
        shutil.copy2(HERE / "verify_cityvoice_etl.py", stage / "verify_cityvoice_etl.py")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        print("Running isolated reporting tests (SQLite): 22 tests", flush=True)
        completed = subprocess.run([sys.executable, "-B", str(stage / TEST_PATH)], cwd=stage,
                                   env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        log = completed.stdout + completed.stderr
        write_bytes(HERE / "reporting_current_tests.log", log.encode("utf-8"))
        if completed.returncode != 0:
            print(log[-8000:])
            raise ValueError("فشلت الفحوص المعزولة؛ ملفات المشروع لم تتغير. أرسلي reporting_current_tests.log.")
    return str(HERE / "reporting_current_tests.log")


def verify_live():
    try:
        with tempfile.TemporaryDirectory(prefix="cityvoice_reporting_readonly_") as temporary:
            script = Path(temporary) / "read_metrics.py"
            script.write_text(VERIFY, encoding="utf-8")
            result = subprocess.run([sys.executable, "-B", str(script), str(HERE)], cwd=HERE,
                                    env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                                    capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return {"verification_warning": "حُفظ التصحيح؛ تعذر تشغيل فحص الاتصال. حدّثي الصفحة وأرسلي النتيجة."}
    if result.returncode:
        return {"verification_warning": "تعذر فحص الاتصال بعد حفظ التصحيح. حدّثي الصفحة وأرسلي النتيجة.",
                "verification_exit_code": result.returncode}
    try:
        return {"live_verification": json.loads(result.stdout)}
    except ValueError:
        return {"verification_warning": "حُفظ التصحيح، لكن لم أتمكن من قراءة ملخص التحقق.", "verification_output": result.stdout[-1500:]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print("CityVoice reporting fix: " + BUILD, flush=True)
    state = inspect()
    if args.verify:
        if state["reporting"] != "already_fixed":
            raise ValueError("التصحيح لم يطبّق بعد.")
        print(json.dumps(verify_live(), ensure_ascii=False, indent=2))
        return
    if not args.apply:
        print(json.dumps({"status": "ready", "state": state, "database_changed": False,
                          "next": "python .\\fix_cityvoice_reporting_current.py --apply"}, ensure_ascii=False, indent=2))
        return
    log = run_tests()
    if inspect() != state:
        raise ValueError("تغيرت الملفات أثناء الفحص؛ أعيدي تشغيل الأداة.")
    if state == {"reporting": "already_fixed", "regression_tests": "already_present"}:
        result = {"status": "already_fixed", "tests_passed": True, "database_changed": False}
        result.update(verify_live())
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    targets = {REPORT_PATH: PATCH.encode("utf-8"), TEST_PATH: TESTS.encode("utf-8")}
    originals = {name: (HERE / name).read_bytes() if (HERE / name).exists() else None for name in targets}
    backup = HERE / "analytics_code_backups" / ("current_records_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8])
    backup.mkdir(parents=True)
    for name, original in originals.items():
        if original is not None:
            saved = backup / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            write_bytes(saved, original)
    manifest = {"build": BUILD, "database_changed": False,
                "files": {name: hashlib.sha256(data).hexdigest() if data is not None else None for name, data in originals.items()}}
    write_bytes(backup / "manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
    replaced = []
    try:
        for name, data in targets.items():
            path = HERE / name
            now = path.read_bytes() if path.exists() else None
            if now != originals[name]:
                raise ValueError("تغير ملف قبل حفظ التصحيح: " + name)
            write_bytes(path, data)
            replaced.append(name)
        after = inspect()
        if after != {"reporting": "already_fixed", "regression_tests": "already_present"}:
            raise ValueError("فشل فحص الملفات بعد الحفظ.")
    except BaseException:
        for name in reversed(replaced):
            if originals[name] is None:
                (HERE / name).unlink(missing_ok=True)
            else:
                write_bytes(HERE / name, originals[name])
        raise
    result = {"status": "patched", "build": BUILD, "tests_passed": True, "test_count": 22,
              "changed_files": list(targets), "backup": str(backup), "test_log": log,
              "database_changed": False, "next": "حدّثي صفحة النظام التحليلي؛ أرسلي ملخص التحقق."}
    result.update(verify_live())
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"status": "stopped", "error": str(error), "database_changed": False},
                         ensure_ascii=False, indent=2))
        sys.exit(1)
