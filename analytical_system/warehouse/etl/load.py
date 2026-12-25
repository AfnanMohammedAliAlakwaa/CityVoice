"""Publish one source snapshot as a single destination transaction."""
from collections import Counter
from datetime import date, timedelta
from django.core.exceptions import ValidationError
from django.db import DataError, IntegrityError, transaction
from django.utils import timezone
from .. import models as m
from .quality import Quality, RULESET_VERSION
from .transform import (
    PRIORITIES, COMPLAINT_STATUSES, ORDER_STATUSES, CONDITIONS, SourceDataError,
    complaint_values, order_values, historical_asset_id, grouped, latest, timestamp, require,
)

MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
WEEKDAYS = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]


def date_defaults(day):
    return dict(full_date=day, year=day.year, quarter=(day.month-1)//3+1,
        month=day.month, month_name_ar=MONTHS[day.month-1], day=day.day,
        weekday=day.isoweekday(), weekday_name_ar=WEEKDAYS[day.weekday()], year_month=day.strftime("%Y-%m"))


class Publisher:
    def __init__(self, data, cutoff, database="default", scope_district_id=None, plan=None):
        self.data, self.cutoff, self.database = data, timestamp(cutoff), database
        self.quality = Quality(self.cutoff, scope_district_id)
        self.original_counts = {entity:len(rows) for entity,rows in data.items()}
        self.loaded = Counter()
        self.rejected = []
        self.maps = {}
        self.dates = {}
        self.plan = plan

    def reject(self, entity, row, error):
        if isinstance(error, SourceDataError):
            reason = str(error)
        elif isinstance(error, ValidationError):
            reason = "invalid_warehouse_fields:" + ",".join(sorted(getattr(error, "message_dict", {}).keys()))
        else:
            reason = "invalid_relationship_or_constraint"
        self.quality.issue(entity,row,"WAREHOUSE_REJECTION",action="quarantine",severity="error",
                           details={"reason_code":reason.split(":")[0][:60]})
        self.rejected.append(dict(
            source_entity=entity, source_record_id=str(row.get("id", "")),
            reason_code=reason.split(":")[0][:60], reason=reason,
            record_data={"source_id": row.get("id")},
        ))

    def upsert(self, model, row, values):
        if self.plan is not None:
            reused = self.plan.reuse(model,row['id'])
            if reused is not None:
                return reused
        values = dict(values, warehouse_updated_at=self.cutoff)
        if issubclass(model, (m.WarehouseFact, m.SourceDimension)):
            values["is_current_source_record"] = True
            entity = {"DimServiceCategory":"categories", "DimLocation":"neighborhoods", "DimAsset":"assets",
                      "DimFieldWorker":"workers", "DimMaintenanceTeam":"teams", "FactComplaint":"complaints",
                      "FactWorkOrder":"orders", "FactAssetCondition":"orders"}[model.__name__]
            values["data_quality_status"] = self.quality.status(entity,row["id"])
        if issubclass(model, m.WarehouseFact):
            values["last_etl_run"] = self.run
        # Savepoints allow one rejected row without partially changing that row.
        with transaction.atomic(using=self.database):
            instance = model(source_id=row["id"], **values)
            instance._state.db = self.database
            instance.full_clean(validate_unique=False)
            obj, _ = model.objects.using(self.database).update_or_create(source_id=row["id"], defaults=values)
        self.loaded[model.__name__] += 1
        if self.plan is not None:
            self.plan.record_write(model,row["id"])
        return obj

    def attempt(self, model, row, callback):
        try:
            return self.upsert(model, row, callback())
        except (SourceDataError, ValidationError, IntegrityError, DataError, KeyError, TypeError, ValueError) as error:
            self.reject(model.__name__, row, error)
            return None

    def related(self, name, source_id, optional=False):
        if source_id is None and optional:
            return None
        result = self.maps[name].get(source_id)
        require(result is not None, f"missing_dimension:{name}")
        return result

    def date(self, when):
        if when is None:
            return None
        day = timezone.localtime(timestamp(when), timezone.get_fixed_timezone(180)).date()
        key = day.year * 10000 + day.month * 100 + day.day
        if key not in self.dates:
            obj, _ = m.DimDate.objects.using(self.database).update_or_create(
                date_key=key, defaults=date_defaults(day),
            )
            self.dates[key] = obj
        return self.dates[key]

    def calendar(self):
        days = list(m.DimDate.objects.using(self.database).values_list("full_date", flat=True))
        existing=set(days)
        days.append(timezone.localtime(self.cutoff, timezone.get_fixed_timezone(180)).date())
        first, last = date(min(days).year,1,1), date(max(days).year,12,31)
        new=[]
        while first<=last:
            if first not in existing:
                new.append(m.DimDate(date_key=int(first.strftime("%Y%m%d")), **date_defaults(first)))
            first+=timedelta(days=1)
        m.DimDate.objects.using(self.database).bulk_create(new,batch_size=500,ignore_conflicts=True)

    def static_dimensions(self):
        for model, values in ((m.DimPriority, PRIORITIES), (m.DimComplaintStatus, COMPLAINT_STATUSES), (m.DimWorkOrderStatus, ORDER_STATUSES)):
            for sort, (code, label) in enumerate(values.items(), 1):
                model.objects.using(self.database).update_or_create(code=code, defaults={"name_ar": label, "sort_order": sort})

    def dimensions(self):
        d = self.data
        services = {r["id"]: r for r in d["services"]}
        districts = {r["id"]: r for r in d["districts"]}
        types = {r["id"]: r for r in d["asset_types"]}
        self.maps = {name: {} for name in ("category", "location", "asset", "worker", "team")}
        for row in d["categories"]:
            def category(row=row):
                service = services[row["service_id"]]
                return dict(source_service_id=service["id"], service_name_ar=service["name_ar"],
                    category_name_ar=row["name_ar"], is_active=row["is_active"] and service["is_active"],
                    source_updated_at=latest(row["updated_at"], service["updated_at"]))
            obj = self.attempt(m.DimServiceCategory, row, category)
            if obj: self.maps["category"][row["id"]] = obj
        for row in d["neighborhoods"]:
            def location(row=row):
                district = districts[row["district_id"]]
                require(row["boundary_source"] in {"unknown", "official", "generated"}, "unknown_boundary_source")
                return dict(source_district_id=district["id"], district_name_ar=district["name_ar"],
                    neighborhood_name_ar=row["name_ar"], boundary_source=row["boundary_source"],
                    source_updated_at=latest(row["updated_at"], district["updated_at"]))
            obj = self.attempt(m.DimLocation, row, location)
            if obj: self.maps["location"][row["id"]] = obj
        for row in d["assets"]:
            def asset(row=row):
                kind = types[row["asset_type_id"]]
                services[kind["service_id"]]
                condition = row["condition"] or None
                require(condition is None or condition in CONDITIONS | {"unknown"}, "unknown_asset_condition")
                return dict(asset_code=row["asset_code"], name_ar=row["name_ar"], source_asset_type_id=kind["id"],
                    asset_type_name_ar=kind["name_ar"], source_service_id=kind["service_id"], current_status_code=row["status"],
                    current_condition_id=condition, source_updated_at=latest(row["updated_at"], kind["updated_at"]))
            obj = self.attempt(m.DimAsset, row, asset)
            if obj: self.maps["asset"][row["id"]] = obj
        for row in d["workers"]:
            def worker(row=row):
                label = " ".join(part.strip() for part in (row["first_name"], row["last_name"]) if part.strip()) or row["username"]
                return dict(worker_label=label, is_active=row["is_active"], source_updated_at=None)
            obj = self.attempt(m.DimFieldWorker, row, worker)
            if obj: self.maps["worker"][row["id"]] = obj
        for row in d["teams"]:
            def team(row=row):
                services[row["service_id"]]
                return dict(name_ar=row["name"], source_service_id=row["service_id"],
                            is_active=row["is_active"], source_updated_at=row["updated_at"])
            obj = self.attempt(m.DimMaintenanceTeam, row, team)
            if obj: self.maps["team"][row["id"]] = obj

    def facts(self):
        d = self.data
        complaints = {r["id"]: r for r in d["complaints"]}
        histories = grouped(d["history"], "complaint_id")
        queues = grouped(d["queue"], "complaint_id")
        assignments = grouped(d["assignments"], "work_order_id")
        feedback = {r["complaint_id"]: r for r in d["feedback"]}
        require(len(feedback) == len(d["feedback"]), "duplicate_feedback_records")
        orders = {r["complaint_id"]: r for r in d["orders"]}
        order_ids = {r["id"]: r for r in d["orders"]}
        require(len(orders) == len(d["orders"]), "multiple_orders_per_complaint")
        parsed_orders = {}
        loaded_complaints = set()
        for row in d["orders"]:
            try:
                parsed_orders[row["id"]] = order_values(row, complaints[row["complaint_id"]], assignments[row["id"]])
            except (SourceDataError, KeyError, ValueError, TypeError) as error:
                self.reject("FactWorkOrder", row, error)
        for row in d["complaints"]:
            def values(row=row):
                order = orders.get(row["id"])
                if order and order["id"] not in parsed_orders: order = None
                for entry in queues[row["id"]]:
                    if entry["status"] == "assigned":
                        bound = order_ids.get(entry.get("work_order_id"))
                        require(bound is not None and bound["complaint_id"] == row["id"], "queue_order_complaint_mismatch")
                val = complaint_values(row, histories[row["id"]], queues[row["id"]], feedback.get(row["id"]), order)
                require(not val["is_waiting_for_team"] or orders.get(row["id"]) is None, "waiting_complaint_already_has_order")
                category = self.related("category", row["category_id"])
                require(category.source_service_id == row["service_id"], "category_service_mismatch")
                asset = self.related("asset", row["asset_id"], optional=True)
                require(asset is None or asset.source_service_id == row["service_id"], "asset_service_mismatch")
                val.update(service_category=category, location=self.related("location", row["neighborhood_id"], optional=True),
                    asset=asset, submitted_date=self.date(val["submitted_at"]), first_closed_date=self.date(val["first_closed_at"]),
                    first_resolved_date=self.date(val["first_resolved_at"]), feedback_date=self.date(val["feedback_created_at"]))
                return val
            fact = self.attempt(m.FactComplaint, row, values)
            if fact: loaded_complaints.add(row["id"])
        for row in d["orders"]:
            if row["id"] not in parsed_orders: continue
            complaint = complaints[row["complaint_id"]]
            if complaint["id"] not in loaded_complaints:
                self.reject("FactWorkOrder",row,SourceDataError("invalid_parent_complaint"))
                continue
            def values(row=row, complaint=complaint):
                val = dict(parsed_orders[row["id"]])
                category = self.related("category", complaint["category_id"])
                require(category.source_service_id == complaint["service_id"] and complaint["priority"] in PRIORITIES, "invalid_order_complaint")
                team = self.related("team", row["team_id"], optional=True)
                require(team is None or team.source_service_id == complaint["service_id"], "team_service_mismatch")
                val.update(service_category=category, location=self.related("location", complaint["neighborhood_id"], optional=True),
                    asset=self.related("asset", complaint["asset_id"], optional=True), worker=self.related("worker", row["assigned_to_id"]), team=team,
                    created_date=self.date(val["created_at"]), accepted_date=self.date(val["accepted_at"]),
                    started_date=self.date(val["started_at"]), completed_date=self.date(val["completed_at"]))
                return val
            fact = self.attempt(m.FactWorkOrder, row, values)
            if fact is None or row["status"] != "completed" or row.get("asset_condition_after") not in CONDITIONS:
                continue
            if complaint.get("_history_incomplete"):
                self.quality.issue("orders",row,"INVALID_HISTORY","asset_at_completion","omit_observation")
                continue
            def observation(row=row, complaint=complaint, fact=fact):
                asset_id = historical_asset_id(complaint, histories[complaint["id"]], row["completed_at"])
                asset = self.related("asset", asset_id, optional=True)
                require(asset is not None, "completed_order_has_no_documented_asset")
                require(asset.source_service_id == complaint["service_id"], "historical_asset_service_mismatch")
                return dict(source_complaint_id=complaint["id"], asset=asset, service_category=fact.service_category,
                    location=fact.location, worker=fact.worker, team=fact.team, observed_date=self.date(row["completed_at"]),
                    observed_at=row["completed_at"], condition_after_id=row["asset_condition_after"],
                    completion_result_id=row.get("completion_result") or None, source_updated_at=row["updated_at"])
            # No source asset is a normal case: an unlinked complaint yields no asset observation.
            if complaint.get("asset_id") is None and not any(
                    isinstance(e.get("changes"), dict) and "asset" in e["changes"]
                    for e in histories[complaint["id"]]):
                continue
            self.attempt(m.FactAssetCondition, row, observation)

    def publish(self):
        before = {"web_job_id":self.plan.web_job_id} if self.plan is not None and getattr(self.plan,'web_job_id',None) else {}
        run = m.ETLRun.objects.using(self.database).create(source_cutoff_at=self.cutoff,watermarks_before=before)
        self.run = run
        try:
            self.data = self.quality.prepare(self.data)
            self.rejected.extend(self.quality.rejected)
            with transaction.atomic(using=self.database):
                if self.plan is not None:
                    self.plan.prepare(self)
                else:
                    for model in (m.FactComplaint,m.FactWorkOrder,m.FactAssetCondition,m.DimServiceCategory,
                                  m.DimLocation,m.DimAsset,m.DimFieldWorker,m.DimMaintenanceTeam):
                        model.objects.using(self.database).filter(is_current_source_record=True).update(is_current_source_record=False)
                if self.plan is None or self.plan.full:
                    self.static_dimensions()
                self.dimensions()
                self.facts()
                if self.plan is None or self.plan.full or any(self.loaded.values()):
                    self.calendar()
                if self.plan is not None:
                    self.plan.reconcile(self)
                else:
                    for model in (m.FactComplaint,m.FactWorkOrder,m.FactAssetCondition,m.DimServiceCategory,
                                  m.DimLocation,m.DimAsset,m.DimFieldWorker,m.DimMaintenanceTeam):
                        require(model.objects.using(self.database).filter(is_current_source_record=True).count()
                                == self.loaded[model.__name__],"RECONCILIATION_FAILED:"+model.__name__)
                m.ETLDataQualityIssue.objects.using(self.database).bulk_create([
                    m.ETLDataQualityIssue(run=run,**values) for values in self.quality.issues
                ])
                m.ETLRejectedRecord.objects.using(self.database).bulk_create([
                    m.ETLRejectedRecord(run=run, **values) for values in self.rejected
                ])
                run.status = m.ETLRun.Status.SUCCEEDED
                run.finished_at = timezone.now()
                run.rows_extracted = sum(self.original_counts.values())
                run.rows_loaded = sum(self.loaded.values())
                run.rows_rejected = len(self.rejected)
                run.watermarks_after = {
                    "mode": "full_snapshot_upsert", "source_cutoff_at": self.cutoff.isoformat(),
                    "source_counts": self.original_counts,
                    "data_quality": self.quality.summary(),
                    "loaded_counts": dict(self.loaded), "date_dimension_rows": m.DimDate.objects.using(self.database).count(),
                }
                run.error_summary = f"Rejected rows: {len(self.rejected)}; see ETLRejectedRecord." if self.rejected else ""
                if self.plan is not None:
                    run.watermarks_before.update({"previous_successful_run":self.plan.previous_run_id})
                    run.watermarks_after.update(self.plan.metadata())
                run.save(using=self.database)
                if self.plan is not None and self.plan.checkpoint is not None:
                    self.plan.checkpoint(run)
            return run
        except Exception as error:
            # The publication transaction rolled back; the audit row remains.
            m.ETLRun.objects.using(self.database).filter(pk=run.pk).update(
                status=m.ETLRun.Status.FAILED, finished_at=timezone.now(),
                error_summary=("Publication failed (" + (str(error).split(":")[0][:80] if isinstance(error,SourceDataError) else "system_error") + "); previous successful warehouse snapshot retained."),
                watermarks_after={"data_quality":self.quality.summary()},
            )
            raise
