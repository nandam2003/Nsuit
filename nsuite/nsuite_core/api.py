from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from nmed.billing.models import SalesInvoice, SalesItem, SalesReturn, SalesReturnItem
from nmed.billing.return_service import ReturnLine, post_sales_return
from nmed.billing.services import SalesLine, post_sale
from nmed.catalog.models import Product
from nmed.inventory.models import Batch
from nmed.ledger.models import PaymentAllocation, PaymentVoucher, PurchasePaymentAllocation
from nmed.ledger.services import InvoiceAllocation, post_voucher
from nmed.parties.models import Party
from nmed.purchasing.models import PurchaseInvoice, PurchaseItem, PurchaseReturn, PurchaseReturnItem
from nmed.purchasing.return_service import PurchaseReturnLine, post_purchase_return
from nmed.purchasing.services import PurchaseLine, receive_purchase
from rest_framework import generics, permissions, serializers, status
from rest_framework.response import Response


class TenantReadOrBillingWrite(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or not user.tenant_id:
            return False
        return request.method in permissions.SAFE_METHODS or user.is_superuser or user.can_post_invoices


class TenantAccountantOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated and user.tenant_id
            and (user.is_superuser or user.can_manage_payments)
        )


class PartySerializer(serializers.ModelSerializer):
    class Meta:
        model = Party
        fields = ["id", "name", "party_type", "state_code", "gstin"]


class ProductComponentSerializer(serializers.Serializer):
    component_id = serializers.UUIDField(read_only=True)
    component_name = serializers.CharField(source="component.name", read_only=True)
    quantity = serializers.IntegerField(read_only=True)


class ProductSerializer(serializers.ModelSerializer):
    manufacturer_code = serializers.CharField(source="manufacturer.short_code", read_only=True)
    components = ProductComponentSerializer(many=True, read_only=True)

    class Meta:
        model = Product
        fields = [
            "id", "name", "short_code", "manufacturer_code", "gst_rate", "unit_label", "pack_display",
            "is_composite", "components",
        ]


class BatchSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product.name", read_only=True)
    expiry_status = serializers.CharField(read_only=True)

    class Meta:
        model = Batch
        fields = [
            "id", "product_id", "product_name", "batch_number", "expiry_date", "expiry_status",
            "mrp", "sale_rate", "current_qty",
        ]


class SalesItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = SalesItem
        fields = [
            "id", "product_id", "product_name", "mfr_code", "hsn_code", "pack_display", "unit_label",
            "batch_number", "expiry_date", "mrp", "qty", "free_qty", "rate", "discount_pct",
            "taxable_value", "gst_rate", "cgst_amount", "sgst_amount", "igst_amount", "line_total",
        ]


class SalesOutputSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source="customer_snapshot.name", read_only=True)
    items = SalesItemSerializer(many=True, read_only=True)

    class Meta:
        model = SalesInvoice
        fields = [
            "id", "bill_number", "bill_date", "invoice_type", "payment_mode", "status",
            "customer_name", "gross_amount", "total_discount", "taxable_amount", "cgst_amount",
            "sgst_amount", "igst_amount", "freight_amount", "adjustment_amount", "round_off",
            "net_amount", "total_items", "total_units", "items",
        ]


class PurchaseItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = PurchaseItem
        fields = [
            "id", "product_name", "mfr_code", "hsn_code", "pack_display", "unit_label", "batch_number",
            "expiry_date", "mrp", "qty", "free_qty", "purchase_rate", "discount_pct", "taxable_value",
            "gst_rate", "cgst_amount", "sgst_amount", "igst_amount", "line_total",
        ]


class PurchaseOutputSerializer(serializers.ModelSerializer):
    supplier_name = serializers.SerializerMethodField()
    items = PurchaseItemSerializer(many=True, read_only=True)

    def get_supplier_name(self, invoice) -> str:
        return invoice.supplier_snapshot.get("name", "Historical supplier details unavailable")

    class Meta:
        model = PurchaseInvoice
        fields = [
            "id", "bill_number", "bill_date", "supplier_name", "supplier_invoice_no",
            "supplier_invoice_date", "invoice_type", "payment_mode", "purchase_rate_inclusive",
            "status", "gross_amount", "total_discount", "taxable_amount", "cgst_amount",
            "sgst_amount", "igst_amount", "freight_amount", "adjustment_amount", "round_off", "net_amount", "items",
        ]


class SalesReturnItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = SalesReturnItem
        fields = [
            "id", "original_item_id", "product_name", "batch_number", "qty_returned", "free_qty_returned",
            "unit_label", "quarantine_on_return", "taxable_value", "gst_rate", "cgst_amount",
            "sgst_amount", "igst_amount", "line_total",
        ]


class SalesReturnOutputSerializer(serializers.ModelSerializer):
    items = SalesReturnItemSerializer(many=True, read_only=True)

    class Meta:
        model = SalesReturn
        fields = [
            "id", "original_invoice_id", "credit_note_number", "credit_note_date", "status",
            "taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "net_amount", "items",
        ]


class PurchaseReturnItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = PurchaseReturnItem
        fields = [
            "id", "original_item_id", "product_name", "batch_number", "qty", "free_qty",
            "unit_label", "taxable_value", "gst_rate", "cgst_amount", "sgst_amount", "igst_amount",
            "line_total",
        ]


class PurchaseReturnOutputSerializer(serializers.ModelSerializer):
    items = PurchaseReturnItemSerializer(many=True, read_only=True)

    class Meta:
        model = PurchaseReturn
        fields = [
            "id", "original_invoice_id", "debit_note_number", "debit_note_date", "status",
            "taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "net_amount", "items",
        ]


class PaymentAllocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentAllocation
        fields = ["invoice_id", "amount"]


class PurchasePaymentAllocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = PurchasePaymentAllocation
        fields = ["invoice_id", "amount"]


class VoucherOutputSerializer(serializers.ModelSerializer):
    party_name = serializers.CharField(source="party.name", read_only=True)
    allocations = PaymentAllocationSerializer(many=True, read_only=True)
    purchase_allocations = PurchasePaymentAllocationSerializer(many=True, read_only=True)

    class Meta:
        model = PaymentVoucher
        fields = [
            "id", "voucher_number", "voucher_type", "voucher_date", "party_name", "amount",
            "payment_mode", "reference_no", "allocations", "purchase_allocations",
        ]


class SalesLineInputSerializer(serializers.Serializer):
    product_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    batch_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    quantity = serializers.IntegerField(min_value=1)
    free_quantity = serializers.IntegerField(min_value=0, default=0)
    rate = serializers.DecimalField(max_digits=10, decimal_places=4, min_value=Decimal("0"))
    discount_pct = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"), default=Decimal("0")
    )


class SalesInputSerializer(serializers.Serializer):
    submission_key = serializers.UUIDField()
    customer_id = serializers.UUIDField()
    bill_date = serializers.DateField()
    invoice_type = serializers.ChoiceField(choices=SalesInvoice.InvoiceType.choices)
    payment_mode = serializers.ChoiceField(choices=SalesInvoice.PaymentMode.choices)
    bill_discount_pct = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"), default=Decimal("0")
    )
    freight = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"), default=Decimal("0"))
    adjustment = serializers.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    message = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    lines = SalesLineInputSerializer(many=True, allow_empty=False, max_length=100)


class PurchaseLineInputSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    batch_number = serializers.CharField(max_length=50)
    expiry_date = serializers.DateField()
    mrp = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))
    quantity = serializers.IntegerField(min_value=1)
    free_quantity = serializers.IntegerField(min_value=0, default=0)
    rate = serializers.DecimalField(max_digits=10, decimal_places=4, min_value=Decimal("0"))
    sale_rate = serializers.DecimalField(max_digits=10, decimal_places=4, min_value=Decimal("0"))
    discount_pct = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"), default=Decimal("0")
    )
    gst_rate = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100")
    )


