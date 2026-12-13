"""Revise the existing synthetic CityVoice batch; default --check is read-only.

Place beside operational_system, analytical_system and CityVoice_Full_Lifecycle.
--check builds a preview; --apply backs up and atomically updates the sample;
--audit checks the applied revision and its ETL source contract.
No business models, warehouse tables, users, or media files are deleted/created.
24 additional synthetic complaints reuse their source scenario's test photo.
"""
from pathlib import Path
from datetime import datetime, timedelta, timezone as utc_timezone
from collections import Counter, defaultdict
from copy import deepcopy
import argparse
import csv
import hashlib
import html
import io
import json
import os
import sys
import uuid

HERE = Path(__file__).resolve().parent
REVISION = "cityvoice_analytics_scenarios_v2"
BASE_BATCH = "cityvoice_selected_lifecycle_v1"
PLAN_PATH = HERE / "cityvoice_scenario_revision_plan.json"
BASE_FOLDER = HERE / "CityVoice_Full_Lifecycle"
BASE_PLAN_PATH = BASE_FOLDER / "import_plan.json"
ACTIVE = {"assigned", "accepted", "in_progress"}


def stamp(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def iso(value):
    return stamp(value).isoformat()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                      default=lambda x: x.isoformat()).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def changes(row):
    value = row.get("changes", {})
    return json.loads(value) if isinstance(value, str) else value


def shifted(value, microseconds):
    return None if value is None else stamp(value) + timedelta(microseconds=microseconds)


def interval_shift(delta):
    return delta.days * 86400000000 + delta.seconds * 1000000 + delta.microseconds


def write_bytes(path, data):
    path = Path(path)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def source_signature(data):
    result = deepcopy(data)
    for entity, rows in result.items():
        for row in rows:
            if entity == "history":
                row["changes"] = changes(row)
        rows.sort(key=lambda r: r["id"])
    return digest(result)


def report_reference(kind, root_id, ordinal, year):
    code = uuid.uuid5(uuid.NAMESPACE_URL, f"{REVISION}:{kind}:{root_id}:{ordinal}").hex[:8].upper()
    return f"CV-{year}-{code}"


def order_intervals(data, anchor):
    result = defaultdict(list)
    for order in data["orders"]:
        team = order.get("team_id")
        if team is None:
            continue
        end = anchor + timedelta(days=3650) if order["status"] in ACTIVE else stamp(order.get("completed_at") or order["updated_at"])
        start = stamp(order["created_at"])
        if end < start:
            raise ValueError("أمر عمل قائم بتواريخ غير متسقة.")
        result[team].append((start, end, order["id"]))
    return result


def find_time_slot(intervals, desired, duration, latest_end):
    start = desired
    for a, b, *_ in sorted(intervals):
        if start < b and a < start + duration:
            start = b + timedelta(minutes=15)
    if start + duration > latest_end:
        raise ValueError("لا توجد فسحة آمنة لهذا السيناريو في الشهر الحالي.")
    return start


def validate_capacity(data, anchor):
    for team, rows in order_intervals(data, anchor).items():
        rows.sort()
        for previous, current in zip(rows, rows[1:]):
            if current[0] < previous[1]:
                raise ValueError(f"تداخل أوامر الفريق {team}: {previous[2]} و{current[2]}")


def summarize(data, ids):
    complaints = [r for r in data["complaints"] if r["id"] in ids]
    orders = [r for r in data["orders"] if r["complaint_id"] in ids]
    queues = [r for r in data["queue"] if r["complaint_id"] in ids]
    order_ids = {r["id"] for r in orders}
    return {"complaints": len(complaints), "work_orders": len(orders),
            "completed_orders": sum(r["status"] == "completed" for r in orders),
            "feedback": sum(r["complaint_id"] in ids for r in data["feedback"]),
            "assignment_histories": sum(r["work_order_id"] in order_ids for r in data["assignments"]),
            "waiting_requests": sum(r["status"] == "waiting" for r in queues),
            "processed_requests": sum(r["status"] == "assigned" for r in queues),
            "cancelled_queue_requests": sum(r["status"] == "cancelled" for r in queues),
            "complaint_statuses": dict(Counter(r["status"] for r in complaints))}


