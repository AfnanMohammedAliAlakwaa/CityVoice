from django import forms

from maintenance.team_availability import (
    ensure_team_available,
    team_choice_label,
    teams_with_availability,
)


class TeamAvailabilitySelect(forms.Select):
    """إظهار الفريق المشغول مع تعطيل اختياره."""

    def create_option(
        self,
        name,
        value,
        label,
        selected,
        index,
        subindex=None,
        attrs=None,
    ):
        option = super().create_option(
            name,
            value,
            label,
            selected,
            index,
            subindex=subindex,
            attrs=attrs,
        )

        team = getattr(value, "instance", None)

        if team is not None and team.is_busy:
            option["attrs"]["disabled"] = True

        return option


class ComplaintAssignmentForm(forms.Form):
    team = forms.ModelChoiceField(
        queryset=teams_with_availability(None),
        label="فريق الصيانة",
        empty_label="اختر فريق الصيانة",
        widget=TeamAvailabilitySelect(
            attrs={"class": "mc-input"}
        ),
        error_messages={
            "required": "اختر فريق الصيانة.",
            "invalid_choice": (
                "الفريق غير متاح أو لا يتبع خدمة البلاغ."
            ),
        },
    )

    instructions = forms.CharField(
        required=False,
        label="تعليمات التنفيذ",
        widget=forms.Textarea(
            attrs={
                "class": "mc-input",
                "rows": 4,
                "placeholder": (
                    "اكتب تعليمات تنفيذ المهمة للفريق."
                ),
            }
        ),
    )

    def __init__(
        self,
        *args,
        complaint=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)

        service_id = (
            complaint.service_id
            if complaint is not None
            else None
        )

        self.fields["team"].queryset = (
            teams_with_availability(service_id)
        )

        self.fields["team"].label_from_instance = (
            team_choice_label
        )

        self.fields["team"].help_text = (
            "اختر فريقًا متاحًا؛ يُحدد قائده تلقائيًا "
            "مسؤولًا عن أمر العمل."
        )

        self.has_available_teams = (
            self.fields["team"].queryset
            .filter(is_busy=False)
            .exists()
        )

    def clean_team(self):
        team = self.cleaned_data["team"]

        try:
            ensure_team_available(team.pk)

        except forms.ValidationError as error:
            raise forms.ValidationError(
                error.messages
            ) from error

        return team

    def clean_instructions(self):
        return (
            self.cleaned_data.get("instructions") or ""
        ).strip()


class WorkOrderReassignmentForm(forms.Form):
    team = forms.ModelChoiceField(
        queryset=teams_with_availability(None),
        label="فريق الصيانة الجديد",
        empty_label="اختر الفريق الجديد",
        widget=TeamAvailabilitySelect(
            attrs={"class": "mc-input"}
        ),
        error_messages={
            "required": "اختر الفريق الجديد.",
            "invalid_choice": (
                "الفريق الجديد غير متاح "
                "أو لا يتبع خدمة البلاغ."
            ),
        },
    )

    reason = forms.CharField(
        label="سبب إعادة الإسناد",
        max_length=1000,
        widget=forms.Textarea(
            attrs={
                "class": "mc-input",
                "rows": 3,
            }
        ),
        error_messages={
            "required": "اكتب سبب إعادة الإسناد.",
        },
    )

    def __init__(
        self,
        *args,
        work_order=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)

        self.current_order_id = (
            work_order.pk
            if work_order is not None
            else None
        )

        service_id = (
            work_order.complaint.service_id
            if work_order is not None
            else None
        )

        teams = teams_with_availability(
            service_id,
            exclude_order_id=self.current_order_id,
        )

        if work_order is not None:
            teams = teams.exclude(
                pk=work_order.team_id,
            )

        self.fields["team"].queryset = teams

        self.fields["team"].label_from_instance = (
            team_choice_label
        )

    def clean_team(self):
        team = self.cleaned_data["team"]

        try:
            ensure_team_available(
                team.pk,
                exclude_order_id=self.current_order_id,
            )

        except forms.ValidationError as error:
            raise forms.ValidationError(
                error.messages
            ) from error

        return team

    def clean_reason(self):
        reason = self.cleaned_data["reason"].strip()

        if len(reason) < 5:
            raise forms.ValidationError(
                "اكتب سببًا واضحًا لإعادة الإسناد."
            )

        return reason
    
    
class AutoAssignmentForm(forms.Form):
    instructions = forms.CharField(
        required=False,
        label="تعليمات التنفيذ",
        widget=forms.Textarea(
            attrs={
                "class": "mc-input",
                "rows": 4,
                "placeholder": (
                    "ستُرسل هذه التعليمات إلى الفريق "
                    "عند الإسناد التلقائي."
                ),
            }
        ),
    )

    def clean_instructions(self):
        return (
            self.cleaned_data.get("instructions") or ""
        ).strip()