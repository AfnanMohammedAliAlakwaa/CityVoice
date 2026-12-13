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
from django.views.decorators.http import require_http_methods

from .access import AUDIT_PREFIX, is_manager
from .operational_client import (
    OperationalConnectionError,
    OperationalValidationError,
    get_management_accounts,
    get_management_catalog,
    reset_management_password,
    save_management_account,
)
from django.core.validators import RegexValidator

logger = logging.getLogger(__name__)


class StaffAccountForm(forms.Form):
    role = forms.ChoiceField(
        label="نوع الحساب",
        choices=[
            ("municipal_employee", "موظف البلدية"),
            ("municipal_manager", "مدير البلدية"),
            ("field_worker", "عامل صيانة"),
        ],
    )

    username = forms.CharField(
        label="اسم المستخدم",
        max_length=150,
    )

    first_name = forms.CharField(
        label="الاسم الأول",
        max_length=150,
        required=False,
    )

    last_name = forms.CharField(
        label="اسم العائلة",
        max_length=150,
        required=False,
    )

    email = forms.EmailField(
        label="البريد الإلكتروني",
        required=True,
        max_length=254,
        error_messages={
            "required": "البريد الإلكتروني مطلوب.",
            "invalid": "أدخل بريدًا إلكترونيًا صحيحًا.",
            "max_length": "البريد الإلكتروني طويل جدًا.",
        },
        widget=forms.EmailInput(
            attrs={
                "placeholder": "name@example.com",
                "pattern": r"[^\s@]+@[^\s@]+\.[^\s@]+",
                "title": "أدخل بريدًا مثل name@example.com",
                "autocomplete": "email",
                "dir": "ltr",
            },
        ),
    )

    phone_number = forms.CharField(
        label="رقم الهاتف",
        required=True,
        max_length=9,
        validators=[
            RegexValidator(
                regex=r"\A7[0-9]{8}\Z",
                message="أدخل رقم هاتف من 9 أرقام يبدأ بالرقم 7.",
            ),
        ],
        error_messages={
            "required": "رقم الهاتف مطلوب.",
            "max_length": "رقم الهاتف يجب أن يتكوّن من 9 أرقام فقط.",
        },
        widget=forms.TextInput(
            attrs={
                "type": "tel",
                "inputmode": "numeric",
                "maxlength": "9",
                "pattern": "7[0-9]{8}",
                "placeholder": "7xxxxxxxx",
                "title": "9 أرقام تبدأ بالرقم 7.",
                "dir": "ltr",
            },
        ),
    )

    worker_service = forms.ChoiceField(
        label="خدمة عامل الصيانة",
        required=False,
    )

    is_active = forms.BooleanField(
        label="الحساب مفعّل",
        required=False,
        initial=True,
    )

    password1 = forms.CharField(
        label="كلمة المرور",
        strip=False,
        widget=forms.PasswordInput(
            attrs={"autocomplete": "new-password"},
        ),
    )

    password2 = forms.CharField(
        label="تأكيد كلمة المرور",
        strip=False,
        widget=forms.PasswordInput(
            attrs={"autocomplete": "new-password"},
        ),
    )

    def __init__(self, services, account=None, data=None):
        initial = {
            "role": "municipal_employee",
            "is_active": True,
        }

        if account is not None:
            for field in (
                "role",
                "username",
                "first_name",
                "last_name",
                "email",
                "phone_number",
                "is_active",
            ):
                initial[field] = account[field]

            initial["worker_service"] = (
                str(account["worker_service"])
                if account["worker_service"] is not None
                else ""
            )

        super().__init__(
            data=data,
            initial=initial,
        )

        self.fields["worker_service"].choices = [
            ("", "اختار الخدمة"),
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
                for service in services
            ],
        ]

        if account is not None:
            self.fields.pop("password1")
            self.fields.pop("password2")

    def clean(self):
        cleaned = super().clean()

        if (
            cleaned.get("role") == "field_worker"
            and not cleaned.get("worker_service")
        ):
            self.add_error(
                "worker_service",
                "اختار الخدمة التي يعمل بها عامل الصيانة.",
            )

        if "password1" in self.fields:
            if (
                cleaned.get("password1")
                != cleaned.get("password2")
            ):
                self.add_error(
                    "password2",
                    "كلمتا المرور غير متطابقتين.",
                )

        return cleaned

    def as_payload(self):
        data = self.cleaned_data

        payload = {
            field: data[field]
            for field in (
                "role",
                "username",
                "first_name",
                "last_name",
                "email",
                "phone_number",
                "is_active",
            )
        }

        payload["worker_service"] = (
            int(data["worker_service"])
            if data["role"] == "field_worker"
            else None
        )

        if "password1" in self.fields:
            payload["password1"] = data["password1"]
            payload["password2"] = data["password2"]

        return payload


