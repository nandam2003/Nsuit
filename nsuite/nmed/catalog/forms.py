from django import forms
from django.forms import BaseInlineFormSet, inlineformset_factory

from nmed.inventory.models import Batch

from .models import HsnCode, Manufacturer, Product, ProductComponent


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

    def clean_short_code(self):
        code = (self.cleaned_data.get("short_code") or "").strip().upper()
        if code:
            matches = Product.objects.filter(short_code__iexact=code)
            if self.instance.pk:
                matches = matches.exclude(pk=self.instance.pk)
            if matches.exists():
                raise forms.ValidationError(f"Short code '{code}' is already assigned to another product.")
        return code

    def clean_gst_rate(self):
        rate = self.cleaned_data["gst_rate"]
        if not 0 <= rate <= 100:
            raise forms.ValidationError("GST rate must be between 0 and 100.")
        return rate


class ProductForm(forms.ModelForm):
    manufacturer = forms.ModelChoiceField(queryset=Manufacturer.unscoped_objects.none())
    hsn = forms.ModelChoiceField(queryset=HsnCode.unscoped_objects.none(), required=False)

    class Meta:
        model = Product
        fields = [
            "name",
            "short_code",
            "manufacturer",
            "hsn",
            "gst_rate",
            "schedule_type",
            "unit_label",
            "pack_display",
            "is_composite",
            "min_stock_level",
            "is_active",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["short_code"].required = False
        self.fields["short_code"].widget.attrs.update({
            "placeholder": "e.g., PCM, DOLO650, AMOX",
            "style": "text-transform:uppercase",
            "autocomplete": "off",
        })
        self.fields["manufacturer"].queryset = Manufacturer.objects.order_by("name")
        self.fields["hsn"].queryset = HsnCode.objects.order_by("code")
        self.fields["gst_rate"].required = False
        self.fields["gst_rate"].help_text = (
            "Leave blank to use the selected HSN rate. The saved rate will not change if the HSN rate changes."
        )
        self.fields["unit_label"].required = False
        self.fields["unit_label"].widget.attrs["placeholder"] = "e.g., Strip, Tablet, Bottle, Box"

    def clean_short_code(self):
        code = (self.cleaned_data.get("short_code") or "").strip().upper()
        if code:
            matches = Product.objects.filter(short_code__iexact=code)
            if self.instance.pk:
                matches = matches.exclude(pk=self.instance.pk)
            if matches.exists():
                raise forms.ValidationError(f"Short code '{code}' is already assigned to another product.")
        return code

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

        is_composite = data.get("is_composite")
        if not self.instance._state.adding and is_composite != self.instance.is_composite:
            if is_composite and Batch.objects.filter(product_id=self.instance.pk).exists():
                self.add_error(
                    "is_composite",
                    "Cannot convert to a composite item because batches already exist for this product.",
                )
            if is_composite and ProductComponent.objects.filter(component_id=self.instance.pk).exists():
                self.add_error(
                    "is_composite",
                    "Cannot convert to a composite item because this product is used as a component in another item.",
                )
        return data


class ProductComponentForm(forms.ModelForm):
    component = forms.ModelChoiceField(queryset=Product.unscoped_objects.none(), label="Component item")

    class Meta:
        model = ProductComponent
        fields = ["component", "quantity"]

    def __init__(self, *args, parent_product=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Product.objects.filter(is_active=True, is_composite=False).select_related("manufacturer").order_by("name")
        if parent_product and parent_product.pk:
            qs = qs.exclude(pk=parent_product.pk)
        self.fields["component"].queryset = qs


class BaseProductComponentFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        seen = set()
        active_count = 0
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            component = form.cleaned_data.get("component")
            if component is None:
                continue
            if component.is_composite:
                raise forms.ValidationError("A composite item cannot contain another composite item.")
            if component.pk in seen:
                raise forms.ValidationError(f"Duplicate component: {component.name}.")
            seen.add(component.pk)
            active_count += 1
        if self.instance and self.instance.is_composite and active_count == 0:
            raise forms.ValidationError("A composite item must have at least one component.")


ProductComponentFormSet = inlineformset_factory(
    Product,
    ProductComponent,
    fk_name="parent",
    form=ProductComponentForm,
    formset=BaseProductComponentFormSet,
    extra=0,
    can_delete=True,
    min_num=0,
)

