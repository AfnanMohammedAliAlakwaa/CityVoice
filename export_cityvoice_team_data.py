"""Export a private team handoff: two PostgreSQL dumps, media, and group mapping.

Place in CityVoice. Default --check is read-only. Stop both development servers,
run the normal ETL once, then --export. The ZIP is not meant for GitHub.
No PostgreSQL passwords, .env files, or server roles are written into the ZIP.
Application accounts and their password hashes ARE part of the private dumps.
"""
from pathlib import Path
from datetime import datetime, timezone
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
ROLES = {"operational": ("operational_system", "operational_config.settings"),
         "analytical": ("analytical_system", "analytical_config.settings")}
EXPORT_FOLDER = ROOT / "team_data_exports"
IGNORE_RULE = "/team_data_exports/"


def sha256(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def run_private(args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs)
    if result.returncode:
        # Do not print a settings traceback, connection string, or environment.
        raise ValueError("تعذر تنفيذ خطوة محلية (" + Path(args[0]).name + "). افحصي مسار PostgreSQL والاتصال، ثم أرسلي ملخص الخطأ دون كلمات مرور.")
    return result


def pg_tools(explicit=None, expected_major=None):
    directories = []
    if explicit:
        directories.append(Path(explicit))
    if not explicit and os.name == "nt":
        base = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL"
        directories.append(base / str(expected_major or 17) / "bin")
        if base.is_dir():
            directories.extend(sorted(base.glob("*/bin"), reverse=True))
    found = shutil.which("pg_dump")
    if found and not explicit:
        directories.append(Path(found).parent)
    for directory in dict.fromkeys(directories):
        suffix = ".exe" if os.name == "nt" else ""
        dump, restore = directory / ("pg_dump" + suffix), directory / ("pg_restore" + suffix)
        if dump.is_file() and restore.is_file():
            version = run_private([str(dump), "--version"]).stdout.strip()
            match = re.search(r"(\d+)(?:\.\d+)", version)
            if match and (expected_major is None or int(match.group(1)) == expected_major):
                return dump, restore, int(match.group(1)), version
    raise ValueError("لم أجد pg_dump وpg_restore. استخدمي --pg-bin مع مسار مثل C:\\Program Files\\PostgreSQL\\17\\bin.")


def metadata(role):
    from django.apps import apps
    from django.conf import settings
    from django.db import connection, transaction, models
    if connection.vendor != "postgresql":
        raise ValueError("تتطلب الحزمة قاعدتي PostgreSQL المعتادتين.")
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cursor.execute("SHOW server_version_num")
            major = int(cursor.fetchone()[0]) // 10000
            cursor.execute("SELECT extname, extversion FROM pg_extension ORDER BY extname")
            extensions = dict(cursor.fetchall())
            cursor.execute("SELECT schemaname, tablename FROM pg_tables WHERE schemaname NOT LIKE 'pg_%' AND schemaname <> 'information_schema' ORDER BY schemaname, tablename")
            tables = cursor.fetchall()
            signatures = {}
            quote = connection.ops.quote_name
            for schema, table in tables:
                # Hashes are computed in PostgreSQL; individual rows are not logged.
                relation = quote(schema) + "." + quote(table)
                cursor.execute("SELECT count(*), md5(coalesce(string_agg(rowhash, '' ORDER BY rowhash), '')) FROM (SELECT md5(row_to_json(t)::text) AS rowhash FROM " + relation + " t) q")
                count, checksum = cursor.fetchone()
                signatures[schema + "." + table] = {"rows": count, "checksum": checksum}
        root = Path(settings.MEDIA_ROOT).resolve() if getattr(settings, "MEDIA_ROOT", "") else None
        references = set()
        for model in apps.get_models():
            for field in model._meta.fields:
                if isinstance(field, models.FileField):
                    values = model.objects.exclude(**{field.name: ""}).exclude(**{field.name + "__isnull": True}).values_list(field.name, flat=True)
                    for name in values:
                        path = Path(field.storage.path(name)).resolve()
                        if root is None or not path.is_relative_to(root):
                            raise ValueError("يوجد مرفق خارج MEDIA_ROOT؛ يلزم مراجعة التخزين قبل التصدير.")
                        if not path.is_file():
                            raise ValueError("صورة أو مرفق مشار إليه في القاعدة غير موجود: " + str(name))
                        references.add(path.relative_to(root).as_posix())
        counts = {}
        if role == "operational":
            for app, model in (("complaints", "Complaint"), ("maintenance", "WorkOrder"),
                               ("maintenance", "MaintenanceTeam"), ("maintenance", "MaintenanceTeamMember"),
                               ("feedback", "ComplaintFeedback")):
                cls = apps.get_model(app, model)
                counts[model] = cls.objects.count()
            counts["field_workers"] = apps.get_model(settings.AUTH_USER_MODEL).objects.filter(role="field_worker").count()
        else:
            for model in ("FactComplaint", "FactWorkOrder", "FactAssetCondition"):
                cls = apps.get_model("warehouse", model)
                counts[model] = cls.objects.filter(is_current_source_record=True).count()
            run = apps.get_model("warehouse", "ETLRun").objects.order_by("-pk").first()
            if run is None or run.status != "succeeded" or run.rows_rejected:
                raise ValueError("آخر ETL غير جاهز للتسليم. شغلي ETL وراجعي رفض السجلات أولًا.")
            counts["last_etl_run"] = run.pk
    return {"role": role, "database_name": str(connection.settings_dict["NAME"]),
            "postgresql_major": major, "extensions": extensions,
            "counts": counts, "table_signature": signatures,
            "media_root": str(root) if root else None, "referenced_media": sorted(references)}


def child(role, dump_path=None, pg_bin=None):
    app, module = ROLES[role]
    sys.path.insert(0, str(ROOT / app))
    os.environ["DJANGO_SETTINGS_MODULE"] = module
    import django
    django.setup()
    before = metadata(role)
    if dump_path:
        from django.db import connection
        dump, restore, major, version = pg_tools(pg_bin, before["postgresql_major"])
        if major != before["postgresql_major"]:
            raise ValueError("استخدمي أدوات pg_dump من نفس الإصدار الرئيسي لخادم PostgreSQL.")
        config = connection.settings_dict
        environment = dict(os.environ)
        for key, variable in (("HOST", "PGHOST"), ("PORT", "PGPORT"), ("USER", "PGUSER"), ("PASSWORD", "PGPASSWORD")):
            if config.get(key) not in (None, ""):
                environment[variable] = str(config[key])
        for key, variable in (("sslmode", "PGSSLMODE"), ("sslrootcert", "PGSSLROOTCERT"), ("sslcert", "PGSSLCERT"), ("sslkey", "PGSSLKEY"), ("options", "PGOPTIONS")):
            if config.get("OPTIONS", {}).get(key):
                environment[variable] = str(config["OPTIONS"][key])
        # Keep business/application accounts; discard browser session data.
        result = subprocess.run([str(dump), "--no-password", "--format=custom", "--no-acl",
            "--exclude-table-data=public.django_session", "--file", str(dump_path),
            "--dbname", str(config["NAME"])], env=environment, capture_output=True, text=True,
            encoding="utf-8", errors="replace")
        if result.returncode:
            raise ValueError("فشل pg_dump؛ لم تُنتج حزمة نهائية. تحققي من اتصال القاعدة وصلاحية القراءة.")
        run_private([str(restore), "--list", str(dump_path)])
        after = metadata(role)
        if before["table_signature"] != after["table_signature"]:
            raise ValueError("تغيرت القاعدة أثناء التصدير؛ أوقفي السيرفرات وأعيدي المحاولة.")
        before["dump_tool_version"] = version
    print(json.dumps(before, ensure_ascii=False))


def inspect_app(role, dump_path=None, pg_bin=None):
    arguments = [sys.executable, "-B", str(Path(__file__).resolve()), "--_app", role]
    if dump_path:
        arguments += ["--_dump-file", str(dump_path)]
    if pg_bin:
        arguments += ["--pg-bin", str(pg_bin)]
    result = subprocess.run(arguments, cwd=ROOT, env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        try:
            message = json.loads(result.stdout)["error"]
        except (ValueError, KeyError):
            message = "تعذر قراءة إعدادات " + role + "؛ شغلي الأداة بالبيئة الافتراضية المعتادة."
        raise ValueError(message)
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise ValueError("تعذر قراءة ملخص التطبيق. لم تُطبع إعدادات الاتصال.") from None


def media_files(root):
    if root is None:
        return []
    root = Path(root).resolve()
    if not root.exists():
        return []
    files = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("يوجد رابط إلى ملف خارج مجلد الصور؛ يلزم مراجعته قبل النسخ.")
        files.append(path)
    return files


def git_guard(apply=False):
    ignore = ROOT / ".gitignore"
    existing = ignore.read_bytes() if ignore.exists() else b""
    text = existing.decode("utf-8-sig")
    git = shutil.which("git")
    if git and (ROOT / ".git").exists():
        tracked = run_private([git, "ls-files", "--", "team_data_exports"], cwd=ROOT).stdout.strip()
        if tracked:
            raise ValueError("يوجد ملف تسليم بيانات متتبع في Git؛ يلزم إخراجه من التتبع قبل إنشاء الحزمة.")
    if apply and IGNORE_RULE not in text.splitlines():
        EXPORT_FOLDER.mkdir(exist_ok=True)
        backup = EXPORT_FOLDER / "gitignore_before_export.txt"
        if not backup.exists():
            backup.write_bytes(existing)
        updated = text.rstrip("\r\n") + "\n\n# Private team database/media exports\n" + IGNORE_RULE + "\n"
        with ignore.open("wb") as stream:
            stream.write(updated.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())


README = """CityVoice — تسليم بيانات الفريق
=================================
هذه حزمة خاصة للفريق. تحتوي حسابات التطبيق وتجزئات كلمات مرورها.
لا ترفعيها إلى GitHub العام. لا تتضمن .env أو كلمة مرور PostgreSQL أو أدواره.

المحتوى
- databases/operational.dump: قاعدة التشغيل كاملة، ومنها الفرق والعمال والبلاغات.
- databases/analytical.dump: المستودع والحسابات والصلاحيات والتحليلات المحفوظة.
- media/operational وmedia/analytical: ملفات الصور والمرفقات الفعلية.
- cityvoice_analysis_groups.csv إن وجد: تعريف سيناريوهات التكرار.
- manifest.json: إصدارات PostgreSQL/PostGIS والأعداد وبصمات الملفات.
بيانات جلسات المتصفح مستبعدة؛ تسجل كل زميلة الدخول من جديد.

عند زميلاتك — لا يحتاج إدخال سجلات يدويًا
1. اسحبي الكود النهائي نفسه من GitHub وثبتي متطلباته محليًا.
2. استخدمي PostgreSQL من الإصدار الرئيسي نفسه المذكور في manifest.json،
   مع PostGIS المتوافق المثبت على خادم PostgreSQL، وبيئة GIS المعتادة للمشروع.
3. أنشئي قاعدتين جديدتين وفارغتين حتى تبقى قواعدك الحالية محفوظة.
   مثال أسماء: cityvoice_team_operational وcityvoice_team_warehouse.
4. استعيدي الملفين باستخدام pgAdmin Restore أو أوامر PowerShell أدناه.
5. اضبطي إعداد اسم قاعدة كل نظام في .env المحلي وفق .env.example في المشروع.
   اسم مستخدم PostgreSQL وكلمة مروره ومسارات GDAL/GEOS تبقى خاصة بجهازك.
6. انسخي محتويات media/operational إلى MEDIA_ROOT للنظام التشغيلي،
   ومحتويات media/analytical إلى MEDIA_ROOT للنظام التحليلي.
   لا تستبدلي ملفات مختلفة تحمل الاسم نفسه؛ استخدمي مجلد صور جديدًا إن لزم.
7. شغلي النظامين. لا تعيدي تشغيل سكربتات إنشاء البلاغات بعد استعادة القاعدتين.

أوامر استعادة نموذجية
عدلي مسار إصدار PostgreSQL واسم المستخدم محليًا. سيطلب كلمة مرور جهازك.
الأوامر لا تحذف قواعد قائمة ولا تستخدم --clean:

& "C:\\Program Files\\PostgreSQL\\17\\bin\\createdb.exe" -h localhost -p 5432 -U postgres -T template0 cityvoice_team_operational
& "C:\\Program Files\\PostgreSQL\\17\\bin\\createdb.exe" -h localhost -p 5432 -U postgres -T template0 cityvoice_team_warehouse

من المجلد الذي فُكت الحزمة داخله:
& "C:\\Program Files\\PostgreSQL\\17\\bin\\pg_restore.exe" -h localhost -p 5432 -U postgres --exit-on-error --single-transaction --no-owner --no-acl -d cityvoice_team_operational .\\databases\\operational.dump
& "C:\\Program Files\\PostgreSQL\\17\\bin\\pg_restore.exe" -h localhost -p 5432 -U postgres --exit-on-error --single-transaction --no-owner --no-acl -d cityvoice_team_warehouse .\\databases\\analytical.dump

نسخة البيانات متطابقة وقت التصدير، وليست تزامنًا مستمرًا بين أجهزة منفصلة.
أي تغييرات لاحقة في PostgreSQL محلية حتى تُشارك حزمة محدثة أو تُستخدم قاعدة مشتركة.
لا حاجة لتشغيل migrations قديمة أو أدوات إدخال العينة من جديد على لقطة مستعادة
بكود المشروع نفسه. عند إضافة migrations لاحقة اتبعي تعليمات تحديث المشروع.

مراجع رسمية:
https://www.postgresql.org/docs/17/app-pgdump.html
https://www.postgresql.org/docs/17/app-pgrestore.html
"""


def check_ready(info, tool_major):
    if info["operational"]["database_name"] == info["analytical"]["database_name"]:
        raise ValueError("قاعدتا التشغيل والتحليل يجب أن تكونا منفصلتين.")
    if any(item["postgresql_major"] != tool_major for item in info.values()):
        raise ValueError("يجب استخدام أدوات PostgreSQL من نفس الإصدار الرئيسي للخادمين.")
    op, dw = info["operational"]["counts"], info["analytical"]["counts"]
    if op["Complaint"] != dw["FactComplaint"] or op["WorkOrder"] != dw["FactWorkOrder"]:
        raise ValueError("أعداد التشغيل والمستودع غير متطابقة؛ شغلي ETL قبل التصدير.")


def export_bundle(info, pg_bin):
    git_guard(apply=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = EXPORT_FOLDER / ("CityVoice_Team_Data_" + timestamp + ".zip")
    if destination.exists():
        raise ValueError("ملف حزمة موجود بالاسم نفسه؛ أعيدي المحاولة بعد لحظة.")
    temp_zip = destination.with_suffix(".zip.tmp")
    manifest = {"format_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
                "private_team_data": True, "database_records_changed": False,
                "sessions_excluded": True, "databases": {}, "media": {}, "files": {}}
    try:
        with tempfile.TemporaryDirectory(prefix="cityvoice_team_dump_", dir=EXPORT_FOLDER) as temporary:
            stage = Path(temporary)
            dumped = {}
            for role in ROLES:
                print("Exporting " + role + " database...", flush=True)
                path = stage / (role + ".dump")
                dumped[role] = inspect_app(role, path, pg_bin)
                if dumped[role]["table_signature"] != info[role]["table_signature"]:
                    raise ValueError("تغيرت البيانات منذ الفحص؛ أوقفي السيرفرين وأعيدي التصدير.")
                manifest["databases"][role] = {key: dumped[role][key] for key in
                    ("database_name", "postgresql_major", "extensions", "counts", "dump_tool_version")}
            for role in ROLES:
                final = inspect_app(role, pg_bin=pg_bin)
                if final["table_signature"] != dumped[role]["table_signature"]:
                    raise ValueError("تغيرت البيانات أثناء جمع القاعدتين؛ لم أحفظ حزمة نهائية.")
            with zipfile.ZipFile(temp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for role in ROLES:
                    path = stage / (role + ".dump")
                    name = "databases/" + role + ".dump"
                    archive.write(path, name)
                    manifest["files"][name] = {"bytes": path.stat().st_size, "sha256": sha256(path)}
                    media_root = Path(dumped[role]["media_root"]) if dumped[role]["media_root"] else None
                    files = media_files(media_root)
                    manifest["media"][role] = {"archive_prefix": "media/" + role + "/",
                                             "file_count": len(files),
                                             "referenced_files": len(dumped[role]["referenced_media"])}
                    for path in files:
                        name = "media/" + role + "/" + path.relative_to(media_root).as_posix()
                        before = sha256(path)
                        archive.write(path, name)
                        if sha256(path) != before:
                            raise ValueError("تغير ملف صورة أثناء النسخ؛ لم أحفظ حزمة نهائية.")
                        manifest["files"][name] = {"bytes": path.stat().st_size, "sha256": before}
                support = ROOT / "cityvoice_analysis_groups.csv"
                if support.is_file():
                    archive.write(support, support.name)
                    manifest["files"][support.name] = {"bytes": support.stat().st_size, "sha256": sha256(support)}
                archive.writestr("README_AR.txt", README)
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            with zipfile.ZipFile(temp_zip) as archive:
                if archive.testzip() is not None:
                    raise ValueError("فشل التحقق من الحزمة.")
                for name, item in manifest["files"].items():
                    digest = hashlib.sha256()
                    size = 0
                    with archive.open(name) as stream:
                        for block in iter(lambda: stream.read(1024 * 1024), b""):
                            digest.update(block)
                            size += len(block)
                    if digest.hexdigest() != item["sha256"] or size != item["bytes"]:
                        raise ValueError("فشل تطابق ملف داخل الحزمة؛ لم أحفظ حزمة نهائية.")
            for role in ROLES:
                final = inspect_app(role, pg_bin=pg_bin)
                if final["table_signature"] != dumped[role]["table_signature"]:
                    raise ValueError("تغيرت القاعدة أثناء نسخ الصور؛ أعيدي التصدير بعد إيقاف السيرفرين.")
            temp_zip.replace(destination)
    finally:
        temp_zip.unlink(missing_ok=True)
    checksum = sha256(destination)
    destination.with_suffix(".zip.sha256.txt").write_text(checksum + "  " + destination.name + "\n", encoding="utf-8")
    return {"status": "exported", "file": str(destination), "bytes": destination.stat().st_size,
            "sha256": checksum, "counts": {role: item["counts"] for role, item in info.items()},
            "database_changed": False, "private_team_data": True,
            "next": "شاركي الحزمة مع زميلاتك عبر قناة خاصة. لا حاجة لإرفاق قواعد البيانات في المحادثة."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--export", action="store_true")
    parser.add_argument("--pg-bin")
    parser.add_argument("--_app", choices=ROLES, help=argparse.SUPPRESS)
    parser.add_argument("--_dump-file", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args._app:
        child(args._app, args._dump_file, args.pg_bin)
        return
    for directory, _ in ROLES.values():
        if not (ROOT / directory / "manage.py").is_file():
            raise ValueError("ضعي الأداة داخل CityVoice بجوار مجلدي النظامين.")
    info = {role: inspect_app(role, pg_bin=args.pg_bin) for role in ROLES}
    _, _, major, version = pg_tools(args.pg_bin, info["operational"]["postgresql_major"])
    check_ready(info, major)
    git_guard()
    if args.export:
        output = export_bundle(info, args.pg_bin)
    else:
        output = {"status": "ready", "pg_dump": version,
                  "counts": {role: item["counts"] for role, item in info.items()},
                  "media_files": {role: len(media_files(item["media_root"])) for role, item in info.items()},
                  "database_changed": False,
                  "next": "أوقفي السيرفرين، شغلي ETL مرة أخيرة، ثم شغلي python .\\export_cityvoice_team_data.py --export"}
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(json.dumps({"status": "stopped", "error": str(error), "database_changed": False},
                         ensure_ascii=False, indent=2))
        sys.exit(1)
