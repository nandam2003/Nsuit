def agency_snapshot(tenant):
    return {
        field: getattr(tenant, field)
        for field in ("name", "address", "phone", "gstin", "state_code", "dl_no_20b", "dl_no_21b", "pan_no")
    }


def party_snapshot(party):
    return {
        field: getattr(party, field)
        for field in (
            "name", "address", "city", "state_code", "pincode", "phone", "gstin", "dl_no_20b",
            "dl_no_21b", "medical_reg_no", "pan_no", "aadhaar_no",
        )
    }
