import base64
import json
import uuid
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import User, UserRole
from apps.cart.models import Cart, CartItem
from apps.catalogue.models import Category, Brand, Product, ProductVariant, ProductStatus
from apps.customers.models import CustomerProfile
from apps.inventory.models import InventoryItem, StockReservation
from apps.orders.models import Order, OrderStatus
from apps.payments.gateways import EsewaGateway
from apps.payments.models import Payment, PaymentStatus, FinancialLedgerEntry
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse


class TestPhase7GatewaysAndE2E(APITestCase):
    """Phase 7 verification: eSewa v2 HMAC, Khalti v2 lookup/pidx, cancel & reservation release, and E2E order lifecycle."""

    def setUp(self):
        suffix = uuid.uuid4().hex[:6]
        self.cat = Category.objects.create(name=f"Groceries {suffix}", slug=f"groc-{suffix}")
        self.brand = Brand.objects.create(name=f"OyoFresh {suffix}", slug=f"oyofresh-{suffix}")
        self.wh = Warehouse.objects.create(
            name=f"WH {suffix}",
            code=f"WH7-{suffix.upper()}",
            district="Kathmandu",
            city="Kathmandu",
            address_line="Patan Hub",
        )
        v_user = User.objects.create_user(
            email=f"vendor7_{suffix}@oyopasal.np",
            phone_number="9803334401",
            password="VendorPassword123!",
            role=UserRole.VENDOR,
        )
        self.vendor = VendorProfile.objects.create(
            user=v_user,
            business_name=f"Gateway Mart {suffix}",
            slug=f"gateway-mart-{suffix}",
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name=self.vendor.business_name,
            slug=f"store7-{suffix}",
            contact_phone="9803334401",
            is_active=True,
            is_verified=True,
            latitude=Decimal("27.7172"),
            longitude=Decimal("85.3240"),
        )
        self.product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.cat,
            brand=self.brand,
            name=f"Himalayan Coffee {suffix}",
            slug=f"himalayan-coffee-{suffix}",
            base_sku=f"SKU7-{suffix}",
            status=ProductStatus.APPROVED,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku=f"VAR7-{suffix}",
            regular_price=Decimal("1000.00"),
            selling_price=Decimal("850.00"),
            is_default=True,
            is_active=True,
        )
        self.inv = InventoryItem.objects.create(
            variant=self.variant,
            warehouse=self.wh,
            quantity_on_hand=10,
        )

        self.customer = User.objects.create_user(
            email=f"cust7_{suffix}@oyopasal.np",
            phone_number="9841223344",
            password="CustPassword123!",
            role=UserRole.CUSTOMER,
        )
        CustomerProfile.objects.get_or_create(user=self.customer)
        self.client.force_authenticate(user=self.customer)

    def _place_gateway_order(self, payment_method: str, qty: int = 2) -> dict:
        cart, _ = Cart.objects.get_or_create(user=self.customer)
        cart.items.all().delete()
        CartItem.objects.create(cart=cart, variant=self.variant, quantity=qty)

        res = self.client.post(
            "/api/v1/orders/",
            {
                "shipping_address": {
                    "recipient_name": "Sita Gurung",
                    "phone": "9841223344",
                    "street": "Jhamsikhel Road",
                    "area": "Lalitpur",
                    "city": "Lalitpur",
                    "lat": 27.678,
                    "lng": 85.310,
                },
                "delivery_phone": "9841223344",
                "delivery_option": "EXPRESS_12_MINS",
                "payment_method": payment_method,
            },
            format="json",
        )
        assert res.status_code == status.HTTP_201_CREATED, res.content
        return res.json()["data"]

    def test_esewa_v2_initiate_verify_commit_and_idempotency(self):
        order_data = self._place_gateway_order("ESEWA", qty=2)
        order = Order.objects.get(id=order_data["id"])
        self.inv.refresh_from_db()
        assert self.inv.quantity_reserved == 2
        assert self.inv.quantity_available == 8

        init_res = self.client.post(
            "/api/v1/payments/initiate/",
            {
                "order_id": str(order.id),
                "method": "ESEWA",
                "return_url": "https://oyopasal.com/payment/callback",
            },
            format="json",
        )
        assert init_res.status_code == status.HTTP_200_OK, init_res.content
        init_body = init_res.json()
        assert init_body["method"] == "ESEWA"
        assert init_body["action_url"]
        assert init_body["fields"]["product_code"] == init_body["product_code"]
        assert init_body["fields"]["signature"] == init_body["signature"]

        # Build authentic eSewa base64 ?data= callback payload
        total_amount = init_body["fields"]["total_amount"]
        tx_uuid = init_body["transaction_uuid"]
        product_code = init_body["product_code"]
        tx_code = f"ESW-{uuid.uuid4().hex[:8].upper()}"
        signed_field_names = "transaction_code,status,total_amount,transaction_uuid,product_code,signed_field_names"
        msg = (
            f"transaction_code={tx_code},status=COMPLETE,total_amount={total_amount},"
            f"transaction_uuid={tx_uuid},product_code={product_code},signed_field_names={signed_field_names}"
        )
        cb_sig = EsewaGateway()._generate_signature(msg)
        encoded_data = base64.b64encode(
            json.dumps(
                {
                    "transaction_code": tx_code,
                    "status": "COMPLETE",
                    "total_amount": total_amount,
                    "transaction_uuid": tx_uuid,
                    "product_code": product_code,
                    "signed_field_names": signed_field_names,
                    "signature": cb_sig,
                }
            ).encode("utf-8")
        ).decode("utf-8")

        verify_res = self.client.post(
            "/api/v1/payments/verify/",
            {"data": encoded_data},
            format="json",
        )
        assert verify_res.status_code == status.HTTP_200_OK, verify_res.content
        v_body = verify_res.json()
        assert v_body["success"] is True
        assert v_body["payment_status"] == PaymentStatus.SUCCESS

        order.refresh_from_db()
        self.inv.refresh_from_db()
        assert order.payment_status == "PAID"
        assert order.status == OrderStatus.CONFIRMED
        resv = StockReservation.objects.get(session_id=order.order_number)
        assert resv.is_committed is True
        assert resv.is_released is False
        assert self.inv.quantity_on_hand == 8
        assert self.inv.quantity_reserved == 0
        assert FinancialLedgerEntry.objects.filter(order=order).exists()

        # Idempotent re-verification does not crash or double-post ledger
        ledger_count = FinancialLedgerEntry.objects.filter(order=order).count()
        reverify_res = self.client.post(
            "/api/v1/payments/verify/",
            {"transaction_reference": tx_uuid},
            format="json",
        )
        assert reverify_res.status_code == status.HTTP_200_OK
        assert FinancialLedgerEntry.objects.filter(order=order).count() == ledger_count

    def test_esewa_tampered_amount_fails_and_releases_reservation(self):
        order_data = self._place_gateway_order("ESEWA", qty=3)
        order = Order.objects.get(id=order_data["id"])
        self.inv.refresh_from_db()
        assert self.inv.quantity_available == 7

        init_res = self.client.post(
            "/api/v1/payments/initiate/",
            {"order_id": str(order.id), "method": "ESEWA"},
            format="json",
        )
        tx_uuid = init_res.json()["transaction_uuid"]
        tampered_data = base64.b64encode(
            json.dumps(
                {
                    "transaction_code": "FAKE999",
                    "status": "COMPLETE",
                    "total_amount": "1.00",
                    "transaction_uuid": tx_uuid,
                    "product_code": init_res.json()["product_code"],
                    "signed_field_names": "total_amount,transaction_uuid,product_code",
                    "signature": "invalidsignature",
                }
            ).encode("utf-8")
        ).decode("utf-8")

        fail_res = self.client.post(
            "/api/v1/payments/verify/",
            {"data": tampered_data},
            format="json",
        )
        assert fail_res.status_code == status.HTTP_400_BAD_REQUEST
        assert fail_res.json()["success"] is False

        order.refresh_from_db()
        self.inv.refresh_from_db()
        resv = StockReservation.objects.get(session_id=order.order_number)
        assert order.status == OrderStatus.CANCELLED
        assert resv.is_released is True
        assert self.inv.quantity_available == 10

    def test_khalti_v2_initiate_pidx_verify_and_cancel_release(self):
        # 1. Initiate & Verify via Khalti pidx alone
        order1_data = self._place_gateway_order("KHALTI", qty=2)
        order1 = Order.objects.get(id=order1_data["id"])
        expected_paisa = int(Decimal(str(order1.grand_total)) * 100)

        mock_init_resp = MagicMock()
        mock_init_resp.status_code = 200
        mock_init_resp.json.return_value = {
            "pidx": "pidx_phase7_ok",
            "payment_url": "https://test-pay.khalti.com/?pidx=pidx_phase7_ok",
        }
        with patch("apps.payments.gateways.requests.post", return_value=mock_init_resp) as post_mock:
            init_res = self.client.post(
                "/api/v1/payments/initiate/",
                {
                    "order_id": str(order1.id),
                    "method": "KHALTI",
                    "return_url": "https://oyopasal.com/payment/callback?provider=KHALTI",
                },
                format="json",
            )
            assert init_res.status_code == status.HTTP_200_OK, init_res.content
            post_mock.assert_called_once()
        assert init_res.json()["payment_url"] == "https://test-pay.khalti.com/?pidx=pidx_phase7_ok"
        assert init_res.json()["pidx"] == "pidx_phase7_ok"

        mock_lookup_resp = MagicMock()
        mock_lookup_resp.status_code = 200
        mock_lookup_resp.json.return_value = {
            "pidx": "pidx_phase7_ok",
            "status": "Completed",
            "total_amount": expected_paisa,
            "transaction_id": "kh_tx_phase7_001",
        }
        with patch("apps.payments.gateways.requests.post", return_value=mock_lookup_resp):
            # Verify using ONLY pidx (callback redirect scenario)
            ver_res = self.client.post(
                "/api/v1/payments/verify/",
                {"pidx": "pidx_phase7_ok"},
                format="json",
            )
        assert ver_res.status_code == status.HTTP_200_OK, ver_res.content
        assert ver_res.json()["payment_status"] == PaymentStatus.SUCCESS
        order1.refresh_from_db()
        assert order1.payment_status == "PAID"

        # 2. Second order cancelled via /api/v1/payments/cancel/ releases reservations back to available stock
        self.inv.refresh_from_db()
        avail_before_second = self.inv.quantity_available
        order2_data = self._place_gateway_order("KHALTI", qty=2)
        order2 = Order.objects.get(id=order2_data["id"])
        self.inv.refresh_from_db()
        assert self.inv.quantity_available == avail_before_second - 2

        with patch("apps.payments.gateways.requests.post", return_value=mock_init_resp):
            init2 = self.client.post(
                "/api/v1/payments/initiate/",
                {"order_id": str(order2.id), "method": "KHALTI"},
                format="json",
            )
        tx_ref2 = init2.json()["transaction_reference"]

        cancel_res = self.client.post(
            "/api/v1/payments/cancel/",
            {"order_id": str(order2.id), "transaction_reference": tx_ref2, "reason": "User canceled at gateway"},
            format="json",
        )
        assert cancel_res.status_code == status.HTTP_200_OK, cancel_res.content
        assert cancel_res.json()["payment_status"] == PaymentStatus.FAILED
        assert cancel_res.json()["order_status"] == OrderStatus.CANCELLED

        self.inv.refresh_from_db()
        assert self.inv.quantity_available == avail_before_second
        assert StockReservation.objects.get(session_id=order2.order_number).is_released is True

    def test_between_new_arrivals_and_hot_deals_advertisement_admin_link(self):
        # Empty DB returns default banner for homepage_between_arrivals_deals
        pub_default = self.client.get("/api/v1/advertisements/?placement=homepage_between_arrivals_deals")
        assert pub_default.status_code == status.HTTP_200_OK, pub_default.content
        default_results = pub_default.json().get("results", [])
        assert any(ad.get("placement") == "homepage_between_arrivals_deals" for ad in default_results)

        # Admin publishes a campaign targeting homepage_between_arrivals_deals
        admin = User.objects.create_superuser(
            email="ads_admin@oyopasal.np",
            password="AdminPassword123!",
        )
        self.client.force_authenticate(user=admin)
        create_res = self.client.post(
            "/api/v1/admin/advertisements/",
            {
                "title": "Mid-Section Flash Offer",
                "subtitle": "Save 25% on Pantry Staples",
                "image_url": "/media/uploads/banner.jpg",
                "destination_url": "/search?section=top_deals",
                "placement": "homepage_between_arrivals_deals",
                "priority": 1,
            },
            format="json",
        )
        assert create_res.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED), create_res.content

        # Public storefront receives Admin campaign cleanly under placement filter
        self.client.force_authenticate(user=None)
        pub_live = self.client.get("/api/v1/advertisements/?placement=homepage_between_arrivals_deals")
        assert pub_live.status_code == status.HTTP_200_OK
        live_ads = pub_live.json().get("results", [])
        assert len(live_ads) == 1
        assert live_ads[0]["title"] == "Mid-Section Flash Offer"
        assert live_ads[0]["placement"] == "homepage_between_arrivals_deals"
