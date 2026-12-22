"""Append a labeled, synthetic CityVoice demonstration batch, using existing entities.
Default is a genuinely read-only preview. --apply requires the designated local DB,
a successful pg_dump backup, and one atomic transaction. No original rows are edited.
"""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
import os
import random
import shutil
import subprocess
import sys

BATCH = "[SIM-CV-300-20261222]"
PATTERN = r"^CV-[0-9]{4}-DE26[0-9A-F]{4}$"
DB_NAME = "cityvoice_team_operational"
N = 300
SEED = 20261222

# Actual service/category identifiers were inspected in the team's database.
SERVICE_CATEGORIES = [
    ("الإنارة العامة", [7,8,9,19]),
    ("الطرق والأرصفة", [4,5,6,20]),
    ("المياه والصرف الصحي", [10,11,12,21]),
    ("النظافة وإدارة النفايات", [1,2,3,22]),
]
DESCRIPTIONS = {
    1: ["تراكمت أكياس نفايات حول نقطة التجميع.", "تجمع مخلفات متناثرة بالقرب من الحاوية.", "تحتاج منطقة التجميع إلى تنظيف وإزالة المخلفات."],
    2: ["الحاوية ممتلئة وتحتاج إلى تفريغ.", "تظهر مشكلة في الحاوية وتحتاج إلى فحص.", "تعذر استخدام الحاوية بشكل طبيعي بسبب تراكم النفايات."],
    3: ["تأخر تفريغ الحاوية عن الموعد المتوقع.", "تحتاج نقطة جمع المخلفات إلى مرور فريق النظافة.", "لم يتم جمع المخلفات في موقع التجميع وفق السيناريو."],
    4: ["توجد حفرة تؤثر على مرور المركبات.", "تضرر سطح الطريق في مقطع قريب من موقع البلاغ.", "ظهرت تشققات وتلف في طبقة الطريق."],
    5: ["توجد أجزاء متضررة من الرصيف تعيق المشاة.", "يحتاج الرصيف إلى إعادة تسوية جزء منه.", "توجد مشكلة في بلاط الرصيف تتطلب المعالجة."],
    6: ["توجد عوائق تؤثر على انسيابية المرور.", "تحتاج حافة الطريق إلى إزالة العائق.", "عائق في مقطع الطريق يحد من سهولة الحركة."],
    7: ["عمود الإنارة لا يضيء أثناء فترة المساء.", "الإضاءة متقطعة وتحتاج إلى فحص.", "تعطل مصباح الإنارة في الموقع المحدد."],
    8: ["يظهر تلف في عمود الإنارة ويحتاج إلى فحص فني.", "تحتاج قاعدة عمود الإنارة إلى تقييم.", "لوحظ خلل في أجزاء عمود الإنارة وفق السيناريو."],
    9: ["توجد أسلاك مكشوفة قرب عمود الإنارة.", "تحتاج توصيلات الإنارة إلى عزل وفحص.", "خلل ظاهر في التوصيلات الكهربائية يحتاج إلى معالجة."],
    10: ["لوحظ تسرب مياه قرب نقطة المياه.", "تجمع مياه مستمر بالقرب من مصدر المياه.", "يوجد خلل محتمل في نقطة المياه يحتاج إلى فحص."],
    11: ["تجمع مياه الصرف قرب فتحة التصريف.", "بطء تصريف المياه واحتمال انسداد المنهل.", "طفح مياه يتطلب فحص شبكة الصرف."],
    12: ["غطاء المنهل متضرر ويحتاج إلى استبدال.", "يحتاج غطاء فتحة الصرف إلى تثبيت وفحص.", "لوحظ نقص أو تلف في غطاء المنهل."],
    19: ["ملاحظة فنية أخرى تخص الإنارة العامة."],
    20: ["ملاحظة أخرى تتعلق بسلامة الطريق أو الرصيف."],
    21: ["ملاحظة أخرى تخص شبكة المياه والصرف."],
    22: ["ملاحظة أخرى تتعلق بمستوى النظافة في الموقع."],
}
# Only use existing public-asset types appropriate for the reported category.
TYPE_HINTS = {
    1: ["حاوية نفايات"], 2: ["حاوية نفايات"], 3: ["حاوية نفايات"],
    4: ["طريق/شارع"], 5: ["طريق/شارع"], 6: ["طريق/شارع"],
    7: ["عمود إنارة"], 8: ["عمود إنارة"], 9: ["عمود إنارة"],
    10: ["نقطة مياه"], 11: ["منهل صرف صحي","مصرف مياه أمطار"],
    12: ["منهل صرف صحي"],
}
FEEDBACK = {
    5: "المعالجة التجريبية ممتازة وتمت في وقت مناسب.",
    4: "النتيجة التجريبية جيدة، مع إمكانية تحسين سرعة الاستجابة.",
    3: "الخدمة مقبولة في هذا السيناريو وتوجد فرصة للتحسين.",
    2: "تمت المعالجة في السيناريو لكن وقت الاستجابة أطول من المتوقع.",
    1: "التقييم التجريبي منخفض بسبب التأخر في الاستجابة.",
}
STATUS_LABEL = {}
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def root_path():
    current = Path.cwd()
    if (current / "operational_system" / "manage.py").is_file():
        return current
    if current.name == "operational_system" and (current / "manage.py").is_file():
        return current.parent
    raise SystemExit("Run from the CityVoice root or operational_system directory.")

