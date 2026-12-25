"""ETL transformations and warehouse publication on an isolated SQLite database."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
from pathlib import Path
import sys
import importlib.util
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "analytical_system"))
from django.conf import settings
settings.configure(INSTALLED_APPS=["warehouse"], DATABASES={"default":{"ENGINE":"django.db.backends.sqlite3","NAME":":memory:"}},
                   SECRET_KEY="isolated-etl-tests", USE_TZ=True, TIME_ZONE="Asia/Aden", DEFAULT_AUTO_FIELD="django.db.models.BigAutoField")
import django
django.setup()
from django.core.management import call_command
from django.db import transaction
from django.db.migrations.executor import MigrationExecutor
from django.db import connections
from django.test import TestCase
from warehouse import models as m
from warehouse.etl.load import Publisher
from warehouse.etl.transform import complaint_values, order_values, SourceDataError, minutes, historical_asset_id
from warehouse.etl import source
from warehouse.etl.quality import Quality, RULES, RULESET_VERSION, canonical, integer
from warehouse.etl.report import validate_snapshot, publication_report, write_report

NOW = datetime(2026,12,7,8,tzinfo=timezone.utc)
def at(minutes_): return NOW + timedelta(minutes=minutes_)


def dataset():
    return {
        "services":[dict(id=1,name_ar="النظافة",is_active=True,updated_at=at(0))],
        "categories":[dict(id=2,service_id=1,name_ar="نفايات",is_active=True,updated_at=at(0))],
        "districts":[dict(id=3,name_ar="معين",is_active=True,updated_at=at(0))],
        "neighborhoods":[dict(id=4,district_id=3,name_ar="الحي الأول",is_active=True,boundary_source="generated",updated_at=at(0))],
        "asset_types":[dict(id=5,service_id=1,name_ar="حاوية",is_active=True,updated_at=at(0))],
        "assets":[dict(id=6,asset_code="WASTE-0006",asset_type_id=5,name_ar="حاوية",status="operational",condition="unknown",updated_at=at(60))],
        "teams":[dict(id=7,name="فريق النظافة الأول",service_id=1,is_active=True,updated_at=at(0))],
        "workers":[dict(id=8,username="leader",first_name="قائد",last_name="الفريق",is_active=True)],
        "complaints":[dict(id=9,reference_number="CV-2026-ONE",service_id=1,category_id=2,asset_id=6,neighborhood_id=4,
            priority="high",status="resolved",created_at=at(0),updated_at=at(60),photo="photo.jpg",latitude=15.3,longitude=44.2,srid=4326),
            dict(id=19,reference_number="CV-2026-TWO",service_id=1,category_id=2,asset_id=None,neighborhood_id=None,
            priority="medium",status="under_review",created_at=at(2),updated_at=at(5),photo="",latitude=15.4,longitude=44.3,srid=4326)],
        "history":[dict(id=20,complaint_id=9,action="reviewed",changes={"priority":{"old_value":"medium","new_value":"high"}},created_at=at(5))],
        "feedback":[dict(id=21,complaint_id=9,rating=4,comment="تم الإصلاح، شكرًا",created_at=at(70),updated_at=at(70))],
        "orders":[dict(id=10,complaint_id=9,team_id=7,assigned_to_id=8,status="completed",scheduled_for=None,accepted_at=at(20),
            started_at=at(30),completed_at=at(60),completion_result="repaired",asset_condition_after="fair",completion_photo="after.jpg",created_at=at(10),updated_at=at(60))],
        "assignments":[],
        "queue":[dict(id=22,complaint_id=9,service_id=1,status="assigned",work_order_id=10,created_at=at(6),processed_at=at(10),updated_at=at(10)),
                 dict(id=23,complaint_id=19,service_id=1,status="waiting",work_order_id=None,created_at=at(40),processed_at=None,updated_at=at(40))],
    }


call_command("migrate", "warehouse", verbosity=0)


class ETLTests(TestCase):
    def setUp(self):
        self.data = dataset()
        # Django TestCase flushes data at the class boundary only; explicitly keep static seeds.
        m.DimAssetCondition.objects.update_or_create(code="unknown", defaults={"name_ar":"غير محددة","sort_order":0})

    def publish(self):
        return Publisher(self.data, at(180)).publish()

    def test_full_load_exact_facts_dimensions_and_no_rejections(self):
        run=self.publish()
        self.assertEqual(run.rows_rejected,0)
        self.assertEqual(run.status,"succeeded")
        self.assertEqual(m.FactComplaint.objects.count(),2)
        self.assertEqual(m.FactWorkOrder.objects.count(),1)
        self.assertEqual(m.FactAssetCondition.objects.count(),1)
        self.assertEqual(m.DimMaintenanceTeam.objects.get(source_id=7).name_ar,"فريق النظافة الأول")
        self.assertEqual(m.FactWorkOrder.objects.get(source_id=10).worker.source_id,8)

    def test_repeat_run_updates_without_duplicates(self):
        self.publish(); run=self.publish()
        self.assertEqual(run.rows_rejected,0)
        self.assertEqual(m.FactComplaint.objects.count(),2)
        self.assertEqual(m.FactWorkOrder.objects.count(),1)
        self.assertEqual(m.FactAssetCondition.objects.count(),1)

    def test_feedback_change_loaded_without_complaint_timestamp_change(self):
        self.publish()
        self.data["feedback"][0].update(rating=2,comment="تغير التقييم",updated_at=at(100))
        self.publish()
        fact=m.FactComplaint.objects.get(source_id=9)
        self.assertEqual(fact.feedback_rating,2)
        self.assertEqual(fact.feedback_comment,"تغير التقييم")
        self.assertIsNone(m.FactComplaint.objects.get(source_id=19).feedback_rating)

    def test_feedback_removal_clears_stale_values(self):
        self.publish(); self.data["feedback"]=[]; self.publish()
        fact=m.FactComplaint.objects.get(source_id=9)
        self.assertIsNone(fact.feedback_rating); self.assertEqual(fact.feedback_comment,"")

    def test_waiting_and_assigned_queue_metrics_are_separate(self):
        self.publish()
        done=m.FactComplaint.objects.get(source_id=9); waiting=m.FactComplaint.objects.get(source_id=19)
        self.assertFalse(done.is_waiting_for_team)
        self.assertEqual(done.queue_assigned_wait_minutes,Decimal("4.00"))
        self.assertTrue(waiting.is_waiting_for_team)
        self.assertEqual(waiting.active_queue_entered_at,at(40))
        self.assertIsNone(waiting.queue_assigned_wait_minutes)

    def test_queue_cancellation_updates_without_complaint_timestamp_change(self):
        self.publish()
        self.data["queue"][1].update(status="cancelled",processed_at=at(80),updated_at=at(80))
        self.publish()
        fact=m.FactComplaint.objects.get(source_id=19)
        self.assertFalse(fact.is_waiting_for_team); self.assertEqual(fact.queue_cancelled_count,1)
        self.assertEqual(fact.queue_cancelled_wait_minutes,Decimal("40.00"))

    def test_history_review_resolution_and_no_invented_suggestion(self):
        self.publish()
        fact=m.FactComplaint.objects.get(source_id=9)
        self.assertEqual(fact.first_reviewed_at,at(5)); self.assertEqual(fact.first_response_minutes,5)
        self.assertEqual(fact.first_resolved_at,at(60)); self.assertIsNone(fact.first_closed_at)
        self.assertEqual(fact.confirmed_priority_id,"high")
        self.assertIsNone(fact.suggested_priority_id); self.assertIsNone(fact.priority_changed)

    def test_partial_repair_does_not_invent_resolution(self):
        self.data["orders"][0]["completion_result"]="partially_repaired"
        self.data["complaints"][0]["status"]="under_review"
        self.publish()
        self.assertIsNone(m.FactComplaint.objects.get(source_id=9).first_resolved_at)
        self.assertEqual(m.FactWorkOrder.objects.get(source_id=10).status_id,"completed")

    def test_explicit_history_can_record_prior_resolution_after_reopening(self):
        self.data["orders"][0]["completion_result"]="partially_repaired"
        self.data["history"].append(dict(id=24,complaint_id=9,action="status_changed",changes='{"status":{"new_value":"resolved"}}',created_at=at(45)))
        self.publish()
        self.assertEqual(m.FactComplaint.objects.get(source_id=9).first_resolved_at,at(45))

    def test_unknown_current_condition_and_historical_condition_are_distinct(self):
        self.publish()
        self.assertEqual(m.DimAsset.objects.get(source_id=6).current_condition_id,"unknown")
        self.assertEqual(m.FactAssetCondition.objects.get(source_id=10).condition_after_id,"fair")
        self.assertEqual(m.DimLocation.objects.get(source_id=4).boundary_source,"generated")

    def test_completed_order_without_asset_creates_no_asset_observation(self):
        self.data["complaints"][0]["asset_id"]=None
        run=self.publish()
        self.assertEqual(run.rows_rejected,0); self.assertEqual(m.FactAssetCondition.objects.count(),0)

    def test_missing_completion_condition_creates_no_fabricated_observation(self):
        self.data["orders"][0]["asset_condition_after"]=""
        self.publish()
        self.assertEqual(m.FactAssetCondition.objects.count(),0)

    def test_reassignment_wait_has_explicit_two_denominators(self):
        self.data["workers"].append(dict(self.data["workers"][0],id=18,username="old_leader"))
        self.data["assignments"]=[dict(id=26,work_order_id=10,previous_assigned_to_id=18,new_assigned_to_id=8,created_at=at(15))]
        self.publish()
        fact=m.FactWorkOrder.objects.get(source_id=10)
        self.assertEqual(fact.reassignment_count,1); self.assertEqual(fact.acceptance_wait_minutes,10)
        self.assertEqual(fact.acceptance_after_last_assignment_minutes,5)

    def test_negative_times_reject_order_and_do_not_resolve_complaint(self):
        self.data["orders"][0]["accepted_at"]=at(0)
        run=self.publish()
        self.assertGreater(run.rows_rejected,0)
        self.assertEqual(m.FactWorkOrder.objects.count(),0)
        self.assertIsNone(m.FactComplaint.objects.get(source_id=9).first_resolved_at)

    def test_bad_rating_is_isolated_parent_stays_current(self):
        self.publish(); self.data["feedback"][0]["rating"]=0
        run=self.publish()
        self.assertEqual(run.rows_rejected,1)
        self.assertTrue(m.FactComplaint.objects.get(source_id=9).is_current_source_record)
        self.assertIsNone(m.FactComplaint.objects.get(source_id=9).feedback_rating)
        self.assertEqual(run.rejected_records.get().reason_code,"INVALID_FEEDBACK")

    def test_source_deletion_archives_old_fact_instead_of_dropping_it(self):
        self.publish(); self.data["complaints"]=[self.data["complaints"][0]]; self.data["queue"]=self.data["queue"][:1]
        self.publish()
        self.assertEqual(m.FactComplaint.objects.count(),2)
        self.assertFalse(m.FactComplaint.objects.get(source_id=19).is_current_source_record)

    def test_removed_source_dimension_is_archived_but_keeps_old_links(self):
        self.publish()
        self.data["orders"] = []
        self.data["queue"] = self.data["queue"][1:]
        self.data["teams"] = []
        self.publish()
        self.assertFalse(m.DimMaintenanceTeam.objects.get(source_id=7).is_current_source_record)
        self.assertFalse(m.FactWorkOrder.objects.get(source_id=10).is_current_source_record)
        self.assertEqual(m.FactWorkOrder.objects.get(source_id=10).team.source_id,7)

    def test_invalid_coordinates_reject_without_silently_relocating(self):
        self.data["complaints"][0]["latitude"]=95
        run=self.publish()
        self.assertGreaterEqual(run.rows_rejected,1)
        self.assertFalse(m.FactComplaint.objects.filter(source_id=9).exists())

    def test_empty_point_is_quarantined_without_aborting_other_rows(self):
        self.data["complaints"][0].update(latitude=None,longitude=None)
        run=self.publish()
        self.assertGreaterEqual(run.rows_rejected,1)
        self.assertTrue(m.FactComplaint.objects.filter(source_id=19).exists())

    def test_missing_dimension_rejected_and_legacy_team_not_guessed(self):
        self.data["orders"][0]["team_id"]=None
        self.publish()
        self.assertIsNone(m.FactWorkOrder.objects.get(source_id=10).team_id)

    def test_large_worker_names_fit_without_truncation(self):
        self.data["workers"][0].update(first_name="أ"*150,last_name="ب"*150)
        run=self.publish()
        self.assertEqual(run.rows_rejected,0)
        self.assertEqual(len(m.DimFieldWorker.objects.get(source_id=8).worker_label),301)

    def test_nullable_optional_locations_do_not_create_fake_neighborhoods(self):
        self.publish()
        self.assertIsNone(m.FactComplaint.objects.get(source_id=19).location_id)

    def test_dates_use_yemen_timezone(self):
        publisher=Publisher(self.data,at(180))
        day=publisher.date(datetime(2026,12,7,22,30,tzinfo=timezone.utc))
        self.assertEqual(day.date_key,20261208)

    def test_calendar_contains_full_contiguous_year(self):
        self.publish()
        self.assertEqual(m.DimDate.objects.count(),365)
        self.assertTrue(m.DimDate.objects.filter(date_key=20260101).exists())
        self.assertTrue(m.DimDate.objects.filter(date_key=20261231).exists())

    def test_empty_source_produces_a_complete_calendar_without_fake_facts(self):
        self.data={key:[] for key in self.data}
        run=self.publish()
        self.assertEqual(run.rows_rejected,0)
        self.assertEqual(m.DimDate.objects.count(),365)
        self.assertEqual(m.FactComplaint.objects.count(),0)

    def test_atomic_failure_retains_previous_publication_and_logs_failed_run(self):
        self.publish()
        with patch.object(Publisher,"facts",side_effect=RuntimeError("test failure")):
            with self.assertRaises(RuntimeError): self.publish()
        self.assertEqual(m.FactComplaint.objects.filter(is_current_source_record=True).count(),2)
        self.assertEqual(m.ETLRun.objects.filter(status="failed").count(),1)

    def test_snapshot_audit_records_counts_and_not_feedback_comment(self):
        run=self.publish()
        self.assertEqual(run.watermarks_after["source_counts"]["complaints"],2)
        self.assertEqual(run.watermarks_after["mode"],"full_snapshot_upsert")
        self.assertNotIn("شكرًا",str(run.watermarks_after))

    def test_duplicate_active_queue_is_rejected(self):
        self.data["queue"].append(dict(self.data["queue"][1],id=90))
        run=self.publish()
        self.assertGreater(run.rows_rejected,0)
        self.assertTrue(m.FactComplaint.objects.filter(source_id=19).exists())
        self.assertIsNone(m.FactComplaint.objects.get(source_id=19).is_waiting_for_team)

    def test_historical_asset_walks_back_later_change(self):
        complaint=dict(self.data["complaints"][0],asset_id=99)
        history=[dict(id=1,created_at=at(80),changes={"asset":{"old_value":6,"new_value":99}})]
        self.assertEqual(historical_asset_id(complaint,history,at(60)),6)

    def test_ambiguous_historical_asset_is_not_guessed(self):
        history=[dict(id=1,created_at=at(80),changes={"asset":{"old":"الحاوية القديمة","new":"الجديدة"}})]
        with self.assertRaises(SourceDataError): historical_asset_id(self.data["complaints"][0],history,at(60))



class QualityTests(TestCase):
    def setUp(self):
        self.data=dataset()
        self.data["districts"][0]["boundary_usable"]=True
        for row in self.data["complaints"]:
            row.update(covering_district_ids=[3],covering_neighborhood_ids=[4])
        self.data["neighborhoods"][0]["boundary_usable"]=True
        m.DimAssetCondition.objects.update_or_create(code="unknown",defaults={"name_ar":"غير محددة","sort_order":0})

    def publish(self): return Publisher(self.data,at(180)).publish()
    def fact(self,identity=9): return m.FactComplaint.objects.get(source_id=identity)
    def issues(self,run,code): return run.quality_issues.filter(rule_code=code)

    def test_contract_preserves_three_facts_eleven_dimensions(self):
        models=list(m.DimDate._meta.apps.get_app_config("warehouse").get_models())
        self.assertEqual(sum(c.__name__.startswith("Fact") for c in models),3)
        self.assertEqual(sum(c.__name__.startswith("Dim") for c in models),11)
        self.assertEqual(sum(c.__name__.startswith("ETL") for c in models),4)

    def test_normalized_arabic_priority_and_uppercase_status(self):
        self.data["complaints"][0].update(priority=" عالية ",status=" RESOLVED ")
        run=self.publish()
        self.assertEqual(self.fact().priority_id,"high")
        self.assertEqual(self.fact().status_id,"resolved")
        self.assertEqual(self.fact().data_quality_status,"corrected")
        self.assertTrue(self.issues(run,"NORMALIZED_VALUE").exists())

    def test_hyphenated_code_is_only_explicit_separator_normalization(self):
        self.data["complaints"][1]["status"]=" Under-Review "
        self.publish();self.assertEqual(self.fact(19).status_id,"under_review")

    def test_arabic_digits_rating_normalized_without_defaulting(self):
        self.data["feedback"][0]["rating"]=" ٤ "
        run=self.publish();self.assertEqual(self.fact().feedback_rating,4)
        self.assertTrue(self.issues(run,"NORMALIZED_VALUE").exists())

    def test_fractional_rating_is_rejected_not_rounded(self):
        self.data["feedback"][0]["rating"]=4.5
        run=self.publish();self.assertIsNone(self.fact().feedback_rating)
        self.assertEqual(self.fact().feedback_quality_status,"invalid")
        self.assertTrue(self.issues(run,"INVALID_FEEDBACK").exists())

    def test_boolean_rating_is_not_a_star(self):
        self.data["feedback"][0]["rating"]=True
        self.publish();self.assertIsNone(self.fact().feedback_rating)

    def test_comment_too_long_keeps_rating_and_never_truncates(self):
        self.data["feedback"][0]["comment"]="X"*1001
        run=self.publish();self.assertEqual(self.fact().feedback_rating,4)
        self.assertEqual(self.fact().feedback_comment,"")
        self.assertEqual(self.fact().feedback_quality_status,"warning")
        self.assertTrue(self.issues(run,"INVALID_COMMENT").exists())

    def test_missing_feedback_is_null_not_zero(self):
        self.data["feedback"]=[]
        self.publish();self.assertIsNone(self.fact().feedback_rating)
        self.assertEqual(self.fact().feedback_quality_status,"absent")

    def test_feedback_predating_complaint_is_isolated(self):
        self.data["feedback"][0]["created_at"]=at(-1)
        self.publish();self.assertTrue(self.fact().is_current_source_record)
        self.assertIsNone(self.fact().feedback_rating)

    def test_identical_duplicate_is_loaded_once_and_audited(self):
        self.data["complaints"].append(deepcopy(self.data["complaints"][0]))
        run=self.publish();self.assertEqual(m.FactComplaint.objects.count(),2)
        self.assertEqual(run.rows_rejected,0)
        self.assertTrue(self.issues(run,"DUPLICATE_IDENTICAL").exists())
        count=run.watermarks_after["data_quality"]["source_reconciliation"]["complaints"]
        self.assertEqual(count["extracted"],count["accepted_source_rows"]+count["quarantined_rows"]+count["identical_duplicates"])

    def test_conflicting_duplicate_does_not_choose_first_or_last(self):
        self.data["complaints"].append(dict(self.data["complaints"][0],priority="low"))
        run=self.publish();self.assertFalse(m.FactComplaint.objects.filter(source_id=9).exists())
        self.assertTrue(self.issues(run,"DUPLICATE_CONFLICT").exists())
        self.assertFalse(m.FactWorkOrder.objects.exists())

    def test_duplicate_business_reference_quarantines_both(self):
        self.data["complaints"][1]["reference_number"]=self.data["complaints"][0]["reference_number"]
        run=self.publish();self.assertEqual(m.FactComplaint.objects.count(),0)
        self.assertTrue(self.issues(run,"DUPLICATE_BUSINESS_KEY").exists())

    def test_duplicate_feedback_does_not_discard_complaint(self):
        self.data["feedback"].append(dict(self.data["feedback"][0],id=89,rating=1))
        run=self.publish();self.assertTrue(self.fact().is_current_source_record)
        self.assertIsNone(self.fact().feedback_rating)
        self.assertEqual(self.fact().feedback_quality_status,"invalid")

    def test_orphan_feedback_is_logged(self):
        self.data["feedback"][0]["complaint_id"]=999
        run=self.publish();self.assertTrue(self.issues(run,"MISSING_PARENT").exists())
        self.assertEqual(m.FactComplaint.objects.count(),2)

    def test_foreign_key_to_missing_asset_is_not_guessed(self):
        self.data["complaints"][0]["asset_id"]=999
        run=self.publish();self.assertFalse(m.FactComplaint.objects.filter(source_id=9).exists())
        self.assertTrue(self.issues(run,"MISSING_PARENT").exists())

    def test_malformed_history_does_not_discard_complaint_or_invent_earliest_event(self):
        self.data["history"][0]["changes"]="{oops"
        run=self.publish();fact=self.fact()
        self.assertFalse(fact.history_metrics_complete)
        self.assertIsNone(fact.first_resolved_at)
        self.assertIsNone(fact.first_reviewed_at)
        self.assertEqual(m.FactWorkOrder.objects.count(),1)
        self.assertEqual(m.FactAssetCondition.objects.count(),0)
        self.assertTrue(self.issues(run,"INVALID_HISTORY").exists())

    def test_unhashable_history_value_quarantined_without_crash(self):
        self.data["history"][0]["changes"]={"priority":{"new_value":["high"]}}
        self.publish();self.assertFalse(self.fact().history_metrics_complete)

    def test_history_before_complaint_marks_metrics_unknown(self):
        self.data["history"][0]["created_at"]=at(-1)
        self.publish();self.assertFalse(self.fact().history_metrics_complete)
        self.assertIsNone(self.fact().first_response_minutes)

    def test_invalid_queue_keeps_parent_with_unknown_not_false_waiting(self):
        self.data["queue"][1]["processed_at"]=at(50)
        run=self.publish();fact=self.fact(19)
        self.assertFalse(fact.queue_metrics_complete)
        self.assertIsNone(fact.is_waiting_for_team)
        self.assertIsNone(fact.queue_request_count)
        self.assertTrue(self.issues(run,"INVALID_QUEUE").exists())

    def test_queue_order_must_belong_to_same_complaint(self):
        self.data["queue"][0]["complaint_id"]=19
        self.publish();self.assertFalse(self.fact(19).queue_metrics_complete)

    def test_overlapping_cancelled_and_waiting_queue_is_ambiguous(self):
        self.data["queue"].append(dict(id=92,complaint_id=19,service_id=1,status="cancelled",work_order_id=None,created_at=at(30),processed_at=at(70),updated_at=at(70)))
        self.publish();self.assertIsNone(self.fact(19).queue_cancelled_count)

    def test_valid_cancel_and_request_cycle_counts_separately(self):
        self.data["queue"].append(dict(id=92,complaint_id=19,service_id=1,status="cancelled",work_order_id=None,created_at=at(20),processed_at=at(30),updated_at=at(30)))
        self.publish();fact=self.fact(19)
        self.assertTrue(fact.queue_metrics_complete);self.assertTrue(fact.is_waiting_for_team)
        self.assertEqual(fact.queue_request_count,2);self.assertEqual(fact.queue_cancelled_wait_minutes,10)

    def test_reassignment_to_same_worker_marks_unknown_summary(self):
        self.data["assignments"]=[dict(id=91,work_order_id=10,previous_assigned_to_id=8,new_assigned_to_id=8,created_at=at(15))]
        self.publish();fact=m.FactWorkOrder.objects.get(source_id=10)
        self.assertFalse(fact.reassignment_metrics_complete)
        self.assertIsNone(fact.reassignment_count)
        self.assertIsNone(fact.acceptance_after_last_assignment_minutes)
        self.assertEqual(fact.acceptance_wait_minutes,10)

    def test_chain_final_worker_must_match_work_order(self):
        self.data["workers"].append(dict(self.data["workers"][0],id=18,username="other"))
        self.data["assignments"]=[dict(id=91,work_order_id=10,previous_assigned_to_id=8,new_assigned_to_id=18,created_at=at(15))]
        self.publish();self.assertIsNone(m.FactWorkOrder.objects.get(source_id=10).reassignment_count)

    def test_completion_before_acceptance_rejects_order(self):
        self.data["orders"][0].update(started_at=None,completed_at=at(15))
        run=self.publish();self.assertFalse(m.FactWorkOrder.objects.exists())
        self.assertTrue(self.issues(run,"TIMESTAMP_ORDER").exists())

    def test_source_updated_before_milestone_rejected(self):
        self.data["orders"][0]["updated_at"]=at(40)
        run=self.publish();self.assertTrue(self.issues(run,"TIMESTAMP_ORDER").exists())
        self.assertFalse(m.FactWorkOrder.objects.exists())

    def test_future_created_at_is_rejected_without_shifting_clock(self):
        self.data["complaints"][1].update(created_at=at(500),updated_at=at(500))
        run=self.publish();self.assertFalse(m.FactComplaint.objects.filter(source_id=19).exists())
        self.assertTrue(self.issues(run,"INVALID_TIMESTAMP").exists())

    def test_future_schedule_is_allowed(self):
        self.data["orders"][0]["scheduled_for"]=at(500)
        self.publish();self.assertEqual(m.FactWorkOrder.objects.get(source_id=10).scheduled_for,at(500))

    def test_naive_required_time_rejected(self):
        self.data["complaints"][1]["created_at"]=datetime(2026,12,7,8)
        self.publish();self.assertFalse(m.FactComplaint.objects.filter(source_id=19).exists())

    def test_aware_iso_date_is_accepted_without_timezone_guess(self):
        self.data["complaints"][1]["created_at"]="2026-12-07T11:02:00+03:00"
        self.publish();self.assertEqual(self.fact(19).submitted_at,at(2))

    def test_invalid_optional_schedule_is_omitted(self):
        self.data["orders"][0]["scheduled_for"]="not a date"
        run=self.publish();self.assertIsNone(m.FactWorkOrder.objects.get(source_id=10).scheduled_for)
        self.assertTrue(self.issues(run,"OPTIONAL_TIMESTAMP_INVALID").exists())

    def test_legacy_missing_start_is_not_zero_execution(self):
        self.data["orders"][0]["started_at"]=None
        run=self.publish();self.assertIsNone(m.FactWorkOrder.objects.get(source_id=10).execution_minutes)
        self.assertTrue(self.issues(run,"MISSING_MILESTONE").exists())

    def test_unknown_completion_result_not_assumed_repaired(self):
        self.data["orders"][0]["completion_result"]="probably repaired"
        run=self.publish();self.assertIsNone(self.fact().first_resolved_at)
        self.assertIsNone(m.FactWorkOrder.objects.get(source_id=10).completion_result_id)
        self.assertTrue(self.issues(run,"INVALID_OPTIONAL_CODE").exists())

    def test_unknown_required_priority_is_rejected(self):
        self.data["complaints"][0]["priority"]="important-ish"
        run=self.publish();self.assertFalse(m.FactComplaint.objects.filter(source_id=9).exists())
        self.assertTrue(self.issues(run,"INVALID_CODE").exists())

    def test_asset_condition_unknown_and_bad_code_are_different(self):
        self.data["assets"][0]["condition"]="excellent-ish"
        run=self.publish();self.assertIsNone(m.DimAsset.objects.get(source_id=6).current_condition_id)
        self.assertTrue(self.issues(run,"INVALID_OPTIONAL_CODE").exists())

    def test_nonfinite_coordinates_quarantined(self):
        for coordinate in (float("nan"),float("inf"),float("-inf")):
            with self.subTest(coordinate=coordinate):
                self.data["complaints"][1]["latitude"]=coordinate
                clean=Quality(at(180)).prepare(self.data)
                self.assertNotIn(19,[r["id"] for r in clean["complaints"]])

    def test_wrong_srid_does_not_autoreproject_or_swap_coordinates(self):
        self.data["complaints"][1]["srid"]=3857
        self.publish();self.assertFalse(m.FactComplaint.objects.filter(source_id=19).exists())

    def test_inside_scope_and_boundary_inclusion_metadata(self):
        self.publish();self.assertEqual(self.fact().spatial_quality_status,"inside")

    def test_outside_scope_is_retained_flagged_never_relocated(self):
        self.data["complaints"][1]["covering_district_ids"]=[]
        run=self.publish();fact=self.fact(19)
        self.assertEqual(fact.spatial_quality_status,"outside")
        self.assertEqual(fact.latitude,Decimal("15.4000000"))
        self.assertTrue(self.issues(run,"SPATIAL_OUTSIDE").exists())

    def test_missing_or_invalid_boundary_means_unchecked(self):
        self.data["districts"][0]["boundary_usable"]=False
        run=self.publish();self.assertEqual(self.fact().spatial_quality_status,"unchecked")
        self.assertTrue(self.issues(run,"BOUNDARY_UNUSABLE").exists())

    def test_unique_official_neighborhood_corrected_only_in_warehouse(self):
        self.data["neighborhoods"][0]["boundary_source"]="official"
        before=deepcopy(self.data)
        run=self.publish();self.assertEqual(self.fact(19).location.source_id,4)
        self.assertIsNone(self.data["complaints"][1]["neighborhood_id"])
        self.assertEqual(self.data,before)
        self.assertTrue(self.issues(run,"NEIGHBORHOOD_CORRECTED").exists())

    def test_generated_boundary_not_used_to_guess_neighborhood(self):
        run=self.publish();self.assertIsNone(self.fact(19).location_id)
        self.assertTrue(self.issues(run,"NEIGHBORHOOD_AMBIGUOUS").exists())

    def test_multiple_official_candidates_are_not_resolved_by_smallest_pk(self):
        self.data["neighborhoods"][0]["boundary_source"]="official"
        self.data["neighborhoods"].append(dict(self.data["neighborhoods"][0],id=14,name_ar="حي ثان"))
        self.data["complaints"][1]["covering_neighborhood_ids"]=[4,14]
        self.publish();self.assertIsNone(self.fact(19).location_id)

    def test_arabic_identifiers_become_exact_integer_references(self):
        self.data["complaints"][1]["id"]="١٩"
        self.publish();self.assertTrue(m.FactComplaint.objects.filter(source_id=19).exists())

    def test_extremely_large_id_quarantined_without_sql_overflow(self):
        self.data["complaints"][1]["id"]=10**110
        run=self.publish();self.assertTrue(self.issues(run,"INVALID_ID").exists())

    def test_false_string_does_not_become_truthy_active_flag(self):
        self.data["teams"][0]["is_active"]="false"
        self.publish();self.assertFalse(m.DimMaintenanceTeam.objects.get(source_id=7).is_active)

    def test_invalid_boolean_is_not_guessed(self):
        self.data["teams"][0]["is_active"]="maybe"
        run=self.publish();self.assertTrue(self.issues(run,"INVALID_BOOLEAN").exists())

    def test_cross_service_category_rejected(self):
        self.data["services"].append(dict(self.data["services"][0],id=11,name_ar="مياه"))
        self.data["categories"][0]["service_id"]=11
        run=self.publish();self.assertTrue(self.issues(run,"RELATION_MISMATCH").exists())
        self.assertFalse(m.FactComplaint.objects.filter(source_id=9).exists())

    def test_worker_role_is_checked_when_projected(self):
        self.data["workers"][0]["role"]="citizen"
        run=self.publish();self.assertFalse(m.FactWorkOrder.objects.exists())
        self.assertTrue(self.issues(run,"RELATION_MISMATCH").exists())

    def test_inactive_historical_team_retained_with_warning(self):
        self.data["teams"][0]["is_active"]=False
        run=self.publish();self.assertEqual(m.FactWorkOrder.objects.count(),1)
        self.assertTrue(self.issues(run,"INACTIVE_REFERENCE").exists())

    def test_missing_schema_column_fails_before_publication(self):
        self.publish();self.data["complaints"][0].pop("updated_at")
        with self.assertRaises(SourceDataError): self.publish()
        self.assertEqual(m.FactComplaint.objects.filter(is_current_source_record=True).count(),2)
        self.assertEqual(m.ETLRun.objects.filter(status="failed").count(),1)

    def test_extra_unknown_entity_fails_closed(self):
        self.data["not_part_of_contract"]=[]
        with self.assertRaises(SourceDataError): self.publish()

    def test_quality_report_no_comments_passwords_or_html_injection(self):
        self.data["feedback"][0]["comment"]="SECRET CITIZEN COMMENT <script>alert(1)</script>"
        run=self.publish();report=publication_report(run)
        self.assertNotIn("SECRET CITIZEN",json.dumps(report))
        with tempfile.TemporaryDirectory() as directory:
            path=write_report(report,Path(directory)/"report.json")
            self.assertTrue(path.with_suffix(".html").is_file())
            self.assertNotIn("<script>",path.with_suffix(".html").read_text(encoding="utf-8"))

    def test_validation_does_not_write_warehouse_or_source(self):
        before=deepcopy(self.data)
        report=validate_snapshot(self.data,at(180))
        self.assertEqual(report["mode"],"validation_only_no_writes")
        self.assertEqual(m.ETLRun.objects.count(),0)
        self.assertEqual(m.FactComplaint.objects.count(),0)
        self.assertEqual(self.data,before)

    def test_export_existing_audit_does_not_reload_source_or_create_run(self):
        self.publish()
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"audit.json"
            call_command("export_etl_quality_report",report=str(path),stdout=StringIO())
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["mode"],"published")
            self.assertTrue(path.with_suffix(".html").is_file())
        self.assertEqual(m.ETLRun.objects.count(),1)

    def test_issue_rule_codes_are_documented_and_audit_is_persisted(self):
        self.data["feedback"][0]["rating"]=0
        run=self.publish()
        self.assertTrue(run.quality_issues.exists())
        self.assertTrue(all(i.rule_code in RULES for i in run.quality_issues.all()))
        self.assertEqual(run.watermarks_after["data_quality"]["ruleset_version"],"cityvoice-dq-2.1")

    def test_publication_reconciliation_detects_unaccounted_row_and_rolls_back(self):
        self.publish()
        original=Publisher.facts
        def broken(publisher):
            original(publisher)
            m.FactComplaint.objects.filter(source_id=9).update(is_current_source_record=False)
        with patch.object(Publisher,"facts",broken):
            with self.assertRaises(SourceDataError): self.publish()
        self.assertEqual(m.FactComplaint.objects.filter(is_current_source_record=True).count(),2)

    def test_feedback_before_observed_solution_retained_with_review_flag(self):
        self.data["feedback"][0]["created_at"]=at(50)
        run=self.publish()
        self.assertEqual(self.fact().feedback_rating,4)
        self.assertEqual(self.fact().feedback_quality_status,"warning")
        self.assertTrue(run.quality_issues.filter(field_name="feedback_before_observed_resolution").exists())

    def test_non_submitted_complaint_without_history_has_unknown_earliest_event(self):
        self.data["history"]=[]
        run=self.publish();self.assertFalse(self.fact().history_metrics_complete)
        self.assertIsNone(self.fact().first_resolved_at)
        self.assertTrue(self.issues(run,"MISSING_HISTORY").exists())

    def test_history_display_only_asset_change_not_guessed(self):
        self.data["history"].append(dict(id=93,complaint_id=9,action="updated",created_at=at(80),changes={"asset":{"old":"old asset","new":"new asset"}}))
        run=self.publish();self.assertEqual(m.FactWorkOrder.objects.count(),1)
        self.assertEqual(m.FactAssetCondition.objects.count(),0)
        self.assertTrue(run.rejected_records.filter(reason_code="historical_asset_not_identifiable").exists())

    def test_normalized_historical_asset_id_preserves_old_binding(self):
        self.data["history"].append(dict(id=93,complaint_id=9,action="updated",created_at=at(80),changes={"asset":{"old_value":"٦","new_value":6}}))
        run=self.publish();self.assertEqual(m.FactAssetCondition.objects.get(source_id=10).asset.source_id,6)
        self.assertTrue(self.issues(run,"NORMALIZED_VALUE").exists())

    def test_status_change_without_payload_is_incomplete(self):
        self.data["history"].append(dict(id=93,complaint_id=9,action="status_changed",created_at=at(80),changes={}))
        self.publish();self.assertFalse(self.fact().history_metrics_complete)

    def test_inconsistent_assigned_state_cannot_create_completion_observation(self):
        self.data["orders"][0]["status"]="assigned"
        run=self.publish();self.assertEqual(m.FactAssetCondition.objects.count(),0)
        self.assertIsNone(m.FactWorkOrder.objects.get(source_id=10).work_order_cycle_minutes)
        self.assertTrue(self.issues(run,"STATE_MISMATCH").exists())

    def test_explicit_unknown_scope_fails_without_publishing(self):
        with self.assertRaises(SourceDataError): Publisher(self.data,at(180),scope_district_id=888).publish()
        self.assertEqual(m.FactComplaint.objects.count(),0)

    def test_sql_geospatial_predicate_is_guarded_and_uses_covers(self):
        query=source.QUERIES["complaints"]
        self.assertIn("ST_Covers",query)
        self.assertIn("ST_IsValid",query)
        self.assertIn("CASE WHEN",query)
        self.assertNotIn("ST_MakeValid",query)


class AdapterTests(unittest.TestCase):
    def test_launcher_passes_settings_in_memory_and_check_flag(self):
        spec=importlib.util.spec_from_file_location("etl_launcher",ROOT/"run_cityvoice_etl.py")
        launcher=importlib.util.module_from_spec(spec); spec.loader.exec_module(launcher)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for name in ("operational_system","analytical_system"):
                (root/name).mkdir(); (root/name/"manage.py").write_text("")
            launcher.__file__=str(root/"run_cityvoice_etl.py")
            config={"ENGINE":"django.contrib.gis.db.backends.postgis","NAME":"operational","PASSWORD":"private-test-secret"}
            result=SimpleNamespace(returncode=0,stdout="23 objects imported\n"+launcher.MARKER+json.dumps(config)+"\n")
            output=StringIO()
            with patch.object(sys,"argv",["run_cityvoice_etl.py","--check"]), patch.object(launcher.subprocess,"run",side_effect=[result,SimpleNamespace(returncode=0)]) as run, patch("sys.stdout",output):
                self.assertEqual(launcher.main(),0)
            call=run.call_args_list[1]
            self.assertIn("--check-only",call.args[0])
            self.assertNotIn(config["PASSWORD"],str(call.args))
            self.assertEqual(json.loads(call.kwargs["input"])["PASSWORD"],config["PASSWORD"])
            self.assertNotIn(config["PASSWORD"],output.getvalue())

    def test_source_postgis_connection_is_forced_read_only(self):
        target=MagicMock(vendor="postgresql",settings_dict={"NAME":"cityvoice_warehouse","OPTIONS":{}})
        fake=MagicMock(); fake.__getitem__.return_value=target; fake.databases={}
        with patch.object(source,"connections",fake):
            source.configure_source({"ENGINE":"django.contrib.gis.db.backends.postgis","NAME":"cityvoice_operational","OPTIONS":{}})
        self.assertIn("default_transaction_read_only=on",fake.databases[source.SOURCE_ALIAS]["OPTIONS"]["options"])
        self.assertEqual(fake.databases[source.SOURCE_ALIAS]["ENGINE"],"django.db.backends.postgresql")

    def test_same_database_configuration_is_refused(self):
        target=MagicMock(vendor="postgresql",settings_dict={"NAME":"same"})
        fake=MagicMock(); fake.__getitem__.return_value=target
        with patch.object(source,"connections",fake), self.assertRaises(ValueError):
            source.configure_source({"ENGINE":"django.db.backends.postgresql","NAME":"same"})

    def test_all_source_statements_are_selects(self):
        self.assertTrue(all(query.strip().upper().startswith("SELECT") for query in source.QUERIES.values()))

    def test_upgrade_0006_to_0007_preserves_existing_dimension(self):
        executor=MigrationExecutor(connections["default"])
        executor.migrate([("warehouse","0006_seed_unknown_asset_condition")])
        old_apps=executor.loader.project_state([("warehouse","0006_seed_unknown_asset_condition")]).apps
        old=old_apps.get_model("warehouse","DimFieldWorker")
        old.objects.create(source_id=888,worker_label="existing leader",is_active=True)
        try:
            executor=MigrationExecutor(connections["default"])
            executor.migrate([("warehouse","0007_data_quality_contract")])
            worker=m.DimFieldWorker.objects.get(source_id=888)
            self.assertEqual(worker.worker_label,"existing leader")
            self.assertEqual(worker.data_quality_status,"unchecked")
        finally:
            executor=MigrationExecutor(connections["default"])
            executor.migrate([("warehouse","0008_etl_incremental_state")])
            m.DimFieldWorker.objects.filter(source_id=888).delete()

    def test_source_snapshot_sets_repeatable_read_before_queries(self):
        cursor=MagicMock();cursor.fetchone.return_value=(NOW,);cursor.fetchall.return_value=[];cursor.description=[]
        connection=MagicMock();connection.cursor.return_value.__enter__.return_value=cursor
        fake=MagicMock();fake.__getitem__.return_value=connection
        with patch.object(source,"connections",fake),patch.object(source.transaction,"atomic"):
            with source.source_snapshot() as (data,cutoff):
                self.assertEqual(cutoff,NOW)
                self.assertEqual(set(data),set(source.QUERIES))
        self.assertEqual(cursor.execute.call_args_list[0].args[0],"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")

    def test_migrations_match_models(self):
        call_command("check",verbosity=0)
        call_command("makemigrations","warehouse",check=True,dry_run=True,verbosity=0)




from copy import deepcopy
from unittest.mock import patch
base = sys.modules[__name__]
from warehouse.etl.incremental_plan import PublicationPlan
from warehouse.etl.change_contract import TABLES
from warehouse.etl.report import publication_report

class IncrementalPublicationTests(base.TestCase):
    def setUp(self):
        self.data=base.dataset()
        base.m.DimAssetCondition.objects.update_or_create(code='unknown',defaults={'name_ar':'غير محددة','sort_order':0})
        self.first=base.Publisher(self.data,base.at(180)).publish()

    def delta(self,cids=(),changed=None,checkpoint=None):
        data=deepcopy(self.data);cids=set(cids)
        data['complaints']=[r for r in data['complaints'] if r['id'] in cids]
        for e in ('history','feedback','orders','queue'):data[e]=[r for r in data[e] if r['complaint_id'] in cids]
        orderids={r['id'] for r in data['orders']}
        data['assignments']=[r for r in data['assignments'] if r['work_order_id'] in orderids]
        affected={e:set() for e in TABLES};affected['complaints']=cids
        for e,ids in (changed or {}).items():affected[e]=set(ids)
        plan=PublicationPlan(affected,event_ids=[100],previous_run_id=self.first.pk,checkpoint=checkpoint)
        return base.Publisher(data,base.at(240),plan=plan).publish()

    def untouched(self):
        f=base.m.FactComplaint.objects.get(source_id=19)
        return (f.pk,f.warehouse_updated_at,f.last_etl_run_id,f.is_current_source_record,f.status_id)

    def test_new_complaint_added_without_touching_older_facts(self):
        before=list(base.m.FactComplaint.objects.order_by('source_id').values())
        self.data['complaints'].append(dict(self.data['complaints'][1],id=29,reference_number='CV-2026-NEW',status='submitted',created_at=base.at(200),updated_at=base.at(200)))
        run=self.delta([29]);self.assertEqual(run.rows_rejected,0)
        self.assertEqual(base.m.FactComplaint.objects.filter(is_current_source_record=True).count(),3)
        self.assertEqual(list(base.m.FactComplaint.objects.exclude(source_id=29).order_by('source_id').values()),before)
        self.assertEqual(run.rows_loaded,1)

    def test_feedback_change_without_parent_timestamp_is_applied(self):
        old=self.untouched();stamp=self.data['complaints'][0]['updated_at']
        self.data['feedback'][0].update(rating=2,comment='تقييم معدل',updated_at=base.at(190))
        run=self.delta([9]);f=base.m.FactComplaint.objects.get(source_id=9)
        self.assertEqual(f.feedback_rating,2);self.assertEqual(self.untouched(),old)
        self.assertEqual(self.data['complaints'][0]['updated_at'],stamp)
        self.assertEqual(run.watermarks_after['mode'],'incremental_cdc')

    def test_feedback_delete_clears_previous_rating(self):
        self.data['feedback']=[];self.delta([9]);self.assertIsNone(base.m.FactComplaint.objects.get(source_id=9).feedback_rating)

    def test_order_delete_archives_order_and_condition_only_for_parent(self):
        old=self.untouched();self.data['orders']=[];self.data['queue']=[]
        self.delta([9]);self.assertFalse(base.m.FactWorkOrder.objects.get(source_id=10).is_current_source_record)
        self.assertFalse(base.m.FactAssetCondition.objects.get(source_id=10).is_current_source_record)
        self.assertEqual(old,self.untouched())

    def test_complaint_delete_archives_selected_family_not_unrelated(self):
        old=self.untouched()
        self.data['complaints']=[r for r in self.data['complaints'] if r['id']!=9]
        for e in ('history','orders','feedback','queue'):self.data[e]=[r for r in self.data[e] if r['complaint_id']!=9]
        self.delta([9]);self.assertFalse(base.m.FactComplaint.objects.get(source_id=9).is_current_source_record)
        self.assertEqual(old,self.untouched())

    def test_queue_cancel_updates_metrics_without_reloading_other_complaint(self):
        old=base.m.FactComplaint.objects.get(source_id=9).last_etl_run_id
        self.data['queue'][1].update(status='cancelled',processed_at=base.at(190),updated_at=base.at(190))
        self.delta([19]);f=base.m.FactComplaint.objects.get(source_id=19)
        self.assertFalse(f.is_waiting_for_team);self.assertEqual(f.queue_cancelled_count,1)
        self.assertEqual(base.m.FactComplaint.objects.get(source_id=9).last_etl_run_id,old)

    def test_context_dimensions_are_reused_without_timestamp_change(self):
        old=list(base.m.DimAsset.objects.values());self.delta([9]);self.assertEqual(list(base.m.DimAsset.objects.values()),old)

    def test_changed_dimension_updates_its_label(self):
        self.data['assets'][0]['name_ar']='أصل معدل'
        self.delta([],changed={'assets':[6]});self.assertEqual(base.m.DimAsset.objects.get(source_id=6).name_ar,'أصل معدل')

    def test_deleted_dimension_is_archived_not_removed(self):
        self.data['assets']=[]
        # There are no affected facts in this publisher-only fixture. Real CDC
        # expansion includes dependent complaints before publishing a deletion.
        self.data['complaints']=[];self.data['orders']=[];self.data['history']=[];self.data['feedback']=[];self.data['queue']=[]
        self.delta([],changed={'assets':[6]});self.assertFalse(base.m.DimAsset.objects.get(source_id=6).is_current_source_record)

    def test_no_events_means_zero_data_writes(self):
        before=list(base.m.FactComplaint.objects.values())
        empty={e:[] for e in TABLES};plan=PublicationPlan({e:set() for e in TABLES})
        run=base.Publisher(empty,base.at(240),plan=plan).publish()
        self.assertEqual(run.rows_extracted,0);self.assertEqual(run.rows_loaded,0)
        self.assertEqual(list(base.m.FactComplaint.objects.values()),before)
        self.assertEqual(run.watermarks_after['warehouse_current_counts']['FactComplaint'],2)

    def test_replayed_events_do_not_duplicate_facts(self):
        self.delta([9]);self.delta([9]);self.assertEqual(base.m.FactComplaint.objects.count(),2)
        self.assertEqual(base.m.FactWorkOrder.objects.count(),1);self.assertEqual(base.m.FactAssetCondition.objects.count(),1)

    def test_previous_run_history_is_retained(self):
        self.delta([9]);self.assertTrue(base.m.ETLRun.objects.filter(pk=self.first.pk,status='succeeded').exists())
        self.assertEqual(base.m.ETLRun.objects.count(),2)

    def test_invalid_changed_record_does_not_archive_unaffected_complaint(self):
        old=self.untouched();self.data['complaints'][0]['priority']='invalid'
        run=self.delta([9]);self.assertGreater(run.rows_rejected,0)
        self.assertFalse(base.m.FactComplaint.objects.get(source_id=9).is_current_source_record)
        self.assertEqual(self.untouched(),old)

    def test_checkpoint_failure_rolls_back_data_and_retains_failure_audit(self):
        before=list(base.m.FactComplaint.objects.order_by('id').values());self.data['feedback'][0]['rating']=1
        def fail(run):raise RuntimeError('simulated checkpoint write failure')
        with self.assertRaises(RuntimeError):self.delta([9],checkpoint=fail)
        self.assertEqual(list(base.m.FactComplaint.objects.order_by('id').values()),before)
        self.assertEqual(base.m.ETLRun.objects.order_by('-id').first().status,'failed')

    def test_checkpoint_is_saved_atomically_with_the_run(self):
        import uuid
        def save(run):base.m.ETLIncrementalState.objects.create(source_identity='a'*64,tracker_epoch=uuid.uuid4(),last_successful_run=run,last_successful_cutoff=run.source_cutoff_at)
        run=self.delta([9],checkpoint=save)
        self.assertEqual(base.m.ETLIncrementalState.objects.get().last_successful_run_id,run.pk)

    def test_publication_report_marks_delta_and_total_counts_separately(self):
        report=publication_report(self.delta([9]));self.assertEqual(report['load_mode'],'incremental_cdc')
        self.assertEqual(report['loaded_counts']['FactComplaint'],1)
        self.assertEqual(report['warehouse_current_counts']['FactComplaint'],2)

    def test_full_refresh_plan_keeps_legacy_publication_semantics(self):
        plan=PublicationPlan({e:{r['id'] for r in rows} for e,rows in self.data.items()},full=True)
        run=base.Publisher(self.data,base.at(240),plan=plan).publish()
        self.assertEqual(run.rows_rejected,0);self.assertEqual(run.watermarks_after['mode'],'full_snapshot_upsert')
        self.assertEqual(run.watermarks_after['warehouse_current_counts']['FactComplaint'],2)

    def test_historical_asset_change_includes_its_observation_parent(self):
        from warehouse.etl.incremental_source import DeltaReader
        old=base.m.DimAsset.objects.get(source_id=6)
        old.pk=None;old.source_id=99;old.asset_code='HISTORIC-99';old.save()
        base.m.FactAssetCondition.objects.filter(source_id=10).update(asset=old)
        reader=DeltaReader(None)
        reader.ids=lambda *args:set()
        def fetch(entity,ids=None,parent_field=None,parent_ids=None):
            rows=deepcopy(self.data[entity])
            if ids is not None:rows=[r for r in rows if r['id'] in ids]
            if parent_ids is not None:rows=[r for r in rows if r[parent_field] in parent_ids]
            return rows
        reader.fetch=fetch
        data,affected=reader.read([{'id':1,'entity':'assets','record_id':99,'operation':'D','changed_fields':[], 'old_links':{},'new_links':{}}])
        self.assertEqual(affected['complaints'],{9})
        self.assertEqual([r['id'] for r in data['complaints']],[9])


"""Additional isolated SQLite publication tests; uses the existing ETL test setup."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
base = sys.modules[__name__]


