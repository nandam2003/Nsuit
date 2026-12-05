from decimal import Decimal

from django.test import SimpleTestCase

from .tax_service import calculate_purchase_line, calculate_sales_line, round_invoice_total


class SalesTaxTests(SimpleTestCase):
    def setUp(self):
        self.data = {
            "qty": 10, "rate": Decimal("50.00"), "discount_pct": Decimal("10"),
            "gst_rate": Decimal("12"), "invoice_type": "TAX_INVOICE", "seller_state": "37",
            "buyer_state": "37", "buyer_gstin": "registered",
        }

    def test_intra_state_discount_and_tax(self):
        line = calculate_sales_line(**self.data)
        self.assertEqual((line.gross, line.discount, line.taxable), (Decimal("500"), Decimal("50"), Decimal("450")))
        self.assertEqual((line.cgst, line.sgst, line.igst, line.total), (Decimal("27"), Decimal("27"), Decimal("0"), Decimal("504")))

    def test_interstate_unregistered_and_bill_of_supply(self):
        interstate = calculate_sales_line(**{**self.data, "buyer_state": "33"})
        self.assertEqual((interstate.cgst, interstate.sgst, interstate.igst), (Decimal("0"), Decimal("0"), Decimal("54")))
        local = calculate_sales_line(**{**self.data, "buyer_state": "33", "buyer_gstin": ""})
        self.assertEqual(local.cgst, Decimal("27"))
        supply = calculate_sales_line(**{**self.data, "invoice_type": "BILL_OF_SUPPLY"})
        self.assertEqual((supply.gst_rate, supply.cgst, supply.sgst, supply.igst, supply.total),
                         (Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0"), Decimal("450")))

    def test_half_up_rounding_and_invalid_values(self):
        line = calculate_sales_line(**{**self.data, "qty": 1, "rate": Decimal("1.0050"), "discount_pct": Decimal("0")})
        self.assertEqual(line.gross, Decimal("1.01"))
        self.assertEqual(round_invoice_total(Decimal("10.50")), (Decimal("11"), Decimal("0.50")))
        for changes in ({"qty": 0}, {"rate": 1.0}, {"gst_rate": Decimal("101")}, {"buyer_state": ""}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                calculate_sales_line(**{**self.data, **changes})

    def test_inclusive_purchase_preserves_quoted_total_and_tax_rounding(self):
        data = {
            **self.data, "qty": 1, "rate": Decimal("112"), "discount_pct": Decimal("0"),
            "rate_inclusive": True,
        }
        line = calculate_purchase_line(**data)
        self.assertEqual((line.taxable, line.cgst, line.sgst, line.total),
                         (Decimal("100"), Decimal("6"), Decimal("6"), Decimal("112")))
        line = calculate_purchase_line(**{**data, "rate": Decimal("0.03"), "gst_rate": Decimal("100")})
        self.assertEqual((line.taxable, line.cgst, line.sgst, line.total),
                         (Decimal("0.02"), Decimal("0.01"), Decimal("0"), Decimal("0.03")))
        line = calculate_purchase_line(**{**data, "buyer_state": "33"})
        self.assertEqual((line.taxable, line.igst, line.total), (Decimal("100"), Decimal("12"), Decimal("112")))