def boot(project):
    require(os.environ.get("OPERATIONAL_DB_NAME") == DB_NAME,
            "Set OPERATIONAL_DB_NAME to cityvoice_team_operational.")
    sys.path.insert(0, str(project / "operational_system"))
    os.environ["DJANGO_SETTINGS_MODULE"] = "operational_config.settings"
    import django
    django.setup()

def verify_db():
    from django.db import connection
    with connection.cursor() as cur:
        cur.execute("SELECT current_database()")
        require(cur.fetchone()[0] == DB_NAME, "Wrong actual database.")

def backup(project):
    from django.db import connection
    config = connection.settings_dict
    dump = shutil.which("pg_dump") or r"C:\Program Files\PostgreSQL\17\bin\pg_dump.exe"
    restore = shutil.which("pg_restore") or str(Path(dump).with_name("pg_restore.exe"))
    require(Path(dump).is_file() and Path(restore).is_file(), "PostgreSQL backup tools not found; no records have been added.")
    path = project.parent / ("CityVoice_operational_before_demo300_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".dump")
    env = os.environ.copy()
    env["PGPASSWORD"] = str(config.get("PASSWORD") or "")
    command = [dump, "--no-password", "-Fc", "-f", str(path)]
    for key, flag in [("HOST","-h"),("PORT","-p"),("USER","-U")]:
        if config.get(key):
            command += [flag, str(config[key])]
    command.append(config["NAME"])
    subprocess.run(command, env=env, check=True)
    subprocess.run([restore,"--list",str(path)], stdout=subprocess.DEVNULL, check=True)
    print("BACKUP VERIFIED:", path, flush=True)
    return path

def oldest(*dates):
    return min(x for x in dates if x is not None)

def random_time(rng, lower, upper):
    seconds = int((upper-lower).total_seconds())
    if seconds < 0:
        return None
    return lower + timedelta(seconds=rng.randrange(seconds+1))

def overlaps(intervals, start, end):
    return any(start < old_end and old_start < end for old_start,old_end in intervals)

def actor_name(user):
    full = user.get_full_name().strip()
    return (f"{full} — {user.get_username()}" if full else user.get_username())

def distribution_for_service(index):
    # 50 completed orders: 40 repaired, 6 partial, 4 failed.
    # 25 closed + 15 resolved; 25 closed and 5 resolved receive feedback.
    order = [("closed","repaired",True)] * 25
    order += [("resolved","repaired",True)] * 5
    order += [("resolved","repaired",False)] * 10
    order += [("under_review","partially_repaired",False)] * 6
    order += [("under_review","not_repaired",False)] * 4
    no_order_review = [14,14,14,13][index]
    submitted = [8,8,7,7][index]
    rejected = [3,3,4,5][index]
    order += [("under_review",None,False)] * no_order_review
    order += [("submitted",None,False)] * submitted
    order += [("rejected",None,False)] * rejected
    require(len(order) == 75, "Unexpected service allocation.")
    return order

@dataclass
class Case:
    reference: str
    service: object
    category: object
    asset: object
    neighborhood_id: int
    citizen: object
    reviewer: object
    status: str
    result: str | None
    description: str
    address: str
    priority: str
    reported: datetime
    reviewed: datetime | None = None
    team: object = None
    worker: object = None
    assigned: datetime | None = None
    accepted: datetime | None = None
    started: datetime | None = None
    completed: datetime | None = None
    closed: datetime | None = None
    rejected: datetime | None = None
    feedback_at: datetime | None = None
    rating: int | None = None
    condition: str = ""
    complaint: object = field(default=None,repr=False)
    work_order: object = field(default=None,repr=False)

    @property
    def updated(self):
        return self.closed or self.rejected or self.completed or self.reviewed or self.reported

def make_plan():
    from django.db.models import Count, Min, Q
    from django.utils import timezone
    from complaints.models import Complaint, ComplaintHistory
    from maintenance.models import MaintenanceTeamMember, WorkOrder
    from municipal_services.models import MunicipalService, ServiceCategory
    from assets.models import MunicipalAsset
    from locations.models import Neighborhood
    from accounts.models import User

    rng = random.Random(SEED)
    require(not Complaint.objects.filter(Q(reference_number__regex=PATTERN) | Q(description__startswith=BATCH)).exists(),
            "Batch marker already exists, or a reference prefix collides. Refusing a duplicate import.")
    now = timezone.now()
    window = now - DAY*365
    end_limit = now - HOUR*2
    statuses = dict(Complaint._meta.get_field("status").flatchoices)
    STATUS_LABEL.update(statuses)
    require(set(["submitted","under_review","assigned","in_progress","resolved","closed","rejected"]) <= set(statuses),
            "Complaint status contract changed.")

    citizens = list(User.objects.filter(role="citizen",username__startswith="cv_lifecycle_demo_",is_active=True,is_staff=False,is_superuser=False).order_by("pk"))
    reviewers = list(User.objects.filter(role__in=["municipal_employee","municipal_manager"],is_active=True,is_superuser=False).order_by("pk"))
    require(citizens and reviewers, "Existing demo citizens or municipal reviewers are missing.")
    earliest_citizen = dict((r["citizen_id"],r["first"]) for r in Complaint.objects.filter(citizen_id__in=[x.pk for x in citizens]).values("citizen_id").annotate(first=Min("created_at")))
    earliest_actor = dict((r["actor_id"],r["first"]) for r in ComplaintHistory.objects.filter(actor_id__in=[x.pk for x in reviewers]).values("actor_id").annotate(first=Min("created_at")))
    citizen_since = {u.pk:oldest(u.date_joined,earliest_citizen.get(u.pk)) for u in citizens}
    reviewer_since = {u.pk:oldest(u.date_joined,earliest_actor.get(u.pk)) for u in reviewers}

    # Imported demo records can have database creation timestamps after historical events.
    # Existing dated work orders are treated as evidence of the team's simulated availability.
    orders = list(WorkOrder.objects.order_by("created_at","pk").values("team_id","assigned_to_id","assigned_by_id","status","created_at","completed_at","updated_at"))
    team_first, binding_first = {}, {}
    team_busy, worker_busy = defaultdict(list), defaultdict(list)
    for row in orders:
        start = row["created_at"]
        if row["status"] == "completed" and row["completed_at"]:
            stop = row["completed_at"]
        elif row["status"] == "cancelled":
            stop = row["updated_at"]
        else:
            stop = now
        if stop <= start:
            stop = start + HOUR
        team_id, worker_id = row["team_id"],row["assigned_to_id"]
        worker_busy[worker_id].append((start,stop))
        if team_id is not None:
            team_busy[team_id].append((start,stop))
            team_first[team_id] = min(team_first.get(team_id,start),start)
            binding_first[(team_id,worker_id)] = min(binding_first.get((team_id,worker_id),start),start)
        if row["assigned_by_id"] in reviewer_since:
            uid = row["assigned_by_id"]
            reviewer_since[uid] = min(reviewer_since[uid],start)

    leaders = list(MaintenanceTeamMember.objects.filter(
        role="leader", team__is_active=True, worker__is_active=True,
        worker__role="field_worker", worker__is_superuser=False,
    ).select_related("team","worker").order_by("team_id","worker_id"))
    eligible = defaultdict(list)
    for member in leaders:
        if member.worker.worker_service_id != member.team.service_id:
            continue
        first = binding_first.get((member.team_id,member.worker_id))
        team_since = oldest(member.team.created_at,team_first.get(member.team_id))
        member_since = oldest(member.joined_at,first)
        worker_since = oldest(member.worker.date_joined,first)
        eligible[member.team.service_id].append((member,max(team_since,member_since,worker_since)))

    neighborhood_ids = set(Neighborhood.objects.filter(is_active=True,district__is_active=True).values_list("pk",flat=True))
    require(neighborhood_ids, "No active neighborhoods.")
    categories = {c.pk:c for c in ServiceCategory.objects.filter(is_active=True).select_related("service")}
    all_assets = list(MunicipalAsset.objects.filter(asset_type__is_active=True,asset_type__service__is_active=True).select_related("asset_type","neighborhood").order_by("pk"))
    pools = defaultdict(list)
    for asset in all_assets:
        if asset.location and asset.location.geom_type == "Point":
            pools[asset.asset_type.service_id].append(asset)
    category_weights = {r["category_id"]:r["n"] for r in Complaint.objects.values("category_id").annotate(n=Count("pk"))}
    asset_usage = Counter()
    detected = {}
    cases = []

    def geo(asset, service):
        if asset.pk not in detected:
            probe = Complaint(service=service,location=asset.location.clone())
            nid = probe.detect_neighborhood_id(probe.location,using="default")
            detected[asset.pk] = nid if nid in neighborhood_ids and (asset.neighborhood_id is None or asset.neighborhood_id == nid) else None
        return detected[asset.pk]

    def choose_asset(category, service):
        pool = pools[service.pk]
        hints = TYPE_HINTS.get(category.pk)
        if hints:
            pool = [a for a in pool if a.asset_type.name_ar in hints]
        pool = sorted(pool,key=lambda a:(asset_usage[a.pk],rng.random()))
        for asset in pool:
            nid = geo(asset,service)
            if nid:
                asset_usage[asset.pk]+=1
                return asset,nid
        raise RuntimeError(f"No geometrically consistent asset for category {category.pk}.")

    def eligible_citizens(at):
        return [u for u in citizens if citizen_since[u.pk] <= at]
    def eligible_reviewers(at):
        return [u for u in reviewers if reviewer_since[u.pk] <= at]

    least_citizen = min(citizen_since.values())
    least_reviewer = min(reviewer_since.values())

    def timing(service, status, result, rated, asset):
        # All generated timestamps are in the past; new orders are terminal, never active.
        # Existing and generated team/leader assignment intervals must not overlap.
        floor = max(window,least_citizen,least_reviewer if status!="submitted" else window)
        if asset.installation_date:
            from django.utils.timezone import make_aware, get_current_timezone
            from datetime import time
            installed = make_aware(datetime.combine(asset.installation_date,time.min),get_current_timezone()) if timezone.is_aware(now) else datetime.combine(asset.installation_date,time.min)
            floor = max(floor,installed)
        if not result:
            span = HOUR*rng.randint(2,22)
            extra = HOUR*rng.randint(2,20) if status=="rejected" else timedelta()
            reported = random_time(rng,floor,end_limit-span-extra)
            require(reported is not None,"No historical window for an unassigned complaint.")
            reviewed = reported+span if status!="submitted" else None
            rejected = reviewed+extra if status=="rejected" else None
            return dict(reported=reported,reviewed=reviewed,rejected=rejected,
                        citizen=rng.choice(eligible_citizens(reported)),
                        reviewer=rng.choice(eligible_reviewers(reviewed)) if reviewed else None)
        require(eligible[service.pk],f"No eligible existing team leader for service {service.pk}.")
        for _ in range(3500):
            member,since = rng.choice(eligible[service.pk])
            review_delay = HOUR*rng.randint(1,24)
            assign_delay = HOUR*rng.randint(1,30)
            accept_delay = HOUR*rng.randint(1,4)
            start_delay = HOUR*rng.randint(1,10)
            repair_delay = HOUR*rng.randint(2,18)
            feedback_delay = HOUR*rng.randint(3,30) if rated else timedelta()
            close_delay = HOUR*rng.randint(1,12) if status=="closed" else timedelta()
            before_assign = review_delay+assign_delay
            after_assign = accept_delay+start_delay+repair_delay+feedback_delay+close_delay
            earliest = max(floor,since-before_assign)
            reported = random_time(rng,earliest,end_limit-before_assign-after_assign)
            if reported is None:
                continue
            reviewed = reported+review_delay
            assigned = reviewed+assign_delay
            accepted = assigned+accept_delay
            started = accepted+start_delay
            completed = started+repair_delay
            fb = completed+feedback_delay if rated else None
            closed = (fb or completed)+close_delay if status=="closed" else None
            if assigned<since or overlaps(team_busy[member.team_id],assigned,completed) or overlaps(worker_busy[member.worker_id],assigned,completed):
                continue
            cc,rr = eligible_citizens(reported),eligible_reviewers(reviewed)
            if not cc or not rr:
                continue
            team_busy[member.team_id].append((assigned,completed))
            worker_busy[member.worker_id].append((assigned,completed))
            return dict(reported=reported,reviewed=reviewed,assigned=assigned,accepted=accepted,started=started,completed=completed,closed=closed,feedback_at=fb,team=member.team,worker=member.worker,citizen=rng.choice(cc),reviewer=rng.choice(rr))
        raise RuntimeError(f"No non-overlapping historical slot for service {service.pk}. No rows were added.")

    counter = 0
    for i,(name,ids) in enumerate(SERVICE_CATEGORIES):
        group = [categories.get(pk) for pk in ids]
        require(all(group),f"Expected active categories missing for {name}.")
        service = group[0].service
        require(service.is_active and all(cat.service_id==service.pk for cat in group) and service.name_ar==name,
                f"Service/category mapping changed for {name}.")
        schedule=distribution_for_service(i)
        rng.shuffle(schedule)
        for j,(status,result,rated) in enumerate(schedule):
            category=group[j] if j<len(group) else rng.choices(group,weights=[max(5,category_weights.get(c.pk,0)) for c in group],k=1)[0]
            asset,nid=choose_asset(category,service)
            times=timing(service,status,result,rated,asset)
            counter += 1
            year = timezone.localtime(times["reported"]).year if timezone.is_aware(times["reported"]) else times["reported"].year
            reference=f"CV-{year}-DE26{counter:04X}"
            desc=f"{BATCH} {rng.choice(DESCRIPTIONS[category.pk])} موقع محاكاة للأصل {asset.asset_code}."
            address=asset.address or (asset.neighborhood.name_ar if asset.neighborhood_id else asset.name_ar) or "موقع أصل بلدي"
            address=address[:Complaint._meta.get_field("address").max_length]
            priority_weights=[4,31,42,23] if category.pk in {8,9,11,12} else [13,48,34,5]
            priority=rng.choices(["low","medium","high","urgent"],weights=priority_weights,k=1)[0]
            rating=rng.choices([1,2,3,4,5],weights=[3,7,18,42,30],k=1)[0] if rated else None
            condition=rng.choice(["good","good","fair"]) if result=="repaired" else rng.choice(["fair","poor"]) if result=="partially_repaired" else rng.choice(["poor","critical"]) if result=="not_repaired" else ""
            cases.append(Case(reference,service,category,asset,nid,status=status,result=result,description=desc,address=address,priority=priority,rating=rating,condition=condition,**times))

    require(len(cases)==N and len({x.reference for x in cases})==N,"Incorrect batch length or duplicate references.")
    require(not Complaint.objects.filter(reference_number__in=[c.reference for c in cases]).exists(),"Reference collision. Aborting.")
    require(sum(bool(c.result) for c in cases)==200 and sum(c.rating is not None for c in cases)==120,"Batch totals changed.")
    for c in cases:
        require(c.category.service_id==c.service.pk==c.asset.asset_type.service_id and c.updated<=now,
                "Invalid service or future timestamp.")
        if c.result:
            require(c.team.service_id==c.service.pk==c.worker.worker_service_id and c.reported<=c.reviewed<=c.assigned<=c.accepted<=c.started<=c.completed<=now,
                    "Invalid order relationships or chronology.")
            require((c.status in {"resolved","closed"})==(c.result=="repaired"),"Complaint/order result mismatch.")
        if c.rating is not None:
            require(c.status in {"closed","resolved"} and c.completed<=c.feedback_at<=now,"Invalid feedback chronology.")
    return cases

def planned_history_count(c):
    return 1 + bool(c.reviewed) + (3 if c.result else 0) + bool(c.closed) + bool(c.rejected)

def preview(cases):
    print("\n=== SYNTHETIC BATCH PREVIEW ===")
    print("BATCH:", BATCH)
    print("COMPLAINTS:",len(cases))
    print("WORK ORDERS (ALL COMPLETED):",sum(bool(c.result) for c in cases))
    print("FEEDBACK:",sum(c.rating is not None for c in cases))
    print("EXPECTED HISTORY:",sum(planned_history_count(c) for c in cases))
    print("STATUS DISTRIBUTION:",dict(Counter(c.status for c in cases)))
    print("COMPLETION RESULTS:",dict(Counter(c.result for c in cases if c.result)))
    print("COMPLAINT MONTHS:",dict(sorted(Counter(c.reported.strftime("%Y-%m") for c in cases).items())))
    print("NEIGHBORHOODS:",len({c.neighborhood_id for c in cases}))
    print("EXISTING ASSETS USED:",len({c.asset.pk for c in cases}))
    print("EXISTING TEAMS USED:",len({c.team.pk for c in cases if c.team}))
    print("SYNTHETIC CITIZEN ACCOUNTS USED:",len({c.citizen.pk for c in cases}))
    print("NEW ACTIVE ORDERS: 0 | NEW QUEUE ENTRIES: 0 | NEW USERS/ASSETS: 0")
    print("No original images, accounts, notifications or records are modified.")

def detail(label,old,new,old_text=None,new_text=None):
    return {"label":label,"old":old_text if old_text is not None else ("—" if old is None else str(old)),
            "new":new_text if new_text is not None else ("—" if new is None else str(new)),
            "old_value":old,"new_value":new}

def status_change(old,new):
    return {"status":detail("الحالة",old,new,STATUS_LABEL.get(old,"—"),STATUS_LABEL.get(new,new))}

def apply_batch(cases):
    from complaints.models import Complaint, ComplaintHistory
    from maintenance.models import WorkOrder, WorkOrderQueueEntry, MaintenanceTeam, MaintenanceTeamMember
    from feedback.models import ComplaintFeedback
    from accounts.models import User
    from assets.models import MunicipalAsset
    from notifications.models import Notification

    # Only historical insert operations; never call live assignment or repair actions.
    # Their save hooks would change today's complaint state or team availability.
    protected = [User, MunicipalAsset, MaintenanceTeam, MaintenanceTeamMember, WorkOrderQueueEntry, Notification]
    original_counts = {m:m.objects.count() for m in protected+[Complaint, WorkOrder, ComplaintHistory, ComplaintFeedback]}
    original_assets = list(MunicipalAsset.objects.order_by("pk").values_list("pk","status","condition","last_maintenance_date"))
    new_complaints=[]
    for c in cases:
        obj=Complaint(reference_number=c.reference,citizen=c.citizen,service=c.service,category=c.category,
                      asset=c.asset,neighborhood_id=c.neighborhood_id,description=c.description,
                      photo=None,location=c.asset.location.clone(),address=c.address,priority=c.priority,
                      status=c.status,created_at=c.reported,updated_at=c.updated)
        obj.full_clean(exclude={"photo"},validate_unique=False,validate_constraints=False)
        c.complaint=obj
        new_complaints.append(obj)
    Complaint.objects.bulk_create(new_complaints,batch_size=100)
    require(all(c.pk for c in new_complaints),"Database did not return inserted complaint IDs.")
    for c in cases:
        c.complaint.created_at,c.complaint.updated_at=c.reported,c.updated
    Complaint.objects.bulk_update(new_complaints,["created_at","updated_at"],batch_size=100)

    new_orders=[]
    for c in cases:
        if not c.result:
            continue
        notes={"repaired":"تمت محاكاة الإصلاح والفحص النهائي بنجاح.",
               "partially_repaired":"تمت محاكاة معالجة جزئية؛ يلزم استكمال التقييم.",
               "not_repaired":"لم تنجح المعالجة في المحاكاة؛ أُعيد البلاغ للمراجعة."}[c.result]
        order=WorkOrder(complaint=c.complaint,team=c.team,assigned_to=c.worker,assigned_by=c.reviewer,
                       status="completed",instructions=f"{BATCH} محاكاة فحص ومعالجة: {c.category.name_ar}.",
                       scheduled_for=c.started,accepted_at=c.accepted,started_at=c.started,completed_at=c.completed,
                       completion_result=c.result,asset_condition_after=c.condition,
                       completion_notes=f"{BATCH} {notes}",completion_photo=None,
                       created_at=c.assigned,updated_at=c.completed)
        # Do not invoke WorkOrder.clean(): it enforces NEW LIVE bindings and current
        # busy-team restrictions. Historical bindings have been checked against
        # active membership, role, service, result, chronology and interval overlap.
        order.clean_fields(exclude={"completion_photo"})
        c.work_order=order
        new_orders.append(order)
    WorkOrder.objects.bulk_create(new_orders,batch_size=100)
    require(all(x.pk for x in new_orders),"Database did not return inserted order IDs.")
    for c in cases:
        if c.work_order:
            c.work_order.created_at,c.work_order.updated_at=c.assigned,c.completed
    WorkOrder.objects.bulk_update(new_orders,["created_at","updated_at"],batch_size=100)

    history=[]
    dates=[]
    def add(c,actor,action,when,changes,notes):
        name=actor_name(actor)
        field=ComplaintHistory._meta.get_field("actor_name")
        if field.max_length: name=name[:field.max_length]
        event=ComplaintHistory(complaint=c.complaint,actor=actor,actor_name=name,action=action,notes=f"{BATCH} {notes}",changes=changes,created_at=when)
        history.append(event)
        dates.append(when)
    feedback=[]
    feedback_cases=[]
    for c in cases:
        add(c,c.citizen,"submitted",c.reported,status_change(None,"submitted"),"تقديم بلاغ اصطناعي.")
        if c.reviewed:
            add(c,c.reviewer,"reviewed",c.reviewed,status_change("submitted","under_review"),"مراجعة البلاغ التجريبي.")
        if c.result:
            changes=status_change("under_review","assigned")
            changes.update({
                "team":detail("الفريق",None,c.team.pk,new_text=c.team.name),
                "work_order":detail("أمر العمل",None,c.work_order.pk,new_text=f"WO-{c.work_order.pk:06d}"),
                "assigned_to":detail("مسؤول أمر العمل",None,c.worker.pk,new_text=actor_name(c.worker)),
            })
            add(c,c.reviewer,"assigned",c.assigned,changes,"إسناد تاريخي ضمن المحاكاة.")
            add(c,c.worker,"status_changed",c.started,status_change("assigned","in_progress"),"محاكاة بدء العمل.")
            final="resolved" if c.result=="repaired" else "under_review"
            add(c,c.worker,"status_changed",c.completed,status_change("in_progress",final),"محاكاة إكمال أمر العمل وتسجيل النتيجة.")
            if c.closed:
                add(c,c.reviewer,"status_changed",c.closed,status_change("resolved","closed"),"إغلاق البلاغ التجريبي بعد المعالجة.")
        if c.rejected:
            add(c,c.reviewer,"status_changed",c.rejected,status_change("under_review","rejected"),"رفض في المحاكاة لعدم اكتمال معلومات البلاغ.")
        if c.rating is not None:
            item=ComplaintFeedback(complaint=c.complaint,rating=c.rating,comment=f"{BATCH} {FEEDBACK[c.rating]}",created_at=c.feedback_at,updated_at=c.feedback_at)
            item.full_clean(validate_unique=False,validate_constraints=False)
            feedback.append(item)
            feedback_cases.append(c)
    ComplaintHistory.objects.bulk_create(history,batch_size=200)
    require(all(x.pk for x in history),"Database did not return inserted history IDs.")
    for event,when in zip(history,dates): event.created_at=when
    ComplaintHistory.objects.bulk_update(history,["created_at"],batch_size=200)
    ComplaintFeedback.objects.bulk_create(feedback,batch_size=100)
    require(all(x.pk for x in feedback),"Database did not return inserted feedback IDs.")
    for item,c in zip(feedback,feedback_cases): item.created_at=item.updated_at=c.feedback_at
    ComplaintFeedback.objects.bulk_update(feedback,["created_at","updated_at"],batch_size=100)

    refs=[c.reference for c in cases]
    batch=Complaint.objects.filter(reference_number__in=refs,description__startswith=BATCH)
    require(batch.count()==300,"Batch complaint count mismatch.")
    batch_orders=WorkOrder.objects.filter(complaint__in=batch)
    require(batch_orders.count()==200 and not batch_orders.exclude(status="completed").exists(),"Batch orders invalid.")
    require(ComplaintFeedback.objects.filter(complaint__in=batch).count()==120,"Batch feedback count mismatch.")
    require(ComplaintHistory.objects.filter(complaint__in=batch).count()==sum(planned_history_count(c) for c in cases),"Batch history count mismatch.")
    from django.db.models import F,Q
    require(not batch.exclude(service_id=F("category__service_id")).exists(),"Complaint category mismatch.")
    require(not batch.exclude(service_id=F("asset__asset_type__service_id")).exists(),"Complaint asset service mismatch.")
    require(not batch_orders.exclude(complaint__service_id=F("team__service_id")).exists(),"Order team service mismatch.")
    require(not batch_orders.filter(Q(accepted_at__lt=F("created_at"))|Q(started_at__lt=F("accepted_at"))|Q(completed_at__lt=F("started_at"))).exists(),"Order chronology mismatch.")
    require(not batch_orders.filter(completion_result="repaired").exclude(complaint__status__in=["resolved","closed"]).exists(),"Repaired order status mismatch.")
    require(not batch_orders.exclude(completion_result="repaired").exclude(complaint__status="under_review").exists(),"Failed order status mismatch.")
    require(not ComplaintFeedback.objects.filter(complaint__in=batch).exclude(complaint__status__in=["closed","resolved"]).exists(),"Feedback status mismatch.")
    for model in protected:
        require(model.objects.count()==original_counts[model],f"Unexpected change to existing {model._meta.label} count.")
    require(list(MunicipalAsset.objects.order_by("pk").values_list("pk","status","condition","last_maintenance_date"))==original_assets,
            "Unexpected change to current asset states.")
    require(Complaint.objects.count()-original_counts[Complaint]==300,"Complaints delta mismatch.")
    require(WorkOrder.objects.count()-original_counts[WorkOrder]==200,"Orders delta mismatch.")
    require(ComplaintFeedback.objects.count()-original_counts[ComplaintFeedback]==120,"Feedback delta mismatch.")
    require(ComplaintHistory.objects.count()-original_counts[ComplaintHistory]==len(history),"History delta mismatch.")
    print("BATCH VALIDATION: PASSED",flush=True)
    print("FINAL COUNTS:",{"complaints":Complaint.objects.count(),"orders":WorkOrder.objects.count(),"feedback":ComplaintFeedback.objects.count(),"history":ComplaintHistory.objects.count()})

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true",help="Add the batch after backup and validations.")
    args=parser.parse_args()
    project=root_path()
    boot(project)
    from django.db import connection, transaction
    if not args.apply:
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
            verify_db()
            cases=make_plan()
            preview(cases)
        print("READ-ONLY PREVIEW COMPLETE — NOTHING ADDED.")
        return
    # Repeatable read prevents a changing snapshot while constructing the batch.
    # The backup is created before the very first inserted record.
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        verify_db()
        cases=make_plan()
        preview(cases)
        backup(project)
        print("ADDING LABELED SYNTHETIC BATCH...",flush=True)
        apply_batch(cases)
    print("SYNTHETIC BATCH COMMITTED. ORIGINAL RECORDS PRESERVED.")
    print("Run ETL --validate before publishing to the analytical warehouse.")

if __name__ == "__main__":
    main()
