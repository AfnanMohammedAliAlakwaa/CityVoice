"""Remove only the four old test complaints, after a local preview and backup.

Place this file beside operational_system in CityVoice. Default: --check.
"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import sys
import uuid
import zipfile
from datetime import datetime, timezone

HERE = Path(__file__).resolve().parent
TARGET_IDS = (21, 22, 23, 24)
EXPECTED_ORDERS = {21: 13, 22: 16, 23: 15, 24: 14}
CUTOFF = datetime.fromisoformat("2026-12-13T13:29:48.583057+00:00")
PLAN_FILE = HERE / "old_complaints_cleanup_plan.json"
ALLOWED = {
    "complaints.complaint", "complaints.complainthistory",
    "maintenance.workorder", "maintenance.workorderassignmenthistory",
    "maintenance.workorderqueueentry", "feedback.complaintfeedback",
}


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


def digest(value):
    return hashlib.sha256(json_text(value).encode("utf-8")).hexdigest()


def write_json(path, value):
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as stream:
            stream.write(json_text(value))
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def validate_targets(rows, orders, marked_ids):
    if not rows:
        return "already_absent"
    if {r["id"] for r in rows} != set(TARGET_IDS):
        raise ValueError("الموجود ليس البلاغات الأربعة نفسها. أرسلي ناتج الفحص للمراجعة.")
    if marked_ids:
        raise ValueError("أحد البلاغات يحمل علامة دفعة مولدة؛ لن يُحذف.")
    for row in rows:
        created = datetime.fromisoformat(row["created_at"])
        if created.tzinfo is None or created > CUTOFF or row["asset_id"] is not None:
            raise ValueError("بيانات البلاغات تختلف عن العينة السابقة؛ توقف الحذف للمراجعة.")
    actual = {r["complaint_id"]: r["id"] for r in orders}
    if len(orders) != 4 or actual != EXPECTED_ORDERS:
        raise ValueError("أوامر العمل تختلف عن الأربعة السابقة؛ توقف الحذف للمراجعة.")
    return "ready"


def check_queue_scope(rows):
    if any(row["complaint_id"] not in TARGET_IDS for row in rows):
        raise ValueError("طلب انتظار مرتبط ببلاغ خارج نطاق الحذف؛ يلزم مراجعة الرابط.")


def validate_queue_collector(collector, queue_model):
    if any(model is not queue_model for model in collector.data):
        raise ValueError("تبعيات غير متوقعة لطلب الانتظار.")
    if any(query.model is not queue_model for query in collector.fast_deletes) or collector.field_updates:
        raise ValueError("تبعيات غير متوقعة لطلب الانتظار.")


def setup():
    app = HERE / "operational_system"
    if not (app / "manage.py").is_file():
        raise ValueError("ضعي الملف في CityVoice بجوار operational_system.")
    sys.path.insert(0, str(app))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "operational_config.settings")
    import django
    django.setup()
    from django.conf import settings
    db = settings.DATABASES["default"]
    if db["NAME"] != "cityvoice_operational" or not db["ENGINE"].endswith("postgis"):
        raise ValueError("هذا الملف مخصص لقاعدة cityvoice_operational التشغيلية فقط.")


def get_models():
    from complaints.models import Complaint, ComplaintHistory
    from maintenance.models import WorkOrder, WorkOrderAssignmentHistory
    from maintenance.queue_models import WorkOrderQueueEntry
    from feedback.models import ComplaintFeedback
    return Complaint, ComplaintHistory, WorkOrder, WorkOrderAssignmentHistory, WorkOrderQueueEntry, ComplaintFeedback


def scoped_queries(models):
    from django.db.models import Q
    C, H, W, A, QEntry, F = models
    order_ids = list(W.objects.filter(complaint_id__in=TARGET_IDS).values_list("pk", flat=True))
    queries = [
        C.objects.filter(pk__in=TARGET_IDS), H.objects.filter(complaint_id__in=TARGET_IDS),
        W.objects.filter(complaint_id__in=TARGET_IDS), A.objects.filter(work_order_id__in=order_ids),
        QEntry.objects.filter(Q(complaint_id__in=TARGET_IDS) | Q(work_order_id__in=order_ids)),
        F.objects.filter(complaint_id__in=TARGET_IDS),
    ]
    # Include notifications that refer directly to these complaints/orders.
    from django.apps import apps
    for model in apps.get_models():
        if model._meta.app_label != "notifications":
            continue
        filters = Q()
        found = False
        for field in model._meta.fields:
            if not field.is_relation:
                continue
            if field.related_model is C:
                filters |= Q(**{field.attname + "__in": TARGET_IDS})
                found = True
            elif field.related_model is W:
                filters |= Q(**{field.attname + "__in": order_ids})
                found = True
        if found:
            queries.append(model.objects.filter(filters))
    return queries


def snapshot(models):
    from django.core import serializers
    C, H, W, A, QEntry, F = models
    rows = []
    for complaint in C.objects.filter(pk__in=TARGET_IDS).order_by("pk"):
        rows.append({"id": complaint.pk, "reference_number": complaint.reference_number,
                     "status": complaint.status, "service_id": complaint.service_id,
                     "asset_id": complaint.asset_id, "created_at": complaint.created_at.isoformat()})
    orders = list(W.objects.filter(complaint_id__in=TARGET_IDS).order_by("pk").values("id", "complaint_id"))
    marked = [h.complaint_id for h in H.objects.filter(complaint_id__in=TARGET_IDS)
              if isinstance(h.changes, dict) and h.changes.get("demo_seed")]
    status = validate_targets(rows, orders, marked)
    queries = scoped_queries(models)
    queue_rows = list(queries[4].values("id", "complaint_id", "work_order_id"))
    check_queue_scope(queue_rows)
    fixture, counts = [], {}
    for query in queries:
        records = json.loads(serializers.serialize("json", query.order_by("pk")))
        fixture.extend(records)
        counts[query.model._meta.label] = len(records)
    fixture.sort(key=lambda item: (item["model"], str(item["pk"])))
    return {"status": status, "database": "cityvoice_operational", "target_ids": list(TARGET_IDS),
            "complaints": rows, "related_counts": counts, "fingerprint": digest(fixture),
            "other_complaints_preserved": C.objects.exclude(pk__in=TARGET_IDS).count()}


def backup_collector(collector, queue_fixture, preview):
    from django.core import serializers
    objects = {}

    def keep(items, deleting):
        for obj in items:
            label = obj._meta.label_lower
            if deleting and label not in ALLOWED and obj._meta.app_label != "notifications":
                raise ValueError("تبعيات حذف غير متوقعة: " + label + ". لم يُحفظ أي حذف.")
            if not deleting and obj._meta.app_label != "notifications":
                raise ValueError("تحديث مرتبط غير متوقع: " + label + ". لم يُحفظ أي حذف.")
            objects[(label, obj.pk)] = obj

    for items in collector.data.values():
        keep(items, True)
    for query in collector.fast_deletes:
        keep(query, True)
    for groups in collector.field_updates.values():
        for items in groups:
            keep(items, False)
    fixture = json.loads(serializers.serialize("json", list(objects.values()))) + queue_fixture
    expected = set(TARGET_IDS)
    actual = {item["pk"] for item in fixture if item["model"] == "complaints.complaint"}
    if actual != expected:
        raise ValueError("نطاق النسخة الاحتياطية لا يطابق البلاغات الأربعة.")
    folder = HERE / "old_complaints_backups"
    folder.mkdir(exist_ok=True)
    name = "before_delete_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8] + ".zip"
    path = folder / name
    manifest = {"preview": preview, "created_at": datetime.now(timezone.utc).isoformat(),
                "fixture_sha256": digest(fixture), "media_files_deleted": False,
                "note": "نسخة خاصة بالسجلات التابعة للبلاغات الأربعة، وليست نسخة كاملة لقاعدة البيانات. احتفظي بها محليًا؛ قد تتضمن بيانات مواطنين."}
    # Windows requires a writable descriptor for os.fsync / _commit.
    # Close the ZIP first so its directory is complete, then flush and sync
    # the same writable handle before the database transaction can commit.
    with path.open("x+b") as stream:
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("fixture.json", json_text(fixture))
            archive.writestr("manifest.json", json_text(manifest))
        stream.flush()
        os.fsync(stream.fileno())
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None or digest(json.loads(archive.read("fixture.json"))) != manifest["fixture_sha256"]:
            raise ValueError("تعذر التحقق من النسخة الاحتياطية. لم يُحفظ أي حذف.")
    return path


def apply(models, plan):
    from django.core import serializers
    from django.db import connection, transaction
    from django.db.models.deletion import Collector
    C, H, W, A, QEntry, F = models
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [7360251201])
        # Lock the reviewed roots and dependent rows before checking the plan again.
        for query in scoped_queries(models):
            list(query.select_for_update().order_by("pk"))
        current = snapshot(models)
        if current["fingerprint"] != plan.get("fingerprint") or current["target_ids"] != plan.get("target_ids"):
            raise ValueError("تغيرت البلاغات بعد المعاينة. أعيدي --check.")
        if current["status"] != "ready":
            raise ValueError("البلاغات غير جاهزة للحذف.")
        other_rows = list(C.objects.exclude(pk__in=TARGET_IDS).order_by("pk"))
        other_ids = [obj.pk for obj in other_rows]
        other_hash = digest(json.loads(serializers.serialize("json", other_rows)))
        queues = scoped_queries(models)[4]
        queue_fixture = json.loads(serializers.serialize("json", queues.order_by("pk")))
        queue_collector = Collector(using="default")
        queue_collector.collect(queues)
        # Queue entries are removed first to satisfy WorkOrder's PROTECT relation.
        # All changes are still uncommitted and roll back if backup or auditing fails.
        validate_queue_collector(queue_collector, QEntry)
        queue_collector.delete()
        collector = Collector(using="default")
        collector.collect(C.objects.filter(pk__in=TARGET_IDS))
        backup = backup_collector(collector, queue_fixture, current)
        total, counts = collector.delete()
        if C.objects.filter(pk__in=TARGET_IDS).exists() or W.objects.filter(complaint_id__in=TARGET_IDS).exists():
            raise ValueError("فشل تدقيق الحذف؛ ستُلغى المعاملة.")
        after = C.objects.filter(pk__in=other_ids).order_by("pk")
        if digest(json.loads(serializers.serialize("json", after))) != other_hash:
            raise ValueError("تغير بلاغ خارج النطاق؛ ستُلغى المعاملة.")
        result = {"status": "deleted", "deleted_complaint_ids": list(TARGET_IDS),
                  "deleted_related_rows": counts, "backup": str(backup),
                  "remaining_complaints": C.objects.count(), "media_files_deleted": False,
                  "warehouse_changed": False,
                  "next": "شغلي فحص حزمة البلاغات من جديد: python .\\CityVoice_Full_Lifecycle\\import_lifecycle.py --check"}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    setup()
    models = get_models()
    if args.apply:
        if not PLAN_FILE.is_file():
            raise ValueError("شغلي --check أولًا.")
        plan = json.loads(PLAN_FILE.read_text(encoding="utf-8"))
        if plan.get("database") != "cityvoice_operational" or plan.get("target_ids") != list(TARGET_IDS):
            raise ValueError("خطة حذف غير صالحة.")
        result = apply(models, plan)
    else:
        from django.db import connection, transaction
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            result = snapshot(models)
        result["database_changed"] = False
        write_json(PLAN_FILE, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"status": "stopped", "error": str(error),
                          "next": "أرسلي نص الخطأ. إذا حدث انقطاع اتصال أثناء --apply، افحصي البلاغات أولًا باستخدام --check قبل إعادة المحاولة."}, ensure_ascii=False, indent=2))
        sys.exit(1)
