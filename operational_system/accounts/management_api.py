from django.contrib.auth import authenticate
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_POST

import json

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from maintenance.management_api import authorize_management_request
from django.contrib.auth import authenticate
from django.views.decorators.debug import sensitive_variables

User = get_user_model()

MANAGED_ROLES = (
    "municipal_employee",
    "municipal_manager",
    "field_worker",
)

ACCOUNT_FIELDS = (
    "username",
    "first_name",
    "last_name",
    "email",
    "phone_number",
    "role",
    "worker_service",
    "is_active",
)

ACCOUNT_LABELS = {
    "username": "اسم المستخدم",
    "first_name": "الاسم الأول",
    "last_name": "اسم العائلة",
    "email": "البريد الإلكتروني",
    "phone_number": "رقم الهاتف",
    "role": "نوع الحساب",
    "worker_service": "خدمة عامل الصيانة",
    "is_active": "الحساب مفعّل",
}


def managed_accounts():
    return User.objects.filter(
        role__in=MANAGED_ROLES,
        is_staff=False,
        is_superuser=False,
    )


def serialize_account(account):
    service = account.worker_service

    return {
        "id": account.pk,
        "username": account.username,
        "first_name": account.first_name,
        "last_name": account.last_name,
        "full_name": account.get_full_name().strip(),
        "email": account.email,
        "phone_number": account.phone_number,
        "role": account.role,
        "role_label": account.get_role_display(),
        "worker_service": account.worker_service_id,
        "service_name": service.name_ar if service else "",
        "is_active": account.is_active,
        "last_login": (
            account.last_login.isoformat()
            if account.last_login
            else None
        ),
        "teams": [
            {
                "id": membership.team_id,
                "name": membership.team.name,
                "role": membership.role,
            }
            for membership in (
                account.maintenance_team_memberships.all()
            )
        ],
    }


def form_error_response(form):
    return JsonResponse(
        {
            "error": "راجع البيانات المدخلة.",
            "errors": {
                field: [str(message) for message in errors]
                for field, errors in form.errors.items()
            },
        },
        status=400,
    )


def read_payload(request):
    if request.content_type != "application/json":
        return None, JsonResponse(
            {"error": "يجب إرسال البيانات بصيغة JSON."},
            status=415,
        )

    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeError):
        return None, JsonResponse(
            {"error": "البيانات المرسلة غير صالحة."},
            status=400,
        )

    if not isinstance(payload, dict):
        return None, JsonResponse(
            {"error": "صيغة البيانات المرسلة غير صحيحة."},
            status=400,
        )

    return payload, None


class OperationalAccountValidationMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["role"].choices = [
            (value, label)
            for value, label in User.Role.choices
            if value in MANAGED_ROLES
        ]

        self.original_role = self.instance.role
        self.original_service_id = self.instance.worker_service_id
        self.original_active = self.instance.is_active

    def clean_username(self):
        username = self.cleaned_data["username"]

        duplicates = User.objects.filter(
            username__iexact=username,
        )

        if self.instance.pk:
            duplicates = duplicates.exclude(
                pk=self.instance.pk,
            )

        if duplicates.exists():
            raise ValidationError(
                "اسم المستخدم مستخدم بالفعل."
            )

        return username

    def clean(self):
        cleaned = super().clean()

        role = cleaned.get("role")
        service = cleaned.get("worker_service")

        if role not in MANAGED_ROLES:
            return cleaned

        if role == "field_worker":
            if service is None:
                self.add_error(
                    "worker_service",
                    "اختار الخدمة التي يعمل بها عامل الصيانة.",
                )
        else:
            service = None
            cleaned["worker_service"] = None

        if not self.instance.pk:
            return cleaned

        service_id = service.pk if service else None

        role_changed = role != self.original_role
        service_changed = service_id != self.original_service_id

        deactivating = (
            self.original_active
            and not cleaned.get("is_active", False)
        )

        memberships = (
            self.instance.maintenance_team_memberships.all()
        )

        if memberships.exists():
            if role != "field_worker":
                self.add_error(
                    "role",
                    "أزيل المستخدم من فرق الصيانة قبل تغيير نوع حسابه.",
                )

            elif service_changed:
                self.add_error(
                    "worker_service",
                    "أزيل المستخدم من فرقه الحالية قبل تغيير خدمته.",
                )

        if deactivating and memberships.filter(
            role="leader",
            team__is_active=True,
        ).exists():
            self.add_error(
                "is_active",
                "عيّن قائدًا بديلًا للفريق قبل إيقاف حساب القائد الحالي.",
            )

        if role_changed or service_changed or deactivating:
            has_open_orders = (
                self.instance.assigned_work_orders.filter(
                    status__in=[
                        "assigned",
                        "accepted",
                        "in_progress",
                    ],
                ).exists()
            )

            if has_open_orders:
                field = (
                    "role"
                    if role_changed
                    else "worker_service"
                    if service_changed
                    else "is_active"
                )

                self.add_error(
                    field,
                    (
                        "لدى المستخدم أوامر عمل مفتوحة. "
                        "أعيد إسنادها قبل تغيير دوره أو خدمته "
                        "أو إيقاف حسابه."
                    ),
                )

        return cleaned


class CreateOperationalAccountForm(
    OperationalAccountValidationMixin,
    UserCreationForm,
):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ACCOUNT_FIELDS
        labels = ACCOUNT_LABELS


