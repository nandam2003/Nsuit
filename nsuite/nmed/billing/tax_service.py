"""Line-level tax calculations for tax-exclusive sales rates."""
from dataclasses import dataclass
from decimal import Decimal

from nsuite_core.utils.money import round0, round2

ZERO = Decimal("0.00")
HUNDRED = Decimal("100")


@dataclass(frozen=True)
class SalesLineAmounts:
    gross: Decimal
    discount: Decimal
    taxable: Decimal
    gst_rate: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    total: Decimal


def calculate_sales_line(
    *,
    qty: int,
    rate: Decimal,
    discount_pct: Decimal,
    gst_rate: Decimal,
    invoice_type: str,
    seller_state: str,
    buyer_state: str,
    buyer_gstin: str,
) -> SalesLineAmounts:
    """Calculate a billed line; free quantities do not affect its monetary amounts."""
    for label, value in (("rate", rate), ("discount_pct", discount_pct), ("gst_rate", gst_rate)):
        if not isinstance(value, Decimal) or not value.is_finite():
            raise ValueError(f"{label} must be a finite Decimal.")
    if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
        raise ValueError("qty must be a positive integer.")
    if rate < 0:
        raise ValueError("rate cannot be negative.")
    if not ZERO <= discount_pct <= HUNDRED or not ZERO <= gst_rate <= HUNDRED:
        raise ValueError("Discount and GST percentages must be between 0 and 100.")
    if invoice_type not in ("TAX_INVOICE", "BILL_OF_SUPPLY"):
        raise ValueError("Invalid invoice type.")
    if invoice_type == "TAX_INVOICE" and buyer_gstin and (not seller_state or not buyer_state):
        raise ValueError("Seller and registered buyer state codes are required for tax.")

    gross = round2(rate * qty)
    discount = round2(gross * discount_pct / HUNDRED)
    taxable = gross - discount
    cgst = sgst = igst = ZERO
    applied_gst_rate = gst_rate
    if invoice_type == "BILL_OF_SUPPLY":
        applied_gst_rate = ZERO
    elif not buyer_gstin or seller_state == buyer_state:
        cgst = round2(taxable * gst_rate / Decimal("200"))
        sgst = cgst
    else:
        igst = round2(taxable * gst_rate / HUNDRED)
    return SalesLineAmounts(
        gross, discount, taxable, applied_gst_rate, cgst, sgst, igst,
        taxable + cgst + sgst + igst,
    )


def round_invoice_total(subtotal: Decimal) -> tuple[Decimal, Decimal]:
    """Return rounded net and round-off for a two-decimal subtotal."""
    if not isinstance(subtotal, Decimal) or not subtotal.is_finite():
        raise ValueError("subtotal must be a finite Decimal.")
    if subtotal != round2(subtotal):
        raise ValueError("subtotal must have at most two decimal places.")
    net = round0(subtotal)
    return net, net - subtotal


def calculate_purchase_line(
    *,
    qty: int,
    rate: Decimal,
    discount_pct: Decimal,
    gst_rate: Decimal,
    invoice_type: str,
    seller_state: str,
    buyer_state: str,
    buyer_gstin: str,
    rate_inclusive: bool,
) -> SalesLineAmounts:
    """Calculate purchase amounts while preserving a GST-inclusive quoted total."""
    if not isinstance(rate_inclusive, bool):
        raise ValueError("The inclusive-rate flag must be boolean.")
    base = calculate_sales_line(
        qty=qty, rate=rate, discount_pct=discount_pct, gst_rate=gst_rate,
        invoice_type=invoice_type, seller_state=seller_state,
        buyer_state=buyer_state, buyer_gstin=buyer_gstin,
    )
    if not rate_inclusive or invoice_type == "BILL_OF_SUPPLY":
        return base
    inclusive_total = base.gross - base.discount
    taxable = round2(inclusive_total * HUNDRED / (HUNDRED + gst_rate))
    tax = inclusive_total - taxable
    if not buyer_gstin or seller_state == buyer_state:
        cgst = round2(tax / Decimal("2"))
        sgst = tax - cgst
        igst = ZERO
    else:
        cgst = sgst = ZERO
        igst = tax
    return SalesLineAmounts(base.gross, base.discount, taxable, gst_rate, cgst, sgst, igst, inclusive_total)
