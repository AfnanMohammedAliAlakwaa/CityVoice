from datetime import date, timedelta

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
