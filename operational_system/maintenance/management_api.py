import json
import os
import secrets

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from municipal_services.models import MunicipalService

from .models import MaintenanceTeam, MaintenanceTeamMember


User = get_user_model()


def authorize_management_request(request):
    expected_key = os.getenv(
        "CITYVOICE_MANAGEMENT_KEY",
        "",
    ).strip()

    if not expected_key:
        return JsonResponse(
            {
                "error": (
                    "لم يتم إعداد مفتاح الربط بين النظامين."
                )
            },
            status=503,
        )

    provided_key = request.headers.get(
        "X-CityVoice-Management-Key",
        "",
    )

    if not secrets.compare_digest(
        provided_key.encode("utf-8"),
        expected_key.encode("utf-8"),
    ):
        return JsonResponse(
            {
                "error": "غير مصرح بالوصول.",
            },
            status=403,
        )

    return None


def serialize_team(team):
    memberships = list(team.memberships.all())

    leader_id = next(
        (
            membership.worker_id
            for membership in memberships
            if membership.role == MaintenanceTeamMember.Role.LEADER
        ),
        None,
    )

    return {
        "id": team.pk,
        "name": team.name,
        "service_id": team.service_id,
        "service_name": team.service.name_ar,
        "is_active": team.is_active,
        "notes": team.notes,
        "leader_id": leader_id,
        "members": [
            {
                "worker_id": membership.worker_id,
                "role": membership.role,
            }
            for membership in memberships
        ],
    }


