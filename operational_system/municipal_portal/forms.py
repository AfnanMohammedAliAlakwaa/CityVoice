from django import forms
from django.contrib.gis.geos import Point
from django.db.models import Q

from assets.models import AssetType, MunicipalAsset
from municipal_services.models import MunicipalService


ROAD_ADDRESS_SUGGESTIONS = (
    "الخط الدائري",
    "خط وادي ظهر - شبام",
    "شارع 16",
    "شارع 20",
    "شارع الرباط",
    "شارع الرقاص",
    "شارع الزبيري",
    "شارع الزراعة",
    "شارع الستين",
    "شارع العدل",
    "شارع القاهرة",
    "شارع المحروقات",
    "شارع الوحدة",
    "شارع بغداد",
    "شارع جمال عبدالناصر",
    "شارع هائل",
    "شارع هايل امام",
    "طريق صنعاء الحديدة",
)


class MunicipalAssetForm(forms.ModelForm):
    asset_code = forms.CharField(
        label="رمز الأصل",
        required=False,
        disabled=True,
        help_text=(
            "يُنشئ النظام الرمز تلقائيًا عند حفظ الأصل."
        ),
        widget=forms.TextInput(
            attrs={
                "placeholder": "يُنشأ تلقائيًا عند الحفظ",
                "autocomplete": "off",
            }
        ),
    )

    service = forms.ModelChoiceField(
        label="الخدمة",
        queryset=MunicipalService.objects.none(),
        empty_label="اختيار الخدمة",
        error_messages={
            "required": "يرجى اختيار الخدمة.",
            "invalid_choice": "الخدمة المختارة غير صالحة.",
        },
    )

    asset_type_name = forms.CharField(
        label="نوع الأصل",
        max_length=100,
        help_text=(
            "يمكن الاختيار من الاقتراحات أو كتابة نوع جديد."
        ),
        error_messages={
            "required": "يرجى اختيار أو كتابة نوع الأصل.",
            "max_length": (
                "اسم نوع الأصل أطول من الحد المسموح."
            ),
        },
        widget=forms.TextInput(
            attrs={
                "placeholder": "اختيار نوع الأصل أو كتابة نوع جديد",
                "autocomplete": "off",
                "list": "asset-type-suggestions",
            }
        ),
    )

    latitude = forms.DecimalField(
        label="خط العرض",
        max_digits=12,
        decimal_places=7,
        min_value=-90,
        max_value=90,
        error_messages={
            "required": "يرجى إدخال خط العرض.",
            "invalid": "خط العرض يجب أن يكون رقمًا صحيحًا.",
            "min_value": "خط العرض يجب ألا يقل عن ‎-90.",
            "max_value": "خط العرض يجب ألا يزيد على 90.",
            "max_digits": "عدد خانات خط العرض أكبر من المسموح.",
            "max_decimal_places": (
                "خط العرض يجب ألا يتجاوز 7 أرقام بعد الفاصلة."
            ),
            "max_whole_digits": "قيمة خط العرض كبيرة جدًا.",
        },
        widget=forms.TextInput(
            attrs={
                "inputmode": "decimal",
                "placeholder": "15.3694000",
                "autocomplete": "off",
            }
        ),
    )

    longitude = forms.DecimalField(
        label="خط الطول",
        max_digits=12,
        decimal_places=7,
        min_value=-180,
        max_value=180,
        error_messages={
            "required": "يرجى إدخال خط الطول.",
            "invalid": "خط الطول يجب أن يكون رقمًا صحيحًا.",
            "min_value": "خط الطول يجب ألا يقل عن ‎-180.",
            "max_value": "خط الطول يجب ألا يزيد على 180.",
            "max_digits": "عدد خانات خط الطول أكبر من المسموح.",
            "max_decimal_places": (
                "خط الطول يجب ألا يتجاوز 7 أرقام بعد الفاصلة."
            ),
            "max_whole_digits": "قيمة خط الطول كبيرة جدًا.",
        },
        widget=forms.TextInput(
            attrs={
                "inputmode": "decimal",
                "placeholder": "44.1910000",
                "autocomplete": "off",
            }
        ),
    )

    class Meta:
        model = MunicipalAsset
        fields = [
            "asset_code",
            "service",
            "asset_type_name",
            "name_ar",
            "neighborhood",
            "address",
            "status",
            "condition",
            "installation_date",
            "last_maintenance_date",
            "latitude",
            "longitude",
            "notes",
        ]
        labels = {
            "asset_code": "رمز الأصل",
            "name_ar": "اسم الأصل",
            "neighborhood": "الحي",
            "address": "العنوان",
            "status": "حالة التشغيل",
            "condition": "الحالة الفنية",
            "installation_date": "تاريخ التركيب",
            "last_maintenance_date": "تاريخ آخر صيانة",
            "notes": "ملاحظات",
        }
        help_texts = {
            "address": (
                "يمكن اختيار شارع أو مكان معروف من الاقتراحات، "
                "أو كتابة وصف أدق للموقع."
            ),
        }
        error_messages = {
            "neighborhood": {
                "invalid_choice": "الحي المختار غير صالح.",
            },
        }
        widgets = {
            "name_ar": forms.TextInput(
                attrs={
                    "placeholder": "اسم مختصر للأصل",
                    "autocomplete": "off",
                }
            ),
            "address": forms.TextInput(
                attrs={
                    "placeholder": (
                        "اختيار عنوان مقترح أو كتابة وصف الموقع"
                    ),
                    "autocomplete": "off",
                    "list": "address-suggestions",
                }
            ),
            "installation_date": forms.DateInput(
                attrs={
                    "type": "date",
                },
                format="%Y-%m-%d",
            ),
            "last_maintenance_date": forms.DateInput(
                attrs={
                    "type": "date",
                },
                format="%Y-%m-%d",
            ),
            "notes": forms.Textarea(
                attrs={
                    "rows": 3,
                    "placeholder": "أي ملاحظات إضافية",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.address_suggestions = (
            ROAD_ADDRESS_SUGGESTIONS
        )

        current_asset_type = None

        if self.instance.pk:
            current_asset_type = getattr(
                self.instance,
                "asset_type",
                None,
            )

        service_filter = Q(is_active=True)

        if current_asset_type is not None:
            service_filter |= Q(
                pk=current_asset_type.service_id
            )

        self.fields["service"].queryset = (
            MunicipalService.objects
            .filter(service_filter)
            .distinct()
            .order_by("name_ar")
        )

        if (
            not self.is_bound
            and current_asset_type is not None
        ):
            self.fields["service"].initial = (
                current_asset_type.service_id
            )
            self.fields["asset_type_name"].initial = (
                current_asset_type.name_ar
            )

        location = getattr(
            self.instance,
            "location",
            None,
        )

        if self.instance.pk and location is not None:
            self.fields["latitude"].initial = (
                f"{location.y:.7f}"
            )
            self.fields["longitude"].initial = (
                f"{location.x:.7f}"
            )

        for field in self.fields.values():
            existing_class = field.widget.attrs.get(
                "class",
                "",
            )
            field.widget.attrs["class"] = (
                f"{existing_class} mp-form-control"
            ).strip()

    def clean(self):
        cleaned_data = super().clean()

        asset_type_name = cleaned_data.get(
            "asset_type_name",
            "",
        )

        asset_type_name = " ".join(
            asset_type_name.split()
        )

        cleaned_data["asset_type_name"] = (
            asset_type_name
        )

        installation_date = cleaned_data.get(
            "installation_date"
        )
        last_maintenance_date = cleaned_data.get(
            "last_maintenance_date"
        )

        if (
            installation_date is not None
            and last_maintenance_date is not None
            and last_maintenance_date < installation_date
        ):
            self.add_error(
                "last_maintenance_date",
                (
                    "تاريخ آخر صيانة لا يمكن أن يسبق "
                    "تاريخ تركيب الأصل."
                ),
            )

        return cleaned_data

    def save(self, commit=True):
        asset = super().save(commit=False)

        service = self.cleaned_data["service"]
        asset_type_name = self.cleaned_data[
            "asset_type_name"
        ]

        asset_type = (
            AssetType.objects
            .filter(
                service=service,
                name_ar__iexact=asset_type_name,
            )
            .first()
        )

        if asset_type is None:
            asset_type = AssetType.objects.create(
                service=service,
                name_ar=asset_type_name,
                is_active=True,
            )
        elif not asset_type.is_active:
            asset_type.is_active = True
            asset_type.save(
                update_fields=[
                    "is_active",
                    "updated_at",
                ]
            )

        asset.asset_type = asset_type

        latitude = float(
            self.cleaned_data["latitude"]
        )
        longitude = float(
            self.cleaned_data["longitude"]
        )

        asset.location = Point(
            longitude,
            latitude,
            srid=4326,
        )

        if commit:
            asset.save()
            self.save_m2m()

        return asset


class AssetExcelUploadForm(forms.Form):
    excel_file = forms.FileField(
        label="ملف Excel",
        help_text="يسمح بملفات xlsx فقط.",
        error_messages={
            "required": "يرجى اختيار ملف Excel.",
            "invalid": "تعذر قراءة الملف المختار.",
        },
        widget=forms.FileInput(
            attrs={
                "accept": (
                    ".xlsx,"
                    "application/vnd.openxmlformats-"
                    "officedocument.spreadsheetml.sheet"
                ),
                "class": "mp-form-control",
            }
        ),
    )

    def clean_excel_file(self):
        excel_file = self.cleaned_data[
            "excel_file"
        ]

        if not excel_file.name.lower().endswith(
            ".xlsx"
        ):
            raise forms.ValidationError(
                "يجب اختيار ملف Excel بصيغة xlsx."
            )

        maximum_size = 5 * 1024 * 1024

        if excel_file.size > maximum_size:
            raise forms.ValidationError(
                "حجم الملف يجب ألا يتجاوز 5 ميجابايت."
            )

        return excel_file
