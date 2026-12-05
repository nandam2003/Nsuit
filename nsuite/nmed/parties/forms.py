from django import forms
from nsuite_core.identity_validation import validate_identity_fields

from nmed.ledger.models import PartyLedgerEntry

from .models import Party


class PartyForm(forms.ModelForm):
    class Meta:
        model = Party
        fields = [
            "name", "party_type", "address", "city", "state_code", "pincode", "phone",
            "email", "gstin", "dl_no_20b", "dl_no_21b", "medical_reg_no", "pan_no",
            "aadhaar_no", "credit_limit", "credit_period_days", "opening_balance",
            "opening_balance_date", "is_active", "notes",
        ]
        widgets = {"opening_balance_date": forms.DateInput(attrs={"type": "date"})}

    def clean(self):
        data = super().clean()
        validate_identity_fields(self, data)
        if not self.instance._state.adding and "opening_balance" in data and "opening_balance_date" in data and (
            data.get("opening_balance") != self.instance.opening_balance
            or data.get("opening_balance_date") != self.instance.opening_balance_date
        ):
            if PartyLedgerEntry.objects.filter(party_id=self.instance.pk).exists():
                self.add_error(
                    "opening_balance", "Opening balance and date cannot be changed after ledger entries exist."
                )
        return data
