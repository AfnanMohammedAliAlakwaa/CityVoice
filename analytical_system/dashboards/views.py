import csv
import logging
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from warehouse.models import ETLRun

from . import reporting
from .access import can_access

logger = logging.getLogger(__name__)


def analytics_scope(scope):
    def decorator(view):
        @never_cache
        @require_safe
        @login_required
        @wraps(view)
        def checked(request, *args, **kwargs):
            if not can_access(request.user, scope):
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return checked
    return decorator


def report_page(request, section, calculate, defaults, use_warehouse=True):
    submitted = defaults | request.GET.dict()
    context = {'section': section, 'operational': not use_warehouse}
    try:
        form = reporting.ReportFilters(submitted, use_warehouse=use_warehouse)
        if section in ('dashboard', 'findings'):
            form.fields.pop('kind')
        if section == 'dashboard':
            form.fields.pop('service')
            form.fields.pop('area')
        context['filters'] = form
        if use_warehouse:
            context['last_load'] = reporting.latest_load()
            if form.is_valid():
                context['result'] = calculate(form.cleaned_data)
    except DatabaseError:
        logger.exception('CityVoice warehouse query failed')
        context['data_error'] = True
        if 'filters' not in context:
            context['filters'] = reporting.ReportFilters(submitted, use_warehouse=False)
    return context


@analytics_scope('view_factcomplaint')
def overview(request):
    context = report_page(request, 'dashboard', reporting.overview, {'period': '7'})
    return render(request, 'dashboards/overview.html', context)


def csv_report(result):
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="cityvoice-analysis.csv"'
    response.write('\ufeff')
    writer = csv.writer(response)
    def cell(value):
        return "'" + value if isinstance(value, str) and value.lstrip().startswith(
            ('=', '+', '-', '@'),
        ) else value
    writer.writerow(('المجموعة', 'البند', 'القيمة', 'الوحدة'))
    for item in result['metrics']:
        writer.writerow(('المؤشرات', item['label'], item['value'], item['unit']))
    for heading, rows in result['panels']:
        for label, count in rows:
            writer.writerow((heading, cell(label), count, 'سجل'))
    for label, received, completed in result['series']:
        writer.writerow(('البلاغات الواردة', label, received, 'بلاغ'))
        writer.writerow(('أوامر العمل المكتملة', label, completed, 'أمر'))
    return response


@analytics_scope('view_factworkorder')
def analysis(request):
    use_warehouse = request.GET.get('mode') != 'operations'
    context = report_page(
        request, 'analysis', reporting.report,
        {'kind': 'maintenance', 'period': '30' if use_warehouse else '7'},
        use_warehouse,
    )
    result = context.get('result')
    if request.GET.get('export') == 'csv' and result and result['has_data']:
        return csv_report(result)
    if result and result['has_data']:
        query = request.GET.copy()
        query['export'] = 'csv'
        context['export_query'] = query.urlencode()
    return render(request, 'dashboards/analysis.html', context)


@analytics_scope('view_factassetcondition')
def findings(request):
    context = report_page(request, 'findings', reporting.findings, {'period': '30'})
    return render(request, 'dashboards/findings.html', context)


@analytics_scope('view_etlrun')
def warehouse(request):
    context = {'section': 'warehouse'}
    try:
        runs = ETLRun.objects.all()
        context.update(last_load=reporting.latest_load(), latest_run=runs.first(),
                       page=Paginator(runs, 20).get_page(request.GET.get('page')))
    except DatabaseError:
        logger.exception('CityVoice ETL history unavailable')
        context['data_error'] = True
    return render(request, 'dashboards/warehouse.html', context)
