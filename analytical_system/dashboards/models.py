from django.db import models

# Create your models here.

import uuid

from django.conf import settings
from django.db import models


class OperationalManagerIdentity(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="operational_manager_identity",
    )
    operational_user_id = models.PositiveBigIntegerField(unique=True)
    session_nonce = models.UUIDField(default=uuid.uuid4, editable=False)

    class Meta:
        verbose_name = "ربط حساب المدير"
        verbose_name_plural = "روابط حسابات المديرين"

    def __str__(self):
        return self.user.get_username()
    
    
class AnalyticalUserProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="analytical_profile",
    )

    avatar = models.ImageField(
        upload_to="profiles/avatars/%Y/%m/",
        blank=True,
        verbose_name="الصورة الشخصية",
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "ملف شخصي"
        verbose_name_plural = "الملفات الشخصية"

    def __str__(self):
        return self.user.get_username()

from .etl_control_models import ETLAutomationSettings, ETLWebJob, ETLWorkerRuntime  # noqa: E402,F401