def build_revision(base, data, photo_map, citizen_by_complaint, demo_users, anchor):
    """Pure planning: keep 16 queues, move 16 completed cases, add 24 reports."""
    anchor = stamp(anchor)
    month = anchor.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if anchor - month < timedelta(days=9):
        raise ValueError("تتطلب هذه النسخة فسحة لا تقل عن 9 أيام في الشهر الحالي لجدولة المراحل بأمان.")
    by_id = {r["id"]: r for r in data["complaints"]}
    originals = {cid: row for cid, row in photo_map.items()}
    ids = set(originals)
    if len(ids) != 244:
        raise ValueError("تتطلب المراجعة الدفعة الأصلية كاملة: 244 بلاغًا.")
    profiles = {row["id"]: row for row in base["rows"]}
    orders = {r["complaint_id"]: r for r in data["orders"]}
    queues = {r["complaint_id"]: r for r in data["queue"] if r["status"] == "waiting"}
    eligible_users = sorted(u["id"] for u in demo_users if u["role"] == "citizen" and u["is_active"])
    if len(eligible_users) < 3:
        raise ValueError("لا توجد حسابات مواطنين تجريبية كافية.")
    waiting_ids = [cid for cid in ids if cid in queues]
    if len(waiting_ids) != 72:
        raise ValueError("تغير عدد المنتظرين عن 72؛ لن يُعاد توزيع عمل عُدّل يدويًا.")
    keep = set()
    same_roots, recurrence_roots = [], []
    services = sorted({by_id[cid]["service_id"] for cid in ids})
    if len(services) != 4:
        raise ValueError("توقع أربع خدمات في الدفعة.")
    for service in services:
        waiting = sorted([cid for cid in waiting_ids if by_id[cid]["service_id"] == service], key=lambda cid: originals[cid]["id"])
        linked = [cid for cid in waiting if by_id[cid].get("asset_id") is not None]
        if len(waiting) < 4 or len(linked) < 2:
            raise ValueError(f"لا توجد حالتا انتظار مرتبطتان بأصل مناسب للخدمة {service}.")
        selected = linked[:2]
        same_roots.extend(selected)
        keep.update(selected)
        keep.update([cid for cid in waiting if cid not in selected][:2])
        past = [cid for cid in ids if by_id[cid]["service_id"] == service
                and by_id[cid].get("asset_id") is not None and cid in orders
                and orders[cid]["status"] == "completed" and orders[cid].get("completion_result") == "repaired"
                and stamp(orders[cid]["completed_at"]) <= anchor - timedelta(days=21)]
        past.sort(key=lambda cid: (not bool(originals[cid].get("reassigned_example")), stamp(orders[cid]["completed_at"]), cid))
        if len(past) < 2:
            raise ValueError(f"لا توجد حالتا إصلاح كامل قديمتان مرتبطتان بأصل للخدمة {service}.")
        recurrence_roots.extend(past[:2])
    roots = same_roots + recurrence_roots
    if len({by_id[cid]["asset_id"] for cid in roots}) != 16:
        raise ValueError("أصول مجموعات التكرار ليست مستقلة؛ يلزم مراجعة التوزيع.")
    remove_queues = []
    for cid in sorted(set(waiting_ids) - keep):
        queue = queues[cid]
        if cid in orders or by_id[cid]["status"] != "under_review" or queue.get("processed_at") is not None or queue.get("work_order_id") is not None:
            raise ValueError("طلب انتظار تغير أو أصبح مرتبطًا بأمر عمل.")
        matches = [h for h in data["history"] if h["complaint_id"] == cid
                   and isinstance(changes(h).get("assignment_queue"), dict)
                   and changes(h)["assignment_queue"].get("new_value") == queue["id"]]
        if len(matches) != 1:
            raise ValueError("لا يوجد حدث انتظار أصلي وحيد مطابق؛ لن تُحذف أحداث غير مؤكدة.")
        remove_queues.append({"complaint_id": cid, "queue_id": queue["id"], "history_id": matches[0]["id"], "photo_id": originals[cid]["id"]})
    busy = order_intervals(data, anchor)
    active_starts = defaultdict(list)
    for order in data["orders"]:
        if order["status"] in ACTIVE and order.get("team_id"):
            active_starts[order["team_id"]].append(stamp(order["created_at"]))
    monthly = []
    for service in services:
        for position, profile in enumerate(("repaired_unrated", "resolved_rated", "closed_rated", "partially_repaired")):
            candidates = [cid for cid in ids if by_id[cid]["service_id"] == service
                          and originals[cid]["effective_profile"] == profile
                          and cid not in recurrence_roots and not originals[cid].get("reassigned_example")
                          and (originals[cid].get("feedback") or {}).get("rating", 5) >= 3]
            candidates.sort(key=lambda cid: originals[cid]["id"])
            placed = None
            for cid in candidates:
                order = orders[cid]
                team = order["team_id"]
                created, assigned, completed = map(stamp, (by_id[cid]["created_at"], order["created_at"], order["completed_at"]))
                if created.month == month.month and created.year == month.year:
                    continue
                lag = assigned - created
                last = max(stamp(v) for v in originals[cid]["times"].values())
                tail = last - completed
                latest = min(anchor - timedelta(hours=2) - tail,
                             min([a - timedelta(hours=1) for a in active_starts[team]] or [anchor - timedelta(hours=2)]))
                desired = month + timedelta(hours=10 + position * 8) + lag
                try:
                    start = find_time_slot(busy[team], desired, completed - assigned, latest)
                except ValueError:
                    continue
                delta = start - assigned
                if created + delta < month or last + delta >= anchor:
                    continue
                placed = {"complaint_id": cid, "order_id": order["id"], "photo_id": originals[cid]["id"],
                          "delta_us": interval_shift(delta), "created_before": iso(created),
                          "created_after": iso(created + delta), "completed_after": iso(completed + delta),
                          "profile": profile}
                busy[team].append((start, start + (completed - assigned), order["id"]))
                break
            if placed is None:
                raise ValueError(f"تعذر وضع حالة {profile} من الخدمة {service} في الشهر الحالي دون تعارض.")
            monthly.append(placed)
    cases = []
    for kind, selected_roots in (("same_incident", same_roots), ("recurrence", recurrence_roots)):
        for group_index, cid in enumerate(selected_roots):
            root = by_id[cid]
            other_users = [u for u in eligible_users if u != citizen_by_complaint[cid]]
            if len(other_users) < 2:
                raise ValueError("لا يمكن اختيار مواطنين مختلفين عن صاحب البلاغ الأصلي.")
            group = ("D" if kind == "same_incident" else "R") + f"{group_index + 1:02d}"
            for ordinal in range(1, 3 if kind == "same_incident" else 2):
                if kind == "same_incident":
                    created = stamp(root["created_at"]) + timedelta(minutes=10 if ordinal == 1 else 25)
                else:
                    created = anchor - timedelta(days=2 + group_index % 3, hours=1 + group_index % 5)
                    if created <= stamp(orders[cid]["completed_at"]) + timedelta(days=21):
                        raise ValueError("الفاصل بين الإصلاح والعطل المتكرر غير كافٍ.")
                reviewed = created + timedelta(minutes=40 + ordinal * 5)
                if kind == "same_incident":
                    reviewed = max(reviewed, stamp(originals[cid]["times"]["reviewed"]) + timedelta(minutes=ordinal * 5))
                if reviewed >= anchor:
                    raise ValueError("لا يمكن توليد مراجعة مستقبلية.")
                owner = other_users[(group_index + ordinal - 1) % len(other_users)]
                cases.append({"key": f"{group}-{ordinal}", "group": group, "kind": kind,
                              "root_complaint_id": cid, "root_reference": root["reference_number"],
                              "source_photo_id": originals[cid]["id"], "citizen_id": owner,
                              "reference_number": report_reference(kind, cid, ordinal, created.year),
                              "created_at": created.isoformat(), "reviewed_at": reviewed.isoformat(),
                              "service_id": root["service_id"], "category_id": root["category_id"],
                              "asset_id": root["asset_id"], "neighborhood_id": root["neighborhood_id"],
                              "priority": root["priority"], "photo": root["photo"],
                              "actor_id": originals[cid]["actor_id"],
                              "description": "بلاغ تجريبي: " + originals[cid]["description"] + (
                                  " — بلاغ إضافي من مواطن آخر عن العطل نفسه؛ يُتابع مع البلاغ " if kind == "same_incident" else
                                  " — تكرار تجريبي للعطل بعد إصلاح سابق موثق بالبلاغ ") + root["reference_number"] +
                                  ". الصورة معاد استخدامها لتمثيل الحالة في المحاكاة فقط."})
    if len(remove_queues) != 56 or len(monthly) != 16 or len(cases) != 24:
        raise ValueError("توزيع المراجعة غير مكتمل.")
    updated = deepcopy(base)
    updated_rows = {row["id"]: row for row in updated["rows"]}
    for operation in remove_queues:
        row = updated_rows[operation["photo_id"]]
        old_queued = row["times"].pop("queued")
        row["times"]["scenario_adjusted"] = old_queued
        row["effective_profile"] = "review"
        row["capacity_note"] = "مراجعة أولية؛ لم يُطلب الإسناد بعد في النسخة المعدلة من المحاكاة."
    for operation in monthly:
        row = updated_rows[operation["photo_id"]]
        row["times"] = {key: shifted(value, operation["delta_us"]).isoformat() for key, value in row["times"].items()}
    updated["summary"]["waiting_requests"] = 16
    updated["summary"]["profiles"] = dict(Counter(r["effective_profile"] for r in updated["rows"]))
    updated["analytics_revision"] = {"batch": REVISION, "anchor": anchor.isoformat()}
    return {"revision": REVISION, "anchor": anchor.isoformat(), "database": base["database"],
            "source_signature": source_signature(data), "base_plan_signature": digest(base),
            "base_ids": sorted(ids), "remove_waiting": remove_queues, "monthly": monthly,
            "new_cases": cases, "updated_base_plan": updated,
            "summary": {"base_complaints": 244, "new_complaints": 24, "total_complaints": 268,
                        "waiting_before": 72, "waiting_after": 16, "monthly_moved": 16,
                        "same_incident_groups": 8, "same_incident_extra_reports": 16,
                        "recurrence_groups": 8, "recurrence_extra_reports": 8,
                        "new_work_orders": 0, "media_files_changed": 0}}


