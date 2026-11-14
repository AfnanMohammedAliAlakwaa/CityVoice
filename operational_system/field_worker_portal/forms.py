from django import forms

from accounts.models import User
from maintenance.models import WorkOrder


class WorkOrderCompletionForm(forms.ModelForm):
    class Meta:
        model = WorkOrder

        fields = [
            "completion_result",
            "asset_condition_after",
            "completion_notes",
            "completion_photo",
        ]

        labels = {
            "completion_result": "نتيجة الصيانة",
            "asset_condition_after": (
                "الحالة الفنية بعد الصيانة"
            ),
            "completion_notes": "ملاحظات الإنجاز",
            "completion_photo": "صورة بعد الإنجاز",
        }

        widgets = {
            "completion_result": forms.Select(
                attrs={
                    "class": "task-input",
                }
            ),
            "asset_condition_after": forms.Select(
                attrs={
                    "class": "task-input",
                }
            ),
            "completion_notes": forms.Textarea(
                attrs={
                    "class": "task-input",
                    "rows": 5,
                    "placeholder": (
                        "اشرح الأعمال التي نُفذت، "
                        "والنتيجة وأي ملاحظات مهمة."
                    ),
                }
            ),
            "completion_photo": forms.ClearableFileInput(
                attrs={
                    "class": "task-file-input",
                    "accept": "image/*",
                    "capture": "environment",
                }
            ),
        }

        error_messages = {
            "completion_result": {
                "required": "حدد نتيجة الصيانة.",
            },
            "asset_condition_after": {
                "required": (
                    "حدد الحالة الفنية بعد الصيانة."
                ),
            },
            "completion_notes": {
                "required": "أضف ملاحظات الإنجاز.",
            },
            "completion_photo": {
                "required": "أرفق صورة توضح نتيجة العمل.",
                "invalid_image": (
                    "الملف المحدد ليس صورة صالحة."
                ),
            },
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["completion_result"].required = True
        self.fields["asset_condition_after"].required = True
        self.fields["completion_notes"].required = True
        self.fields["completion_photo"].required = True

    def clean_completion_notes(self):
        notes = (
            self.cleaned_data.get("completion_notes")
            or ""
        ).strip()

        if len(notes) < 10:
            raise forms.ValidationError(
                "اكتب ملاحظات أوضح عن العمل المنجز."
            )

        return notes

    def clean_completion_photo(self):
        photo = self.cleaned_data.get("completion_photo")

        if not photo:
            raise forms.ValidationError(
                "أرفق صورة توضح نتيجة العمل."
            )

        maximum_size = 5 * 1024 * 1024

        if photo.size > maximum_size:
            raise forms.ValidationError(
                "يجب ألا يتجاوز حجم الصورة 5 ميجابايت."
            )

        return photo


class WorkerAvatarForm(forms.ModelForm):
    class Meta:
        model = User
        fields = (
            "avatar",
        )
        widgets = {
            "avatar": forms.ClearableFileInput(
                attrs={
                    "accept": "image/*",
                }
            ),
        }

    def clean_avatar(self):
        avatar = self.cleaned_data.get("avatar")

        if avatar and avatar.size > 5 * 1024 * 1024:
            raise forms.ValidationError(
                "يجب ألا يتجاوز حجم الصورة 5 ميجابايت."
            )

        return avatar



