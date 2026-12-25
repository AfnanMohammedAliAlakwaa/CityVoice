"""Read-only warehouse monitoring. Facts, source rows and audit issues stay distinct."""
import csv
import logging
import re
from datetime import timedelta

from django import forms
from django.conf import settings
from django.core.paginator import Paginator
from django.db import DatabaseError, router, transaction
from django.db.models import Count, Max, Min, Q
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponseBadRequest, JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone

from warehouse import models as m

logger = logging.getLogger(__name__)
MODEL_SPECS = (
    ('FactComplaint', 'البلاغات', 'حقيقة'),
    ('FactWorkOrder', 'أوامر العمل', 'حقيقة'),
    ('FactAssetCondition', 'ملاحظات حالة الأصول بعد الصيانة', 'حقيقة'),
    ('DimAsset', 'الأصول البلدية', 'بُعد'),
    ('DimServiceCategory', 'الخدمات والتصنيفات', 'بُعد'),
    ('DimLocation', 'الأحياء والمديريات', 'بُعد'),
    ('DimFieldWorker', 'عمال الصيانة', 'بُعد'),
    ('DimMaintenanceTeam', 'فرق الصيانة', 'بُعد'),
    ('DimDate', 'التقويم', 'مرجعي'),
    ('DimPriority', 'الأولويات', 'مرجعي'),
    ('DimComplaintStatus', 'حالات البلاغات', 'مرجعي'),
    ('DimWorkOrderStatus', 'حالات أوامر العمل', 'مرجعي'),
    ('DimCompletionResult', 'نتائج الصيانة', 'مرجعي'),
    ('DimAssetCondition', 'تصنيفات حالة الأصل', 'مرجعي'),
)
MODEL_LABELS = {name: label for name, label, _ in MODEL_SPECS}
ENTITY_LABELS = dict(MODEL_LABELS, services='الخدمات', categories='التصنيفات',
    districts='المديريات', neighborhoods='الأحياء', asset_types='أنواع الأصول',
    assets='الأصول', teams='فرق الصيانة', workers='عمال الصيانة', complaints='البلاغات',
    history='سجل إجراءات البلاغ', feedback='التقييمات', orders='أوامر العمل',
    assignments='سجل الإسناد', queue='قائمة انتظار الفرق')
RULE_LABELS = {
    'NORMALIZED_VALUE': 'توحيد آمن لقيمة أو تنسيق',
    'INVALID_ID': 'معرّف غير صالح', 'DUPLICATE_IDENTICAL': 'إزالة نسخة مكررة متطابقة',
    'DUPLICATE_CONFLICT': 'نسخ متعارضة للمعرّف نفسه',
    'DUPLICATE_BUSINESS_KEY': 'تعارض في المرجع الفريد',
    'INVALID_CODE': 'رمز مطلوب غير معتمد', 'INVALID_OPTIONAL_CODE': 'رمز اختياري غير معروف',
    'INVALID_TEXT': 'نص مطلوب مفقود أو غير صالح', 'INVALID_BOOLEAN': 'قيمة منطقية غير صالحة',
    'INVALID_TIMESTAMP': 'تاريخ مطلوب غير صالح', 'OPTIONAL_TIMESTAMP_INVALID': 'تاريخ اختياري غير صالح',
    'TIMESTAMP_ORDER': 'تسلسل التواريخ غير متسق', 'MISSING_PARENT': 'سجل مرجعي مفقود',
    'RELATION_MISMATCH': 'علاقة غير متسقة بين السجلات', 'MISSING_HISTORY': 'سجل الإجراءات غير مكتمل',
    'INVALID_HISTORY': 'إجراء أو محتوى تاريخي غير صالح', 'INVALID_FEEDBACK': 'تقييم غير صالح أو غير متسق',
    'INVALID_COMMENT': 'تعليق غير صالح؛ حُفظ التقييم الصالح', 'INVALID_QUEUE': 'بيانات انتظار غير متسقة',
    'INVALID_ASSIGNMENT': 'سجل إسناد غير مكتمل أو غير صالح', 'MISSING_MILESTONE': 'توقيت مرحلة غير موثّق',
    'STATE_MISMATCH': 'الحالة لا تتفق مع المراحل المسجلة', 'INACTIVE_REFERENCE': 'مرجع تاريخي غير نشط',
    'SPATIAL_UNCHECKED': 'النطاق المكاني لم يُتحقق منه', 'SPATIAL_OUTSIDE': 'موقع خارج النطاق المحدد',
    'NEIGHBORHOOD_MISMATCH': 'الحي لا يطابق الحدود المكانية', 'NEIGHBORHOOD_CORRECTED': 'تصحيح الحي من حدود صالحة',
    'NEIGHBORHOOD_AMBIGUOUS': 'تحديد الحي غير حاسم', 'BOUNDARY_UNUSABLE': 'حدود مكانية غير صالحة للفحص',
    'INVALID_COORDINATES': 'إحداثيات مفقودة أو غير صالحة', 'WAREHOUSE_REJECTION': 'رفض أثناء تحميل المستودع',
    'RECONCILIATION_FAILED': 'عدم تطابق أعداد السجلات عند النشر',
    'invalid_warehouse_fields': 'حقول لا تستوفي شروط المستودع',
    'invalid_relationship_or_constraint': 'علاقة أو قيد بيانات غير مستوفى',
    'invalid_parent_complaint': 'البلاغ المرتبط لم يُحمّل بصورة صالحة',
    'system_error': 'تعذّر إكمال النشر؛ راجعي سجل تشغيل مسار التحديث',
}
ACTION_LABELS = {'normalize': 'توحيد آمن', 'quarantine': 'عزل عن التحميل',
    'deduplicate': 'إزالة نسخة مكررة', 'flag': 'تسجيل ملاحظة',
    'mark_incomplete': 'تعليم البيانات بغير مكتملة', 'omit': 'استبعاد قيمة اختيارية',
    'omit_observation': 'استبعاد ملاحظة غير موثّقة', 'correct': 'تصحيح موثّق'}