def adjustment_changes(operation):
    return {"analytics_adjustment": {"label": "تصحيح توزيع بيانات المحاكاة", "old_value": "waiting",
            "new_value": "initial_review", "old": "طلب انتظار في السيناريو الأول",
            "new": "مراجعة أولية قبل طلب الإسناد", "batch": REVISION, "old_queue_id": operation["queue_id"]}}


def scenario_changes(case):
    return {"analytics_scenario": {"label": "سيناريو تحليل تجريبي", "old_value": None,
            "new_value": case["kind"], "old": "", "new": "بلاغات متزامنة" if case["kind"] == "same_incident" else "عطل متكرر بعد إصلاح",
            "batch": REVISION, "key": case["key"], "group": case["group"],
            "kind": case["kind"], "root_complaint_id": case["root_complaint_id"],
            "source_photo_id": case["source_photo_id"], "photo_reused_for_simulation": True}}


def project_snapshot(data, plan):
    result = deepcopy(data)
    shifts = {op["complaint_id"]: op["delta_us"] for op in plan["monthly"]}
    order_cids = {o["id"]: o["complaint_id"] for o in result["orders"]}
    for entity in ("complaints", "history", "orders", "feedback", "queue", "assignments"):
        for row in result[entity]:
            cid = row["id"] if entity == "complaints" else order_cids.get(row["work_order_id"]) if entity == "assignments" else row["complaint_id"]
            if cid in shifts:
                for key in ("created_at", "updated_at", "scheduled_for", "accepted_at", "started_at", "completed_at", "processed_at"):
                    if key in row:
                        row[key] = shifted(row[key], shifts[cid])
    queue_ids = {op["queue_id"] for op in plan["remove_waiting"]}
    result["queue"] = [q for q in result["queue"] if q["id"] not in queue_ids]
    histories = {h["id"]: h for h in result["history"]}
    for operation in plan["remove_waiting"]:
        histories[operation["history_id"]]["changes"] = adjustment_changes(operation)
    by_id = {c["id"]: c for c in result["complaints"]}
    next_cid = max(by_id, default=0) + 1000000
    next_hid = max(histories, default=0) + 1000000
    new_ids = set()
    for index, case in enumerate(plan["new_cases"]):
        cid = next_cid + index
        new_ids.add(cid)
        root = by_id[case["root_complaint_id"]]
        row = dict(root, id=cid, reference_number=case["reference_number"], status="under_review",
                   created_at=stamp(case["created_at"]), updated_at=stamp(case["reviewed_at"]))
        result["complaints"].append(row)
        result["history"].extend([
            {"id": next_hid + index * 2, "complaint_id": cid, "action": "submitted",
             "created_at": stamp(case["created_at"]), "changes": scenario_changes(case)},
            {"id": next_hid + index * 2 + 1, "complaint_id": cid, "action": "reviewed",
             "created_at": stamp(case["reviewed_at"]), "changes": {"status": {
                 "old_value": "submitted", "new_value": "under_review"}, "priority": {
                 "old_value": case["priority"], "new_value": case["priority"]}}},
        ])
    return result, set(plan["base_ids"]) | new_ids