def marker(**overrides):
    result = {
        "demo_seed": "cityvoice_selected_lifecycle_v1", "photo_id": "N001",
        "catalog_sha256": "a" * 64, "source_sha256": "b" * 64,
        "payload_sha256": "c" * 64, "synthetic_complaint": True,
        "location_is_simulated": True, "initial_asset_id": 6,
    }
    result.update(overrides)
    return result


class HistoryMetadataPublicationTests(base.TestCase):
    def setUp(self):
        self.data = base.dataset()
        base.m.DimAssetCondition.objects.update_or_create(
            code="unknown", defaults={"name_ar": "غير محددة", "sort_order": 0})

    def add_marker(self, changes=None, action="submitted"):
        self.data["history"].append(dict(
            id=100, complaint_id=9, action=action,
            changes=marker() if changes is None else changes, created_at=base.at(0)))

    def publish(self):
        return base.Publisher(self.data, base.at(180)).publish()

    def rejected_marker(self, changes, action="submitted"):
        self.add_marker(changes, action)
        run = self.publish()
        self.assertTrue(run.rejected_records.filter(
            source_entity="history", source_record_id="100", reason_code="INVALID_HISTORY").exists())
        self.assertFalse(base.m.FactComplaint.objects.get(source_id=9).history_metrics_complete)

    def test_valid_metadata_object_retained_and_history_complete(self):
        self.add_marker()
        run = self.publish()
        self.assertEqual(run.rows_rejected, 0)
        self.assertTrue(base.m.FactComplaint.objects.get(source_id=9).history_metrics_complete)

    def test_new_ruleset_version_persisted_exactly(self):
        self.add_marker()
        run = self.publish()
        self.assertEqual(base.RULESET_VERSION, "cityvoice-dq-2.1")
        self.assertEqual(run.watermarks_after["data_quality"]["ruleset_version"], "cityvoice-dq-2.1")

    def test_postgresql_json_string_accepted_without_mutating_source(self):
        self.add_marker(json.dumps(marker()))
        before = deepcopy(self.data)
        run = self.publish()
        self.assertEqual(run.rows_rejected, 0)
        self.assertEqual(self.data, before)

    def test_previous_selected_photos_metadata_supported(self):
        values = marker(demo_seed="cityvoice_selected_photos_20261212_v1", source_filename="صور/asset_photo.jpg")
        del values["catalog_sha256"]
        del values["initial_asset_id"]
        self.add_marker(values)
        self.assertEqual(self.publish().rows_rejected, 0)

    def test_ordinary_field_changes_still_validated_with_metadata(self):
        values = marker()
        values["priority"] = {"new_value": "made_up_priority"}
        self.rejected_marker(values)

    def test_unknown_scalar_is_not_hidden_as_metadata(self):
        self.rejected_marker(marker(unrecognized="arbitrary text"))

    def test_invalid_metadata_hash_rejected(self):
        self.rejected_marker(marker(source_sha256="broken"))

    def test_text_boolean_metadata_rejected(self):
        self.rejected_marker(marker(synthetic_complaint="true"))

    def test_boolean_asset_identity_rejected(self):
        self.rejected_marker(marker(initial_asset_id=True))

    def test_zero_metadata_asset_identity_rejected(self):
        self.rejected_marker(marker(initial_asset_id=0))

    def test_incomplete_metadata_rejected(self):
        values = marker()
        del values["payload_sha256"]
        self.rejected_marker(values)

    def test_metadata_on_non_submission_action_rejected(self):
        self.rejected_marker(marker(), action="reviewed")

    def test_normal_status_event_remains_supported(self):
        self.data["history"].append(dict(id=101, complaint_id=9, action="status_changed",
            changes={"status": {"old_value": "in_progress", "new_value": "resolved"}}, created_at=base.at(60)))
        self.add_marker()
        run = self.publish()
        self.assertEqual(run.rows_rejected, 0)
        self.assertEqual(base.m.FactComplaint.objects.get(source_id=9).first_resolved_at, base.at(60))

    def test_null_asset_metadata_does_not_create_asset_observation(self):
        self.data["complaints"][0]["asset_id"] = None
        self.add_marker(marker(initial_asset_id=None))
        run = self.publish()
        self.assertEqual(run.rows_rejected, 0)
        self.assertEqual(base.m.FactAssetCondition.objects.count(), 0)

    def test_metadata_does_not_supply_an_asset_missing_from_complaint(self):
        self.data["complaints"][0]["asset_id"] = None
        self.add_marker(marker(initial_asset_id=6))
        run = self.publish()
        self.assertEqual(run.rows_rejected, 0)
        self.assertEqual(base.m.FactAssetCondition.objects.count(), 0)

    def test_linked_asset_observation_restored_when_history_is_complete(self):
        self.add_marker()
        run = self.publish()
        self.assertEqual(run.rows_rejected, 0)
        self.assertEqual(base.m.FactAssetCondition.objects.get(source_id=10).asset.source_id, 6)

    def test_response_metrics_restored(self):
        self.add_marker()
        self.publish()
        fact = base.m.FactComplaint.objects.get(source_id=9)
        self.assertEqual(fact.first_reviewed_at, base.at(5))
        self.assertEqual(fact.first_response_minutes, 5)
        self.assertIsNotNone(fact.first_resolved_at)

    def test_asset_in_filename_is_not_an_asset_change(self):
        self.data["complaints"][0]["asset_id"] = None
        self.add_marker(marker(initial_asset_id=None, source_filename="asset_street.jpg"))
        self.assertEqual(self.publish().rows_rejected, 0)
        self.assertEqual(base.m.FactAssetCondition.objects.count(), 0)

    def test_real_later_asset_change_still_used(self):
        self.data["complaints"][0]["asset_id"] = None
        self.add_marker()
        self.data["history"].append(dict(id=101, complaint_id=9, action="updated",
            created_at=base.at(80), changes={"asset": {"old_value": 6, "new_value": None}}))
        self.assertEqual(self.publish().rows_rejected, 0)
        self.assertEqual(base.m.FactAssetCondition.objects.get(source_id=10).asset.source_id, 6)

    def test_ambiguous_real_asset_change_not_guessed(self):
        self.add_marker()
        self.data["history"].append(dict(id=101, complaint_id=9, action="updated",
            created_at=base.at(80), changes={"asset": {"old": "old asset", "new": "new asset"}}))
        run = self.publish()
        self.assertTrue(run.rejected_records.filter(reason_code="historical_asset_not_identifiable").exists())

    def test_broken_json_still_rejected(self):
        self.rejected_marker("{oops")

    def test_status_changed_without_status_still_rejected(self):
        self.rejected_marker({}, action="status_changed")

    def test_empty_legacy_submission_still_supported(self):
        self.add_marker({})
        self.assertEqual(self.publish().rows_rejected, 0)

    def test_repeat_publication_does_not_duplicate_facts(self):
        self.add_marker()
        self.publish()
        self.assertEqual(self.publish().rows_rejected, 0)
        self.assertEqual(base.m.FactComplaint.objects.count(), 2)
        self.assertEqual(base.m.FactWorkOrder.objects.count(), 1)
        self.assertEqual(base.m.FactAssetCondition.objects.count(), 1)

    def test_removed_source_complaint_marked_not_current(self):
        self.add_marker()
        self.publish()
        self.data["complaints"] = [r for r in self.data["complaints"] if r["id"] != 19]
        self.data["queue"] = [r for r in self.data["queue"] if r["complaint_id"] != 19]
        self.assertEqual(self.publish().rows_rejected, 0)
        self.assertFalse(base.m.FactComplaint.objects.get(source_id=19).is_current_source_record)


if __name__ == "__main__":
    unittest.main(verbosity=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