class StaffPasswordForm(forms.Form):
    new_password1 = forms.CharField(
        label="كلمة المرور الجديدة",
        strip=False,
        widget=forms.PasswordInput(
            attrs={"autocomplete": "new-password"},
        ),
    )

    new_password2 = forms.CharField(
        label="تأكيد كلمة المرور",
        strip=False,
        widget=forms.PasswordInput(
            attrs={"autocomplete": "new-password"},
        ),
    )

    def clean(self):
        cleaned = super().clean()

        if (
            cleaned.get("new_password1")
            != cleaned.get("new_password2")
        ):
            self.add_error(
                "new_password2",
                "كلمتا المرور غير متطابقتين.",
            )

        return cleaned


def record_staff_event(actor, account, action):
    try:
        with transaction.atomic():
            LogEntry.objects.create(
                user=actor,
                content_type=None,
                object_id=None,
                object_repr=account["username"][:200],
                action_flag=(
                    ADDITION
                    if action == "operational_create"
                    else CHANGE
                ),
                change_message=(
                    AUDIT_PREFIX
                    + action
                    + ":"
                    + json.dumps(
                        {
                            "actor": actor.get_username(),
                            "target": account["username"],
                            "source": "operational",
                            "account_id": account["id"],
                        },
                        ensure_ascii=False,
                    )
                ),
            )

    except DatabaseError:
        logger.exception("Unable to record staff account event")
        return False

    return True


@never_cache
@require_http_methods(("GET", "HEAD", "POST"))
@login_required
def staff_account(request, pk=None, action="account"):
    if not is_manager(request.user):
        raise PermissionDenied

    context = {
        "section": "users",
        "tab": "users",
        "form": None,
        "account": None,
        "connection_error": "",
        "title": (
            "إضافة موظف أو عامل صيانة"
            if pk is None
            else "تعديل بيانات المستخدم"
        ),
    }

    target = None
    services = []

    try:
        if pk is not None:
            data = get_management_accounts()

            target = next(
                (
                    account
                    for account in data["users"]
                    if account["id"] == pk
                ),
                None,
            )

            if target is None:
                raise Http404("الحساب غير موجود.")

        if action != "reset":
            catalog = get_management_catalog()
            services = catalog["services"]

    except OperationalConnectionError as exc:
        context["connection_error"] = str(exc)

        return render(
            request,
            "dashboards/staff_account.html",
            context,
        )

    submitted = (
        request.POST
        if request.method == "POST"
        else None
    )

    if action == "reset":
        if target is None:
            raise Http404("الحساب غير موجود.")

        form = StaffPasswordForm(submitted)
        context["title"] = "تغيير كلمة المرور"

    else:
        form = StaffAccountForm(
            services=services,
            account=target,
            data=submitted,
        )

        if target is None:
            role_titles = {
                "municipal_employee": "إضافة موظف بلدية",
                "municipal_manager": "إضافة مدير بلدية",
                "field_worker": "إضافة عامل صيانة",
            }

            requested_role = (
                request.POST.get("role")
                if request.method == "POST"
                else request.GET.get(
                    "role",
                    "municipal_employee",
                )
            )

            if requested_role not in role_titles:
                requested_role = "municipal_employee"

            if not form.is_bound:
                form.initial["role"] = requested_role

            context["title"] = role_titles[requested_role]

    if request.method == "POST" and form.is_valid():
        try:
            if action == "reset":
                reset_management_password(
                    pk,
                    form.cleaned_data["new_password1"],
                    form.cleaned_data["new_password2"],
                )

                saved_account = target
                event = "operational_reset"

            else:
                saved_account = save_management_account(
                    form.as_payload(),
                    user_id=pk,
                )

                event = (
                    "operational_create"
                    if pk is None
                    else "operational_update"
                )

        except OperationalValidationError as exc:
            if not exc.errors:
                form.add_error(None, str(exc))

            for field, errors in exc.errors.items():
                target_field = (
                    field if field in form.fields else None
                )

                if not isinstance(errors, list):
                    errors = [errors]

                for error in errors:
                    form.add_error(
                        target_field,
                        str(error),
                    )

        except OperationalConnectionError as exc:
            form.add_error(None, str(exc))

        else:
            recorded = record_staff_event(
                request.user,
                saved_account,
                event,
            )

            messages.success(
                request,
                (
                    "تم تغيير كلمة المرور بنجاح."
                    if action == "reset"
                    else "تم حفظ المستخدم بنجاح."
                ),
            )

            if not recorded:
                messages.warning(
                    request,
                    "تم الحفظ، لكن تعذّر تسجيل الحدث في سجل النشاط.",
                )

            return redirect("analytical_auth:users")

    context.update(
        form=form,
        account=target,
    )

    return render(
        request,
        "dashboards/staff_account.html",
        context,
    )