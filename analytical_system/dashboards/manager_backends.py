import logging
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from .access import MANAGER_GROUP
from .manager_client import authenticate_manager, get_manager_identity
from .models import OperationalManagerIdentity
from .operational_client import (
    OperationalConnectionError,
    OperationalValidationError,
)


logger = logging.getLogger(__name__)
REMOTE_PASSWORD_PREFIX = "!cityvoice-manager:"


class LocalAccountBackend(ModelBackend):
    """Keep existing local administrators; mapped managers use remote validation."""

    @sensitive_variables("password", "kwargs")
    def authenticate(self, request, username=None, password=None, **kwargs):
        User = get_user_model()
        identifier = username if username is not None else kwargs.get(User.USERNAME_FIELD)
        if identifier is not None and OperationalManagerIdentity.objects.filter(
            user__username=identifier,
        ).exists():
            return None
        return super().authenticate(request, username=username, password=password, **kwargs)

    def get_user(self, user_id):
        if OperationalManagerIdentity.objects.filter(user_id=user_id).exists():
            return None
        return super().get_user(user_id)


class MunicipalManagerBackend(ModelBackend):
    def _synchronize(self, profile):
        User = get_user_model()

        with transaction.atomic():
            link = (
                OperationalManagerIdentity.objects.select_for_update()
                .filter(operational_user_id=profile["id"]).first()
            )
            user = (
                User.objects.select_for_update().get(pk=link.user_id)
                if link else User()
            )
            session_nonce = link.session_nonce if link else uuid.uuid4()

            conflict = User.objects.filter(username__iexact=profile["username"])
            if user.pk is not None:
                conflict = conflict.exclude(pk=user.pk)
            if conflict.exists():
                raise ValidationError(
                    "اسم المستخدم يتعارض مع حساب إداري موجود. غيّر اسم الحساب ثم حاول مجددًا.",
                    code="manager_username_conflict",
                )

            values = {
                "username": profile["username"],
                "first_name": profile["first_name"],
                "last_name": profile["last_name"],
                "email": profile["email"],
                "is_active": True,
                "is_staff": False,
                "is_superuser": False,
                # An unusable password containing only an opaque session stamp.
                # No password or source password hash is copied here.
                "password": (
                    REMOTE_PASSWORD_PREFIX + profile["session_stamp"]
                    + ":" + session_nonce.hex
                ),
            }
            changed = [name for name, value in values.items() if getattr(user, name) != value]
            for name, value in values.items():
                setattr(user, name, value)

            if user.pk is None:
                user.save()
            elif changed:
                user.save(update_fields=changed)

            if link is None:
                OperationalManagerIdentity.objects.create(
                    user=user, operational_user_id=profile["id"],
                    session_nonce=session_nonce,
                )

            group, _ = Group.objects.get_or_create(name=MANAGER_GROUP)
            if not user.groups.filter(pk=group.pk).exists():
                user.groups.add(group)

            return user

    @sensitive_variables("password", "kwargs")
    def authenticate(self, request, username=None, password=None, **kwargs):
        if not isinstance(username, str) or not isinstance(password, str):
            return None
        username = username.strip()
        if not username or not password:
            return None

        # Existing independent accounts, especially analytics_admin, are never
        # converted into remote accounts just because their usernames match.
        if get_user_model().objects.filter(
            username__iexact=username,
            operational_manager_identity__isnull=True,
        ).exists():
            return None

        try:
            profile = authenticate_manager(username, password)
        except (OperationalConnectionError, OperationalValidationError) as exc:
            raise ValidationError(
                "تعذر التحقق من حساب المدير الآن. تأكد من تشغيل الخدمة ثم أعد المحاولة.",
                code="manager_service_unavailable",
            ) from exc

        if profile is None:
            return None

        try:
            return self._synchronize(profile)
        except IntegrityError as exc:
            raise ValidationError(
                "تعذر إكمال تسجيل الدخول. أعد المحاولة.",
                code="manager_identity_conflict",
            ) from exc

    def get_user(self, user_id):
        link = (
            OperationalManagerIdentity.objects.select_related("user")
            .filter(user_id=user_id).first()
        )
        if link is None or not link.user.is_active:
            return None

        try:
            profile = get_manager_identity(link.operational_user_id)
        except (OperationalConnectionError, OperationalValidationError):
            # Never allow a linked account to fall back to local permissions
            # when its current role cannot be verified.
            return None

        if profile is None:
            with transaction.atomic():
                link = OperationalManagerIdentity.objects.select_for_update().get(pk=link.pk)
                user = get_user_model().objects.select_for_update().get(pk=user_id)
                link.session_nonce = uuid.uuid4()
                link.save(update_fields=["session_nonce"])
                user.is_active = False
                user.set_unusable_password()
                user.save(update_fields=["is_active", "password"])
                user.groups.remove(*user.groups.filter(name=MANAGER_GROUP))
            return None

        try:
            # Django compares the returned user's session auth hash with the
            # session's stored hash. A changed password stamp invalidates it.
            return self._synchronize(profile)
        except (ValidationError, IntegrityError):
            logger.warning("Unable to synchronize manager identity for local user %s", user_id)
            return None
