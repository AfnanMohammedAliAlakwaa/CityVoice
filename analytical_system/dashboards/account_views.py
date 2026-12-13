from django import forms
from django.contrib import messages
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe
from django.utils.dateparse import parse_datetime

from .operational_client import (
    OperationalConnectionError,
    get_management_accounts,
)
from .access import (
    ACTIONS, AUDIT_PREFIX, MANAGER_GROUP, SCOPES, audit, audit_activity,
    is_manager, may_edit_account,
)

User = get_user_model()


class CreateAccountForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username', 'first_name', 'last_name', 'email')
        labels = {'username': 'اسم المستخدم', 'first_name': 'الاسم',
                  'last_name': 'اسم العائلة', 'email': 'البريد الإلكتروني'}


class EditAccountForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'email', 'is_active')
        labels = {'first_name': 'الاسم', 'last_name': 'اسم العائلة',
                  'email': 'البريد الإلكتروني', 'is_active': 'الحساب نشط'}


class AccessForm(forms.Form):
    scopes = forms.MultipleChoiceField(
        label='الصفحات المسموحة', choices=SCOPES,
        widget=forms.CheckboxSelectMultiple, required=False,
    )


class ActivityFilter(forms.Form):
    actor = forms.CharField(label='اسم المستخدم', max_length=150, required=False)
    event = forms.ChoiceField(label='نوع الحدث', choices=[('', 'كل الأحداث'), *ACTIONS.items()],
                              required=False)
    date = forms.DateField(label='التاريخ', required=False,
                           widget=forms.DateInput(attrs={'type': 'date'}))


@never_cache
@require_safe
@login_required
def users(request):
    if not is_manager(request.user):
        raise PermissionDenied

    tab = request.GET.get("tab", "users")

    if tab not in ("users", "permissions", "activity"):
        tab = "users"

    context = {
        "section": "users",
        "tab": tab,
        "connection_error": "",
    }

    if tab == "activity":
        filters = ActivityFilter(request.GET)

        entries = LogEntry.objects.filter(
            change_message__startswith=AUDIT_PREFIX,
        )

        if filters.is_valid():
            data = filters.cleaned_data

            if data["actor"]:
                entries = entries.filter(
                    user__username__icontains=data["actor"],
                )

            if data["event"]:
                entries = entries.filter(
                    change_message__startswith=(
                        f'{AUDIT_PREFIX}{data["event"]}:'
                    ),
                )

            if data["date"]:
                entries = entries.filter(
                    action_time__date=data["date"],
                )

        page = Paginator(
            entries.order_by("-action_time", "-pk"),
            20,
        ).get_page(request.GET.get("page"))

        context.update(
            filters=filters,
            page=page,
            events=[
                audit_activity(entry)
                for entry in page
            ],
        )

    else:
        query = request.GET.get("q", "").strip()[:150]
        source_filter = "all"

        rows = []

        if source_filter in ("all", "analytical"):
            local_accounts = (
                User.objects.filter(operational_manager_identity__isnull=True)
                .order_by("username")
                .prefetch_related("groups")
            )

            for account in local_accounts:
                if account.is_superuser:
                    role = "مدير النظام"

                elif any(
                    group.name == MANAGER_GROUP
                    for group in account.groups.all()
                ):
                    role = 'مدير'

                else:
                    role = 'دون دور معتمد'

                rows.append(
                    {
                        "id": account.pk,
                        "username": account.username,
                        "name": account.get_full_name().strip(),
                        "role": role,
                        "source": "analytical",
                        "source_label": "النظام التحليلي",
                        "is_active": account.is_active,
                        "last_login": account.last_login,
                        "editable": may_edit_account(
                            request.user,
                            account,
                        ),
                    }
                )

        if source_filter in ("all", "operational"):
            try:
                operational_data = get_management_accounts()

            except OperationalConnectionError as exc:
                context["connection_error"] = str(exc)

            else:
                for account in operational_data["users"]:
                    role = account["role_label"]

                    if any(
                        team["role"] == "leader"
                        for team in account["teams"]
                    ):
                        role += " — قائد فريق"

                    rows.append(
                        {
                            "id": account["id"],
                            "username": account["username"],
                            "name": account["full_name"],
                            "role": role,
                            "source": "operational",
                            "source_label": "البلدية وتطبيق العامل",
                            "is_active": account["is_active"],
                            "last_login": (
                                parse_datetime(account["last_login"])
                                if account["last_login"]
                                else None
                            ),
                            "editable": True,
                        }
                    )

        if query:
            search = query.casefold()

            rows = [
                row
                for row in rows
                if search in row["username"].casefold()
                or search in row["name"].casefold()
            ]

        rows.sort(
            key=lambda row: (
                row["username"].casefold(),
                row["source"],
            )
        )

        page = Paginator(
            rows,
            20,
        ).get_page(request.GET.get("page"))

        context.update(
            page=page,
            accounts=page.object_list,
            query=query,
            source_filter=source_filter,
        )

    page_query = request.GET.copy()
    page_query.pop("page", None)

    context["page_query"] = page_query.urlencode()

    return render(
        request,
        "dashboards/users.html",
        context,
    )