class EditOperationalAccountForm(
    OperationalAccountValidationMixin,
    forms.ModelForm,
):
    class Meta:
        model = User
        fields = ACCOUNT_FIELDS
        labels = ACCOUNT_LABELS

    def save(self, commit=True):
        account = super().save(commit=False)

        if "email" in self.changed_data:
            account.verified_email = None
            account.email_verified_at = None
            account.pending_email = ""

        if commit:
            account.save()
            self.save_m2m()

        return account


@never_cache
@require_GET
def list_operational_accounts(request):
    authorization_error = authorize_management_request(request)

    if authorization_error is not None:
        return authorization_error

    accounts = (
        managed_accounts()
        .select_related("worker_service")
        .prefetch_related(
            "maintenance_team_memberships__team",
        )
        .order_by("role", "username")
    )

    return JsonResponse(
        {
            "users": [
                serialize_account(account)
                for account in accounts
            ],
            "roles": [
                {"value": value, "label": label}
                for value, label in User.Role.choices
                if value in MANAGED_ROLES
            ],
        },
        json_dumps_params={
            "ensure_ascii": False,
        },
    )


@csrf_exempt
@never_cache
@require_POST
def save_operational_account(request, user_id=None):
    authorization_error = authorize_management_request(request)

    if authorization_error is not None:
        return authorization_error

    payload, error_response = read_payload(request)

    if error_response is not None:
        return error_response

    creating = user_id is None

    try:
        with transaction.atomic():
            if creating:
                target = None
            else:
                target = (
                    managed_accounts()
                    .select_for_update()
                    .filter(pk=user_id)
                    .first()
                )

                if target is None:
                    return JsonResponse(
                        {
                            "error": (
                                "الحساب غير موجود أو غير متاح للإدارة."
                            )
                        },
                        status=404,
                    )

            if "is_active" not in payload:
                payload["is_active"] = (
                    True if creating else target.is_active
                )

            if creating:
                form = CreateOperationalAccountForm(payload)
            else:
                form = EditOperationalAccountForm(
                    payload,
                    instance=target,
                )

            if not form.is_valid():
                return form_error_response(form)

            account = form.save()
            result = serialize_account(account)

    except ValidationError as exc:
        return JsonResponse(
            {
                "error": "تعذر حفظ الحساب.",
                "errors": (
                    exc.message_dict
                    if hasattr(exc, "message_dict")
                    else {"__all__": exc.messages}
                ),
            },
            status=400,
        )

    except IntegrityError:
        return JsonResponse(
            {
                "error": (
                    "تعارضت البيانات مع حساب موجود. "
                    "تحقق من اسم المستخدم وحدّثي القائمة."
                )
            },
            status=409,
        )

    return JsonResponse(
        {
            "message": "تم حفظ الحساب بنجاح.",
            "account": result,
        },
        status=201 if creating else 200,
        json_dumps_params={
            "ensure_ascii": False,
        },
    )


@csrf_exempt
@never_cache
@require_POST
def reset_operational_password(request, user_id):
    authorization_error = authorize_management_request(request)

    if authorization_error is not None:
        return authorization_error

    payload, error_response = read_payload(request)

    if error_response is not None:
        return error_response

    with transaction.atomic():
        account = (
            managed_accounts()
            .select_for_update()
            .filter(pk=user_id)
            .first()
        )

        if account is None:
            return JsonResponse(
                {
                    "error": (
                        "الحساب غير موجود أو غير متاح للإدارة."
                    )
                },
                status=404,
            )

        form = SetPasswordForm(
            account,
            data=payload,
        )

        if not form.is_valid():
            return form_error_response(form)

        form.save()

    return JsonResponse(
        {
            "message": "تم تغيير كلمة المرور بنجاح.",
        },
    )

def manager_authentication_payload(account):
    if (
        account is None
        or not account.is_active
        or account.role != "municipal_manager"
    ):
        return {"authenticated": False}

    stamp = salted_hmac(
        "cityvoice.manager.session.v1",
        f"{account.pk}:{account.password}:{account.role}:{account.is_active}",
        algorithm="sha256",
    ).hexdigest()

    return {
        "authenticated": True,
        "manager": {
            "id": account.pk,
            "username": account.username,
            "first_name": account.first_name,
            "last_name": account.last_name,
            "email": account.email,
            "role": account.role,
            "is_active": account.is_active,
            "session_stamp": stamp,
        },
    }


@csrf_exempt
@never_cache
@require_POST
@sensitive_variables("payload", "password")
def authenticate_management_manager(request):
    authorization_error = authorize_management_request(request)
    if authorization_error is not None:
        return authorization_error

    payload, error_response = read_payload(request)
    if error_response is not None:
        return error_response

    username = payload.get("username")
    password = payload.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        return JsonResponse({"authenticated": False})

    username = username.strip()
    if not username or not password:
        return JsonResponse({"authenticated": False})

    account = authenticate(request=request, username=username, password=password)
    data = manager_authentication_payload(account)
    if data["authenticated"]:
        User.objects.filter(pk=account.pk).update(last_login=timezone.now())
    return JsonResponse(data, json_dumps_params={"ensure_ascii": False})


@never_cache
@require_GET
def management_manager_identity(request, user_id):
    authorization_error = authorize_management_request(request)
    if authorization_error is not None:
        return authorization_error

    account = User.objects.filter(pk=user_id).first()
    return JsonResponse(
        manager_authentication_payload(account),
        json_dumps_params={"ensure_ascii": False},
    )