class PurchaseInputSerializer(serializers.Serializer):
    supplier_id = serializers.UUIDField()
    bill_date = serializers.DateField()
    supplier_invoice_no = serializers.CharField(max_length=50)
    supplier_invoice_date = serializers.DateField()
    invoice_type = serializers.ChoiceField(choices=PurchaseInvoice.InvoiceType.choices)
    payment_mode = serializers.ChoiceField(choices=PurchaseInvoice.PaymentMode.choices)
    rate_inclusive = serializers.BooleanField(default=False)
    freight = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"), default=Decimal("0"))
    adjustment = serializers.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    lines = PurchaseLineInputSerializer(many=True, allow_empty=False, max_length=100)


class ReturnLineInputSerializer(serializers.Serializer):
    original_item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=0)
    free_quantity = serializers.IntegerField(min_value=0, default=0)
    quarantine = serializers.BooleanField(default=True)


class SalesReturnInputSerializer(serializers.Serializer):
    submission_key = serializers.UUIDField()
    invoice_id = serializers.UUIDField()
    return_date = serializers.DateField()
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    lines = ReturnLineInputSerializer(many=True, allow_empty=False, max_length=100)


class PurchaseReturnLineInputSerializer(serializers.Serializer):
    original_item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=0)
    free_quantity = serializers.IntegerField(min_value=0, default=0)


class PurchaseReturnInputSerializer(serializers.Serializer):
    submission_key = serializers.UUIDField()
    invoice_id = serializers.UUIDField()
    return_date = serializers.DateField()
    reason = serializers.ChoiceField(choices=PurchaseReturn.ReturnReason.choices)
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    lines = PurchaseReturnLineInputSerializer(many=True, allow_empty=False, max_length=100)


class AllocationInputSerializer(serializers.Serializer):
    invoice_id = serializers.UUIDField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))


class VoucherInputSerializer(serializers.Serializer):
    submission_key = serializers.UUIDField()
    party_id = serializers.UUIDField()
    voucher_type = serializers.ChoiceField(choices=PaymentVoucher.VoucherType.choices)
    voucher_date = serializers.DateField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    payment_mode = serializers.ChoiceField(choices=PaymentVoucher.PaymentMode.choices)
    reference_no = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    bank_name = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    narration = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    allocations = AllocationInputSerializer(many=True, required=False, max_length=100, default=list)
    purchase_allocations = AllocationInputSerializer(many=True, required=False, max_length=100, default=list)


class PartyListAPI(generics.ListAPIView):
    serializer_class = PartySerializer
    permission_classes = [TenantReadOrBillingWrite]

    def get_queryset(self):
        return Party.objects.filter(is_active=True).order_by("name", "pk")


class ProductListAPI(generics.ListAPIView):
    serializer_class = ProductSerializer
    permission_classes = [TenantReadOrBillingWrite]

    def get_queryset(self):
        return Product.objects.filter(
            is_active=True, manufacturer__tenant_id=self.request.user.tenant_id
        ).select_related("manufacturer").prefetch_related("components__component").order_by("name", "pk")


class BatchListAPI(generics.ListAPIView):
    serializer_class = BatchSerializer
    permission_classes = [TenantReadOrBillingWrite]

    def get_queryset(self):
        return Batch.objects.filter(
            current_qty__gt=0, quarantine=False, expiry_date__gte=timezone.localdate(),
            product__is_active=True, product__tenant_id=self.request.user.tenant_id,
        ).select_related("tenant", "product").order_by("expiry_date", "product__name", "pk")


class SalesListCreateAPI(generics.ListCreateAPIView):
    permission_classes = [TenantReadOrBillingWrite]

    def get_queryset(self):
        return SalesInvoice.objects.prefetch_related("items").order_by("-bill_date", "-created_at")

    def get_serializer_class(self):
        return SalesInputSerializer if self.request.method == "POST" else SalesOutputSerializer

    @extend_schema(request=SalesInputSerializer, responses={201: SalesOutputSerializer})
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data["lines"] = [SalesLine(**item) for item in data["lines"]]
        try:
            invoice = post_sale(**data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages) from exc
        return Response(SalesOutputSerializer(invoice).data, status=status.HTTP_201_CREATED)