@never_cache
@require_http_methods(("GET", "HEAD", "POST"))
@login_required
def account(request, pk=None, action='account'):
    if not is_manager(request.user):
        raise PermissionDenied
    # CityVoice manager identity guards
    if pk is None:
        return redirect("analytical_auth:staff_create")
    target = get_object_or_404(User.objects.filter(operational_manager_identity__isnull=True), pk=pk) if pk is not None else None
    submitted = request.POST if request.method == 'POST' else None
    with transaction.atomic():
        if target and submitted is not None:
            target = get_object_or_404(User.objects.select_for_update(), pk=target.pk)
        if target and not may_edit_account(request.user, target):
            raise PermissionDenied
        if action == 'permissions':
            allowed = Permission.objects.filter(
                content_type__app_label='warehouse', codename__in=[code for code, _ in SCOPES],
            )
            form = AccessForm(submitted, initial={'scopes': target.user_permissions.filter(
                pk__in=allowed,
            ).values_list('codename', flat=True)})
            title = 'صلاحيات الحساب'
        elif action == 'reset':
            form = SetPasswordForm(target, submitted)
            form.fields['new_password1'].label = 'كلمة المرور الجديدة'
            form.fields['new_password2'].label = 'تأكيد كلمة المرور'
            title = 'إعادة تعيين كلمة المرور'
        elif target:
            form = EditAccountForm(submitted, instance=target)
            title = 'تعديل الحساب'
        else:
            form = CreateAccountForm(submitted)
            form.fields['password1'].label = 'كلمة المرور'
            form.fields['password2'].label = 'تأكيد كلمة المرور'
            title = 'إضافة مستخدم'
        if request.user.is_superuser and action == 'account':
            form.fields['manager_role'] = forms.BooleanField(
                label='مدير', required=False,
                initial=bool(target and target.groups.filter(name=MANAGER_GROUP).exists()),
            )
        if submitted is not None and form.is_valid():
            if action == 'permissions':
                selected = set(form.cleaned_data['scopes'])
                existing = set(target.user_permissions.filter(pk__in=allowed).values_list('codename', flat=True))
                target.user_permissions.remove(*allowed.exclude(codename__in=selected))
                target.user_permissions.add(*allowed.filter(codename__in=selected))
                audit(request.user, action, target, granted=sorted(selected - existing),
                      revoked=sorted(existing - selected))
            else:
                edited = form.save()
                changes = {'fields': form.changed_data}
                if 'manager_role' in form.cleaned_data:
                    manager_role = form.cleaned_data['manager_role']
                    if manager_role:
                        group, _ = Group.objects.get_or_create(name=MANAGER_GROUP)
                        edited.groups.add(group)
                    else:
                        edited.groups.remove(*edited.groups.filter(name=MANAGER_GROUP))
                    changes['manager_role'] = manager_role
                audit(request.user, action if target else 'create', edited, **changes)
            messages.success(request, 'تم الحفظ.')
            return redirect('analytical_auth:users')
    return render(request, 'dashboards/account.html', {
        'section': 'users', 'title': title, 'form': form, 'account': target,
        'show_account_actions': bool(target and action == 'account'),
    })
