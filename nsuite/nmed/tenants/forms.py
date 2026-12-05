from django import forms
from nsuite_core.identity_validation import validate_identity_fields

from .models import Tenant


class TenantProfileForm(forms.ModelForm):
    class Meta:
        model = Tenant
        fields = [
            "name", "address", "phone", "email", "website", "gstin", "state_code",
            "dl_no_20b", "dl_no_21b", "pan_no", "default_invoice_type", "invoice_prefix",
            "purchase_prefix", "credit_note_prefix", "debit_note_prefix",
            "short_expiry_days", "critical_expiry_days", "bank_name", "bank_account_no",
            "bank_ifsc", "bank_branch", "footer_message",
        ]

    def clean(self):
        data = super().clean()
        validate_identity_fields(self, data)
        short = data.get("short_expiry_days")
        critical = data.get("critical_expiry_days")
        if short is not None and critical is not None and critical > short:
            self.add_error("critical_expiry_days", "Critical threshold cannot exceed short expiry threshold.")
        return data