SEVERITY_LABELS = {'info': 'تصحيح وتوحيد', 'warning': 'تحذير', 'error': 'خطأ'}
SOURCE_ORDER = ('services', 'categories', 'districts', 'neighborhoods', 'asset_types',
    'assets', 'teams', 'workers', 'complaints', 'history', 'feedback', 'orders', 'assignments', 'queue')
QUERY_KEYS = {'run', 'status', 'from_date', 'to_date', 'severity', 'entity', 'rule',
    'page', 'issues_page', 'rejected_page', 'tab', 'inspect', 'view', 'panel', 'table_group'}


class MonitorFilters(forms.Form):
    run = forms.IntegerField(required=False, min_value=1, max_value=9223372036854775807)
    status = forms.ChoiceField(required=False, label='حالة التشغيل', choices=(
        ('', 'كل الحالات'), ('succeeded', 'نجح'), ('failed', 'فشل'), ('running', 'قيد التنفيذ')))
    from_date = forms.DateField(required=False, label='من تاريخ', widget=forms.DateInput(attrs={'type': 'date'}))
    to_date = forms.DateField(required=False, label='إلى تاريخ', widget=forms.DateInput(attrs={'type': 'date'}))
    severity = forms.ChoiceField(required=False, label='نوع الملاحظة', choices=(('', 'كل الملاحظات'), *SEVERITY_LABELS.items()))
    entity = forms.ChoiceField(required=False, label='نوع السجل', choices=(('', 'كل الأنواع'), *(
        (code, label + (' — مستودع' if code in MODEL_LABELS else ' — مصدر')) for code, label in ENTITY_LABELS.items())))
    rule = forms.RegexField(r'^[A-Za-z0-9_:.-]*$', required=False, max_length=60, label='رمز القاعدة',
        widget=forms.TextInput(attrs={'placeholder': 'مثال: MISSING_HISTORY', 'dir': 'ltr'}))

    def clean(self):
        values = super().clean()
        start, end = values.get('from_date'), values.get('to_date')
        if start and end and start > end:
            raise forms.ValidationError('تاريخ البداية يجب أن يسبق تاريخ النهاية.')
        return values


def mapping(value):
    return value if isinstance(value, dict) else {}