def bootstrap():
    if not (BASE_FOLDER / "import_lifecycle.py").is_file() or not BASE_PLAN_PATH.is_file():
        raise ValueError("ضعي الأداة في CityVoice بجوار مجلد الحزمة المستوردة وخطتها الأصلية.")
    sys.path.insert(0, str(BASE_FOLDER))
    from geo_support import setup_django
    from import_lifecycle import check_source
    check_source(HERE)
    setup_django(HERE)
    from planner import models
    m = models()
    from django.db import connection
    if connection.settings_dict["NAME"] != "cityvoice_operational" or connection.vendor != "postgresql":
        raise ValueError("الأداة مخصصة لقاعدة cityvoice_operational التشغيلية.")
    sys.path.insert(0, str(HERE / "analytical_system"))
    from warehouse.etl.quality import RULESET_VERSION
    if RULESET_VERSION != "cityvoice-dq-2.1":
        raise ValueError("طبقي تصحيح ETL ذي الإصدار cityvoice-dq-2.1 أولًا.")
    return m


def fetch_source():
    from django.db import connection
    from warehouse.etl.source import QUERIES
    result = {}
    with connection.cursor() as cursor:
        for name, query in QUERIES.items():
            cursor.execute(query)
            columns = [field[0] for field in cursor.description]
            result[name] = [dict(zip(columns, values)) for values in cursor.fetchall()]
    return result


def verify_quality(data, cutoff, district_id):
    from warehouse.etl.quality import Quality
    validator = Quality(cutoff, district_id)
    validator.prepare(data)
    problems = [issue for issue in validator.issues if issue["severity"] != "info"]
    if validator.rejected or problems:
        raise ValueError("فحص ETL للمراجعة لم يمر: " + json.dumps(problems[:8], ensure_ascii=False))
    return validator.summary()


def revision_marker(m):
    rows = list(m["History"].objects.filter(changes__analytics_revision__batch=REVISION))
    if len(rows) > 1:
        raise ValueError("علامة مراجعة مكررة؛ توقفت الأداة لحماية البيانات.")
    return rows[0] if rows else None


def check_inputs(m, base):
    from seed_backend import audit_import, existing_markers
    audit = audit_import(base, m)
    if not audit["passed"]:
        raise ValueError("تغيرت سجلات الدفعة الأصلية: " + str(audit["errors"][:8]))
    if base.get("batch_id") != BASE_BATCH or len(base["rows"]) != 244:
        raise ValueError("ملف الخطة ليس الدفعة الأصلية المطلوبة.")
    markers = existing_markers(m, BASE_BATCH)
    catalog = json.loads((BASE_FOLDER / "lifecycle_catalog.json").read_text(encoding="utf-8-sig"))
    from lifecycle_rules import hash_json
    if hash_json(catalog) != base["catalog_sha256"]:
        raise ValueError("الحزمة أو الخطة تغيرت منذ الإدخال.")
    if any(row["changes"].get("catalog_sha256") != base["catalog_sha256"] for row in markers.values()):
        raise ValueError("علامات الحزمة لا تطابق الخطة.")
    by_photo = {r["id"]: r for r in base["rows"]}
    photo_map = {item["complaint_id"]: by_photo[photo] for photo, item in markers.items()}
    citizens = dict(m["Complaint"].objects.filter(pk__in=photo_map).values_list("pk", "citizen_id"))
    users = list(m["User"].objects.filter(username__startswith="cv_lifecycle_demo_")
                 .values("id", "username", "role", "is_active", "date_joined"))
    if any(not row["is_active"] or row["role"] != "citizen" for row in users):
        raise ValueError("تغيرت حسابات المواطنين التجريبيين.")
    active_actors = set(m["User"].objects.filter(is_active=True, role__in=["municipal_employee", "municipal_manager"]).values_list("pk", flat=True))
    if any(row["actor_id"] not in active_actors for row in photo_map.values()):
        raise ValueError("أحد الموظفين في خطة التدريب غير متاح.")
    return photo_map, citizens, users


