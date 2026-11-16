from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.contrib.gis.db.models import GeometryField
from django.contrib.gis.db.models.functions import Distance
from django.contrib.gis.measure import D
from django.db.models.functions import Coalesce
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from complaints.models import Complaint, ComplaintHistory
from maintenance.models import WorkOrder

from .complaint_forms import (
    ComplaintAssignmentForm,
    ComplaintReviewForm as BaseComplaintReviewForm,
)
from .decorators import municipal_required



# اقتراحات داخل حقل الأصل الموجود؛ لا يتم ربط أي أصل دون اختيار الموظف.
NEARBY_ASSET_RADIUS_METERS = 300
NEARBY_ASSET_LIMIT = 5


def asset_suggestion_label(asset):
    name = asset.name_ar or asset.asset_type.name_ar
    label = f"{name} — {asset.asset_code}"
    if asset.address:
        label += f" — {asset.address}"
    distance = getattr(asset, "nearby_distance", None)
    if distance is not None:
        label += f" — {round(distance.m):,} متر"
    if getattr(asset, "is_existing_link", False):
        label += " (مرتبط حاليًا)"
    return label


def configure_nearby_assets(form):
    field = form.fields["asset"]
    complaint = form.instance
    original_queryset = field.queryset
    radius = NEARBY_ASSET_RADIUS_METERS
    limit = NEARBY_ASSET_LIMIT
    form.nearby_asset_options = []
    form.nearby_asset_radius = radius
    field.required = False
    field.empty_label = "لا يوجد أصل مسجل مطابق / دون ربط"
    field.label = "الأصل المرتبط (اختياري)"
    field.help_text = (
        f"اقتراحات من الخدمة المختارة: أقرب {limit} أصول ضمن {radius} متر. "
        "تحقق من الاسم والموقع قبل الاختيار؛ القرب وحده لا يؤكد المطابقة."
    )
    field.widget.attrs["data-review-asset"] = ""

    location = complaint.location
    measured_queryset = original_queryset.select_related(
        "asset_type", "asset_type__service"
    )
    has_location = location is not None and not location.empty

    if has_location:
        geometry = "location"
        # بعض نسخ المشروع تربط أصل الطريق بمرجع مكاني خطي.
        # نحسب المسافة من خط الطريق عند توفره، وإلا من نقطة الأصل.
        try:
            reference_field = original_queryset.model._meta.get_field(
                "location_reference"
            )
            reference_field.related_model._meta.get_field("geometry")
        except FieldDoesNotExist:
            pass
        else:
            geometry = Coalesce(
                "location_reference__geometry",
                "location",
                output_field=GeometryField(srid=4326),
            )

        measured_queryset = measured_queryset.annotate(
            nearby_distance=Distance(geometry, location, spheroid=True)
        )

    candidates = []
    counts = {}
    if has_location:
        nearby_queryset = measured_queryset.filter(
            nearby_distance__lte=D(m=radius),
            asset_type__is_active=True,
            asset_type__service__is_active=True,
        ).order_by("nearby_distance", "pk")

        for asset in nearby_queryset:
            service_id = asset.asset_type.service_id
            if counts.get(service_id, 0) < limit:
                candidates.append(asset)
                counts[service_id] = counts.get(service_id, 0) + 1

    # لا نخفي الأصل المرتبط سابقًا، حتى لو كان خارج نطاق الاقتراحات.
    existing_id = complaint.asset_id
    allowed_ids = {asset.pk for asset in candidates}
    if existing_id is not None and existing_id not in allowed_ids:
        existing = measured_queryset.filter(pk=existing_id).first()
        if existing is not None:
            candidates.append(existing)
            allowed_ids.add(existing.pk)

    labels = {}
    for asset in candidates:
        asset.is_existing_link = asset.pk == existing_id
        label = asset_suggestion_label(asset)
        labels[asset.pk] = label
        form.nearby_asset_options.append({
            "value": str(field.prepare_value(asset)),
            "service_id": str(asset.asset_type.service_id),
            "label": label,
        })

    # نطبق القيود على الخادم أيضًا، وليس على القائمة المرئية فقط.
    field.queryset = measured_queryset.filter(pk__in=allowed_ids)
    field.label_from_instance = lambda asset: labels.get(
        asset.pk, asset_suggestion_label(asset)
    )

    # تحقق ModelChoiceField من مجموعة الخدمة المختارة عند POST.
    # هذا يمنع تمرير أصل تابع لخدمة أخرى يدويًا.
    if form.is_bound:
        service_value = form.data.get(form.add_prefix("service"), "")
        service_field = form.fields["service"]
        try:
            selected_service = service_field.clean(service_value)
        except ValidationError:
            field.queryset = field.queryset.none()
        else:
            if selected_service is None:
                field.queryset = field.queryset.none()
            else:
                field.queryset = field.queryset.filter(
                    asset_type__service_id=selected_service.pk
                )


