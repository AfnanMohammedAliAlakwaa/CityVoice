import logging
import uuid
import warnings
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError
from django import forms
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .access import can_sign_in
from .models import AnalyticalUserProfile


logger = logging.getLogger(__name__)
MAX_AVATAR_BYTES = 5 * 1024 * 1024


class AvatarImageField(forms.ImageField):
    def to_python(self, data):
        if data is not None and getattr(data, "size", 0) > MAX_AVATAR_BYTES:
            raise forms.ValidationError("حجم الصورة يجب ألا يتجاوز 5 ميجابايت.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            return super().to_python(data)


class AvatarUploadForm(forms.Form):
    avatar = AvatarImageField(
        required=True,
        error_messages={
            "required": "اختر صورة أولًا.",
            "invalid_image": "اختر صورة صحيحة بصيغة JPG أو PNG أو WEBP.",
            "invalid_extension": "اختر صورة بصيغة JPG أو PNG أو WEBP.",
        },
    )

    def clean_avatar(self):
        upload = self.cleaned_data["avatar"]
        if upload.image.format not in {"JPEG", "PNG", "WEBP"}:
            raise forms.ValidationError("اختر صورة بصيغة JPG أو PNG أو WEBP.")
        width, height = upload.image.size
        if width > 6000 or height > 6000 or width * height > 24000000:
            raise forms.ValidationError("أبعاد الصورة كبيرة جدًا. اختر صورة أصغر.")
        return upload


def prepare_avatar(upload):
    upload.seek(0)
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(upload) as source:
            photo = ImageOps.exif_transpose(source)
            if photo.mode in {"P", "RGBA", "LA"}:
                rgba = photo.convert("RGBA")
                background = Image.new("RGB", rgba.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                photo = background
            else:
                photo = photo.convert("RGB")
            photo = ImageOps.fit(photo, (256, 256), method=Image.Resampling.LANCZOS)
            output = BytesIO()
            photo.save(output, format="JPEG", quality=88, optimize=True)
    return ContentFile(output.getvalue())


@never_cache
@require_POST
@login_required(login_url="analytical_auth:login")
def update_avatar(request):
    if not can_sign_in(request.user):
        return JsonResponse({"error": "الحساب غير مخوّل بهذا الإجراء."}, status=403)

    form = AvatarUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse({
            "error": "تعذر حفظ الصورة.",
            "errors": {
                name: [str(message) for message in errors]
                for name, errors in form.errors.items()
            },
        }, status=400)

    try:
        image = prepare_avatar(form.cleaned_data["avatar"])
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        return JsonResponse({"error": "تعذر قراءة الصورة. اختر صورة أخرى."}, status=400)

    new_name = ""
    storage = None
    try:
        with transaction.atomic():
            profile, _ = (
                AnalyticalUserProfile.objects.select_for_update()
                .get_or_create(user=request.user)
            )
            storage = profile.avatar.storage
            old_name = profile.avatar.name
            profile.avatar.save(uuid.uuid4().hex + ".jpg", image, save=False)
            new_name = profile.avatar.name
            profile.save()
            avatar_url = profile.avatar.url

            if old_name and old_name != new_name:
                def remove_previous():
                    try:
                        storage.delete(old_name)
                    except Exception:
                        logger.warning("Could not remove previous profile image for user %s", request.user.pk)
                transaction.on_commit(remove_previous)
    except Exception:
        if new_name and storage is not None:
            try:
                storage.delete(new_name)
            except OSError:
                pass
        logger.exception("Could not save profile image for user %s", request.user.pk)
        return JsonResponse({"error": "تعذر حفظ الصورة الآن. أعد المحاولة."}, status=500)

    return JsonResponse({"ok": True, "avatar_url": avatar_url})