def make_preview(m):
    from django.db import connection, transaction
    from django.utils import timezone
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if revision_marker(m):
            raise ValueError("المراجعة مطبقة بالفعل. شغلي --audit؛ لن تتكرر البلاغات الإضافية.")
        base = json.loads(BASE_PLAN_PATH.read_text(encoding="utf-8"))
        photos, citizens, users = check_inputs(m, base)
        source = fetch_source()
        anchor = timezone.localtime(timezone.now())
        verify_quality(source, anchor, base["district"]["id"])
        plan = build_revision(base, source, photos, citizens, users, anchor)
        plan["citizen_signature"] = digest([{"complaint_id": cid, "citizen_id": citizens[cid]} for cid in sorted(citizens)])
        plan["demo_users_signature"] = digest(sorted(users, key=lambda row: row["id"]))
        references = {c["reference_number"] for c in source["complaints"]}
        if any(case["reference_number"] in references for case in plan["new_cases"]):
            raise ValueError("أحد الأرقام المرجعية المقترحة مستخدم؛ يلزم مراجعة الدفعة السابقة.")
        joined = {u["id"]: u["date_joined"] for u in users}
        if any(stamp(case["created_at"]) < joined[case["citizen_id"]] for case in plan["new_cases"]):
            raise ValueError("أحد البلاغات المقترحة يسبق إنشاء حساب مالكه.")
        projected, scope = project_snapshot(source, plan)
        validate_capacity(projected, anchor)
        plan["projected_quality"] = verify_quality(projected, anchor, base["district"]["id"])
        plan["expected_counts"] = summarize(projected, scope)
        plan["plan_hash"] = digest(plan)
    write_bytes(PLAN_PATH, encoded(plan))
    render_preview(plan)
    return {"status": "ready", "database_changed": False, "revision": REVISION,
            "summary": plan["summary"], "expected_counts": plan["expected_counts"],
            "projected_quality": plan["projected_quality"]["issues_by_severity"],
            "review": str(HERE / "cityvoice_scenario_revision_review.html")}


def read_plan():
    if not PLAN_PATH.is_file():
        raise ValueError("شغلي --check أولًا.")
    plan = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
    recorded = plan.pop("plan_hash", None)
    if recorded != digest(plan) or plan.get("revision") != REVISION or plan.get("database") != "cityvoice_operational":
        raise ValueError("خطة مراجعة غير صالحة أو معدلة.")
    plan["plan_hash"] = recorded
    return plan


def render_preview(plan):
    e = html.escape
    sections = []
    sections.append("<h2>الحالات المنتهية التي ستُنقل إلى الشهر الحالي</h2><table><tr><th>الصورة</th><th>تاريخ التقديم السابق</th><th>تاريخ التقديم الجديد</th><th>تاريخ الإنجاز الجديد</th></tr>")
    for operation in plan["monthly"]:
        sections.append("<tr>" + "".join("<td>" + e(str(operation[key])) + "</td>" for key in ("photo_id", "created_before", "created_after", "completed_after")) + "</tr>")
    sections.append("</table><h2>بلاغات المحاكاة الإضافية</h2><table><tr><th>المجموعة</th><th>النوع</th><th>البلاغ الأصلي</th><th>البلاغ الإضافي</th><th>الأصل</th><th>المواطن التجريبي</th><th>التاريخ</th></tr>")
    for case in plan["new_cases"]:
        sections.append("<tr>" + "".join("<td>" + e(str(value)) + "</td>" for value in (case["group"], "نفس العطل" if case["kind"] == "same_incident" else "عطل متجدد", case["root_reference"], case["reference_number"], case["asset_id"], case["citizen_id"], case["created_at"])) + "</tr>")
    sections.append("</table>")
    page = '<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><title>CityVoice — مراجعة سيناريوهات التحليل</title><style>body{font:16px/1.8 system-ui;margin:30px;color:#194833}table{border-collapse:collapse;width:100%}td,th{border:1px solid #cbd8d1;padding:8px}pre{direction:ltr;text-align:left;white-space:pre-wrap}.note{background:#fff1cf;padding:15px}</style><h1>مراجعة سيناريوهات التحليل</h1><p class="note">بيانات محاكاة. ستُعاد صياغة 56 حدث انتظار تجريبي إلى ملاحظة مراجعة أولية، وتُحذف طلبات الانتظار التجريبية المقابلة بعد حفظ نسخة احتياطية. لا تُنشأ إلغاءات انتظار وهمية. الصور الإضافية معاد استخدامها عمدًا من الأصل نفسه لتجربة التكرار، وليست صور حوادث ميدانية جديدة.</p><pre>' + e(json.dumps(plan["summary"], ensure_ascii=False, indent=2)) + "</pre>" + "".join(sections) + "</html>"
    write_bytes(HERE / "cityvoice_scenario_revision_review.html", page.encode("utf-8"))