class MaintenanceTeamManagementForm(forms.ModelForm):
    leader_id = forms.ModelChoiceField(
        queryset=User.objects.none(),
        label="قائد الفريق",
        required=True,
    )

    worker_ids = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(),
        label="أعضاء الفريق",
        required=False,
    )

    class Meta:
        model = MaintenanceTeam

        fields = [
            "name",
            "service",
            "is_active",
            "notes",
            "leader_id",
            "worker_ids",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        workers = User.objects.filter(
            role="field_worker",
            is_active=True,
        ).order_by("username")

        self.fields["leader_id"].queryset = workers
        self.fields["worker_ids"].queryset = workers

    def clean(self):
        cleaned_data = super().clean()

        service = cleaned_data.get("service")
        leader = cleaned_data.get("leader_id")
        workers = cleaned_data.get("worker_ids")

        if service is None:
            return cleaned_data

        if (
            cleaned_data.get("is_active")
            and not service.is_active
        ):
            self.add_error(
                "service",
                "لا يمكن تفعيل فريق لخدمة غير مفعّلة.",
            )

        if (
            leader is not None
            and leader.worker_service_id != service.pk
        ):
            self.add_error(
                "leader_id",
                "يجب أن تكون خدمة القائد مطابقة لخدمة الفريق.",
            )

        if workers is not None:
            incompatible_workers = [
                worker.get_full_name().strip()
                or worker.get_username()
                for worker in workers
                if worker.worker_service_id != service.pk
            ]

            if incompatible_workers:
                self.add_error(
                    "worker_ids",
                    (
                        "هؤلاء العمال لا يتبعون خدمة الفريق: "
                        + "، ".join(incompatible_workers)
                    ),
                )

        return cleaned_data


@never_cache
@require_GET
def management_catalog(request):
    authorization_error = authorize_management_request(request)

    if authorization_error is not None:
        return authorization_error

    services = list(
        MunicipalService.objects
        .order_by("name_ar")
        .values(
            "id",
            "name_ar",
            "is_active",
        )
    )

    workers = [
        {
            "id": worker.pk,
            "username": worker.get_username(),
            "full_name": worker.get_full_name().strip(),
            "service_id": worker.worker_service_id,
            "is_active": worker.is_active,
        }
        for worker in (
            User.objects
            .filter(role="field_worker")
            .order_by("username")
        )
    ]

    teams = (
        MaintenanceTeam.objects
        .select_related("service")
        .prefetch_related("memberships")
        .order_by("service__name_ar", "name")
    )

    return JsonResponse(
        {
            "services": services,
            "workers": workers,
            "teams": [
                serialize_team(team)
                for team in teams
            ],
        },
        json_dumps_params={
            "ensure_ascii": False,
        },
    )


@csrf_exempt
@never_cache
@require_POST
def save_maintenance_team(request, team_id=None):
    authorization_error = authorize_management_request(request)

    if authorization_error is not None:
        return authorization_error

    if request.content_type != "application/json":
        return JsonResponse(
            {
                "error": "يجب إرسال البيانات بصيغة JSON.",
            },
            status=415,
        )

    try:
        payload = json.loads(request.body)

    except (ValueError, UnicodeError):
        return JsonResponse(
            {
                "error": "البيانات المرسلة غير صالحة.",
            },
            status=400,
        )

    if not isinstance(payload, dict):
        return JsonResponse(
            {
                "error": "صيغة البيانات المرسلة غير صحيحة.",
            },
            status=400,
        )

    creating = team_id is None

    try:
        with transaction.atomic():
            if creating:
                team = MaintenanceTeam()

            else:
                team = (
                    MaintenanceTeam.objects
                    .select_for_update()
                    .filter(pk=team_id)
                    .first()
                )

                if team is None:
                    return JsonResponse(
                        {
                            "error": "الفريق غير موجود.",
                        },
                        status=404,
                    )

            form = MaintenanceTeamManagementForm(
                payload,
                instance=team,
            )

            if not form.is_valid():
                return JsonResponse(
                    {
                        "error": "راجعي البيانات المدخلة.",
                        "errors": {
                            field: [
                                str(message)
                                for message in errors
                            ]
                            for field, errors in form.errors.items()
                        },
                    },
                    status=400,
                )

            team = form.save(commit=False)
            team.save()

            leader = form.cleaned_data["leader_id"]
            workers = list(
                form.cleaned_data["worker_ids"]
            )

            selected_workers = {
                worker.pk: worker
                for worker in workers
            }

            # القائد عضو في الفريق تلقائيًا.
            selected_workers[leader.pk] = leader

            # حذف العضويات التي أزيلت من الاختيار.
            team.memberships.exclude(
                worker_id__in=selected_workers.keys(),
            ).delete()

            # إلغاء صفة القائد السابق أولًا،
            # لتجنب تعارض قيد القائد الواحد عند تغييره.
            team.memberships.filter(
                role=MaintenanceTeamMember.Role.LEADER,
            ).update(
                role=MaintenanceTeamMember.Role.MEMBER,
            )

            for worker_id, worker in selected_workers.items():
                role = (
                    MaintenanceTeamMember.Role.LEADER
                    if worker_id == leader.pk
                    else MaintenanceTeamMember.Role.MEMBER
                )

                membership, created = (
                    MaintenanceTeamMember.objects.get_or_create(
                        team=team,
                        worker=worker,
                        defaults={
                            "role": role,
                        },
                    )
                )

                if not created and membership.role != role:
                    membership.role = role
                    membership.save(
                        update_fields=["role"],
                    )

            result = serialize_team(team)

    except ValidationError as exc:
        errors = (
            exc.message_dict
            if hasattr(exc, "message_dict")
            else {"__all__": exc.messages}
        )

        return JsonResponse(
            {
                "error": "تعذر حفظ بيانات الفريق.",
                "errors": errors,
            },
            status=400,
        )

    except IntegrityError:
        return JsonResponse(
            {
                "error": (
                    "تعارضت البيانات مع سجل موجود. "
                    "حدّثي القائمة وتحققي من اسم الفريق وأعضائه."
                ),
            },
            status=409,
        )

    return JsonResponse(
        {
            "message": "تم حفظ الفريق بنجاح.",
            "team": result,
        },
        status=201 if creating else 200,
        json_dumps_params={
            "ensure_ascii": False,
        },
    )