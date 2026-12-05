import re


def validate_identity_fields(form, data):
    state = data.get("state_code", "")
    gstin = data.get("gstin", "").upper()
    pan = data.get("pan_no", "").upper()
    aadhaar = data.get("aadhaar_no", "")
    data["gstin"] = gstin
    data["pan_no"] = pan
    if state and not re.fullmatch(r"[0-9]{2}", state):
        form.add_error("state_code", "State code must contain two digits.")
    if gstin and not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]", gstin):
        form.add_error("gstin", "Enter a valid 15-character GSTIN format.")
    elif gstin and (not state or state != gstin[:2]):
        form.add_error("state_code", "State code must match the GSTIN.")
    if pan and not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", pan):
        form.add_error("pan_no", "Enter a valid 10-character PAN format.")
    elif pan and re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]", gstin) and pan != gstin[2:12]:
        form.add_error("pan_no", "PAN must match the GSTIN.")
    if aadhaar and not re.fullmatch(r"[0-9]{12}", aadhaar):
        form.add_error("aadhaar_no", "Aadhaar must contain 12 digits.")