def backup(m, plan):
    from django.core import serializers
    from django.utils import timezone
    folder = HERE / "scenario_revision_backups" / (timezone.now().strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    ids = plan["base_ids"]
    order_ids = list(m["Order"].objects.filter(complaint_id__in=ids).values_list("pk", flat=True))
    queries = [m["Complaint"].objects.filter(pk__in=ids), m["History"].objects.filter(complaint_id__in=ids),
               m["Order"].objects.filter(complaint_id__in=ids), m["Feedback"].objects.filter(complaint_id__in=ids),
               m["Queue"].objects.filter(complaint_id__in=ids), m["Assignment"].objects.filter(work_order_id__in=order_ids)]
    fixtures = []
    for query in queries:
        fixtures.extend(json.loads(serializers.serialize("json", query.order_by("pk"))))
    write_bytes(folder / "fixture.json", encoded(fixtures))
    write_bytes(folder / "import_plan_before.json", BASE_PLAN_PATH.read_bytes())
    write_bytes(folder / "revision_plan.json", encoded(plan))
    write_bytes(folder / "manifest.json", encoded({"revision": REVISION, "plan_hash": plan["plan_hash"],
                "fixture_sha256": digest(fixtures), "media_files_changed": False,
                "note": "نسخة محلية خاصة؛ قد تتضمن أوصاف البلاغات ومعرفات المواطنين. لا حاجة لإرسالها."}))
    if digest(json.loads((folder / "fixture.json").read_text(encoding="utf-8"))) != digest(fixtures):
        raise ValueError("فشل التحقق من النسخة الاحتياطية.")
    return folder


def change_times(m, operation):
    cid, delta = operation["complaint_id"], operation["delta_us"]
    order_ids = list(m["Order"].objects.filter(complaint_id=cid).values_list("pk", flat=True))
    groups = [m["Complaint"].objects.filter(pk=cid), m["History"].objects.filter(complaint_id=cid),
              m["Order"].objects.filter(complaint_id=cid), m["Feedback"].objects.filter(complaint_id=cid),
              m["Queue"].objects.filter(complaint_id=cid), m["Assignment"].objects.filter(work_order_id__in=order_ids)]
    for query in groups:
        for obj in query:
            names = {field.name for field in obj._meta.fields}
            fields = {key: shifted(getattr(obj, key), delta) for key in
                      ("created_at", "updated_at", "scheduled_for", "accepted_at", "started_at", "completed_at", "processed_at")
                      if key in names}
            type(obj).objects.filter(pk=obj.pk).update(**fields)


def add_history(m, complaint, actor, action, note, when, payload):
    event = m["History"](complaint=complaint, actor=actor, action=action,
                         notes="[محاكاة تدريبية] " + note, changes=payload)
    event.full_clean()
    event.save()
    m["History"].objects.filter(pk=event.pk).update(created_at=stamp(when))
    return event


def add_case(m, case):
    root = m["Complaint"].objects.get(pk=case["root_complaint_id"])
    citizen = m["User"].objects.get(pk=case["citizen_id"], role="citizen", is_active=True)
    actor = m["User"].objects.get(pk=case["actor_id"], is_active=True)
    if citizen.pk == root.citizen_id or not citizen.username.startswith("cv_lifecycle_demo_"):
        raise ValueError("صاحب البلاغ الإضافي ليس مواطنًا تجريبيًا مستقلًا.")
    obj = m["Complaint"](reference_number=case["reference_number"], citizen=citizen,
          service_id=case["service_id"], category_id=case["category_id"], asset_id=case["asset_id"],
          neighborhood_id=case["neighborhood_id"], description=case["description"], photo=root.photo.name,
          location=root.location.clone(), address=root.address, priority=case["priority"], status="submitted")
    obj.full_clean()
    obj.save()
    if obj.neighborhood_id != case["neighborhood_id"] or obj.asset_id != case["asset_id"]:
        raise ValueError("تغير الرابط الجغرافي للبلاغ الإضافي.")
    m["Complaint"].objects.filter(pk=obj.pk).update(created_at=stamp(case["created_at"]), updated_at=stamp(case["reviewed_at"]), status="under_review")
    add_history(m, obj, citizen, "submitted", "إضافة سيناريو تحليل مع إعادة استخدام صورة الاختبار للأصل نفسه.", case["created_at"], scenario_changes(case))
    add_history(m, obj, actor, "reviewed", ("بلاغ إضافي عن العطل نفسه؛ لا يُنشأ له أمر عمل مكرر. البلاغ الأساسي: " if case["kind"] == "same_incident" else "تجدد تجريبي للعطل بعد إصلاح سابق. البلاغ السابق: ") + case["root_reference"],
                case["reviewed_at"], {"status": {"label": "الحالة", "old_value": "submitted", "new_value": "under_review", "old": "مقدم", "new": "قيد المراجعة"},
                "priority": {"label": "الأولوية", "old_value": case["priority"], "new_value": case["priority"]}})
    return obj


def audit_revision(m, plan):
    from django.utils import timezone
    from seed_backend import audit_import
    errors = []
    base_audit = audit_import(plan["updated_base_plan"], m)
    errors.extend(base_audit["errors"])
    new_ids = set()
    owners = defaultdict(set)
    groups = defaultdict(list)
    for case in plan["new_cases"]:
        candidates = list(m["Complaint"].objects.filter(reference_number=case["reference_number"]))
        if len(candidates) != 1:
            errors.append(case["key"] + ": بلاغ إضافي مفقود أو مكرر")
            continue
        obj = candidates[0]
        root = m["Complaint"].objects.get(pk=case["root_complaint_id"])
        new_ids.add(obj.pk)
        owners[case["group"]].add(obj.citizen_id)
        groups[case["group"]].append(obj.pk)
        fields = {"citizen_id": case["citizen_id"], "asset_id": root.asset_id, "service_id": root.service_id,
                  "category_id": root.category_id, "neighborhood_id": root.neighborhood_id, "status": "under_review",
                  "created_at": stamp(case["created_at"]), "updated_at": stamp(case["reviewed_at"])}
        if any(getattr(obj, key) != value for key, value in fields.items()) or obj.citizen_id == root.citizen_id:
            errors.append(case["key"] + ": حقول البلاغ لا تطابق السيناريو")
        if not obj.photo or not obj.photo.storage.exists(obj.photo.name) or not obj.location.equals(root.location):
            errors.append(case["key"] + ": صورة أو موضع غير مطابق")
        if m["Order"].objects.filter(complaint=obj).exists() or m["Queue"].objects.filter(complaint=obj).exists() or m["Feedback"].objects.filter(complaint=obj).exists():
            errors.append(case["key"] + ": مهمة أو انتظار أو تقييم إضافي غير مخطط")
        if m["History"].objects.filter(complaint=obj, action="submitted", changes__analytics_scenario__batch=REVISION, changes__analytics_scenario__key=case["key"]).count() != 1:
            errors.append(case["key"] + ": علامة السيناريو غير مطابقة")
    if len(groups) != 16 or len(new_ids) != 24:
        errors.append("عدد مجموعات التحليل غير مطابق")
    for group, owners_set in owners.items():
        expected = 2 if group.startswith("D") else 1
        if len(owners_set) != expected:
            errors.append("مواطنون مكررون داخل المجموعة " + group)
    if m["Queue"].objects.filter(pk__in=[op["queue_id"] for op in plan["remove_waiting"]]).exists():
        errors.append("ما زالت طلبات الانتظار التجريبية المستبعدة موجودة")
    for operation in plan["monthly"]:
        obj = m["Complaint"].objects.get(pk=operation["complaint_id"])
        if obj.created_at != stamp(operation["created_after"]):
            errors.append("تاريخ الحالة الشهرية لا يطابق الخطة")
    source = fetch_source()
    scope = set(plan["base_ids"]) | new_ids
    actual = summarize(source, scope)
    if actual != plan["expected_counts"]:
        errors.append("أعداد البلاغات أو الأوامر أو الانتظار لا تطابق الخطة")
    try:
        validate_capacity(source, timezone.now())
        quality = verify_quality(source, timezone.now(), plan["updated_base_plan"]["district"]["id"])
    except ValueError as error:
        errors.append(str(error))
        quality = None
    return {"passed": not errors, "errors": errors, "actual": actual,
            "same_incident_groups": 8, "recurrence_groups": 8,
            "etl_source_quality": quality["issues_by_severity"] if quality else None,
            "scope": "244 original synthetic complaints plus 24 scenario reports; other complaints preserved"}


def sync_base_plan(plan):
    current = json.loads(BASE_PLAN_PATH.read_text(encoding="utf-8"))
    if digest(current) not in {plan["base_plan_signature"], digest(plan["updated_base_plan"])}:
        raise ValueError("خطة الحزمة الأصلية عُدلت خارج الأداة؛ لم أستبدلها.")
    write_bytes(BASE_PLAN_PATH, encoded(plan["updated_base_plan"]))


def export_groups(m, plan):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["group", "kind", "role", "asset_id", "service_id", "category_id", "reference_number", "citizen_id", "submitted_at", "root_reference", "synthetic_photo_reuse"])
    seen = set()
    for case in plan["new_cases"]:
        if case["group"] not in seen:
            root = m["Complaint"].objects.get(pk=case["root_complaint_id"])
            writer.writerow([case["group"], case["kind"], "root", root.asset_id, root.service_id, root.category_id, root.reference_number, root.citizen_id, root.created_at.isoformat(), root.reference_number, True])
            seen.add(case["group"])
        obj = m["Complaint"].objects.get(reference_number=case["reference_number"])
        writer.writerow([case["group"], case["kind"], "additional", obj.asset_id, obj.service_id, obj.category_id, obj.reference_number, obj.citizen_id, obj.created_at.isoformat(), case["root_reference"], True])
    write_bytes(HERE / "cityvoice_analysis_groups.csv", output.getvalue().encode("utf-8-sig"))


