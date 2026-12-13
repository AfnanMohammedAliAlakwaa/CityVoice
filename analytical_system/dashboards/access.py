import json
import logging

from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.contrib.contenttypes.models import ContentType
from django.db import DatabaseError
from django.dispatch import receiver

MANAGER_GROUP = 'CityVoice Analytics Managers'
SCOPES = (
    ('view_factcomplaint', 'نظرة عامة'),
    ('view_factworkorder', 'التحليلات'),
    ('view_factassetcondition', 'النتائج والتوصيات'),
    ('view_etlrun', 'مستودع البيانات'),
)
ACTIONS = {
    "login": "تسجيل دخول",
    "logout": "تسجيل خروج",
    "create": "إنشاء حساب",
    "account": "تعديل حساب",
    "permissions": "تعديل الصلاحيات",
    "reset": "إعادة تعيين كلمة المرور",
    "team_create": "إنشاء فريق صيانة",
    "team_update": "تعديل فريق صيانة",
        "operational_create": "إنشاء حساب موظف أو عامل",
    "operational_update": "تعديل حساب موظف أو عامل",
    "operational_reset": "تغيير كلمة مرور موظف أو عامل",
}
AUDIT_PREFIX = 'cityvoice.analytics:'
logger = logging.getLogger(__name__)


def is_manager(user):
    return user.is_authenticated and user.is_active and (
        user.is_superuser or user.groups.filter(name=MANAGER_GROUP).exists()
    )


def can_access(user, codename):
    return user.is_authenticated and user.is_active and (
        is_manager(user) or user.has_perm(f'warehouse.{codename}')
    )


def can_sign_in(user):
    return is_manager(user) or any(can_access(user, code) for code, _ in SCOPES)


def may_edit_account(actor, account):
    # Portal actions never alter the operator's own identity. Managers cannot
    # edit technical administrators, their peers, or any delegated Django account.
    return not (actor.pk == account.pk or (
        not actor.is_superuser and (
            account.is_staff or account.is_superuser or account.groups.exists()
            or account.user_permissions.exclude(
                content_type__app_label='warehouse',
                codename__in=[code for code, _ in SCOPES],
            ).exists()
        )
    ))


def audit(actor, action, account=None, **details):
    account = account or actor
    return LogEntry.objects.create(
        user=actor,
        content_type=ContentType.objects.get_for_model(get_user_model()),
        object_id=str(account.pk),
        object_repr=account.get_username()[:200],
        action_flag=CHANGE,
        change_message=AUDIT_PREFIX + action + ':' + json.dumps({
            'actor': actor.get_username(), 'target': account.get_username(), **details,
        }, ensure_ascii=False),
    )


def audit_activity(entry):
    action, _, payload = entry.change_message[len(AUDIT_PREFIX):].partition(':')
    details = json.loads(payload)
    return {
        'at': entry.action_time,
        'action': ACTIONS.get(action, action),
        'actor': details['actor'],
        'target': details['target'] if entry.object_id != str(entry.user_id) else '',
    }


@receiver(user_logged_in, dispatch_uid='cityvoice.analytics.login')
@receiver(user_logged_out, dispatch_uid='cityvoice.analytics.logout')
def audit_session(sender, request, user, signal, **kwargs):
    if not user or not user.is_authenticated:
        return
    expected = 'analytical_auth:login' if signal is user_logged_in else 'analytical_auth:logout'
    if not request or not request.resolver_match or request.resolver_match.view_name != expected:
        return
    try:
        audit(user, 'login' if signal is user_logged_in else 'logout')
    except DatabaseError:
        logger.exception('Unable to record CityVoice analytical session event')