class PurchaseListCreateAPI(generics.ListCreateAPIView):
    permission_classes = [TenantReadOrBillingWrite]

    def get_queryset(self):
        return PurchaseInvoice.objects.filter(
            supplier__tenant_id=self.request.user.tenant_id
        ).select_related("supplier").prefetch_related("items").order_by("-bill_date", "-created_at")

    def get_serializer_class(self):
        return PurchaseInputSerializer if self.request.method == "POST" else PurchaseOutputSerializer

    @extend_schema(request=PurchaseInputSerializer, responses={201: PurchaseOutputSerializer})
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data["lines"] = [PurchaseLine(**item) for item in data["lines"]]
        try:
            invoice = receive_purchase(**data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages) from exc
        return Response(PurchaseOutputSerializer(invoice).data, status=status.HTTP_201_CREATED)


class SalesDetailAPI(generics.RetrieveAPIView):
    serializer_class = SalesOutputSerializer
    permission_classes = [TenantReadOrBillingWrite]

    def get_queryset(self):
        return SalesInvoice.objects.prefetch_related("items")


class PurchaseDetailAPI(generics.RetrieveAPIView):
    serializer_class = PurchaseOutputSerializer
    permission_classes = [TenantReadOrBillingWrite]

    def get_queryset(self):
        return PurchaseInvoice.objects.filter(supplier__tenant_id=self.request.user.tenant_id).select_related(
            "supplier"
        ).prefetch_related("items")


class SalesReturnListCreateAPI(generics.ListCreateAPIView):
    permission_classes = [TenantReadOrBillingWrite]

    def get_queryset(self):
        return SalesReturn.objects.prefetch_related("items").order_by("-credit_note_date", "-created_at")

    def get_serializer_class(self):
        return SalesReturnInputSerializer if self.request.method == "POST" else SalesReturnOutputSerializer

    @extend_schema(request=SalesReturnInputSerializer, responses={201: SalesReturnOutputSerializer})
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data["lines"] = [ReturnLine(**item) for item in data["lines"]]
        try:
            note = post_sales_return(**data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages) from exc
        return Response(SalesReturnOutputSerializer(note).data, status=status.HTTP_201_CREATED)


class PurchaseReturnListCreateAPI(generics.ListCreateAPIView):
    permission_classes = [TenantReadOrBillingWrite]

    def get_queryset(self):
        return PurchaseReturn.objects.prefetch_related("items").order_by("-debit_note_date", "-created_at")

    def get_serializer_class(self):
        return PurchaseReturnInputSerializer if self.request.method == "POST" else PurchaseReturnOutputSerializer

    @extend_schema(request=PurchaseReturnInputSerializer, responses={201: PurchaseReturnOutputSerializer})
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data["lines"] = [PurchaseReturnLine(**item) for item in data["lines"]]
        try:
            note = post_purchase_return(**data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages) from exc
        return Response(PurchaseReturnOutputSerializer(note).data, status=status.HTTP_201_CREATED)


class VoucherListCreateAPI(generics.ListCreateAPIView):
    permission_classes = [TenantAccountantOnly]

    def get_queryset(self):
        return PaymentVoucher.objects.filter(party__tenant_id=self.request.user.tenant_id).select_related(
            "party"
        ).prefetch_related("allocations", "purchase_allocations").order_by("-voucher_date", "-created_at")

    def get_serializer_class(self):
        return VoucherInputSerializer if self.request.method == "POST" else VoucherOutputSerializer

    @extend_schema(request=VoucherInputSerializer, responses={201: VoucherOutputSerializer})
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data["allocations"] = tuple(InvoiceAllocation(**item) for item in data["allocations"])
        data["purchase_allocations"] = tuple(InvoiceAllocation(**item) for item in data["purchase_allocations"])
        try:
            voucher = post_voucher(**data)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages) from exc
        return Response(VoucherOutputSerializer(voucher).data, status=status.HTTP_201_CREATED)