def count_value(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def duration_text(start, end):
    if not start or not end:
        return 'غير مسجّلة'
    seconds = (end - start).total_seconds()
    if seconds < 0:
        return 'توقيت غير متسق'
    if seconds < 1:
        return 'أقل من ثانية'
    seconds = int(seconds)
    if seconds < 60:
        return f'{seconds} ثانية'
    minutes, second = divmod(seconds, 60)
    if minutes < 60:
        return f'{minutes} د {second} ث'
    hours, minute = divmod(minutes, 60)
    return f'{hours} س {minute} د'


def run_summary(run, now=None, actual_quality=None):
    if run is None:
        return None
    now = now or timezone.now()
    quality = mapping(mapping(run.watermarks_after).get('data_quality'))
    totals = actual_quality if actual_quality is not None else mapping(quality.get('issues_by_severity'))
    has_notes = run.rows_rejected > 0 or any((count_value(value) or 0) > 0 for key, value in totals.items() if key != 'info')
    if run.status == 'succeeded':
        label, tone = ('نجح مع ملاحظات', 'warning') if has_notes else ('نجح', 'success')
    elif run.status == 'failed':
        label, tone = 'فشل النشر', 'danger'
    elif run.status == 'running':
        label, tone = 'قيد التنفيذ', 'info'
    else:
        label, tone = 'حالة غير معروفة', 'warning'
    loaded = mapping(mapping(run.watermarks_after).get('loaded_counts'))
    breakdown = [{'code': code, 'label': MODEL_LABELS.get(code, code), 'count': value}
        for code, value in loaded.items()
        if isinstance(code, str) and re.fullmatch(r'[A-Za-z0-9_]{1,60}', code) and count_value(value) is not None]
    breakdown.sort(key=lambda item: (list(MODEL_LABELS).index(item['code']) if item['code'] in MODEL_LABELS else 99, item['code']))
    reconciliation = mapping(quality.get('source_reconciliation'))
    source_rows = []
    for entity in SOURCE_ORDER:
        data = mapping(reconciliation.get(entity))
        if data:
            source_rows.append({'entity': entity, 'label': ENTITY_LABELS[entity], **{
                key: count_value(data.get(key)) for key in ('extracted', 'accepted_source_rows', 'identical_duplicates', 'quarantined_rows')
            }})
    failure_hint = ''
    if run.status == 'failed':
        match = re.search(r'Publication failed \(([A-Za-z0-9_]{1,80})\)', run.error_summary[:400])
        failure_hint = RULE_LABELS.get(match.group(1), '') if match else ''
        failure_hint = failure_hint or 'لم تُنشر هذه المحاولة؛ راجعي سجل مسار التحديث لمعرفة السبب.'
    return {'id': run.pk, 'status': run.status, 'label': label, 'tone': tone,
        'started_at': run.started_at, 'finished_at': run.finished_at,
        'source_cutoff_at': run.source_cutoff_at, 'pipeline': run.pipeline_name,
        'duration': duration_text(run.started_at, run.finished_at or (now if run.status == 'running' else None)),
        'extracted': run.rows_extracted, 'loaded': run.rows_loaded, 'rejected': run.rows_rejected,
        'mode': {'full_snapshot_upsert': 'لقطة كاملة مع تحديث السجلات القائمة', 'incremental_cdc': 'تحميل تدريجي: التغييرات والسجلات المرتبطة بها'}.get(mapping(run.watermarks_after).get('mode'), 'غير مسجّل لهذا التشغيل'),
        'mode_code': mapping(run.watermarks_after).get('mode'),
        'source_event_count': count_value(mapping(run.watermarks_after).get('source_event_count')),
        'ruleset': quality.get('ruleset_version')[:100] if isinstance(quality.get('ruleset_version'), str) else None,
        'breakdown': breakdown, 'source_rows': source_rows, 'failure_hint': failure_hint,
        'breakdown_mismatch': bool(breakdown) and sum(item['count'] for item in breakdown) != run.rows_loaded,
        'long_running': run.status == 'running' and run.started_at < now - timedelta(hours=1)}


def query_url(request, updates=None, drop=(), anchor=''):
    query = request.GET.copy()
    for key in list(query):
        if key not in QUERY_KEYS or key in drop:
            query.pop(key, None)
    for key, value in (updates or {}).items():
        if value is None:
            query.pop(key, None)
        else:
            query[key] = str(value)
    if anchor in {'quality', 'rejections', 'history', 'run-details'}:
        query['view'] = 'technical'
    if anchor in {'quality', 'rejections'}:
        query['tab'] = 'quality'
    elif anchor in {'history', 'run-details'}:
        query['tab'] = 'history'
    return '?' + query.urlencode() + (('#' + anchor) if anchor else '')


def page_context(request, queryset, parameter, anchor, convert):
    page = Paginator(queryset, 10).get_page(request.GET.get(parameter))
    return {'rows': [convert(item) for item in page], 'number': page.number,
        'pages': page.paginator.num_pages, 'total': page.paginator.count,
        'previous': query_url(request, {parameter: page.previous_page_number()}, anchor=anchor) if page.has_previous() else None,
        'next': query_url(request, {parameter: page.next_page_number()}, anchor=anchor) if page.has_next() else None}


def inventory(alias):
    rows = []
    with transaction.atomic(using=alias):
        for name, label, kind in MODEL_SPECS:
            model = getattr(m, name)
            tracked = kind != 'مرجعي'
            params = {'total': Count('pk')}
            if tracked:
                params.update(current=Count('pk', filter=Q(is_current_source_record=True)),
                    updated_at=Max('warehouse_updated_at', filter=Q(is_current_source_record=True)))
                for code in ('clean', 'corrected', 'warning', 'unchecked'):
                    params[code] = Count('pk', filter=Q(is_current_source_record=True, data_quality_status=code))
            if name == 'FactComplaint':
                params['period_start'] = Min('submitted_at', filter=Q(is_current_source_record=True))
                params['period_end'] = Max('submitted_at', filter=Q(is_current_source_record=True))
            data = model.objects.using(alias).aggregate(**params)
            rows.append({'name': name, 'label': label, 'kind': kind, 'tracked': tracked,
                'table': model._meta.db_table, 'current': data.get('current'), 'updated_at': data.get('updated_at'),
                'archived': data['total'] - data['current'] if tracked else None, **data})
    return rows


def issue_row(item):
    return {'entity': ENTITY_LABELS.get(item['source_entity'], item['source_entity']),
        'source_id': item['source_record_id'], 'rule': item['rule_code'], 'field': item['field_name'],
        'severity': item['severity'] if item['severity'] in SEVERITY_LABELS else 'neutral',
        'severity_label': SEVERITY_LABELS.get(item['severity'], 'شدة غير مصنّفة'),
        'action': ACTION_LABELS.get(item['action'], item['action']),
        'explanation': RULE_LABELS.get(item['rule_code'], 'ملاحظة مسجّلة تحتاج مراجعة السجل في المصدر')}


def rejected_row(item):
    code = item['reason_code']
    return {'entity': ENTITY_LABELS.get(item['source_entity'], item['source_entity']),
        'source_id': item['source_record_id'], 'rule': code,
        'explanation': RULE_LABELS.get(code, 'السجل لم يجتز فحوص التحميل؛ راجعي رمز السبب في مسار التحديث')}


def safe_cell(value):
    text = '' if value is None else str(value)
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', ' ', text)
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) else text


