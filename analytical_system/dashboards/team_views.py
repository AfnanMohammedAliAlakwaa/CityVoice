import json
import logging

from django import forms
from django.contrib import messages
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from .access import AUDIT_PREFIX, is_manager
from .operational_client import (
    OperationalConnectionError,
    OperationalValidationError,
    get_management_catalog,
    save_management_team,
)


logger = logging.getLogger(__name__)


def worker_label(worker):
    full_name = worker.get("full_name", "").strip()
    username = worker["username"]

    if full_name and full_name != username:
        return f"{full_name} — {username}"

    return username


class OperationalTeamForm(forms.Form):
    name = forms.CharField(
        label="اسم الفريق",
        max_length=120,
    )

    service = forms.ChoiceField(
        label="الخدمة",
    )

    leader_id = forms.ChoiceField(
        label="قائد الفريق",
    )

    worker_ids = forms.MultipleChoiceField(
        label="أعضاء الفريق",
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    is_active = forms.BooleanField(
        label="الفريق مفعّل",
        required=False,
        initial=True,
    )

    notes = forms.CharField(
        label="ملاحظات",
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 3},
        ),
    )

    def __init__(self, catalog, team=None, data=None):
        initial = {"is_active": True}

        if team is not None:
            initial.update(
                name=team["name"],
                service=str(team["service_id"]),
                leader_id=(
                    str(team["leader_id"])
                    if team["leader_id"] is not None
                    else ""
                ),
                worker_ids=[
                    str(member["worker_id"])
                    for member in team["members"]
                ],
                is_active=team["is_active"],
                notes=team["notes"],
            )

        super().__init__(
            data=data,
            initial=initial,
        )

        self.available_workers = {
            str(worker["id"]): worker
            for worker in catalog["workers"]
            if worker["is_active"]
        }

        self.fields["service"].choices = [
            ("", "اختاري الخدمة"),
            *[
                (
                    str(service["id"]),
                    service["name_ar"]
                    + (
                        ""
                        if service["is_active"]
                        else " — غير مفعّلة"
                    ),
                )
                for service in catalog["services"]
            ],
        ]

        worker_choices = [
            (worker_id, worker_label(worker))
            for worker_id, worker in self.available_workers.items()
        ]

        self.fields["leader_id"].choices = [
            ("", "اختاري قائد الفريق"),
            *worker_choices,
        ]

        self.fields["worker_ids"].choices = worker_choices

        if team is not None and team["members"]:
            self.fields["service"].disabled = True
            self.fields["service"].help_text = (
                "خدمة الفريق ثابتة ما دام له أعضاء. "
                "يمكن إنشاء فريق آخر للخدمة المختلفة."
            )

    def clean(self):
        cleaned = super().clean()

        service_id = cleaned.get("service")
        leader_id = cleaned.get("leader_id")
        worker_ids = cleaned.get("worker_ids", [])

        if not service_id:
            return cleaned

        if leader_id:
            leader = self.available_workers.get(leader_id)

            if (
                leader is not None
                and str(leader["service_id"]) != service_id
            ):
                self.add_error(
                    "leader_id",
                    "يجب أن يتبع القائد خدمة الفريق.",
                )

        if any(
            str(self.available_workers[worker_id]["service_id"])
            != service_id
            for worker_id in worker_ids
        ):
            self.add_error(
                "worker_ids",
                "يجب أن يتبع جميع الأعضاء خدمة الفريق.",
            )

        return cleaned

    def as_payload(self):
        return {
            "name": self.cleaned_data["name"],
            "service": int(self.cleaned_data["service"]),
            "leader_id": int(self.cleaned_data["leader_id"]),
            "worker_ids": [
                int(worker_id)
                for worker_id in self.cleaned_data["worker_ids"]
            ],
            "is_active": self.cleaned_data["is_active"],
            "notes": self.cleaned_data["notes"],
        }


def record_team_event(actor, team, creating):
    action = "team_create" if creating else "team_update"

    try:
        with transaction.atomic():
            LogEntry.objects.create(
                user=actor,
                content_type=None,
                object_id=None,
                object_repr=team["name"][:200],
                action_flag=ADDITION if creating else CHANGE,
                change_message=(
                    AUDIT_PREFIX
                    + action
                    + ":"
                    + json.dumps(
                        {
                            "actor": actor.get_username(),
                            "target": team["name"],
                            "source": "operational",
                            "team_id": team["id"],
                        },
                        ensure_ascii=False,
                    )
                ),
            )

    except DatabaseError:
        logger.exception("Unable to record maintenance team event")
        return False

    return True


@never_cache
@require_safe
@login_required
def teams(request):
    if not is_manager(request.user):
        raise PermissionDenied

    context = {
        "section": "users",
"tab": "teams",
        "teams": [],
        "connection_error": "",
    }

    try:
        catalog = get_management_catalog()

    except OperationalConnectionError as exc:
        context["connection_error"] = str(exc)

    else:
        workers = {
            worker["id"]: worker
            for worker in catalog["workers"]
        }

        rows = []

        for team in catalog["teams"]:
            leader = workers.get(team["leader_id"])

            rows.append(
                {
                    **team,
                    "leader_name": (
                        worker_label(leader)
                        if leader is not None
                        else "لم يُحدّد قائد"
                    ),
                    "member_names": [
                        worker_label(workers[member["worker_id"]])
                        for member in team["members"]
                        if member["worker_id"] in workers
                    ],
                    "member_count": len(team["members"]),
                }
            )

        context["teams"] = rows

    return render(
        request,
        "dashboards/teams.html",
        context,
    )


@never_cache
@require_http_methods(("GET", "HEAD", "POST"))
@login_required
def team_form(request, pk=None):
    if not is_manager(request.user):
        raise PermissionDenied

    context = {
        "section": "users",
"tab": "teams",
        "title": "إضافة فريق صيانة" if pk is None else "تعديل فريق الصيانة",
        "form": None,
        "workers_data": [],
        "connection_error": "",
    }

    try:
        catalog = get_management_catalog()

    except OperationalConnectionError as exc:
        context["connection_error"] = str(exc)

        return render(
            request,
            "dashboards/team_form.html",
            context,
        )

    team = None

    if pk is not None:
        team = next(
            (
                item
                for item in catalog["teams"]
                if item["id"] == pk
            ),
            None,
        )

        if team is None:
            raise Http404("الفريق غير موجود.")

    form = OperationalTeamForm(
        catalog=catalog,
        team=team,
        data=request.POST if request.method == "POST" else None,
    )

    if request.method == "POST" and form.is_valid():
        try:
            saved_team = save_management_team(
                form.as_payload(),
                team_id=pk,
            )

        except OperationalValidationError as exc:
            if not exc.errors:
                form.add_error(None, str(exc))

            for field, errors in exc.errors.items():
                target_field = field if field in form.fields else None

                if not isinstance(errors, list):
                    errors = [errors]

                for error in errors:
                    form.add_error(target_field, str(error))

        except OperationalConnectionError as exc:
            form.add_error(None, str(exc))

        else:
            recorded = record_team_event(
                request.user,
                saved_team,
                creating=pk is None,
            )

            messages.success(
                request,
                "تم حفظ فريق الصيانة بنجاح.",
            )

            if not recorded:
                messages.warning(
                    request,
                    "تم الحفظ، لكن تعذّر تسجيل الحدث في سجل النشاط.",
                )

            return redirect("analytical_auth:teams")

    context.update(
        form=form,
        workers_data=catalog["workers"],
    )

    return render(
        request,
        "dashboards/team_form.html",
        context,
    )