class ComplaintReviewForm(BaseComplaintReviewForm):
    """الإبقاء على فحص وحفظ النموذج الأصلي مع تضييق اقتراحات الأصل."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        configure_nearby_assets(self)


def get_work_order(complaint):
    return (
        WorkOrder.objects
        .select_related("assigned_to", "assigned_by")
        .filter(complaint=complaint)
        .first()
    )


def add_validation_errors(form, error):
    if hasattr(error, "message_dict"):
        for field_name, field_errors in error.message_dict.items():
            target = (
                field_name
                if field_name in form.fields
                else None
            )

            for message in field_errors:
                form.add_error(target, message)
    else:
        for message in error.messages:
            form.add_error(None, message)


def complaint_snapshot(complaint):
    """نسخة من القيم قبل التعديل أو بعده."""

    return {
        "service": {
            "label": "الخدمة",
            "value": complaint.service_id,
            "display": str(complaint.service),
        },
        "category": {
            "label": "التصنيف",
            "value": complaint.category_id,
            "display": str(complaint.category),
        },
        "asset": {
            "label": "الأصل المرتبط",
            "value": complaint.asset_id,
            "display": (
                str(complaint.asset)
                if complaint.asset_id
                else "لا يوجد أصل مرتبط"
            ),
        },
        "priority": {
            "label": "الأولوية",
            "value": complaint.priority,
            "display": complaint.get_priority_display(),
        },
        "status": {
            "label": "الحالة",
            "value": complaint.status,
            "display": complaint.get_status_display(),
        },
    }


def get_changes(before, after):
    """تسجيل الحقول التي تغيرت فقط."""

    changes = {}

    for field_name, old_data in before.items():
        new_data = after[field_name]

        if old_data["value"] != new_data["value"]:
            changes[field_name] = {
                "label": old_data["label"],
                "old_value": old_data["value"],
                "new_value": new_data["value"],
                "old": old_data["display"],
                "new": new_data["display"],
            }

    return changes


@municipal_required
@require_http_methods(["GET", "POST"])
def complaint_detail(request, reference_number):
    complaint = get_object_or_404(
        Complaint.objects.select_related(
            "citizen",
            "service",
            "category",
            "asset",
            "neighborhood",
            "feedback",
        ),
        reference_number=reference_number,
    )

    review_form = ComplaintReviewForm(
        instance=complaint,
        prefix="review",
    )

    assignment_form = ComplaintAssignmentForm(
        prefix="assignment",
    )

    if request.method == "POST":
        action = request.POST.get("action", "")

        if action == "review":
            with transaction.atomic():
                locked_complaint = (
                    Complaint.objects
                    .select_for_update()
                    .get(pk=complaint.pk)
                )

                # تؤخذ النسخة قبل فحص ModelForm؛
                # لأن فحصه قد يغير بيانات instance في الذاكرة.
                before = complaint_snapshot(
                    locked_complaint
                )

                was_submitted = (
                    locked_complaint.status
                    == Complaint.Status.SUBMITTED
                )

                review_form = ComplaintReviewForm(
                    request.POST,
                    instance=locked_complaint,
                    prefix="review",
                )

                if locked_complaint.status not in {
                    Complaint.Status.SUBMITTED,
                    Complaint.Status.UNDER_REVIEW,
                }:
                    review_form.add_error(
                        None,
                        "لا يمكن تعديل المراجعة بعد إسناد البلاغ "
                        "أو انتهاء معالجته.",
                    )

                elif WorkOrder.objects.filter(
                    complaint=locked_complaint
                ).exists():
                    review_form.add_error(
                        None,
                        "يوجد أمر عمل لهذا البلاغ بالفعل.",
                    )

                elif review_form.is_valid():
                    reviewed_complaint = review_form.save(
                        commit=False
                    )

                    reviewed_complaint.status = (
                        Complaint.Status.UNDER_REVIEW
                    )

                    after = complaint_snapshot(
                        reviewed_complaint
                    )

                    changes = get_changes(
                        before,
                        after,
                    )

                    if changes:
                        reviewed_complaint.save(
                            update_fields=[
                                "service",
                                "category",
                                "asset",
                                "priority",
                                "status",
                                "updated_at",
                            ]
                        )

                        ComplaintHistory.objects.create(
                            complaint=reviewed_complaint,
                            actor=request.user,
                            action=(
                                ComplaintHistory.Action.REVIEWED
                                if was_submitted
                                else ComplaintHistory.Action.UPDATED
                            ),
                            notes=(
                                "تم اعتماد مراجعة البلاغ."
                                if was_submitted
                                else "تم تعديل بيانات مراجعة البلاغ."
                            ),
                            changes=changes,
                        )

                        messages.success(
                            request,
                            "تم حفظ المراجعة وتسجيل الإجراء.",
                        )

                    else:
                        messages.info(
                            request,
                            "لم تتغير بيانات المراجعة.",
                        )

                    return redirect(
                        "municipal_portal:complaint_detail",
                        reference_number=reference_number,
                    )

        elif action == "assign":
            with transaction.atomic():
                locked_complaint = (
                    Complaint.objects
                    .select_for_update()
                    .get(pk=complaint.pk)
                )

                assignment_form = ComplaintAssignmentForm(
                    request.POST,
                    prefix="assignment",
                )

                if locked_complaint.status != (
                    Complaint.Status.UNDER_REVIEW
                ):
                    assignment_form.add_error(
                        None,
                        "يجب حفظ مراجعة البلاغ أولًا، "
                        "ولا يُسمح بالإسناد من حالته الحالية.",
                    )

                elif WorkOrder.objects.filter(
                    complaint=locked_complaint
                ).exists():
                    assignment_form.add_error(
                        None,
                        "يوجد أمر عمل لهذا البلاغ بالفعل. "
                        "لم يتم إنشاء أمر آخر.",
                    )

                elif assignment_form.is_valid():
                    User = get_user_model()

                    # مؤقتًا نستخدم حسابات الصيانة النشطة.
                    worker = (
                        User.objects
                        .select_for_update()
                        .filter(
                            pk=assignment_form.cleaned_data[
                                "assigned_to"
                            ].pk,
                            role=User.Role.FIELD_WORKER,
                            is_active=True,
                        )
                        .first()
                    )

                    issuer = (
                        User.objects
                        .select_for_update()
                        .get(pk=request.user.pk)
                    )

                    allowed_issuer_roles = {
                        User.Role.MUNICIPAL_EMPLOYEE,
                        User.Role.MUNICIPAL_MANAGER,
                    }

                    if worker is None:
                        assignment_form.add_error(
                            "assigned_to",
                            "الحساب المحدد لم يعد متاحًا. "
                            "اختر حسابًا آخر.",
                        )

                    elif (
                        not issuer.is_active
                        or issuer.role not in allowed_issuer_roles
                    ):
                        assignment_form.add_error(
                            None,
                            "إصدار أمر العمل يتطلب حسابًا نشطًا "
                            "بدور موظف البلدية أو مدير البلدية.",
                        )

                    else:
                        work_order = assignment_form.save(
                            commit=False
                        )

                        work_order.complaint = locked_complaint
                        work_order.assigned_to = worker
                        work_order.assigned_by = issuer
                        work_order.status = (
                            WorkOrder.Status.ASSIGNED
                        )

                        work_order.scheduled_for = None

                        try:
                            work_order.full_clean()

                        except ValidationError as error:
                            add_validation_errors(
                                assignment_form,
                                error,
                            )

                        else:
                            before = complaint_snapshot(
                                locked_complaint
                            )

                            work_order.save()

                            locked_complaint.status = (
                                Complaint.Status.ASSIGNED
                            )

                            locked_complaint.save(
                                update_fields=[
                                    "status",
                                    "updated_at",
                                ]
                            )

                            after = complaint_snapshot(
                                locked_complaint
                            )

                            changes = get_changes(
                                before,
                                after,
                            )

                            worker_name = (
                                worker.get_full_name().strip()
                            )

                            worker_label = (
                                f"{worker_name} — {worker.username}"
                                if worker_name
                                else worker.username
                            )

                            changes["assigned_to"] = {
                                "label": "مستلم أمر العمل",
                                "old_value": None,
                                "new_value": worker.pk,
                                "old": "لم يُسند",
                                "new": worker_label,
                            }

                            changes["work_order"] = {
                                "label": "رقم أمر العمل",
                                "old_value": None,
                                "new_value": work_order.pk,
                                "old": "لا يوجد",
                                "new": str(work_order.pk),
                            }

                            if work_order.instructions:
                                changes["instructions"] = {
                                    "label": "تعليمات التنفيذ",
                                    "old_value": "",
                                    "new_value": work_order.instructions,
                                    "old": "لا توجد",
                                    "new": work_order.instructions,
                                }

                            ComplaintHistory.objects.create(
                                complaint=locked_complaint,
                                actor=issuer,
                                action=(
                                    ComplaintHistory.Action.ASSIGNED
                                ),
                                notes=(
                                    "تم إنشاء أمر العمل وإسناده "
                                    f"إلى {worker_label}."
                                ),
                                changes=changes,
                            )

                            messages.success(
                                request,
                                "تم إنشاء أمر العمل وإسناد البلاغ "
                                "وتسجيل الإجراء.",
                            )

                            return redirect(
                                "municipal_portal:complaint_detail",
                                reference_number=reference_number,
                            )

        else:
            messages.error(
                request,
                "الإجراء المطلوب غير معروف.",
            )

            return redirect(
                "municipal_portal:complaint_detail",
                reference_number=reference_number,
            )

        complaint.refresh_from_db()

        if action == "assign":
            review_form = ComplaintReviewForm(
                instance=complaint,
                prefix="review",
            )

    work_order = get_work_order(complaint)

    can_review = (
        complaint.status in {
            Complaint.Status.SUBMITTED,
            Complaint.Status.UNDER_REVIEW,
        }
        and work_order is None
    )

    can_assign = (
        complaint.status == Complaint.Status.UNDER_REVIEW
        and work_order is None
    )

    # العلاقة OneToOne محمّلة مع البلاغ؛ غياب التقييم لا يسبب خطأ.
    citizen_feedback = getattr(complaint, "feedback", None)

    history_entries = (
        complaint.history
        .select_related("actor")
        .order_by("-created_at", "-pk")
    )

    return render(
        request,
        "municipal_portal/complaints/detail.html",
        {
            "complaint": complaint,
            "work_order": work_order,
            "review_form": review_form,
            "nearby_asset_options": review_form.nearby_asset_options,
            "nearby_asset_radius": review_form.nearby_asset_radius,
            "assignment_form": assignment_form,
            "can_review": can_review,
            "can_assign": can_assign,
            "history_entries": history_entries,
            "citizen_feedback": citizen_feedback,
            "maptiler_api_key": getattr(
                settings,
                "MAPTILER_API_KEY",
                "",
            ),
        },
    )