class Echo:
    def write(self, value):
        return value


def csv_response(queryset, kind, run_id):
    # A count checks table availability before streaming starts.
    queryset.count()
    writer = csv.writer(Echo())
    def stream():
        yield '\ufeff'
        headings = ('نوع السجل', 'معرّف المصدر', 'رمز القاعدة', 'الحقل', 'الشدة', 'الإجراء', 'التفسير') if kind == 'issues' else ('نوع السجل', 'معرّف المصدر', 'رمز السبب', 'التفسير')
        yield writer.writerow(headings)
        for item in queryset.iterator(chunk_size=1000):
            row = issue_row(item) if kind == 'issues' else rejected_row(item)
            fields = ('entity', 'source_id', 'rule', 'field', 'severity_label', 'action', 'explanation') if kind == 'issues' else ('entity', 'source_id', 'rule', 'explanation')
            yield writer.writerow([safe_cell(row[key]) for key in fields])
    response = StreamingHttpResponse(stream(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="cityvoice-run-{run_id}-{kind}.csv"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response



def municipal_summary(context):
    """Translate audit results into a short municipal-facing status, without estimates."""
    latest = context.get('latest')
    last = context.get('last_success')
    freshness = context.get('freshness')
    if not last:
        heading, tone, action = 'لم يُسجَّل تحديث ناجح بعد', 'neutral', 'يلزم نقل بيانات نظام البلدية إلى المستودع.'
    elif freshness == 'old':
        heading, tone, action = 'المستودع يحتاج إلى تحديث', 'warning', f"البيانات المعروضة أقدم من {context.get('freshness_hours',24)} ساعة؛ يلزم تحديثها من نظام البلدية."
    elif freshness == 'future':
        heading, tone, action = 'توقيت البيانات يحتاج إلى مراجعة', 'warning', 'راجعي إعدادات الوقت مع مسؤول النظام.'
    elif freshness == 'recent':
        heading, tone, action = 'تم تحديث المستودع مؤخرًا', 'success', 'البيانات المعروضة من آخر عملية نقل ناجحة من نظام البلدية.'
    else:
        heading, tone, action = 'تاريخ البيانات غير متاح', 'neutral', 'راجعي سجل التحديث مع مسؤول النظام.'
    states = {'succeeded': ('اكتمل النقل', 'success'), 'failed': ('لم يكتمل النقل', 'danger'),
        'running': ('قيد النقل', 'info')}
    def readable(run):
        label, color = states.get(run.get('status'), ('حالة غير معروفة', 'neutral'))
        if run.get('status') == 'succeeded' and run.get('label') == 'نجح مع ملاحظات':
            label, color = 'اكتمل مع ملاحظات', 'warning'
        return {**run, 'municipal_label':label, 'municipal_tone':color}
    check_title, check_text, check_tone = 'لم تُسجَّل نتيجة بعد', 'تظهر نتيجة المراجعة بعد أول عملية نقل.', 'neutral'
    if latest:
        status = latest.get('status')
        if status == 'failed':
            check_title, check_text, check_tone = 'آخر نقل لم يكتمل', 'تظل بيانات آخر تحديث ناجح معروضة. يلزم أن يراجع مسؤول النظام سبب التعثر.', 'danger'
        elif status == 'running':
            check_title, check_text, check_tone = 'التحديث لم ينتهِ بعد', 'انتظري اكتمال النقل قبل الاعتماد على نتيجته.', 'info'
        elif status == 'succeeded':
            if context.get('quality_error') or not context.get('quality_available'):
                check_title, check_text, check_tone = 'اكتمل النقل؛ تفاصيل الفحص غير متاحة', 'نجاح النقل مسجّل، لكن لا تتوفر نتيجة فحص كافية للحكم على جودة البيانات.', 'neutral'
            elif context.get('quality_mismatch') or context.get('rejected_count_mismatch'):
                check_title, check_text, check_tone = 'نتائج الفحص تحتاج إلى مراجعة', 'يوجد اختلاف بين الأعداد المسجّلة؛ يراجعه مسؤول النظام.', 'warning'
            elif context.get('brief_alerts', 0) or (context.get('selected') or {}).get('rejected', 0):
                check_title, check_text, check_tone = 'اكتمل النقل مع ملاحظات', 'بعض البيانات تحتاج إلى مراجعة من مسؤول النظام. التفاصيل محفوظة في التقرير الفني.', 'warning'
            elif latest.get('mode_code')=='incremental_cdc' and latest.get('source_event_count')==0 and latest.get('extracted')==0 and latest.get('loaded')==0:
                check_title, check_text, check_tone = 'لا توجد تغييرات جديدة', 'لم تصل دفعة جديدة للفحص؛ بيانات المستودع الحالية محفوظة.', 'success'
            else:
                check_title, check_text, check_tone = 'اكتمل نقل البيانات', 'لم يسجّل الفحص تحذيرات أو سجلات مستبعدة لهذه المحاولة.', 'success'
    return {'heading':heading, 'tone':tone, 'action':action,
        'check_title':check_title, 'check_text':check_text, 'check_tone':check_tone,
        'cards':[card for card in context.get('cards', []) if card['kind'] in ('FactComplaint','FactWorkOrder','DimAsset')],
        'history':[readable(run) for run in context.get('recent_history', [])[:3]]}



def warehouse_public_summary(context, query):
    """Small public sections with explicit separation of run counts and live inventory."""
    panel = query.get('panel', 'overview')
    if panel not in {'overview', 'quality', 'tables'}:
        panel = 'overview'
    group = query.get('table_group', 'all')
    if group not in {'all', 'facts', 'dimensions'}:
        group = 'all'
    run = context.get('selected')
    published = bool(run and run.get('status') == 'succeeded')
    available = bool(context.get('quality_available') and not context.get('quality_error'))
    totals = {row['code']:row['count'] for row in context.get('quality_totals', [])} if available else {}
    review_count = sum(n for code,n in totals.items() if code != 'info') if available else None
    severity_rows = [
        {'name':'تصحيح وتوحيد', 'tone':'info', 'count':totals.get('info', 0) if available else None},
        {'name':'تحذيرات', 'tone':'warning', 'count':totals.get('warning', 0) if available else None},
        {'name':'أخطاء فحص', 'tone':'danger', 'count':totals.get('error', 0) if available else None},
        {'name':'سجلات رُفض تحميلها', 'tone':'neutral', 'count':run.get('rejected') if published else None},
    ]
    unknown_count = sum(n for code,n in totals.items() if code not in {'info','warning','error'})
    inventory_error = context.get('inventory_error', False)
    tables = []
    for row in context.get('inventory_rows', []):
        is_fact = row['kind'] == 'حقيقة'
        tables.append({'label':row['label'], 'kind':'حقائق' if is_fact else 'أبعاد',
            'is_fact':is_fact, 'count':row['current'] if row['tracked'] else row['total']})
    facts = sum(row['is_fact'] for row in tables)
    dimensions = len(tables) - facts
    visible = [row for row in tables if group == 'all' or (group == 'facts') == row['is_fact']]
    nav = [{'key':key, 'label':label, 'url':'?panel='+key, 'active':panel == key}
        for key,label in (('overview','ملخص المستودع'),('quality','جودة البيانات'),('tables','الحقائق والأبعاد'))]
    result = municipal_summary(context)
    return {**result, 'panel':panel, 'nav':nav, 'table_group':group,
        'refresh_url':'?panel='+panel+'&table_group='+group,
        'run':run, 'published':published, 'quality_available':available,
        'severity_rows':severity_rows, 'review_count':review_count,
        'corrections':totals.get('info', 0) if available else None, 'unknown_count':unknown_count,
        'tables':visible, 'fact_count':facts if not inventory_error else None,
        'dimension_count':dimensions if not inventory_error else None,
        'table_count':len(tables) if not inventory_error else None,
        'top_rules':context.get('top_rules', [])[:5]}


def warehouse_response(request):
    alias = router.db_for_read(m.ETLRun) or 'default'
    pipeline = getattr(settings, 'CITYVOICE_WAREHOUSE_PIPELINE', 'cityvoice_to_dw')
    export = request.GET.get('export', '')
    technical = request.GET.get('view') == 'technical'
    template = 'dashboards/warehouse_technical.html' if technical else 'dashboards/warehouse.html'
    filter_query = request.GET if technical or export else None
    form = MonitorFilters(filter_query or None)
    valid = not filter_query or form.is_valid()
    values = form.cleaned_data if filter_query and valid else {}
    if export and (not valid or export not in {'issues', 'rejected', 'json', 'print'}):
        return HttpResponseBadRequest('خيارات التصفية أو نوع التقرير غير صالح.')
    now = timezone.now()
    tabs = [('overview', 'الملخص'), ('inventory', 'بيانات المستودع'), ('history', 'سجل التحديثات'), ('quality', 'جودة البيانات')]
    default_tab = 'quality' if any(key in request.GET for key in ('severity', 'entity', 'rule', 'issues_page', 'rejected_page')) else 'history' if any(key in request.GET for key in ('status', 'from_date', 'to_date', 'page')) else 'overview'
    active_tab = request.GET.get('tab', default_tab)
    if active_tab not in dict(tabs):
        active_tab = 'overview'
    tab_urls = {key: query_url(request, {'tab': key, 'view': 'technical'}, ('inspect',)) for key, _ in tabs}
    context = {'active_tab': active_tab, 'monitor_tabs': [{'label': label, 'url': tab_urls[key], 'active': key == active_tab} for key, label in tabs],
        'inventory_tab_url': tab_urls['inventory'], 'history_tab_url': tab_urls['history'], 'quality_tab_url': tab_urls['quality'],
        'inspect_run': request.GET.get('inspect') == '1',
        'open_issues': any(request.GET.get(key) for key in ('severity', 'entity', 'rule', 'issues_page')) or not valid,
        'open_rejections': bool(request.GET.get('rejected_page')),
        'section': 'warehouse', 'monitor_form': form, 'invalid_filters': not valid,
        'generated_at': now, 'refresh_url': query_url(request) if technical else '?', 'clear_url': '?view=technical&tab=history',
        'technical_url': '?view=technical&tab=history', 'full_history_url': '?view=technical&tab=history',
        'inventory_rows': [], 'cards': [], 'quality_available': False}
    runs = m.ETLRun.objects.using(alias).filter(pipeline_name=pipeline).defer('watermarks_before').order_by('-started_at', '-pk')
    try:
        latest = runs.first()
        last = runs.filter(status='succeeded').annotate(done=Coalesce('finished_at', 'started_at')).order_by('-done', '-pk').first()
        selected = runs.filter(pk=values['run']).first() if values.get('run') else latest
        if values.get('run') and selected is None:
            raise Http404('التشغيل المطلوب غير موجود في مسار CityVoice.')
        history = runs
        if not valid:
            history = runs.none()
        elif values.get('status'):
            history = history.filter(status=values['status'])
        if values.get('from_date'):
            history = history.filter(started_at__date__gte=values['from_date'])
        if values.get('to_date'):
            history = history.filter(started_at__date__lte=values['to_date'])
        context['history'] = page_context(request, history, 'page', 'history', lambda run: {
            **run_summary(run, now), 'url': query_url(request, {'run': run.pk, 'inspect': 1}, ('issues_page', 'rejected_page'), 'run-details')})
        context.update(latest=run_summary(latest, now), last_success=run_summary(last, now), selected=run_summary(selected, now))
        if not technical and not export:
            context['recent_history'] = [{**run_summary(run, now), 'url': query_url(request, {'view':'technical', 'tab':'history', 'run':run.pk, 'inspect':1}, ('issues_page','rejected_page','page','severity','entity','rule','status','from_date','to_date'), 'run-details')} for run in runs[:3]]
        try:
            hours = int(getattr(settings, 'CITYVOICE_WAREHOUSE_MAX_AGE_HOURS', 24))
        except (TypeError, ValueError):
            hours = 24
        hours = max(1, min(hours, 720))
        context['freshness_hours'] = hours
        cutoff = last.source_cutoff_at if last else None
        context['freshness'] = 'none' if not cutoff else 'future' if cutoff > now + timedelta(minutes=5) else 'old' if cutoff < now - timedelta(hours=hours) else 'recent'
        context['snapshot_age'] = duration_text(cutoff, now) if cutoff and cutoff <= now else None
        if selected:
            base_issues = m.ETLDataQualityIssue.objects.using(alias).filter(run_id=selected.pk)
            base_rejected = m.ETLRejectedRecord.objects.using(alias).filter(run_id=selected.pk)
            issues, rejected = base_issues, base_rejected
            if values.get('severity'):
                issues = issues.filter(severity=values['severity'])
            if values.get('entity'):
                issues, rejected = issues.filter(source_entity=values['entity']), rejected.filter(source_entity=values['entity'])
            if values.get('rule'):
                issues, rejected = issues.filter(rule_code=values['rule']), rejected.filter(reason_code=values['rule'])
            issues = issues.order_by('id').values('source_entity', 'source_record_id', 'rule_code', 'field_name', 'severity', 'action')
            rejected = rejected.order_by('id').values('source_entity', 'source_record_id', 'reason_code')
            if export in {'issues', 'rejected'}:
                return csv_response(issues if export == 'issues' else rejected, export, selected.pk)
            try:
                with transaction.atomic(using=alias):
                    actual = {key: 0 for key in SEVERITY_LABELS}
                    actual.update({item['severity']: item['n'] for item in base_issues.order_by().values('severity').annotate(n=Count('pk'))})
                    rejected_total = base_rejected.count()
                    quality_data = mapping(mapping(selected.watermarks_after).get('data_quality'))
                    has_reported = isinstance(quality_data.get('issues_by_severity'), dict)
                    reported = mapping(quality_data.get('issues_by_severity'))
                    reported = {key: count_value(reported.get(key)) or 0 for key in SEVERITY_LABELS}
                    recorded = bool(mapping(mapping(selected.watermarks_after).get('data_quality'))) or sum(actual.values()) > 0
                    use_summary = sum(actual.values()) == 0 and sum(reported.values()) > 0
                    totals = reported if use_summary else actual
                    quality_totals = [{'code': key, 'label': label, 'count': totals[key]} for key, label in SEVERITY_LABELS.items()]
                    unclassified = sum(value for key, value in actual.items() if key not in SEVERITY_LABELS)
                    if unclassified:
                        quality_totals.append({'code': 'neutral', 'label': 'شدة غير مصنّفة', 'count': unclassified})
                    context.update(quality_available=recorded, quality_totals=quality_totals,
                        quality_source='ملخص الفحص المحفوظ؛ التفاصيل غير متاحة' if use_summary else 'سجل ملاحظات التشغيل',
                        quality_mismatch=has_reported and actual != reported and not use_summary,
                        rejected_count_mismatch=rejected_total != selected.rows_rejected,
                        selected=run_summary(selected, now, totals), audit_rejected_count=rejected_total)
                    context['issues'] = page_context(request, issues if valid else issues.none(), 'issues_page', 'quality', issue_row)
                    context['rejections'] = page_context(request, rejected if valid else rejected.none(), 'rejected_page', 'rejections', rejected_row)
                    top = list(base_issues.order_by().values('rule_code').annotate(n=Count('pk')).order_by('-n', 'rule_code')[:8])
                    context['top_rules'] = [{'code': item['rule_code'], 'label': RULE_LABELS.get(item['rule_code'], item['rule_code']), 'count': item['n']} for item in top]
            except DatabaseError:
                logger.exception('Warehouse quality audit unavailable')
                context['quality_error'] = True
            context['issue_export'] = query_url(request, {'run': selected.pk, 'export': 'issues'})
            context['rejected_export'] = query_url(request, {'run': selected.pk, 'export': 'rejected'})
            context['json_export'] = query_url(request, {'run': selected.pk, 'export': 'json'})
            context['print_export'] = query_url(request, {'run': selected.pk, 'export': 'print'})
        elif export:
            raise Http404('لا يوجد تشغيل مسجّل لإنشاء تقرير عنه.')
    except DatabaseError:
        logger.exception('Warehouse run history unavailable')
        if export:
            return render(request, template, {**context, 'data_error': True}, status=503)
        return render(request, template, {**context, 'data_error': True})

    try:
        context['inventory_rows'] = inventory(alias)
        by_name = {item['name']: item for item in context['inventory_rows']}
        context['cards'] = [{'label': MODEL_LABELS[name], 'value': by_name[name]['current'], 'archived': by_name[name]['archived'], 'kind': name} for name in ('FactComplaint', 'FactWorkOrder', 'DimAsset', 'DimMaintenanceTeam')]
        complaint = by_name['FactComplaint']
        context['period_start'], context['period_end'] = complaint['period_start'], complaint['period_end']
        quality_names = {'clean': 'سليم', 'corrected': 'صُحّح بأمان', 'warning': 'يحتاج مراجعة', 'unchecked': 'لم يُفحص'}
        context['record_quality'] = [{'code': key, 'label': label, 'count': complaint[key],
            'percent': round(100 * complaint[key] / complaint['current'], 1) if complaint['current'] else 0} for key, label in quality_names.items()]
        context['unclassified_quality'] = complaint['current'] - sum(item['count'] for item in context['record_quality'])
        context['table_count'] = len(context['inventory_rows'])
        context['publication_changed'] = runs.filter(status='succeeded').annotate(done=Coalesce('finished_at', 'started_at')).order_by('-done', '-pk').values_list('pk', flat=True).first() != (last.pk if last else None)
    except DatabaseError:
        logger.exception('Warehouse inventory unavailable')
        context['inventory_error'] = True
    if context.get('quality_available') and not context.get('quality_error'):
        totals = {item['code']: item['count'] for item in context.get('quality_totals', [])}
        context['brief_corrections'] = totals.get('info', 0)
        context['brief_alerts'] = sum(count for code,count in totals.items() if code != 'info')
    if export == 'json':
        payload = {key: context.get(key) for key in ('generated_at', 'selected', 'quality_available', 'quality_totals',
            'quality_source', 'quality_mismatch', 'quality_error', 'audit_rejected_count', 'rejected_count_mismatch', 'top_rules')}
        response = JsonResponse(payload, json_dumps_params={'ensure_ascii': False, 'indent': 2})
        response['Content-Disposition'] = f'attachment; filename="cityvoice-run-{selected.pk}-summary.json"'
        response['X-Content-Type-Options'] = 'nosniff'
        return response
    if export == 'print':
        return render(request, 'dashboards/warehouse_report.html', context)
    if not technical:
        context['municipal'] = municipal_summary(context)
        context['display'] = warehouse_public_summary(context, request.GET)
    if not technical:
        from .etl_ui import control_context
        context['etl_control']=control_context(request.user)
    return render(request, template, context)
