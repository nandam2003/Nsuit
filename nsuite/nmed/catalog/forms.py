from django import forms

from nmed.inventory.models import Batch

from .models import HsnCode, Manufacturer, Product


class ManufacturerForm(forms.ModelForm):
    class Meta:
        model = Manufacturer
        fields = ["name", "short_code", "address", "phone", "is_active"]

    def clean_short_code(self):
        short_code = self.cleaned_data["short_code"]
        matches = Manufacturer.objects.filter(short_code=short_code)
        if self.instance.pk:
            matches = matches.exclude(pk=self.instance.pk)
        if matches.exists():
            raise forms.ValidationError("This manufacturer code is already in use.")
        return short_code


class HsnCodeForm(forms.ModelForm):
    class Meta:
        model = HsnCode
        fields = ["code", "description", "gst_rate"]

    def clean_code(self):
        code = self.cleaned_data["code"]
        matches = HsnCode.objects.filter(code=code).exclude(pk=self.instance.pk)
        if matches.exists():
            raise forms.ValidationError("This HSN code is already in use.")
        return code

    def clean_gst_rate(self):
        rate = self.cleaned_data["gst_rate"]
        if not 0 <= rate <= 100:
            raise forms.ValidationError("GST rate must be between 0 and 100.")
        return rate


class ProductForm(forms.ModelForm):
    manufacturer = forms.ModelChoiceField(queryset=Manufacturer.unscoped_objects.none())
    hsn = forms.ModelChoiceField(queryset=HsnCode.unscoped_objects.none(), required=False)
    base_unit_label = forms.ChoiceField(
        choices=[
            ("Tablet", "Tablet"),
            ("Capsule", "Capsule"),
            ("ml", "ml"),
            ("g", "g"),
            ("Ampoule", "Ampoule"),
            ("Vial", "Vial"),
            ("Bottle", "Bottle"),
            ("Sachet", "Sachet"),
            ("Piece", "Piece"),
        ],
        label="Base unit",
    )

    class Meta:
        model = Product
        fields = [
            "name", "manufacturer", "hsn", "gst_rate", "schedule_type", "base_unit_label",
            "units_per_strip", "middle_pack_label", "strips_per_box", "outer_pack_label",
            "pack_display", "min_stock_level", "is_active",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["manufacturer"].queryset = Manufacturer.objects.order_by("name")
        self.fields["hsn"].queryset = HsnCode.objects.order_by("code")
        self.fields["gst_rate"].required = False
        self.fields["gst_rate"].help_text = (
            "Leave blank to use the selected HSN rate. The saved rate will not change if the HSN rate changes."
        )
        current_unit = self.initial.get("base_unit_label") or self.instance.base_unit_label
        choices = self.fields["base_unit_label"].choices
        if current_unit and current_unit not in {value for value, _label in choices}:
            self.fields["base_unit_label"].choices = [*choices, (current_unit, current_unit)]

    def clean_gst_rate(self):
        rate = self.cleaned_data["gst_rate"]
        if rate is not None and not 0 <= rate <= 100:
            raise forms.ValidationError("GST rate must be between 0 and 100.")
        return rate

    def clean(self):
        data = super().clean()
        if "gst_rate" in data and data["gst_rate"] is None:
            if data.get("hsn"):
                data["gst_rate"] = data["hsn"].gst_rate
            else:
                self.add_error("gst_rate", "Enter a GST rate or select an HSN code.")
        unit_fields = (
            "base_unit_label", "units_per_strip", "middle_pack_label", "strips_per_box", "outer_pack_label"
        )
        changed = [
            field for field in unit_fields
            if field in data and data[field] != getattr(self.instance, field)
        ]
        if not self.instance._state.adding and changed and Batch.objects.filter(product_id=self.instance.pk).exists():
            for field in changed:
                self.add_error(field, "Packaging units cannot be changed after batches have been created.")
        return data
