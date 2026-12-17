import uuid
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from apps.accounts.models import UserRole
from apps.cart.models import Cart, CartItem
from apps.catalogue.models import Category, Product, ProductStatus, ProductVariant
from apps.commissions.models import CommissionRule, CommissionRuleType
from apps.commissions.services import CommissionService
from apps.inventory.models import InventoryItem
from apps.orders.models import Order, OrderStatus
from apps.orders.services import CheckoutService
from apps.stores.models import Store
from apps.subscriptions.models import SubscriptionPlan, SubscriptionTier
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse

User = get_user_model()


class TestPhase6AdminAndAccounting(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin_user = User.objects.create_user(
            email=f"admin_{uuid.uuid4().hex[:6]}@oyopasal.np",
            password="AdminPass!234",
            role=UserRole.SUPER_ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        self.customer_user = User.objects.create_user(
            email=f"cust_{uuid.uuid4().hex[:6]}@oyopasal.np",
            password="CustPass!234",
            role=UserRole.CUSTOMER,
            first_name="Sita",
            last_name="Gurung",
            phone_number="9841223344",
        )
        self.vendor_user = User.objects.create_user(
            email=f"vend_{uuid.uuid4().hex[:6]}@oyopasal.np",
            password="VendPass!234",
            role=UserRole.VENDOR,
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name="Mustang Organics Hub",
            slug=f"mustang-org-{uuid.uuid4().hex[:5]}",
            status=VendorStatus.APPROVED,
            commission_rate_override=None,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name="Mustang Organics Hub",
            slug=self.vendor.slug,
            address="Jhamsikhel, Lalitpur",
            is_active=True,
            is_verified=True,
        )
        self.warehouse = Warehouse.objects.create(
            vendor=self.vendor,
            name="Main WH",
            code=f"WH-{uuid.uuid4().hex[:5].upper()}",
            city="Lalitpur",
        )
        self.cat = Category.objects.create(
            name="Dry Fruits",
            slug=f"dry-fruits-{uuid.uuid4().hex[:5]}",
            is_active=True,
        )
        self.product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.cat,
            name="Walnuts",
            slug=f"walnuts-{uuid.uuid4().hex[:5]}",
            base_sku=f"WAL-{uuid.uuid4().hex[:5].upper()}",
            status=ProductStatus.APPROVED,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku=f"VAR-WAL-{uuid.uuid4().hex[:5]}",
            regular_price=Decimal("1200.00"),
            selling_price=Decimal("1000.00"),
            cost_price=Decimal("600.00"),
            is_default=True,
            is_active=True,
        )
        InventoryItem.objects.create(
            variant=self.variant,
            warehouse=self.warehouse,
            quantity_on_hand=20,
            reorder_threshold=5,
        )

    def test_commission_hierarchy_and_checkout_integration(self):
        # Non-admin blocked
        self.client.force_authenticate(user=self.customer_user)
        assert self.client.get("/api/v1/admin/commissions/").status_code == status.HTTP_403_FORBIDDEN

        self.client.force_authenticate(user=self.admin_user)
        # Create CATEGORY rule at 14.00%
        res_cat = self.client.post(
            "/api/v1/admin/commissions/",
            {"rule_type": "CATEGORY", "category_id": str(self.cat.id), "percentage": 14.0},
            format="json",
        )
        assert res_cat.status_code == status.HTTP_201_CREATED, res_cat.content
        assert CommissionService.resolve_rate(vendor=self.vendor, category=self.cat) == Decimal("14.00")

        # Run CheckoutService -> SubOrder gets 14% commission (NPR 280 on NPR 2000)
        cart = Cart.objects.create(user=self.customer_user)
        CartItem.objects.create(cart=cart, variant=self.variant, quantity=2)
        order = CheckoutService.process_checkout(
            user=self.customer_user,
            shipping_address_data={"recipient_name": "Sita Gurung", "street": "Patan", "city": "Lalitpur"},
            payment_method="COD",
        )
        sub = order.suborders.first()
        assert sub is not None
        assert sub.commission_rate == Decimal("14.00")
        assert sub.commission_amount == Decimal("280.00")

        # Explicit VendorProfile override still takes precedence over Category rule
        self.vendor.commission_rate_override = Decimal("7.50")
        self.vendor.save()
        assert CommissionService.resolve_rate(vendor=self.vendor, category=self.cat) == Decimal("7.50")

    def test_admin_overview_products_orders_customers_and_accounting_reports(self):
        # Checkout order first for real sales + COGS (2 * 600 = 1200 COGS, 2000 sales)
        cart = Cart.objects.create(user=self.customer_user)
        CartItem.objects.create(cart=cart, variant=self.variant, quantity=2)
        order = CheckoutService.process_checkout(
            user=self.customer_user,
            shipping_address_data={"recipient_name": "Sita Gurung", "street": "Patan", "city": "Lalitpur"},
            payment_method="COD",
        )
        order.payment_status = "PAID"
        order.save(update_fields=["payment_status"])

        self.client.force_authenticate(user=self.admin_user)

        # 1. Overview KPIs
        res_ov = self.client.get("/api/v1/admin/overview/")
        assert res_ov.status_code == status.HTTP_200_OK, res_ov.content
        ov = res_ov.json()
        assert "average_order_value" in ov["kpis"]
        assert "gross_profit" in ov["kpis"]
        assert "net_profit" in ov["kpis"]
        assert "sales_growth_percentage" in ov["kpis"]
        assert ov["kpis"]["gross_profit"] > 0

        # 2. Order Detail inspection & status patch
        res_ord = self.client.get(f"/api/v1/admin/orders/{order.id}/")
        assert res_ord.status_code == status.HTTP_200_OK
        assert res_ord.json()["order"]["order_number"] == order.order_number
        assert len(res_ord.json()["order"]["suborders"]) == 1

        # 3. Admin Product CRUD + Approval + Store filter + Bulk CSV
        res_p = self.client.post(
            "/api/v1/admin/products/",
            {
                "name": "Jumla Marsi Rice",
                "category_slug": self.cat.slug,
                "store_id": str(self.store.id),
                "price": 320,
                "original_price": 380,
                "cost_price": 210,
                "stock": 30,
                "unit": "1kg",
                "is_featured": True,
                "is_best_selling": True,
                "is_new_arrival": True,
            },
            format="json",
        )
        assert res_p.status_code == status.HTTP_201_CREATED, res_p.content
        pid = res_p.json()["product"]["id"]
        assert res_p.json()["product"]["isFeatured"] is True
        assert res_p.json()["product"]["isBestSelling"] is True

        res_patch = self.client.patch(
            f"/api/v1/admin/products/{pid}/",
            {"price": 299, "cost_price": 195, "is_new_arrival": False},
            format="json",
        )
        assert res_patch.status_code == status.HTTP_200_OK
        assert res_patch.json()["product"]["price"] == 299.0

        res_list = self.client.get(f"/api/v1/admin/products/?store_id={self.store.id}")
        assert res_list.status_code == status.HTTP_200_OK
        assert res_list.json()["count"] >= 2

        # 4. Seller Summary, Subscription assignment & Customer CRM
        plan = SubscriptionPlan.objects.create(name="Pro Seller", slug=f"pro-{uuid.uuid4().hex[:5]}", tier=SubscriptionTier.PROFESSIONAL, price_monthly=Decimal("999.00"))
        res_sub = self.client.patch(f"/api/v1/admin/sellers/{self.vendor.id}/summary/", {"plan_id": str(plan.id)}, format="json")
        assert res_sub.status_code == status.HTTP_200_OK
        assert res_sub.json()["subscription"]["plan_name"] == "Pro Seller"

        res_cust = self.client.get("/api/v1/admin/customers/")
        assert res_cust.status_code == status.HTTP_200_OK
        assert res_cust.json()["count"] >= 1

        res_usr = self.client.get(f"/api/v1/admin/users/{self.customer_user.id}/")
        assert res_usr.status_code == status.HTTP_200_OK
        assert len(res_usr.json()["orders"]) == 1

        # 5. Expenses, Bank Reconciliation, Accounting Overview & CSV/PDF Exports
        res_exp = self.client.post(
            "/api/v1/admin/accounting/expenses/",
            {"title": "Server Hosting", "category": "OPERATIONAL", "amount": 50},
            format="json",
        )
        assert res_exp.status_code == status.HTTP_201_CREATED

        res_rec = self.client.post(
            "/api/v1/admin/accounting/bank-reconciliation/",
            {"bank_name": "Nabil Bank", "reference": "TXN-8891", "amount": 2000, "status": "MATCHED"},
            format="json",
        )
        assert res_rec.status_code == status.HTTP_201_CREATED

        res_acc = self.client.get("/api/v1/admin/accounting/overview/")
        assert res_acc.status_code == status.HTTP_200_OK, res_acc.content
        acc = res_acc.json()
        assert acc["kpis"]["cogs"] >= 1200.0
        assert acc["kpis"]["operational_expenses"] >= 50.0
        assert "balance_sheet" in acc and "pnl" in acc and "daily_cash_flow" in acc

        res_pdf = self.client.get("/api/v1/admin/accounting/exports/?report_type=pnl&file_format=pdf")
        assert res_pdf.status_code == status.HTTP_200_OK
        assert res_pdf.content.startswith(b"%PDF")

        res_csv = self.client.get("/api/v1/admin/accounting/exports/?report_type=balance_sheet&file_format=csv")
        assert res_csv.status_code == status.HTTP_200_OK
        assert b"Total Assets" in res_csv.content