def apply_revision(m, plan):
    from django.db import connection, transaction
    from django.utils import timezone
    marker = revision_marker(m)
    if marker:
        return audit_applied(m, plan, marker)
    folder = None
    body_completed = False
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [7360251202])
            for key in ("Service", "Team", "Member", "User", "Asset", "District", "Neighborhood", "Complaint", "Order", "History", "Feedback", "Assignment", "Queue"):
                list(m[key].objects.select_for_update().order_by("pk"))
            if revision_marker(m):
                raise ValueError("طبقت نسخة أخرى المراجعة أثناء الانتظار. شغلي --audit.")
            source = fetch_source()
            if source_signature(source) != plan["source_signature"]:
                raise ValueError("تغيرت البيانات بعد المعاينة. أعيدي --check.")
            base = json.loads(BASE_PLAN_PATH.read_text(encoding="utf-8"))
            if digest(base) != plan["base_plan_signature"]:
                raise ValueError("تغيرت الخطة الأصلية. أعيدي --check.")
            _, citizens, users = check_inputs(m, base)
            if digest([{"complaint_id": cid, "citizen_id": citizens[cid]} for cid in sorted(citizens)]) != plan["citizen_signature"] or digest(sorted(users, key=lambda row: row["id"])) != plan["demo_users_signature"]:
                raise ValueError("تغيرت ملكية البلاغات أو حسابات التدريب بعد المعاينة. أعيدي --check.")
            now = timezone.localtime(timezone.now())
            planned = stamp(plan["anchor"])
            if (now.year, now.month) != (planned.year, planned.month):
                raise ValueError("تغير الشهر منذ إعداد الخطة. أعيدي --check.")
            before_outside = [r for r in source["complaints"] if r["id"] not in set(plan["base_ids"])]
            folder = backup(m, plan)
            for operation in plan["monthly"]:
                change_times(m, operation)
            for operation in plan["remove_waiting"]:
                queue = m["Queue"].objects.get(pk=operation["queue_id"], complaint_id=operation["complaint_id"], status="waiting", work_order__isnull=True)
                # These are synthetic request rows, not cancellations of actual work.
                _, deleted_models = queue.delete()
                if any(label != m["Queue"]._meta.label for label in deleted_models):
                    raise ValueError("لطلب الانتظار تبعيات إضافية غير متوقعة؛ ستُلغى المراجعة.")
                event = m["History"].objects.get(pk=operation["history_id"], complaint_id=operation["complaint_id"])
                event.notes = "[محاكاة تدريبية] تصحيح توزيع العينة: البلاغ في المراجعة الأولية قبل طلب الإسناد. استُبدل حدث الانتظار التجريبي السابق، وحُفظ أصله في النسخة الاحتياطية."
                event.changes = adjustment_changes(operation)
                event.full_clean()
                event.save(update_fields=["notes", "changes"])
            for case in plan["new_cases"]:
                add_case(m, case)
            event = m["History"].objects.get(pk=plan["remove_waiting"][0]["history_id"])
            payload = deepcopy(event.changes)
            payload["analytics_revision"] = {"label": "مراجعة مجموعة التدريب", "old_value": None, "new_value": REVISION,
                "batch": REVISION, "applied": True, "plan_hash": plan["plan_hash"], "applied_at": timezone.now().isoformat(), "backup": str(folder)}
            event.changes = payload
            event.full_clean()
            event.save(update_fields=["changes"])
            result = audit_revision(m, plan)
            if not result["passed"]:
                raise ValueError("فشل تدقيق المراجعة؛ ستُلغى جميع تغييراتها: " + str(result["errors"][:8]))
            after = fetch_source()
            preserved = [r for r in after["complaints"] if r["id"] in {c["id"] for c in before_outside}]
            if digest(sorted(preserved, key=lambda r: r["id"])) != digest(sorted(before_outside, key=lambda r: r["id"])):
                raise ValueError("تغير بلاغ خارج الدفعة؛ ستُلغى المراجعة.")
            body_completed = True
    except BaseException:
        if body_completed:
            print("نتيجة COMMIT غير مؤكدة. شغلي --audit قبل أي إعادة محاولة.", flush=True)
        raise
    # File synchronization follows commit; --audit can recover a local write failure.
    output = {"status": "revised", "revision": REVISION, "database_changed": True,
              "backup": str(folder), "summary": plan["summary"], "audit": result}
    try:
        sync_base_plan(plan)
        export_groups(m, plan)
        from import_lifecycle import render_review
        render_review(plan["updated_base_plan"]["rows"], plan["updated_base_plan"]["summary"], BASE_FOLDER / "review_plan.html", "خطة البلاغات الأصلية بعد مراجعة سيناريوهات التحليل")
        write_bytes(HERE / "cityvoice_scenario_revision_result.json", encoded(output))
    except Exception as error:
        output["local_file_warning"] = str(error)
        output["next"] = "تم حفظ مراجعة قاعدة البيانات؛ شغلي --audit لمزامنة الملفات."
    return output


def audit_applied(m, plan, marker=None):
    marker = marker or revision_marker(m)
    if not marker or marker.changes["analytics_revision"].get("plan_hash") != plan["plan_hash"]:
        raise ValueError("لم توجد مراجعة مكتملة تطابق خطة المعاينة. لم تُعدّل بيانات إضافية.")
    result = audit_revision(m, plan)
    if result["passed"]:
        sync_base_plan(plan)
        export_groups(m, plan)
    return {"status": "already_revised" if result["passed"] else "audit_failed", "database_changed": False, "audit": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    for flag in ("check", "apply", "audit"):
        mode.add_argument("--" + flag, action="store_true")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print("CityVoice scenario revision: ANALYTICS-V2", flush=True)
    m = bootstrap()
    if args.apply:
        result = apply_revision(m, read_plan())
    elif args.audit:
        result = audit_applied(m, read_plan())
    else:
        result = make_preview(m)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"status": "stopped", "error": str(error),
                          "next": "أرسلي الناتج للمراجعة. عند انقطاع اتصال أثناء --apply شغلي --audit قبل إعادة المحاولة."}, ensure_ascii=False, indent=2))
        sys.exit(1)
