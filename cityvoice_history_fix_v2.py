"""CityVoice ETL history metadata fix (cityvoice-dq-2.1).

Place this file in CityVoice beside analytical_system and operational_system.
Run --check to inspect file compatibility, then --apply to test, back up, and
replace quality.py, load.py, and the version assertion in the ETL test file.
Tests use isolated in-memory SQLite.
This script never connects to your operational or warehouse database.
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

FIX_BUILD = "CV-HISTORY-V2"
HERE = Path(__file__).resolve().parent
ORIGINAL_HASHES = {'analytical_system/warehouse/etl/quality.py': '69044aea33e6fffd86cdd944547c8c5fac1d7a980a20a1335ad8ad1b7be8a1ef', 'analytical_system/warehouse/etl/load.py': '4fad0fa2a34e64636dd881596b906790efb4524a4be715be752f1fea87d40ef8', 'verify_cityvoice_etl.py': 'ba4810fb74ab98858e3569776a80e57ef5a2d512837f7407d1c10d643820f2fc'}
PATCHES = {
'analytical_system/warehouse/etl/quality.py': r'''"""Versioned source data contract. No source mutation, fuzzy matching or invented facts."""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import json
import re
import unicodedata

from .transform import (PRIORITIES, COMPLAINT_STATUSES, ORDER_STATUSES, CONDITIONS,
                        RESULTS, SourceDataError, timestamp, minutes, queue_metrics)

RULESET_VERSION = "cityvoice-dq-2.1"
FUTURE_TOLERANCE_SECONDS = 300  # clock skew only, not business dates
ENTITIES = ("services", "categories", "districts", "neighborhoods", "asset_types",
            "assets", "teams", "workers", "complaints", "history", "feedback",
            "orders", "assignments", "queue")
# Stable rule codes form the audit contract. No original comments/credentials in logs.
RULES = {
 "NORMALIZED_VALUE": "Safe explicit code/number/boolean/outer whitespace normalization",
 "INVALID_ID": "Identity/reference must be a positive integer; no rounding or guessed ID",
 "DUPLICATE_IDENTICAL": "Identical repeated source identity collapsed once",
 "DUPLICATE_CONFLICT": "Conflicting source identity: all versions quarantined",
 "DUPLICATE_BUSINESS_KEY": "Ambiguous unique business key: all conflicting rows quarantined",
 "INVALID_CODE": "Required code outside explicit dictionary quarantined",
 "INVALID_OPTIONAL_CODE": "Unknown optional code omitted with warning; original source retained",
 "INVALID_TEXT": "Required name/reference missing or overlong; no truncation",
 "INVALID_BOOLEAN": "Only actual boolean or explicit true/false/1/0 representations accepted",
 "INVALID_TIMESTAMP": "Required timestamp absent/naive/invalid, before 1900, after 2100 or future beyond 300-second clock tolerance",
 "OPTIONAL_TIMESTAMP_INVALID": "Invalid optional timestamp omitted with warning",
 "TIMESTAMP_ORDER": "updated_at or event precedes its documented parent/start",
 "MISSING_PARENT": "Referenced source entity does not exist in accepted source set",
 "RELATION_MISMATCH": "Service/category/asset/team/queue/order relationship inconsistent",
 "MISSING_HISTORY": "No available action history for a non-submitted complaint; earliest-event metrics unknown",
 "INVALID_HISTORY": "History payload/action invalid; history-derived metrics marked incomplete",
 "INVALID_FEEDBACK": "Rating outside integer 1..5, duplicate, orphan or inconsistent date",
 "INVALID_COMMENT": "Overlong/non-text feedback comment omitted; valid rating preserved",
 "INVALID_QUEUE": "Invalid queue state/binding/timing; parent retained with unknown queue metrics",
 "INVALID_ASSIGNMENT": "Invalid reassignment: summary marked incomplete, parent retained",
 "MISSING_MILESTONE": "Required optional legacy milestone absent: no invented timestamp",
 "STATE_MISMATCH": "State and recorded milestones/result disagree; review required",
 "INACTIVE_REFERENCE": "Inactive historical reference retained; never treated as current availability",
 "SPATIAL_UNCHECKED": "District boundary absent/invalid/ambiguous; geographic scope not verified",
 "SPATIAL_OUTSIDE": "Valid coordinates outside configured district: flag, do not relocate",
 "NEIGHBORHOOD_MISMATCH": "Assigned neighborhood inconsistent with valid covering boundaries",
 "NEIGHBORHOOD_CORRECTED": "Unique official valid neighborhood used in warehouse only",
 "NEIGHBORHOOD_AMBIGUOUS": "Multiple/approximate candidates: no automatic neighborhood guess",
 "BOUNDARY_UNUSABLE": "Boundary missing, empty, invalid or wrong SRID; do not repair source",
 "INVALID_COORDINATES": "Missing/nonfinite/out-of-range/wrong-SRID point quarantined",
 "WAREHOUSE_REJECTION": "Warehouse field/foreign-key/check constraint rejected destination row",
 "RECONCILIATION_FAILED": "Published current row counts must match successful upsert counts",
}


def key(value):
    text = unicodedata.normalize("NFKC", str(value)).strip().casefold()
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"[\s-]+", "_", text)


def integer(value):
    if isinstance(value, bool):
        raise ValueError("bool is not an integer identity/rating")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        normalized = "".join(str(unicodedata.digit(c)) if c.isdecimal() else c for c in value.strip())
        if re.fullmatch(r"[0-9]+", normalized):
            return int(normalized)
    raise ValueError("not an exact integer")


def canonical(value, allowed):
    table = {key(code): code for code in allowed}
    if isinstance(allowed, dict):
        table.update({key(label): code for code, label in allowed.items()})
    # Only the documented source labels, never similarity/fuzzy translation.
    table.update({key(k): v for k, v in {
        "تم الإصلاح بالكامل":"repaired", "تم الإصلاح جزئيًا":"partially_repaired", "تعذر الإصلاح":"not_repaired",
        "جيدة":"good", "مقبولة":"fair", "سيئة":"poor", "حرجة":"critical", "غير محددة":"unknown",
        "بانتظار توفر فريق":"waiting", "تم الإسناد":"assigned", "ملغي":"cancelled",
    }.items() if v in allowed})
    return table.get(key(value)) if value is not None else None


HISTORY_IMPORT_METADATA = frozenset({
    "demo_seed", "photo_id", "catalog_sha256", "source_sha256", "payload_sha256",
    "source_filename", "synthetic_complaint", "location_is_simulated", "initial_asset_id",
})


def validate_history_changes(changes, action):
    """Accept documented import provenance, without treating it as business changes.

    Ordinary changes still require object entries and the existing status/asset
    validation. Metadata is retained unchanged for audit/idempotence and never
    supplies a status, timestamp, priority, or historical asset observation.
    """
    if not isinstance(changes, dict):
        raise ValueError("INVALID_HISTORY:changes")
    metadata = set(changes) & HISTORY_IMPORT_METADATA
    if metadata:
        required = {"demo_seed", "photo_id", "source_sha256", "payload_sha256",
                    "synthetic_complaint", "location_is_simulated"}
        if action != "submitted" or not required.issubset(changes):
            raise ValueError("INVALID_HISTORY:import_metadata")
        if not isinstance(changes["demo_seed"], str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", changes["demo_seed"]):
            raise ValueError("INVALID_HISTORY:import_metadata")
        if not isinstance(changes["photo_id"], str) or not re.fullmatch(r"[A-Z][0-9]{3}", changes["photo_id"]):
            raise ValueError("INVALID_HISTORY:import_metadata")
        for name in ("source_sha256", "payload_sha256", "catalog_sha256"):
            if name in changes and (not isinstance(changes[name], str) or not re.fullmatch(r"[0-9a-f]{64}", changes[name])):
                raise ValueError("INVALID_HISTORY:import_metadata")
        for name in ("synthetic_complaint", "location_is_simulated"):
            if changes[name] is not True:
                raise ValueError("INVALID_HISTORY:import_metadata")
        if "source_filename" in changes and (not isinstance(changes["source_filename"], str)
                or not 1 <= len(changes["source_filename"]) <= 1024):
            raise ValueError("INVALID_HISTORY:import_metadata")
        asset = changes.get("initial_asset_id")
        if asset is not None and (type(asset) is not int or not 1 <= asset <= 9223372036854775807):
            raise ValueError("INVALID_HISTORY:import_metadata")
    if any(name not in HISTORY_IMPORT_METADATA and not isinstance(value, dict)
           for name, value in changes.items()):
        raise ValueError("INVALID_HISTORY:changes")


class Quality:
    def __init__(self, cutoff, scope_district_id=None):
        self.cutoff = timestamp(cutoff)
        self.scope_district_id = scope_district_id
        self.issues = []
        self.rejected = []
        self.states = {}
        self.incomplete = defaultdict(set)
        self.counts = {}

    def issue(self, entity, row, rule, field="", action="flag", severity="warning", details=None):
        assert rule in RULES, rule
        identity = str(row.get("id", ""))[:100]
        self.issues.append(dict(source_entity=entity, source_record_id=identity,
            rule_code=rule, field_name=field, severity=severity, action=action,
            message=RULES[rule], details=details or {}))
        previous = self.states.get((entity, identity), "clean")
        state = "corrected" if severity == "info" else "warning"
        self.states[(entity, identity)] = "warning" if previous == "warning" else state

    def reject(self, entity, row, rule, field=""):
        self.issue(entity, row, rule, field, "quarantine", "error")
        self.rejected.append(dict(source_entity=entity, source_record_id=str(row.get("id", ""))[:80],
            reason_code=rule, reason=RULES[rule], record_data={"source_id": str(row.get("id", ""))[:100]}))
        parent = {"history":("history", "complaint_id"), "feedback":("feedback", "complaint_id"),
                  "queue":("queue", "complaint_id"), "assignments":("assignments", "work_order_id")}.get(entity)
        if parent:
            value=row.get(parent[1])
            try: value=integer(value)
            except (ValueError,TypeError): pass
            self.incomplete[parent[0]].add(value)

    def status(self, entity, identity):
        return self.states.get((entity, str(identity)), "clean")

    def summary(self):
        return {"ruleset_version":RULESET_VERSION, "future_tolerance_seconds":FUTURE_TOLERANCE_SECONDS,
                "issues_by_severity":dict(Counter(i["severity"] for i in self.issues)),
                "issues_by_rule":dict(Counter(i["rule_code"] for i in self.issues)),
                "source_reconciliation":self.counts}

    def corrected(self, entity, row, field, new):
        if row.get(field) != new or type(row.get(field)) is not type(new):
            # Report field name + rule only. Free text/PII is not copied into quality logs.
            row[field] = new
            self.issue(entity, row, "NORMALIZED_VALUE", field, "normalize", "info")

    def prepare(self, source):
        if set(source) != set(ENTITIES) or any(not isinstance(source[e], list) for e in ENTITIES):
            raise SourceDataError("source_contract_missing_or_unexpected_entity")
        required={
          "services":{"id","name_ar","is_active","updated_at"},
          "categories":{"id","service_id","name_ar","is_active","updated_at"},
          "districts":{"id","name_ar","is_active","updated_at"},
          "neighborhoods":{"id","district_id","name_ar","is_active","boundary_source","updated_at"},
          "asset_types":{"id","service_id","name_ar","is_active","updated_at"},
          "assets":{"id","asset_code","asset_type_id","name_ar","status","condition","updated_at"},
          "teams":{"id","name","service_id","is_active","updated_at"},
          "workers":{"id","username","first_name","last_name","is_active"},
          "complaints":{"id","reference_number","service_id","category_id","asset_id","neighborhood_id","priority","status","created_at","updated_at","photo","latitude","longitude","srid"},
          "history":{"id","complaint_id","action","changes","created_at"},
          "feedback":{"id","complaint_id","rating","comment","created_at","updated_at"},
          "orders":{"id","complaint_id","team_id","assigned_to_id","status","scheduled_for","accepted_at","started_at","completed_at","completion_result","asset_condition_after","completion_photo","created_at","updated_at"},
          "assignments":{"id","work_order_id","previous_assigned_to_id","new_assigned_to_id","created_at"},
          "queue":{"id","complaint_id","service_id","status","work_order_id","created_at","processed_at","updated_at"},
        }
        if any(not isinstance(row,dict) or not required[e].issubset(row) for e in ENTITIES for row in source[e]):
            raise SourceDataError("source_contract_missing_columns")
        data = deepcopy(source)
        maps = {}
        for entity in ENTITIES:
            accepted = []
            invalid = 0
            for row in data[entity]:
                try:
                    if not isinstance(row, dict):
                        raise SourceDataError("source_contract_non_object_row")
                    self.normalize(entity, row)
                    accepted.append(row)
                except (ValueError, TypeError, InvalidOperation) as error:
                    if not isinstance(row, dict):
                        raise
                    code, _, field = str(error).partition(":")
                    self.reject(entity, row, code if code in RULES else "INVALID_TEXT", field)
                    invalid += 1
            buckets = defaultdict(list)
            for row in accepted:
                buckets[row["id"]].append(row)
            unique = []
            deduped = 0
            conflicts = 0
            for rows in buckets.values():
                if any(r != rows[0] for r in rows[1:]):
                    for row in rows:
                        self.reject(entity, row, "DUPLICATE_CONFLICT", "id")
                    conflicts += len(rows)
                else:
                    unique.append(rows[0])
                    for row in rows[1:]:
                        self.issue(entity, row, "DUPLICATE_IDENTICAL", "id", "deduplicate", "info")
                        deduped += 1
            data[entity] = unique
            self.counts[entity] = dict(extracted=len(source[entity]), invalid=invalid,
                duplicate_conflicts=conflicts, identical_duplicates=deduped)
        # Unique constraints are checked before dictionaries/upserts, so order never selects a winner.
        for entity, field in (("complaints","reference_number"), ("assets","asset_code"),
                              ("orders","complaint_id"), ("feedback","complaint_id")):
            buckets = defaultdict(list)
            for row in data[entity]:
                buckets[row[field]].append(row)
            bad = {r["id"] for rows in buckets.values() if len(rows)>1 for r in rows}
            for row in data[entity]:
                if row["id"] in bad:
                    self.reject(entity, row, "DUPLICATE_BUSINESS_KEY", field)
            data[entity] = [r for r in data[entity] if r["id"] not in bad]
        # Validate dependency graph in order; all ID references must refer to the accepted snapshot.
        for entity in ("services","districts","workers","categories","asset_types","neighborhoods",
                       "assets","teams","complaints","orders","history","feedback","assignments","queue"):
            maps = {e:{r["id"]:r for r in data[e]} for e in ENTITIES}
            valid=[]
            for row in data[entity]:
                try:
                    self.relations(entity, row, maps)
                    valid.append(row)
                except (ValueError, KeyError, TypeError) as error:
                    code, _, field = str(error).partition(":")
                    self.reject(entity, row, code if code in RULES else "RELATION_MISMATCH", field)
            data[entity]=valid
        # Queue global state: more than one live episode is ambiguous, even when each row is legal.
        grouped = defaultdict(list)
        for row in data["queue"]:
            if row["status"] == "waiting": grouped[row["complaint_id"]].append(row)
        bad = {r["id"] for rows in grouped.values() if len(rows)>1 for r in rows}
        for row in data["queue"]:
            if row["id"] in bad: self.reject("queue",row,"INVALID_QUEUE","status")
        data["queue"]=[r for r in data["queue"] if r["id"] not in bad]
        # Queue episodes cannot overlap, including a cancelled/re-request cycle.
        queue_groups=defaultdict(list)
        for row in data["queue"]: queue_groups[row["complaint_id"]].append(row)
        bad=set()
        for rows in queue_groups.values():
            rows.sort(key=lambda r:(r["created_at"],r["id"]))
            for previous,current in zip(rows,rows[1:]):
                if previous["processed_at"] is None or current["created_at"]<previous["processed_at"]:
                    bad.update(r["id"] for r in rows)
        for row in data["queue"]:
            if row["id"] in bad: self.reject("queue",row,"INVALID_QUEUE","overlapping_episodes")
        data["queue"]=[r for r in data["queue"] if r["id"] not in bad]
        # Reassignment chain and final recorded leader must agree. A gap is unknown, not zero.
        assignment_groups=defaultdict(list)
        order_map={r["id"]:r for r in data["orders"]}
        for row in data["assignments"]: assignment_groups[row["work_order_id"]].append(row)
        bad=set()
        for identity,rows in assignment_groups.items():
            rows.sort(key=lambda r:(r["created_at"],r["id"]))
            if (rows[-1]["new_assigned_to_id"]!=order_map[identity]["assigned_to_id"] or
                any(a["new_assigned_to_id"]!=b["previous_assigned_to_id"] for a,b in zip(rows,rows[1:]))):
                bad.update(r["id"] for r in rows)
        for row in data["assignments"]:
            if row["id"] in bad: self.reject("assignments",row,"INVALID_ASSIGNMENT","chain")
        data["assignments"]=[r for r in data["assignments"] if r["id"] not in bad]
        # Parent completeness is explicit, including quarantined duplicate child rows.
        history_ids={r["complaint_id"] for r in data["history"]}
        for row in data["complaints"]:
            if row["id"] not in history_ids and row["status"]!="submitted":
                self.incomplete["history"].add(row["id"])
                self.issue("complaints",row,"MISSING_HISTORY","history","mark_incomplete")
            for label in ("history", "feedback", "queue"):
                row[f"_{label}_incomplete"] = row["id"] in self.incomplete[label]
            feedback=next((f for f in data["feedback"] if f["complaint_id"]==row["id"]),None)
            row["_feedback_warning"] = feedback is not None and self.status("feedback",feedback["id"])=="warning"
            self.spatial(row, data)
            if row["_feedback_warning"] or any(row[f"_{label}_incomplete"] for label in ("history","feedback","queue")):
                self.issue("complaints", row, "STATE_MISMATCH", "child_data", "mark_incomplete")
        for row in data["orders"]:
            row["_assignments_incomplete"] = row["id"] in self.incomplete["assignments"]
            if row["_assignments_incomplete"]:
                self.issue("orders",row,"INVALID_ASSIGNMENT","assignment_history","mark_incomplete")
        for entity in ENTITIES:
            self.counts[entity]["accepted_source_rows"] = len(data[entity])
            self.counts[entity]["quarantined_rows"] = (self.counts[entity]["extracted"]
                - self.counts[entity]["identical_duplicates"] - len(data[entity]))
        return data

    def normalize(self, entity, row):
        for field in list(row):
            if field == "id" or field.endswith("_id"):
                if row[field] is None and field != "id": continue
                try:
                    new = integer(row[field])
                    if new < 1 or new>9223372036854775807: raise ValueError()
                except (ValueError, TypeError):
                    raise ValueError("INVALID_ID:"+field) from None
                self.corrected(entity,row,field,new)
        for field in ("is_active",):
            if field in row:
                v = row[field]
                if type(v) is not bool:
                    if str(v).strip().casefold() in {"true","1"}: new=True
                    elif str(v).strip().casefold() in {"false","0"}: new=False
                    else: raise ValueError("INVALID_BOOLEAN:"+field)
                    self.corrected(entity,row,field,new)
        required_times={"created_at","updated_at"} & row.keys()
        if entity == "history" or entity == "assignments": required_times={"created_at"}
        for field in ("created_at","updated_at","processed_at","accepted_at","started_at","completed_at","scheduled_for"):
            if field not in row: continue
            value=row[field]
            if value is None and field not in required_times: continue
            try:
                new=timestamp(value)
                if new.year < 1900 or new.year > 2100 or (field != "scheduled_for" and new > self.cutoff+timedelta(seconds=FUTURE_TOLERANCE_SECONDS)):
                    raise ValueError()
            except (ValueError, TypeError, OverflowError):
                if field in required_times: raise ValueError("INVALID_TIMESTAMP:"+field) from None
                row[field]=None
                self.issue(entity,row,"OPTIONAL_TIMESTAMP_INVALID",field,"omit_field")
                continue
            self.corrected(entity,row,field,new)
        if row.get("created_at") and row.get("updated_at") and row["updated_at"]<row["created_at"]:
            raise ValueError("TIMESTAMP_ORDER:updated_at")
        texts={"services":{"name_ar":100},"categories":{"name_ar":100},"districts":{"name_ar":100},
               "neighborhoods":{"name_ar":100},"asset_types":{"name_ar":100},"teams":{"name":120},
               "complaints":{"reference_number":25},"assets":{"asset_code":50},"workers":{"username":150}}
        for field,limit in texts.get(entity,{}).items():
            value=row.get(field)
            if not isinstance(value,str) or not value.strip() or len(value.strip())>limit:
                raise ValueError("INVALID_TEXT:"+field)
            self.corrected(entity,row,field,value.strip())
        choices={"complaints":{"status":COMPLAINT_STATUSES,"priority":PRIORITIES},
                 "orders":{"status":ORDER_STATUSES,"completion_result":RESULTS,"asset_condition_after":CONDITIONS},
                 "queue":{"status":{"waiting":"بانتظار توفر فريق","assigned":"تم الإسناد","cancelled":"ملغي"}},
                 "neighborhoods":{"boundary_source":{"unknown","official","generated"}},
                 "assets":{"condition":CONDITIONS|{"unknown"},"status":{"unknown","operational","needs_maintenance","under_maintenance","out_of_service"}}}
        for field,allowed in choices.get(entity,{}).items():
            value=row.get(field)
            optional=(entity=="orders" and field!="status") or entity=="assets"
            if optional and (value is None or value == ""): continue
            code=canonical(value,allowed)
            if code is None:
                if optional:
                    row[field]=""
                    self.issue(entity,row,"INVALID_OPTIONAL_CODE",field,"omit_field")
                    continue
                raise ValueError("INVALID_CODE:"+field)
            self.corrected(entity,row,field,code)
        if entity == "workers":
            if any(not isinstance(row.get(f),str) or len(row[f])>150 for f in ("first_name","last_name")):
                raise ValueError("INVALID_TEXT:worker_label")
        if entity == "assets" and (not isinstance(row.get("name_ar"),str) or len(row["name_ar"])>150):
            raise ValueError("INVALID_TEXT:name_ar")
        if entity == "history":
            changes=row.get("changes")
            if isinstance(changes,str):
                try: changes=json.loads(changes)
                except (ValueError,TypeError): raise ValueError("INVALID_HISTORY:changes") from None
                self.corrected(entity,row,"changes",changes)
            validate_history_changes(changes, row.get("action"))
            if row.get("action") not in {"submitted","reviewed","updated","assigned","status_changed"}:
                raise ValueError("INVALID_HISTORY:action")
            if row["action"]=="status_changed" and "status" not in changes:
                raise ValueError("INVALID_HISTORY:status")
            asset=changes.get("asset",{})
            for side in ("old_value","new_value"):
                if side in asset and asset[side] is not None:
                    try:
                        identity=integer(asset[side])
                        if not 1<=identity<=9223372036854775807: raise ValueError()
                    except (ValueError,TypeError): raise ValueError("INVALID_HISTORY:asset_id") from None
                    if identity!=asset[side] or type(identity) is not type(asset[side]):
                        asset[side]=identity
                        self.issue(entity,row,"NORMALIZED_VALUE","changes.asset","normalize","info")
            for field,allowed in (("status",COMPLAINT_STATUSES),("priority",PRIORITIES)):
                for side in ("old","new"):
                    entry=changes.get(field,{})
                    value=entry.get(side+"_value",entry.get(side))
                    if value is not None:
                        normalized=canonical(value,allowed)
                        if normalized is None: raise ValueError("INVALID_HISTORY:"+field)
                        if entry.get(side+"_value") != normalized:
                            entry[side+"_value"]=normalized
                            self.issue(entity,row,"NORMALIZED_VALUE","changes."+field,"normalize","info")
        if entity == "feedback":
            try: rating=integer(row.get("rating"))
            except ValueError: raise ValueError("INVALID_FEEDBACK:rating") from None
            if not 1<=rating<=5: raise ValueError("INVALID_FEEDBACK:rating")
            self.corrected(entity,row,"rating",rating)
            comment=row.get("comment")
            if comment is None: row["comment"]=""
            elif not isinstance(comment,str) or len(comment)>1000:
                row["comment"]=""
                self.issue(entity,row,"INVALID_COMMENT","comment","omit_field")
        if entity in {"districts","neighborhoods"} and row.get("boundary_usable") is False:
            self.issue(entity,row,"BOUNDARY_UNUSABLE","boundary")

    def relations(self, entity, row, maps):
        def parent(target,field,optional=False):
            identity=row.get(field)
            if identity is None and optional: return None
            obj=maps[target].get(identity)
            if obj is None: raise ValueError("MISSING_PARENT:"+field)
            return obj
        def same(left,right):
            if left!=right: raise ValueError("RELATION_MISMATCH:service")
        if entity in {"categories","asset_types","teams"}: parent("services","service_id")
        if entity == "neighborhoods": parent("districts","district_id")
        if entity == "assets": parent("asset_types","asset_type_id")
        if entity == "complaints":
            parent("services","service_id")
            category=parent("categories","category_id")
            same(category["service_id"],row["service_id"])
            asset=parent("assets","asset_id",True)
            if asset: same(maps["asset_types"][asset["asset_type_id"]]["service_id"],row["service_id"])
            parent("neighborhoods","neighborhood_id",True)
            try:
                lat,lon=Decimal(str(row.get("latitude"))),Decimal(str(row.get("longitude")))
                if not (lat.is_finite() and lon.is_finite() and -90<=lat<=90 and -180<=lon<=180 and row.get("srid")==4326):
                    raise ValueError()
            except (ValueError,InvalidOperation): raise ValueError("INVALID_COORDINATES:location") from None
            if not category["is_active"] or not maps["services"][row["service_id"]]["is_active"]:
                self.issue(entity,row,"INACTIVE_REFERENCE","service_category")
        if entity in {"orders","history","feedback","queue"}:
            complaint=parent("complaints","complaint_id")
            if row["created_at"]<complaint["created_at"]: raise ValueError("TIMESTAMP_ORDER:created_at")
        if entity == "orders":
            worker=parent("workers","assigned_to_id")
            team=parent("teams","team_id",True)
            if team: same(team["service_id"],complaint["service_id"])
            if not worker["is_active"] or (team and not team["is_active"]):
                self.issue(entity,row,"INACTIVE_REFERENCE","worker_or_team")
            if "role" in worker and worker["role"]!="field_worker": raise ValueError("RELATION_MISMATCH:assigned_to_role")
            if worker.get("worker_service_id") is not None: same(worker["worker_service_id"],complaint["service_id"])
            dates=[row.get(f) for f in ("created_at","accepted_at","started_at","completed_at")]
            present=[d for d in dates if d is not None]
            if present!=sorted(present): raise ValueError("TIMESTAMP_ORDER:milestones")
            if any(d>row["updated_at"] for d in present[1:]):
                raise ValueError("TIMESTAMP_ORDER:updated_at_before_milestone")
            if row["status"] == "completed" and row.get("completed_at") is None:
                raise ValueError("INVALID_TIMESTAMP:completed_at")
            expected={"accepted":("accepted_at",),"in_progress":("accepted_at","started_at"),"completed":("accepted_at","started_at","completion_result","asset_condition_after")}
            for field in expected.get(row["status"],()):
                if not row.get(field): self.issue(entity,row,"MISSING_MILESTONE",field,"leave_null")
            if row.get("scheduled_for") and row["scheduled_for"]<row["created_at"]:
                self.issue(entity,row,"STATE_MISMATCH","scheduled_for","retain_for_review")
            if (row["status"]=="assigned" and (row.get("accepted_at") or row.get("started_at"))) or (row["status"]=="accepted" and row.get("started_at")):
                self.issue(entity,row,"STATE_MISMATCH","milestones","retain_for_review")
            if row["status"]=="completed" and row.get("completion_result") in {"partially_repaired","not_repaired"} and complaint["status"] in {"resolved","closed"}:
                self.issue(entity,row,"STATE_MISMATCH","complaint_outcome","retain_for_review")
            if row["status"]!="completed" and (row.get("completed_at") or row.get("completion_result") or row.get("asset_condition_after")):
                # Retain recorded evidence for review; never interpret as completed in outcome analytics.
                self.issue(entity,row,"STATE_MISMATCH","completion")
        if entity == "feedback":
            solutions=[]
            for event in maps["history"].values():
                if event["complaint_id"]==complaint["id"] and isinstance(event.get("changes"),dict):
                    values=event["changes"].get("status",{})
                    if values.get("new_value",values.get("new")) in {"resolved","closed","تم الحل","مغلق"}:
                        solutions.append(event["created_at"])
            for order in maps["orders"].values():
                if order["complaint_id"]==complaint["id"] and order["status"]=="completed" and order.get("completion_result")=="repaired" and order.get("completed_at"):
                    solutions.append(order["completed_at"])
            if solutions and row["created_at"]<min(solutions):
                self.issue(entity,row,"STATE_MISMATCH","feedback_before_observed_resolution","retain_for_review")
            # Reopened complaints may retain valid earlier feedback; never test current status alone.
            if complaint["status"] not in {"resolved","closed"}:
                self.issue(entity,row,"STATE_MISMATCH","complaint_status","retain_for_review")
        if entity == "assignments":
            order=parent("orders","work_order_id")
            if row["previous_assigned_to_id"]==row["new_assigned_to_id"]:
                raise ValueError("INVALID_ASSIGNMENT:worker")
            if row["previous_assigned_to_id"] not in maps["workers"] or row["new_assigned_to_id"] not in maps["workers"]:
                raise ValueError("MISSING_PARENT:worker")
            when=row["created_at"]
            if when<order["created_at"] or (order.get("accepted_at") and when>order["accepted_at"]):
                raise ValueError("INVALID_ASSIGNMENT:created_at")
        if entity == "queue":
            try:
                queue_metrics([row],complaint)
                if row.get("processed_at") and row["processed_at"]>row["updated_at"]: raise ValueError()
                if row["status"]=="assigned":
                    order=parent("orders","work_order_id")
                    if order["complaint_id"]!=complaint["id"]: raise ValueError()
                    if abs((row["processed_at"]-order["created_at"]).total_seconds())>FUTURE_TOLERANCE_SECONDS:
                        self.issue(entity,row,"STATE_MISMATCH","processed_at","retain_for_review")
                if row["status"]=="waiting" and any(r["complaint_id"]==complaint["id"] for r in maps["orders"].values()):
                    raise ValueError()
            except (ValueError,KeyError,TypeError): raise ValueError("INVALID_QUEUE:state_or_binding") from None

    def spatial(self, row, data):
        districts=[d for d in data["districts"] if d["is_active"]]
        if self.scope_district_id is not None:
            districts=[d for d in districts if d["id"]==self.scope_district_id]
            if not districts: raise SourceDataError("scope_district_id_not_active_or_missing")
        else:
            matches=[d for d in districts if key(d["name_ar"]) in {key("معين"),key("مديرية معين"),key("Ma'in"),key("Main")}]
            districts=matches  # no implicit district by PK or nearest point
        if len(districts)!=1 or districts[0].get("boundary_usable") is not True or "covering_district_ids" not in row:
            row["_spatial_status"]="unchecked"
            self.issue("complaints",row,"SPATIAL_UNCHECKED","location")
        elif districts[0]["id"] not in row["covering_district_ids"]:
            row["_spatial_status"]="outside"
            self.issue("complaints",row,"SPATIAL_OUTSIDE","location")
        else:
            row["_spatial_status"]="inside"
        if "covering_neighborhood_ids" not in row: return
        candidates=[n for n in data["neighborhoods"] if n["id"] in row["covering_neighborhood_ids"] and (len(districts)!=1 or n["district_id"]==districts[0]["id"])]
        selected=next((n for n in data["neighborhoods"] if n["id"]==row.get("neighborhood_id")),None)
        official=[n for n in candidates if n["boundary_source"]=="official"]
        if selected and selected["id"] in row["covering_neighborhood_ids"]: return
        if selected or candidates:
            if len(candidates)==1 and len(official)==1:
                before=row.get("neighborhood_id")
                row["neighborhood_id"]=official[0]["id"]
                self.issue("complaints",row,"NEIGHBORHOOD_CORRECTED","neighborhood_id","correct_reference","info",
                           {"previous_source_id":before,"new_source_id":row["neighborhood_id"]})
            elif candidates:
                self.issue("complaints",row,"NEIGHBORHOOD_AMBIGUOUS","neighborhood_id")
            elif selected and selected.get("boundary_usable") is True:
                self.issue("complaints",row,"NEIGHBORHOOD_MISMATCH","neighborhood_id")
''',
'analytical_system/warehouse/etl/load.py': r'''"""Publish one source snapshot as a single destination transaction."""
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
    def __init__(self, data, cutoff, database="default", scope_district_id=None):
        self.data, self.cutoff, self.database = data, timestamp(cutoff), database
        self.quality = Quality(self.cutoff, scope_district_id)
        self.original_counts = {entity:len(rows) for entity,rows in data.items()}
        self.loaded = Counter()
        self.rejected = []
        self.maps = {}
        self.dates = {}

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
        run = m.ETLRun.objects.using(self.database).create(source_cutoff_at=self.cutoff)
        self.run = run
        try:
            self.data = self.quality.prepare(self.data)
            self.rejected.extend(self.quality.rejected)
            with transaction.atomic(using=self.database):
                for model in (m.FactComplaint, m.FactWorkOrder, m.FactAssetCondition,
                              m.DimServiceCategory, m.DimLocation, m.DimAsset, m.DimFieldWorker, m.DimMaintenanceTeam):
                    model.objects.using(self.database).filter(is_current_source_record=True).update(is_current_source_record=False)
                self.static_dimensions()
                self.dimensions()
                self.facts()
                self.calendar()
                # Reconcile actual current rows, not aggregate unrelated source and destination totals.
                for model in (m.FactComplaint,m.FactWorkOrder,m.FactAssetCondition,m.DimServiceCategory,
                              m.DimLocation,m.DimAsset,m.DimFieldWorker,m.DimMaintenanceTeam):
                    require(model.objects.using(self.database).filter(is_current_source_record=True).count()
                            == self.loaded[model.__name__], "RECONCILIATION_FAILED:"+model.__name__)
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
                run.save(using=self.database)
            return run
        except Exception as error:
            # The publication transaction rolled back; the audit row remains.
            m.ETLRun.objects.using(self.database).filter(pk=run.pk).update(
                status=m.ETLRun.Status.FAILED, finished_at=timezone.now(),
                error_summary=("Publication failed (" + (str(error).split(":")[0][:80] if isinstance(error,SourceDataError) else "system_error") + "); previous successful warehouse snapshot retained."),
                watermarks_after={"data_quality":self.quality.summary()},
            )
            raise
''',
'verify_cityvoice_etl.py': r'''"""ETL transformations and warehouse publication on an isolated SQLite database."""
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
from warehouse.etl.quality import Quality, RULES, canonical, integer, RULESET_VERSION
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
        self.assertEqual(sum(c.__name__.startswith("ETL") for c in models),3)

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
        self.assertEqual(run.watermarks_after["data_quality"]["ruleset_version"], RULESET_VERSION)
        self.assertRegex(RULESET_VERSION, r"^cityvoice-dq-[0-9]+\.[0-9]+$")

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
            executor.migrate([("warehouse","0007_data_quality_contract")])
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
''',
}
REGRESSION_TESTS = r'''"""Additional isolated SQLite publication tests; uses the existing ETL test setup."""
from copy import deepcopy
from pathlib import Path
import json
import sys
import unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import verify_cityvoice_etl as base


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
'''


def digest(path):
    return hashlib.sha256(path.read_text(encoding="utf-8-sig").encode("utf-8")).hexdigest()


def replace_bytes(path, data):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def inspect_files():
    states = {}
    for relative, content in PATCHES.items():
        path = HERE / relative
        if not path.is_file():
            raise ValueError("ملف مفقود: " + relative + ". ضعي أداة التصحيح في CityVoice.")
        current = digest(path)
        replacement = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if current == replacement:
            states[relative] = "already_fixed"
        elif current == ORIGINAL_HASHES[relative]:
            states[relative] = "needs_fix"
        else:
            raise ValueError("الملف يختلف عن الإصدار الذي راجعته: " + relative + ". لم تُستبدل أي ملفات؛ أرسلي هذه الرسالة.")
    for name in ("verify_cityvoice_etl.py", "run_cityvoice_etl.py"):
        if not (HERE / name).is_file():
            raise ValueError("ملف الفحوص أو التشغيل غير موجود: " + name)
    return states


def isolated_tests():
    logs = []
    with tempfile.TemporaryDirectory(prefix="cityvoice_etl_history_v2_") as temp:
        stage = Path(temp)
        shutil.copytree(HERE / "analytical_system" / "warehouse", stage / "analytical_system" / "warehouse",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for relative, content in PATCHES.items():
            (stage / relative).write_text(content, encoding="utf-8")
        for name in ("run_cityvoice_etl.py",):
            shutil.copy2(HERE / name, stage / name)
        (stage / "history_metadata_regression.py").write_text(REGRESSION_TESTS, encoding="utf-8")
        # Verify that every staged module AND test is the new reviewed payload.
        for relative, content in PATCHES.items():
            if digest(stage / relative) != hashlib.sha256(content.encode("utf-8")).hexdigest():
                raise ValueError("Staged patch mismatch: " + relative)
        staged_test = (stage / "verify_cityvoice_etl.py").read_text(encoding="utf-8-sig")
        expected_assertion = 'self.assertEqual(run.watermarks_after["data_quality"]["ruleset_version"], RULESET_VERSION)'
        if expected_assertion not in staged_test:
            raise ValueError("The staged test still contains an old version assertion.")
        environment = dict(os.environ, PYTHONIOENCODING="utf-8")
        log_path = HERE / "etl_history_fix_tests.log"
        for name in ("verify_cityvoice_etl.py", "history_metadata_regression.py"):
            print("Running isolated tests: " + name, flush=True)
            result = subprocess.run([sys.executable, "-B", str(stage / name)], cwd=stage,
                                    env=environment, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace")
            logs += ["=== " + name + " ===\n" + result.stdout + result.stderr]
            replace_bytes(log_path, "\n".join(logs).encode("utf-8"))
            if result.returncode:
                print(result.stdout[-2500:] + result.stderr[-5000:])
                raise ValueError("فشل اختبار معزول. ملفات المشروع لم تتغير. أرسلي etl_history_fix_tests.log.")
    return str(HERE / "etl_history_fix_tests.log")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print("CityVoice ETL Fix build: " + FIX_BUILD, flush=True)
    states = inspect_files()
    if not args.apply:
        print(json.dumps({"status": "ready", "files": states, "database_changed": False,
                          "next": "python .\\cityvoice_history_fix_v2.py --apply"}, ensure_ascii=False, indent=2))
        return
    log = isolated_tests()
    if all(state == "already_fixed" for state in states.values()):
        print(json.dumps({"status": "already_fixed", "tests_passed": True, "database_changed": False,
                          "test_log": log}, ensure_ascii=False, indent=2))
        return
    # Recheck after tests so intervening edits never get overwritten.
    if inspect_files() != states:
        raise ValueError("تغيرت الملفات أثناء الفحص. أعيدي تشغيل الأداة.")
    backup = HERE / "etl_code_backups" / ("history_metadata_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8])
    backup.mkdir(parents=True)
    originals = {relative: (HERE / relative).read_bytes() for relative in PATCHES}
    for relative, data in originals.items():
        path = backup / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        replace_bytes(path, data)
    replace_bytes(backup / "manifest.json", json.dumps({
        "fix": "history_metadata_v1", "old_files": {k: hashlib.sha256(v).hexdigest() for k, v in originals.items()},
        "database_changed": False, "tests_passed": True}, indent=2).encode())
    replaced = []
    try:
        for relative, content in PATCHES.items():
            if (HERE / relative).read_bytes() != originals[relative]:
                raise ValueError("تغير ملف قبل الاستبدال: " + relative)
            replace_bytes(HERE / relative, content.encode("utf-8"))
            replaced.append(relative)
        if any(state != "already_fixed" for state in inspect_files().values()):
            raise ValueError("فشل التحقق من بصمات الملفات المصححة.")
    except BaseException:
        for relative in reversed(replaced):
            replace_bytes(HERE / relative, originals[relative])
        raise
    print(json.dumps({"status": "patched", "ruleset_version": "cityvoice-dq-2.1",
                      "tests_passed": True, "changed_files": list(PATCHES), "backup": str(backup),
                      "test_log": log, "database_changed": False,
                      "next": "python .\\run_cityvoice_etl.py --report .\\etl_reports\\latest_quality.json"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"status": "stopped", "error": str(error), "database_changed": False}, ensure_ascii=False, indent=2))
        sys.exit(1)
