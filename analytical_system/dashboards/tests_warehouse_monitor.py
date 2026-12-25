"""Functional warehouse-monitor tests using the test database, never live source data."""
import csv
import io
import json
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from warehouse import models as m
from . import warehouse_monitor as monitor


class WarehouseMonitorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create(username='monitor_test_admin', is_staff=True, is_superuser=True)
        cls.viewer = get_user_model().objects.create(username='monitor_test_viewer')
        cls.denied = get_user_model().objects.create(username='monitor_test_denied')
        cls.viewer.user_permissions.add(Permission.objects.get(content_type__app_label='warehouse', codename='view_etlrun'))
        cls.now = timezone.now()
        date = m.DimDate.objects.create(date_key=20260101, full_date='2026-01-01', year=2026,
            quarter=1, month=1, month_name_ar='يناير', day=1, weekday=4, weekday_name_ar='الخميس', year_month='2026-01')
        category = m.DimServiceCategory.objects.create(source_id=1, source_service_id=1,
            service_name_ar='الطرق', category_name_ar='رصيف', data_quality_status='clean')
        priority = m.DimPriority.objects.create(code='medium', name_ar='متوسطة', sort_order=2)
        status = m.DimComplaintStatus.objects.create(code='submitted', name_ar='مقدّم', sort_order=1)
        cls.complaints = []
        for pk, current, quality in ((1, True, 'clean'), (2, True, 'warning'), (3, False, 'clean')):
            cls.complaints.append(m.FactComplaint.objects.create(source_id=pk, reference_number=f'CV-TEST-{pk}',
                service_category=category, priority=priority, status=status, submitted_date=date,
                submitted_at=datetime(2026, 1, pk, 9, tzinfo=dt_timezone.utc), source_updated_at=cls.now,
                is_current_source_record=current, data_quality_status=quality, feedback_comment='PRIVATE-CITIZEN-COMMENT'))
        asset = m.DimAsset.objects.create(source_id=1, asset_code='TEST-ASSET-1', name_ar='أصل تجريبي',
            source_asset_type_id=1, asset_type_name_ar='رصيف', source_service_id=1)
        worker = m.DimFieldWorker.objects.create(source_id=1, worker_label='عامل اختبارات')
        order_status = m.DimWorkOrderStatus.objects.create(code='assigned', name_ar='مسند', sort_order=1)
        m.FactWorkOrder.objects.create(source_id=1, source_complaint_id=1, complaint_reference='CV-TEST-1',
            service_category=category, priority=priority, status=order_status, worker=worker, created_date=date,
            created_at=datetime(2026, 1, 2, 9, tzinfo=dt_timezone.utc), source_updated_at=cls.now)
        condition = m.DimAssetCondition.objects.create(code='good', name_ar='جيدة', sort_order=1)
        m.FactAssetCondition.objects.create(source_id=1, source_complaint_id=1, asset=asset,
            service_category=category, worker=worker, observed_date=date, observed_at=cls.now,
            condition_after=condition, source_updated_at=cls.now)
        cls.success = m.ETLRun.objects.create(status='succeeded', started_at=cls.now-timedelta(days=3, seconds=2),
            finished_at=cls.now-timedelta(days=3), source_cutoff_at=cls.now-timedelta(days=3),
            rows_extracted=2000, rows_loaded=1305, rows_rejected=1,
            watermarks_after={'mode':'full_snapshot_upsert', 'loaded_counts':{'FactComplaint':2,'DimServiceCategory':1303},
                'data_quality':{'ruleset_version':'test-dq-1','issues_by_severity':{'warning':1,'error':1},
                'source_reconciliation':{'complaints':{'extracted':3,'accepted_source_rows':2,'identical_duplicates':0,'quarantined_rows':1}}}})
        m.ETLDataQualityIssue.objects.create(run=cls.success, source_entity='complaints', source_record_id='1',
            rule_code='MISSING_HISTORY', severity='warning', action='mark_incomplete', message='PRIVATE-AUDIT-MESSAGE', details={'private':'PRIVATE-DETAILS'})
        m.ETLDataQualityIssue.objects.create(run=cls.success, source_entity='complaints', source_record_id='=1+1',
            rule_code='INVALID_COORDINATES', field_name='location', severity='error', action='quarantine', message='PRIVATE-AUDIT-MESSAGE')
        m.ETLRejectedRecord.objects.create(run=cls.success, source_entity='complaints', source_record_id='=1+1',
            reason_code='INVALID_COORDINATES', reason='PRIVATE-RAW-REASON', record_data={'private':'PRIVATE-RECORD-DATA'})
        cls.failed = m.ETLRun.objects.create(status='failed', started_at=cls.now-timedelta(minutes=10),
            finished_at=cls.now-timedelta(minutes=9), source_cutoff_at=cls.now-timedelta(minutes=10),
            error_summary='PRIVATE-CONNECTION-SECRET', watermarks_after={'data_quality':{'issues_by_severity':{'error':2}}})

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse('analytical_auth:warehouse')

    def selected(self, **params):
        return self.client.get(self.url, {'run': self.success.pk, 'tab': 'quality', 'view':'technical', **params})

    def test_dashboard_distinguishes_inventory_from_load_counter(self):
        response = self.selected()
        self.assertEqual(response.status_code, 200)
        cards = {item['kind']: item for item in response.context['cards']}
        self.assertEqual(cards['FactComplaint']['value'], 2)
        self.assertEqual(cards['FactComplaint']['archived'], 1)
        self.assertEqual(cards['FactWorkOrder']['value'], 1)
        self.assertEqual(response.context['selected']['loaded'], 1305)
        self.assertEqual(response.context['selected']['label'], 'نجح مع ملاحظات')
        self.assertEqual(len(response.context['inventory_rows']), 14)
        self.assertEqual(response.context['period_end'].day, 2)

    def test_failed_latest_does_not_replace_last_success(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context['latest']['id'], self.failed.pk)
        self.assertEqual(response.context['last_success']['id'], self.success.pk)
        self.assertEqual(response.context['freshness'], 'old')
        self.assertNotContains(response, 'PRIVATE-CONNECTION-SECRET')
        self.assertContains(response, 'آخر نقل لم يكتمل')

    def test_legacy_run_has_unknown_quality_instead_of_perfect_score(self):
        run = m.ETLRun.objects.create(status='succeeded', started_at=self.now, finished_at=self.now, watermarks_after={})
        response = self.client.get(self.url, {'view':'technical', 'run': run.pk, 'tab':'quality'})
        self.assertFalse(response.context['quality_available'])
        self.assertContains(response, 'غياب الملاحظات المسجّلة لا يثبت')

    def test_empty_warehouse_history_renders(self):
        m.ETLRun.objects.all().delete()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context['last_success'])
        self.assertContains(response, 'لا توجد تحديثات مسجّلة بعد')

    def test_quality_filters_apply_to_rows_and_exports(self):
        response = self.selected(severity='warning', entity='complaints', rule='MISSING_HISTORY')
        self.assertEqual(response.context['issues']['total'], 1)
        self.assertEqual(response.context['rejections']['total'], 0)
        self.assertEqual(response.context['quality_totals'][1]['count'], 1)

    def test_history_filters_preserve_details_and_pages(self):
        for _ in range(17):
            m.ETLRun.objects.create(status='failed', started_at=self.now, finished_at=self.now)
        response = self.selected(status='failed', page=1)
        self.assertEqual(response.context['history']['total'], 18)
        self.assertIn('status=failed', response.context['history']['next'])
        self.assertIn('run=', response.context['history']['next'])
        self.assertEqual(response.context['selected']['id'], self.success.pk)

    def test_invalid_filters_and_exports(self):
        for params in ({'from_date':'2026-12-31','to_date':'2026-01-01'}, {'status':'bad'}, {'run':'oops'}, {'rule':'<script>'}):
            response = self.client.get(self.url, {'view':'technical', **params})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['invalid_filters'])
            self.assertEqual(response.context['history']['total'], 0)
        self.assertEqual(self.selected(export='arbitrary').status_code, 400)
        self.assertEqual(self.selected(export='json', status='bad').status_code, 400)
        self.assertEqual(self.client.get(self.url, {'view':'technical','run':999999}).status_code, 404)

    def test_reports_do_not_expose_free_text_or_credentials(self):
        for export in ('json', 'print', 'issues', 'rejected'):
            response = self.selected(export=export)
            self.assertEqual(response.status_code, 200)
            raw = b''.join(response.streaming_content) if response.streaming else response.content
            text = raw.decode('utf-8-sig')
            for private in ('PRIVATE-CITIZEN-COMMENT','PRIVATE-AUDIT-MESSAGE','PRIVATE-DETAILS','PRIVATE-RAW-REASON','PRIVATE-RECORD-DATA','PRIVATE-CONNECTION-SECRET'):
                self.assertNotIn(private, text)
            if export == 'json':
                self.assertEqual(json.loads(text)['selected']['id'], self.success.pk)
            if export in ('issues','rejected'):
                rows = list(csv.reader(io.StringIO(text)))
                self.assertTrue(any("'=1+1" in row for row in rows))

    def test_permissions_cover_every_export(self):
        for user, expected in ((self.denied,403),(self.viewer,200)):
            self.client.force_login(user)
            for export in ('','json','print','issues','rejected'):
                response = self.selected(export=export)
                self.assertEqual(response.status_code, expected)
        self.client.logout()
        self.assertEqual(self.selected(export='json').status_code, 302)

    def test_post_is_not_an_etl_trigger(self):
        before = m.ETLRun.objects.count()
        self.assertEqual(self.client.post(self.url).status_code, 405)
        self.assertEqual(m.ETLRun.objects.count(), before)

    def test_page_and_exports_are_read_only(self):
        for export in ('','json','print','issues','rejected'):
            with CaptureQueriesContext(connection) as queries:
                response = self.selected(export=export)
                if response.streaming:
                    list(response.streaming_content)
            for query in queries:
                self.assertFalse(query['sql'].lstrip().upper().startswith(('INSERT ','UPDATE ','DELETE ','CREATE ','DROP ')), query['sql'])

    def test_unavailable_inventory_is_not_shown_as_zero(self):
        with self.assertLogs(monitor.logger, level='ERROR'), patch.object(monitor, 'inventory', side_effect=DatabaseError('TEST-ONLY')):
            response = self.selected(tab='overview')
        self.assertTrue(response.context['inventory_error'])
        self.assertEqual(response.context['cards'], [])
        self.assertContains(response, 'تعذّرت قراءة أعداد الجداول')

    def test_future_cutoff_is_not_marked_fresh(self):
        m.ETLRun.objects.filter(pk=self.success.pk).update(source_cutoff_at=self.now+timedelta(days=2))
        response = self.selected()
        self.assertEqual(response.context['freshness'], 'future')

    def test_summary_audit_mismatch_is_explicit(self):
        self.success.watermarks_after['data_quality']['issues_by_severity'] = {'warning':99}
        self.success.save(update_fields=['watermarks_after'])
        response = self.selected()
        self.assertTrue(response.context['quality_mismatch'])
        self.assertContains(response, 'يوجد اختلاف بين ملخص الجودة')

    def test_existing_audit_without_summary_is_not_a_false_mismatch(self):
        self.success.watermarks_after = {}
        self.success.save(update_fields=['watermarks_after'])
        response = self.selected()
        self.assertTrue(response.context['quality_available'])
        self.assertFalse(response.context['quality_mismatch'])

    def test_unclassified_issue_remains_visible(self):
        m.ETLDataQualityIssue.objects.create(run=self.success, source_entity='complaints', source_record_id='1',
            rule_code='UNRECOGNIZED', severity='legacy', action='flag', message='not displayed')
        response = self.selected()
        self.assertContains(response, 'شدة غير مصنّفة')
        self.assertEqual(response.context['quality_totals'][-1]['count'], 1)

    def test_quality_error_does_not_hide_inventory(self):
        original = monitor.page_context
        def unavailable(request, queryset, parameter, *args):
            if parameter == 'issues_page':
                raise DatabaseError('TEST-ONLY')
            return original(request, queryset, parameter, *args)
        with self.assertLogs(monitor.logger, level='ERROR'), patch.object(monitor, 'page_context', side_effect=unavailable):
            response = self.selected()
        self.assertTrue(response.context['quality_error'])
        self.assertEqual(response.context['cards'][0]['value'], 2)

    def test_other_pipelines_do_not_mix_with_cityvoice(self):
        run = m.ETLRun.objects.create(pipeline_name='other_pipeline', status='succeeded', finished_at=self.now)
        response = self.client.get(self.url)
        self.assertEqual(response.context['last_success']['id'], self.success.pk)
        self.assertEqual(self.client.get(self.url, {'view':'technical', 'run':run.pk}).status_code, 404)

    def test_running_and_invalid_durations(self):
        run = m.ETLRun.objects.create(status='running', started_at=self.now-timedelta(hours=2))
        response = self.client.get(self.url, {'view':'technical', 'run':run.pk})
        self.assertTrue(response.context['selected']['long_running'])
        self.assertEqual(monitor.duration_text(self.now, self.now-timedelta(seconds=1)), 'توقيت غير متسق')

    def test_unknown_status_is_not_misreported_as_running(self):
        run = m.ETLRun.objects.create(status='legacy')
        response = self.client.get(self.url, {'view':'technical', 'run':run.pk})
        self.assertEqual(response.context['selected']['label'], 'حالة غير معروفة')

    def test_query_links_and_csv_values_are_safe(self):
        self.assertEqual(monitor.safe_cell('  =1+1'), "'  =1+1")
        self.assertEqual(monitor.safe_cell('@test'), "'@test")
        self.assertEqual(monitor.safe_cell(0), '0')
        self.assertIsNone(monitor.count_value(True))
        self.assertIsNone(monitor.count_value(-1))

    @override_settings(CITYVOICE_WAREHOUSE_MAX_AGE_HOURS='bad-value')
    def test_invalid_threshold_falls_back(self):
        self.assertEqual(self.selected().context['freshness_hours'], 24)

    def test_tabs_render_only_the_requested_section_without_javascript(self):
        markers = {'overview': 'wh-health-grid', 'inventory': 'id="inventory"',
            'history': 'id="history"', 'quality': 'id="quality"'}
        for tab, marker in markers.items():
            response = self.selected(tab=tab)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'data-wh-tab="'+tab+'"')
            self.assertContains(response, marker)
            nav = response.content.decode().split('<nav class="wh-tabs"',1)[1].split('</nav>',1)[0]
            self.assertEqual(nav.count('aria-current="page"'), 1)
            for other, absent in markers.items():
                if other != tab:
                    self.assertNotContains(response, absent)

    def test_default_summary_and_invalid_tab_are_compact(self):
        for params in ({}, {'tab':'<script>alert(1)</script>'}):
            response = self.client.get(self.url, params)
            self.assertEqual(response.context['active_tab'], 'overview')
            self.assertNotContains(response, 'id="history"')
            self.assertNotContains(response, 'id="quality"')
            self.assertNotContains(response, '<script>alert(1)</script>')

    def test_filters_and_pagination_keep_the_correct_tab(self):
        for i in range(21):
            m.ETLDataQualityIssue.objects.create(run=self.success, source_entity='complaints',
                source_record_id=str(i+100), rule_code='MISSING_HISTORY', severity='warning', action='flag')
            m.ETLRejectedRecord.objects.create(run=self.success, source_entity='complaints',
                source_record_id=str(i+100), reason_code='INVALID_COORDINATES')
        response = self.selected(tab='quality', severity='warning', entity='complaints')
        self.assertEqual(len(response.context['issues']['rows']), 10)
        self.assertIn('tab=quality', response.context['issues']['next'])
        self.assertIn('severity=warning', response.context['issues']['next'])
        self.assertIn('tab=quality', response.context['rejections']['next'])
        self.assertContains(response, 'name="tab" value="quality"')
        self.assertTrue(response.context['open_issues'])
        self.assertTrue(self.selected(tab='quality', rejected_page=2).context['open_rejections'])

    def test_run_inspection_links_open_history_details(self):
        response = self.selected(tab='history')
        link = response.context['history']['rows'][0]['url']
        self.assertIn('tab=history', link)
        self.assertIn('inspect=1', link)
        self.assertFalse(response.context['inspect_run'])
        response = self.client.get(self.url+link)
        self.assertTrue(response.context['inspect_run'])
        self.assertContains(response, 'id="run-details"')
        self.assertEqual(response.context['active_tab'], 'history')

    def test_compact_tabs_keep_export_reports_complete(self):
        response = self.selected(tab='overview', export='print')
        self.assertContains(response, 'id="run-details"')
        self.assertContains(response, 'مطابقة سجلات المصدر')
        self.assertNotContains(response, 'class="wh-tabs"')

    def test_each_tab_is_read_only_and_requires_permission(self):
        for tab in ('overview','inventory','history','quality'):
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.selected(tab=tab).status_code, 200)
            self.assertFalse(any(q['sql'].lstrip().upper().startswith(('INSERT ', 'UPDATE ', 'DELETE ')) for q in queries))
            self.client.force_login(self.denied)
            self.assertEqual(self.selected(tab=tab).status_code, 403)
            self.client.force_login(self.admin)

    def test_project_summary_has_only_three_updates_and_team_count(self):
        m.DimMaintenanceTeam.objects.create(source_id=1, name_ar='فريق اختبارات', source_service_id=1)
        m.DimMaintenanceTeam.objects.create(source_id=2, name_ar='فريق مؤرشف', source_service_id=1, is_current_source_record=False)
        for i in range(8):
            m.ETLRun.objects.create(status='succeeded', started_at=self.now+timedelta(seconds=i), finished_at=self.now+timedelta(seconds=i))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code,200)
        self.assertTemplateUsed(response,'dashboards/warehouse.html')
        self.assertContains(response,'data-wh-recent-run=',count=3)
        expected=list(m.ETLRun.objects.order_by('-started_at','-pk').values_list('pk',flat=True)[:3])
        self.assertEqual([item['id'] for item in response.context['recent_history']],expected)
        cards={item['kind']:item['value'] for item in response.context['cards']}
        self.assertEqual(cards,{'FactComplaint':2,'FactWorkOrder':1,'DimAsset':1,'DimMaintenanceTeam':1})
        self.assertNotContains(response,'class="wh-tabs"')
        self.assertNotContains(response,'NORMALIZED_VALUE')
        self.assertNotContains(response,'تنزيل ملخص JSON')
        self.assertNotContains(response,'مطابقة سجلات المصدر')
        self.assertNotContains(response,'سليم 100%')
        self.assertContains(response,'التقرير الفني الكامل ←')

    def test_summary_ignores_legacy_technical_filters(self):
        response=self.client.get(self.url,{'tab':'quality','page':9,'issues_page':2,'run':self.success.pk,'severity':'bad'})
        self.assertEqual(response.status_code,200)
        self.assertFalse(response.context['invalid_filters'])
        self.assertEqual(response.context['selected']['id'],self.failed.pk)
        self.assertContains(response,'سجل آخر ثلاثة تحديثات')
        self.assertNotContains(response,'استعراض الملاحظات التفصيلية')

    def test_summary_quality_preserves_unknown_and_rejected_counts(self):
        response=self.client.get(self.url)
        self.assertEqual(response.context['brief_alerts'],2)
        self.assertEqual(response.context['brief_corrections'],0)
        m.ETLRun.objects.create(status='succeeded',started_at=self.now,finished_at=self.now,rows_rejected=3)
        response=self.client.get(self.url)
        self.assertIsNone(response.context.get('brief_alerts'))
        self.assertEqual(response.context['selected']['rejected'],3)
        self.assertContains(response,'تفاصيل الفحص غير متاحة')

    def test_simple_summary_and_technical_report_links_and_permissions(self):
        response=self.client.get(self.url)
        link=response.context['recent_history'][0]['url']
        self.assertIn('view=technical',link)
        detail=self.client.get(self.url+link)
        self.assertTemplateUsed(detail,'dashboards/warehouse_technical.html')
        self.assertContains(detail,'العودة إلى الملخص')
        self.assertContains(detail,'id="run-details"')
        with CaptureQueriesContext(connection) as queries:
            self.client.get(self.url)
        self.assertFalse(any(q['sql'].lstrip().upper().startswith(('INSERT ','UPDATE ','DELETE ')) for q in queries))
        self.client.force_login(self.denied)
        self.assertEqual(self.client.get(self.url).status_code,403)
        self.assertEqual(self.client.get(self.url,{'view':'technical'}).status_code,403)

    def test_municipal_summary_has_no_diagnostic_styles_or_long_details(self):
        response=self.client.get(self.url)
        self.assertContains(response,'data-layout-version="7"')
        self.assertContains(response,'dashboards/warehouse/summary.css?v=7')
        self.assertNotContains(response,'dashboards/warehouse/monitor.css')
        self.assertNotContains(response,'wh-simple')
        self.assertContains(response,'<details',count=1)
        self.assertNotContains(response,'class="wh-tabs"')
        self.assertContains(response,'class="cw-run-metrics"',count=1)
        self.assertContains(response,'class="cw-quality-strip"',count=1)
        self.assertContains(response,'class="cw-count"',count=3)

    def test_board_does_not_repeat_operational_data_or_expose_raw_audit(self):
        response=self.client.get(self.url)
        for private in ('PRIVATE-CITIZEN-COMMENT','PRIVATE-AUDIT-MESSAGE','PRIVATE-DETAILS',
            'PRIVATE-RAW-REASON','PRIVATE-RECORD-DATA','PRIVATE-CONNECTION-SECRET'):
            self.assertNotContains(response,private)
        self.assertNotContains(response,'مطابقة سجلات المصدر')
        self.assertNotContains(response,'توزيع مخرجات هذا التشغيل')
        self.assertNotContains(response,'توحيد القيم والتنسيقات والتفاصيل')

    def test_municipal_status_never_promises_unknown_quality(self):
        contexts=[
            {'latest':{'status':'succeeded'},'quality_available':False},
            {'latest':{'status':'succeeded'},'quality_available':True,'quality_error':True},
        ]
        for context in contexts:
            result=monitor.municipal_summary(context)
            self.assertEqual(result['check_tone'],'neutral')
            self.assertIn('غير متاحة',result['check_title'])
            self.assertNotIn('دون',result['check_text'])

    def test_municipal_status_requires_review_for_mismatches_and_issues(self):
        for change in ({'quality_mismatch':True},{'rejected_count_mismatch':True},
                       {'brief_alerts':1},{'selected':{'rejected':2}}):
            context={'latest':{'status':'succeeded'},'quality_available':True,**change}
            self.assertEqual(monitor.municipal_summary(context)['check_tone'],'warning')
        clean=monitor.municipal_summary({'latest':{'status':'succeeded'},'quality_available':True})
        self.assertEqual(clean['check_tone'],'success')

    def test_municipal_labels_keep_failure_and_freshness_separate(self):
        result=monitor.municipal_summary({'latest':{'status':'failed'},'last_success':{'id':1},
            'freshness':'old','freshness_hours':48,'recent_history':[{'status':'failed'},{'status':'running'},
            {'status':'succeeded','label':'نجح مع ملاحظات'}]})
        self.assertIn('48',result['action'])
        self.assertEqual(result['tone'],'warning')
        self.assertEqual(result['check_tone'],'danger')
        self.assertEqual([r['municipal_label'] for r in result['history']],
            ['لم يكتمل النقل','قيد النقل','اكتمل مع ملاحظات'])

    def test_municipal_page_excludes_technical_counters_and_jargon(self):
        response=self.client.get(self.url)
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'data-layout-version="7"')
        for text in ('حداثة اللقطة','مؤرشف','مرجعي','FactComplaint'):
            self.assertNotContains(response,text)
        self.assertEqual(len(response.context['municipal']['cards']),3)
        self.assertEqual(response.context['municipal']['cards'][0]['value'],2)
        self.assertContains(response,'مضى أكثر من 24 ساعة')

    def test_municipal_view_handles_empty_history_and_failed_inventory(self):
        m.ETLRun.objects.all().delete()
        response=self.client.get(self.url)
        self.assertContains(response,'لم يُسجَّل تحديث ناجح بعد')
        self.assertContains(response,'لا توجد تحديثات مسجّلة بعد')
        with self.assertLogs(monitor.logger,level='ERROR'), patch.object(monitor,'inventory',side_effect=DatabaseError('test')):
            response=self.client.get(self.url)
        self.assertContains(response,'أعداد البيانات غير متاحة')
        self.assertNotContains(response,'class="cw-count"')

    def test_warehouse_title_and_scope_are_separate_from_analysis(self):
        response=self.client.get(self.url)
        self.assertContains(response,'<h1>مستودع البيانات</h1>',count=1,html=True)
        self.assertContains(response,'ملخص المستودع')
        self.assertContains(response,'نتيجة الفحص')
        self.assertContains(response,'سجل آخر ثلاثة تحديثات')
        self.assertContains(response,'data-layout-version="7"',count=1)
        self.assertNotContains(response,'بيانات التحليل')
        self.assertNotContains(response,'البيانات المتاحة في التحليلات')

    def test_balanced_summary_restores_run_counts_with_their_scope(self):
        self.failed.delete()
        response=self.client.get(self.url)
        self.assertContains(response,'سجلات قُرئت من نظام البلدية')
        self.assertContains(response,'سجلات حُمّلت أو حُدّثت')
        self.assertContains(response,'1305')
        self.assertContains(response,'2000')
        self.assertContains(response,'ليست عدد بلاغات جديدة')
        self.assertTrue(response.context['display']['published'])
        self.assertEqual(response.context['display']['review_count'],2)
        self.assertEqual(response.context['display']['cards'][0]['value'],2)

    def test_public_panels_render_independently_without_javascript(self):
        markers={'overview':'class="cw-run-metrics"','quality':'class="cw-quality-counts"','tables':'class="cw-table-summary"'}
        for panel,marker in markers.items():
            response=self.client.get(self.url,{'panel':panel})
            self.assertEqual(response.status_code,200)
            self.assertContains(response,marker)
            for other,other_marker in markers.items():
                if panel!=other:
                    self.assertNotContains(response,other_marker)
            nav=response.content.decode().split('<nav class="cw-tabs"',1)[1].split('</nav>',1)[0]
            self.assertEqual(nav.count('aria-current="page"'),1)
            self.assertIn('panel='+panel,response.context['display']['refresh_url'])
        response=self.client.get(self.url,{'panel':'bad<script>'})
        self.assertEqual(response.context['display']['panel'],'overview')
        self.assertNotContains(response,'bad<script>')

    def test_table_counts_and_filters_include_reference_dimensions(self):
        for group,length in (('all',14),('facts',3),('dimensions',11),('not-a-table',14)):
            response=self.client.get(self.url,{'panel':'tables','table_group':group})
            data=response.context['display']
            self.assertEqual((data['table_count'],data['fact_count'],data['dimension_count']),(14,3,11))
            self.assertEqual(len(data['tables']),length)
            if group=='all':
                counts={row['label']:row['count'] for row in data['tables']}
                self.assertEqual(counts['البلاغات'],2)
                self.assertEqual(counts['الأولويات'],1)
            self.assertNotContains(response,'مؤرشف')
            self.assertNotContains(response,'مرجعي')

    def test_incomplete_run_does_not_present_default_zero_as_successful_load(self):
        response=self.client.get(self.url)
        data=response.context['display']
        self.assertFalse(data['published'])
        rejected=next(row for row in data['severity_rows'] if row['name']=='سجلات رُفض تحميلها')
        self.assertIsNone(rejected['count'])
        self.assertContains(response,'آخر نقل لم يكتمل')

    def test_quality_unknown_metadata_and_unknown_severity_stay_visible(self):
        run=m.ETLRun.objects.create(status='succeeded',started_at=self.now,finished_at=self.now)
        response=self.client.get(self.url,{'panel':'quality'})
        self.assertFalse(response.context['display']['quality_available'])
        self.assertIsNone(response.context['display']['severity_rows'][0]['count'])
        self.assertContains(response,'تفاصيل الفحص غير مسجّلة')
        m.ETLDataQualityIssue.objects.create(run=run,source_entity='complaints',source_record_id='1',rule_code='UNRECOGNIZED',severity='legacy',action='flag')
        response=self.client.get(self.url,{'panel':'quality'})
        self.assertEqual(response.context['display']['unknown_count'],1)
        self.assertEqual(response.context['display']['review_count'],1)
        self.assertContains(response,'ملاحظة غير مصنّفة')

    def test_all_public_panels_keep_permissions_privacy_and_read_only_queries(self):
        for panel in ('overview','quality','tables'):
            with CaptureQueriesContext(connection) as queries:
                response=self.client.get(self.url,{'panel':panel})
            self.assertFalse(any(q['sql'].lstrip().upper().startswith(('INSERT ','UPDATE ','DELETE ')) for q in queries))
            for secret in ('PRIVATE-CITIZEN-COMMENT','PRIVATE-AUDIT-MESSAGE','PRIVATE-DETAILS','PRIVATE-CONNECTION-SECRET'):
                self.assertNotContains(response,secret)
            self.client.force_login(self.denied)
            self.assertEqual(self.client.get(self.url,{'panel':panel}).status_code,403)
            self.client.force_login(self.admin)
