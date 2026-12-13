"""Reporting queries on an isolated SQLite warehouse, including retained rows."""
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
