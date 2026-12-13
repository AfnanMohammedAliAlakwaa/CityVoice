import argparse
import csv
import os
import secrets
import string
from datetime import datetime
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent

SERVICES = {
    1: "النظافة وإدارة النفايات",
    2: "الطرق والأرصفة",
    3: "الإنارة العامة",
    4: "المياه والصرف الصحي",
}

# الأسماء افتراضية لبيانات المشروع.
# أول شخص في كل فريق جديد يصبح قائدًا.
# قائد الفريق الموجود يُحفظ كما هو.
PLAN = [
    (
        1,
        "فريق النظافة الأول – مديرية معين",
        [
            ("khaled.alomari", "خالد العمري"),
            ("samer.alsabri", "سامر الصبري"),
            ("adel.alharazi", "عادل الحرازي"),
        ],
    ),
    (
        1,
        "فريق جمع ونقل النفايات – مديرية معين",
        [
            ("fouad.alhaimi", "فؤاد الحيمي"),
            ("saleh.alsharafi", "صالح الشرفي"),
            ("jalal.alansi", "جلال العنسي"),
            ("ameen.alwadeai", "أمين الوادعي"),
            ("nasser.almatari", "ناصر المطري"),
            ("tariq.aldobai", "طارق الدبعي"),
        ],
    ),
    (
        1,
        "فريق تنظيف الشوارع ورفع المخلفات – مديرية معين",
        [
            ("ibrahim.alahdal", "إبراهيم الأهدل"),
            ("hamed.aljabri", "حامد الجبري"),
            ("mohammed.alkibsi", "محمد الكبسي"),
            ("abdulrahman.aljawfi", "عبدالرحمن الجوفي"),
            ("hussein.almashriqi", "حسين المشرقي"),
            ("ammar.almulaiki", "عمار المليكي"),
            ("aref.almarhabi", "عارف المرهبي"),
            ("abdulmalik.alsanaani", "عبدالملك الصنعاني"),
        ],
    ),
    (
        2,
        "فريق صيانة الطرق الأول – مديرية معين",
        [
            ("nabil.almoqatari", "نبيل المقطري"),
            ("yasser.alabsi", "ياسر العبسي"),
            ("fares.alqobati", "فارس القباطي"),
        ],
    ),
    (
        2,
        "فريق صيانة الأرصفة – مديرية معين",
        [
            ("asem.alqaisi", "عاصم القيسي"),
            ("hamza.aldailami", "حمزة الديلمي"),
            ("shehab.aldhamari", "شهاب الذماري"),
            ("mithaq.alhamdani", "ميثاق الهمداني"),
            ("raed.alshami", "رائد الشامي"),
        ],
    ),
    (
        2,
        "فريق معالجة الحفر والهبوطات – مديرية معين",
        [
            ("akram.alqadri", "أكرم القادري"),
            ("rabee.alsalahi", "ربيع الصلاحي"),
            ("moath.alhimyari", "معاذ الحميري"),
            ("tawfiq.alnajjar", "توفيق النجار"),
            ("sameer.alazab", "سمير العزب"),
            ("adel.alshuaibi", "عادل الشعيبي"),
        ],
    ),
    (
        4,
        "فريق صيانة الصرف الصحي الأول – مديرية معين",
        [
            ("waleed.alsharabi", "وليد الشرعبي"),
            ("basem.alareeqi", "باسم العريقي"),
            ("anwar.albadani", "أنور البعداني"),
        ],
    ),
    (
        4,
        "فريق صيانة شبكات المياه – مديرية معين",
        [
            ("mansour.aljalal", "منصور الجلال"),
            ("hisham.almashrai", "هشام المشرعي"),
            ("jaber.alsanabani", "جابر السنباني"),
            ("fawaz.alodaini", "فواز العديني"),
        ],
    ),
    (
        4,
        "فريق طوارئ المياه والصرف الصحي – مديرية معين",
        [
            ("fahd.alyafai", "فهد اليافعي"),
            ("mamoun.alansi", "مأمون العنسي"),
            ("osama.almahweeti", "أسامة المحويتي"),
            ("abdullah.alqasimi", "عبدالله القاسمي"),
            ("salem.alhubaishi", "سالم الحبيشي"),
        ],
    ),
    (
        3,
        "فريق صيانة الإنارة الأول – مديرية معين",
        [
            ("marwan.aldhaifani", "مروان الذيفاني"),
            ("haitham.alsaqqaf", "هيثم السقاف"),
            ("rami.alyafai", "رامي اليافعي"),
        ],
    ),
    (
        3,
        "فريق صيانة أعمدة الإنارة – مديرية معين",
        [
            ("basheer.alhaddad", "بشير الحداد"),
            ("eyad.alsamei", "إياد السامعي"),
            ("anas.alsabri", "أنس الصبري"),
            ("hatem.alharraz", "حاتم الحراز"),
        ],
    ),
    (
        3,
        "فريق طوارئ الإنارة – مديرية معين",
        [
            ("zakaria.alsaqqaf", "زكريا السقاف"),
            ("nizar.alomari", "نزار العمري"),
            ("rafiq.alharazi", "رفيق الحرازي"),
        ],
    ),
]


