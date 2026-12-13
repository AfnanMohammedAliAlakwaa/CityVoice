"""Versioned source data contract. No source mutation, fuzzy matching or invented facts."""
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
