"""Collect analytical app code and read-only counts to fix dashboard queries.

Put beside analytical_system in CityVoice; run with the normal virtualenv.
Creates CityVoice_Analytics_Query_Context.zip only; no database records change.
Excludes settings, .env, uploads, user records, passwords, and citizen comments.
"""
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter
import hashlib
import json
import os
import sys
import zipfile

ROOT = Path(__file__).resolve().parent
APP = ROOT / "analytical_system"
OUTPUT = ROOT / "CityVoice_Analytics_Query_Context.zip"
EXCLUDED = {
    ".git", ".venv", "venv", "env", "__pycache__", "node_modules", "site-packages",
    "media", "private_data", "etl_reports", "backups", "staticfiles", "vendor",
}
EXTENSIONS = {".py", ".html", ".js"}


def selected_files(app):
    result = []
    resolved_root = app.resolve()
    for path in sorted(app.rglob("*")):
        relative = path.relative_to(app)
        parts = relative.parts
        if any(part.startswith(".") or part.casefold() in EXCLUDED for part in parts):
            continue
        if path.suffix.lower() not in EXTENSIONS or not path.is_file():
            continue
        # Settings/configuration modules can contain connection details.
        name = path.name.casefold()
        if "settings" in name or "secret" in name or "credential" in name or "local_config" in name:
            continue
        if not path.resolve().is_relative_to(resolved_root):
            raise ValueError("ملف مرتبط بمسار خارج التطبيق؛ توقف الجمع.")
        if path.stat().st_size > 2_000_000:
            continue
        result.append(path)
    if len(result) > 800:
        raise ValueError("ملفات أكثر من المتوقع؛ لم أُنشئ حزمة كبيرة تلقائيًا.")
    return result


def warehouse_counts():
    sys.path.insert(0, str(APP))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "analytical_config.settings")
    import django
    django.setup()
    from django.apps import apps
    from django.db import connection, transaction
    from django.db.models import Avg
    if connection.vendor != "postgresql":
        raise ValueError("تحتاج أداة التشخيص اتصال PostgreSQL المعتاد.")
    result = {"database_changed": False, "models": {}}
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        for name in ("FactComplaint", "FactWorkOrder", "FactAssetCondition"):
            model = apps.get_model("warehouse", name)
            all_rows = model.objects.all()
            current = all_rows.filter(is_current_source_record=True)
            old = all_rows.filter(is_current_source_record=False)
            entry = {"all_rows": all_rows.count(), "current_rows": current.count(),
                     "archived_rows": old.count(),
                     "archived_source_ids": list(old.order_by("source_id").values_list("source_id", flat=True)[:20])}
            if name == "FactWorkOrder":
                entry.update(completed_all=all_rows.filter(status_id="completed").count(),
                             completed_current=current.filter(status_id="completed").count())
                entry["completion_percent_current"] = round(100 * entry["completed_current"] / entry["current_rows"], 1) if entry["current_rows"] else None
            if name == "FactComplaint":
                fields = {field.name for field in model._meta.fields}
                if "first_resolution_minutes" in fields:
                    entry["mean_resolution_minutes_all"] = all_rows.aggregate(value=Avg("first_resolution_minutes"))["value"]
                    entry["mean_resolution_minutes_current"] = current.aggregate(value=Avg("first_resolution_minutes"))["value"]
            result["models"][name] = entry
        run = apps.get_model("warehouse", "ETLRun").objects.order_by("-pk").first()
        if run:
            result["latest_etl"] = {name: getattr(run, name) for name in ("id", "status", "rows_rejected", "source_cutoff_at")}
    return result


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if not (APP / "manage.py").is_file():
        raise ValueError("ضعي الأداة داخل CityVoice بجوار analytical_system.")
    files = selected_files(APP)
    if not files:
        raise ValueError("لم أجد ملفات كود الواجهة.")
    diagnostics = warehouse_counts()
    manifest = {"collected_at": datetime.now(timezone.utc).isoformat(),
                "database_changed": False, "scope": "Analytical Python/templates/JavaScript and aggregate warehouse counts",
                "excluded": "settings, .env, media, passwords, user rows, citizen descriptions/comments",
                "files": {}, "normalized_utf8_lf_sha256": {}}
    temporary = OUTPUT.with_suffix(".zip.tmp")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                data = path.read_bytes()
                name = path.relative_to(ROOT).as_posix()
                manifest["files"][name] = hashlib.sha256(data).hexdigest()
                try:
                    normalized = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                    manifest["normalized_utf8_lf_sha256"][name] = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
                except UnicodeDecodeError:
                    pass
                archive.writestr(name, data)
            archive.writestr("warehouse_counts.json", json.dumps(diagnostics, ensure_ascii=False, indent=2, default=str))
            archive.writestr("source_inventory.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise ValueError("تعذر التحقق من الحزمة.")
        temporary.replace(OUTPUT)
    finally:
        temporary.unlink(missing_ok=True)
    print(json.dumps({"status": "collected", "code_files": len(files), "warehouse_counts": diagnostics,
                      "file": str(OUTPUT), "bytes": OUTPUT.stat().st_size,
                      "database_changed": False,
                      "next": "أرفقي CityVoice_Analytics_Query_Context.zip في المحادثة."},
                     ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"status": "stopped", "error": str(error), "database_changed": False},
                         ensure_ascii=False, indent=2))
        sys.exit(1)