def seed_teams(apply=False):
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError
    from django.db import transaction

    from maintenance.models import MaintenanceTeam, MaintenanceTeamMember
    from municipal_services.models import MunicipalService

    User = get_user_model()

    if settings.AUTH_USER_MODEL.lower() != "accounts.user":
        raise RuntimeError("يجب تشغيل الملف بإعدادات النظام التشغيلي.")

    usernames = [
        username
        for _, _, workers in PLAN
        for username, _ in workers
    ]

    if len(PLAN) != 12 or len(usernames) != 53:
        raise RuntimeError("عدد الفرق أو العمال في الخطة غير صحيح.")

    if len(set(name.casefold() for name in usernames)) != 53:
        raise RuntimeError("توجد أسماء مستخدمين مكررة في الخطة.")

    phone_numbers = iter(range(777600001, 777699999))
    rows = []
    new_workers = 0
    new_teams = 0
    pending_file = None
    final_file = None

    def next_phone():
        for number in phone_numbers:
            value = str(number)
            if not User.objects.filter(phone_number=value).exists():
                return value
        raise RuntimeError("لم يتوفر رقم تجريبي مناسب.")

    def new_password(user):
        alphabet = string.ascii_letters + string.digits + "!@#"
        for _ in range(100):
            value = "Cv!" + "".join(
                secrets.choice(alphabet) for _ in range(13)
            )
            if not any(character.isdigit() for character in value):
                continue
            try:
                validate_password(value, user=user)
            except ValidationError:
                continue
            return value
        raise RuntimeError("تعذر إنشاء كلمة مرور توافق إعدادات المشروع.")

    print("Database:", settings.DATABASES["default"]["NAME"])
    print("Mode:", "APPLY" if apply else "DRY RUN")

    with transaction.atomic():
        services = {
            service.pk: service
            for service in MunicipalService.objects.select_for_update().filter(
                pk__in=SERVICES,
            )
        }

        for service_id, expected_name in SERVICES.items():
            service = services.get(service_id)

            if service is None:
                raise RuntimeError(f"الخدمة رقم {service_id} غير موجودة.")

            if service.name_ar.strip() != expected_name:
                raise RuntimeError(
                    f"اسم الخدمة رقم {service_id} مختلف عن الخطة."
                )

            if not service.is_active:
                raise RuntimeError(f"الخدمة غير مفعلة: {service.name_ar}")

        for index, (service_id, team_name, planned_workers) in enumerate(
            PLAN, start=1
        ):
            service = services[service_id]

            team = (
                MaintenanceTeam.objects.select_for_update()
                .filter(service_id=service_id, name=team_name)
                .first()
            )

            if team is None:
                team = MaintenanceTeam(
                    name=team_name,
                    service=service,
                    is_active=True,
                )
                team.full_clean()
                team.save()
                new_teams += 1
            elif not team.is_active:
                raise RuntimeError(
                    f"الفريق الموجود موقوف؛ راجعه أولًا: {team_name}"
                )

            workers = []

            for username, full_name in planned_workers:
                matches = list(
                    User.objects.select_for_update()
                    .filter(username__iexact=username)[:2]
                )

                if len(matches) > 1:
                    raise RuntimeError(
                        f"يوجد أكثر من حساب يطابق اسم المستخدم: {username}"
                    )

                password = ""
                created = not matches

                if matches:
                    user = matches[0]

                    if (
                        user.role != "field_worker"
                        or user.worker_service_id != service_id
                        or not user.is_active
                        or user.is_staff
                        or user.is_superuser
                    ):
                        raise RuntimeError(
                            f"الحساب الموجود يحتاج مراجعة: {username}"
                        )
                else:
                    first_name, last_name = full_name.split(" ", 1)

                    user = User(
                        username=username,
                        first_name=first_name,
                        last_name=last_name,
                        email=f"{username}@example.com",
                        phone_number=next_phone(),
                        role="field_worker",
                        worker_service=service,
                        is_active=True,
                        is_staff=False,
                        is_superuser=False,
                    )

                    password = new_password(user)
                    user.set_password(password)
                    user.full_clean()
                    user.save()
                    new_workers += 1

                other_memberships = MaintenanceTeamMember.objects.filter(
                    worker=user,
                ).exclude(team=team)

                if other_memberships.exists():
                    raise RuntimeError(
                        f"العامل مرتبط بفريق آخر؛ لم تُنقل عضويته: {username}"
                    )

                workers.append((user, password, created))

            worker_ids = [user.pk for user, _, _ in workers]

            unexpected = MaintenanceTeamMember.objects.filter(
                team=team,
            ).exclude(worker_id__in=worker_ids)

            if unexpected.exists():
                raise RuntimeError(
                    f"الفريق يحتوي أعضاء إضافيين؛ لم يُحذف أحد: {team_name}"
                )

            leaders = list(
                MaintenanceTeamMember.objects.filter(
                    team=team,
                    role="leader",
                )
            )

            if len(leaders) > 1:
                raise RuntimeError(f"الفريق يحتوي أكثر من قائد: {team_name}")

            leader_id = (
                leaders[0].worker_id
                if leaders
                else workers[0][0].pk
            )

            for user, password, created in workers:
                role = "leader" if user.pk == leader_id else "member"

                membership = MaintenanceTeamMember.objects.filter(
                    team=team,
                    worker=user,
                ).first()

                if membership is None:
                    membership = MaintenanceTeamMember(
                        team=team,
                        worker=user,
                        role=role,
                    )
                    membership.full_clean()
                    membership.save()
                elif membership.role != role:
                    membership.role = role
                    membership.full_clean()
                    membership.save()

                rows.append({
                    "service": service.name_ar,
                    "team": team.name,
                    "name": user.get_full_name().strip(),
                    "username": user.username,
                    "email": user.email,
                    "phone": user.phone_number,
                    "team_role": "قائد" if role == "leader" else "عضو",
                    "password": password,
                    "account_status": (
                        "حساب جديد"
                        if created
                        else "حساب موجود؛ كلمة المرور الحالية لم تتغير"
                    ),
                })

            print(
                f"[{index}/12] {team.name} — "
                f"{len(workers)} أشخاص"
            )

        if apply:
            if new_workers:
                private_dir = PROJECT_DIR / "private_data"
                private_dir.mkdir(exist_ok=True)

                ignore_file = private_dir / ".gitignore"
                if not ignore_file.exists():
                    ignore_file.write_text(
                        "*\n!.gitignore\n",
                        encoding="utf-8",
                    )
                elif "*" not in ignore_file.read_text(
                    encoding="utf-8-sig"
                ).splitlines():
                    with ignore_file.open("a", encoding="utf-8") as handle:
                        handle.write("\n*\n")

                stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                final_file = private_dir / f"team_accounts_{stamp}.csv"
                pending_file = private_dir / f"team_accounts_{stamp}.pending.csv"

                with pending_file.open(
                    "w",
                    encoding="utf-8-sig",
                    newline="",
                ) as handle:
                    writer = csv.DictWriter(
                        handle,
                        fieldnames=list(rows[0]),
                    )
                    writer.writeheader()
                    writer.writerows(rows)
        else:
            transaction.set_rollback(True)

    print()
    print("Target teams:", len(PLAN))
    print("Target workers:", len(rows))
    print("New teams:", new_teams)
    print("New workers:", new_workers)

    if not apply:
        print("DRY RUN OK — لم تُحفظ سجلات التجربة.")
        print("لم يُنشأ ملف كلمات مرور.")
        return

    if pending_file is not None:
        try:
            pending_file.replace(final_file)
            print("Accounts CSV:", final_file)
        except OSError:
            print("تم حفظ الحسابات والفرق.")
            print("افتح ملف الحسابات من هذا المسار:", pending_file)
    else:
        print("لم تُنشأ حسابات جديدة؛ لم تُغيّر كلمات المرور أو ملفاتها السابقة.")

    print("APPLY OK — تم حفظ الفرق والعضويات.")
    print("لم تُنشأ بلاغات أو أوامر عمل.")


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    if not (PROJECT_DIR / "manage.py").is_file():
        raise RuntimeError(
            "ضع الملف بجانب manage.py داخل operational_system."
        )

    os.environ["DJANGO_SETTINGS_MODULE"] = "operational_config.settings"

    import django
    django.setup()

    seed_teams(apply=args.apply)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"توقف التنفيذ: {exc}") from exc