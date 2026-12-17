import io
import uuid
from decimal import Decimal
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import User, UserRole
from apps.accounts.totp import generate_totp_secret, _totp_at
from apps.catalogue.models import Category, Product, ProductVariant, ProductStatus
from apps.customers.models import CustomerProfile
from apps.messaging.models import Conversation, Message
from apps.orders.models import Order, VendorSubOrder, OrderItem, OrderStatus
from apps.settlements.models import VendorWithdrawalRequest
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus


class TestPhase5VendorPanelAndChat(APITestCase):
    """Verify Phase 5 backend: Remember Me, Forgot Password, TOTP 2FA, Pending Product Gate, Edit PATCH, Bulk CSV, Store Settings, Withdrawals/PDF Statement, CRM, Marketing, and Chat Attachments."""

    def setUp(self):
        suffix = uuid.uuid4().hex[:6]
        self.cat = Category.objects.create(name=f"Groceries {suffix}", slug=f"groc-{suffix}")
        self.vendor_password = "VendorSecretPassword123!"
        self.vendor_user = User.objects.create_user(
            email=f"seller_{suffix}@oyopasal.np",
            phone_number=f"9801{suffix[:6]}",
            first_name="Hari",
            last_name="Sharma",
            password=self.vendor_password,
            role=UserRole.VENDOR,
            is_verified=True,
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name=f"Hari Bazaar {suffix}",
            slug=f"hari-bazaar-{suffix}",
            status=VendorStatus.APPROVED,
            bank_name="Nabil Bank",
            bank_account_name="Hari Sharma",
            bank_account_number="0123456789",
            bank_branch="New Baneshwor",
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name=self.vendor.business_name,
            slug=f"hari-store-{suffix}",
            contact_phone="9801112233",
            is_active=True,
            is_verified=True,
            latitude=Decimal("27.7172"),
            longitude=Decimal("85.3240"),
        )
        self.customer_user = User.objects.create_user(
            email=f"buyer_{suffix}@oyopasal.np",
            phone_number="9841009988",
            password="CustomerPassword123!",
            role=UserRole.CUSTOMER,
        )
        CustomerProfile.objects.get_or_create(user=self.customer_user)

    def test_remember_me_forgot_password_and_totp_2fa_flow(self):
        # 1. Remember me login issues tokens cleanly
        res_login = self.client.post(
            "/api/auth/login-vendor/",
            {"identifier": self.vendor_user.email, "password": self.vendor_password, "remember_me": True},
            format="json",
        )
        assert res_login.status_code == status.HTTP_200_OK, res_login.content
        assert res_login.json().get("remember_me") is True
        assert res_login.json().get("refresh")

        # 2. Forgot password supports identifier (email)
        res_reset = self.client.post(
            "/api/auth/password-reset/",
            {"identifier": self.vendor_user.email},
            format="json",
        )
        assert res_reset.status_code == status.HTTP_200_OK
        assert res_reset.json()["success"] is True

        # 3. 2FA Setup -> Verify -> Login requires OTP -> Disable
        self.client.force_authenticate(user=self.vendor_user)
        res_setup = self.client.post("/api/auth/2fa/setup/", {}, format="json")
        assert res_setup.status_code == status.HTTP_200_OK
        secret = res_setup.json()["secret"]
        assert "otpauth://totp/" in res_setup.json()["otpauth_uri"]

        import time
        valid_code = _totp_at(secret, int(time.time() // 30))
        res_verify = self.client.post("/api/auth/2fa/verify/", {"code": valid_code}, format="json")
        assert res_verify.status_code == status.HTTP_200_OK
        assert res_verify.json()["two_factor_enabled"] is True

        self.client.force_authenticate(user=None)
        res_need_otp = self.client.post(
            "/api/auth/login-vendor/",
            {"identifier": self.vendor_user.email, "password": self.vendor_password},
            format="json",
        )
        assert res_need_otp.status_code == status.HTTP_403_FORBIDDEN
        assert res_need_otp.json()["error"]["code"] == "TWO_FACTOR_REQUIRED"

        res_with_otp = self.client.post(
            "/api/auth/login-vendor/",
            {"identifier": self.vendor_user.email, "password": self.vendor_password, "otp_code": valid_code},
            format="json",
        )
        assert res_with_otp.status_code == status.HTTP_200_OK

        self.client.force_authenticate(user=self.vendor_user)
        res_disable = self.client.post(
            "/api/auth/2fa/disable/",
            {"password": self.vendor_password},
            format="json",
        )
        assert res_disable.status_code == status.HTTP_200_OK
        self.vendor_user.refresh_from_db()
        assert self.vendor_user.two_factor_enabled is False

    def test_pending_moderation_gate_edit_patch_and_bulk_csv_import_export(self):
        self.client.force_authenticate(user=self.vendor_user)

        # Create product -> saved as SUBMITTED (Pending admin approval), NOT live in /api/v1/products/
        res_create = self.client.post(
            "/api/v1/seller/products/",
            {
                "name": "Mustang Marpha Brandy Apples",
                "category_slug": self.cat.slug,
                "brand": "Marpha Farms",
                "sku": f"MARPHA-{uuid.uuid4().hex[:5]}",
                "unit": "1kg",
                "origin": "Mustang, Nepal",
                "meta_title": "Fresh Mustang Apples",
                "meta_description": "Crisp highland apples.",
                "original_price": 320,
                "discounted_price": 280,
                "stock": 30,
                "image_url": "/uploads/apples.jpg",
            },
            format="json",
        )
        assert res_create.status_code == status.HTTP_201_CREATED, res_create.content
        prod_data = res_create.json()["product"]
        assert prod_data["status"] == ProductStatus.SUBMITTED

        res_public = self.client.get(f"/api/v1/products/{prod_data['slug']}/")
        assert res_public.status_code == status.HTTP_404_NOT_FOUND

        # Admin approves -> becomes visible
        prod_obj = Product.objects.get(id=prod_data["id"])
        prod_obj.status = ProductStatus.APPROVED
        prod_obj.save(update_fields=["status"])
        res_public_ok = self.client.get(f"/api/v1/products/{prod_data['slug']}/")
        assert res_public_ok.status_code == status.HTTP_200_OK

        # Edit via PATCH preserves product cleanly & updates origin/meta
        res_patch = self.client.patch(
            f"/api/v1/seller/products/{prod_obj.id}/",
            {"origin": "Marpha Valley, Mustang", "meta_title": "Updated Mustang SEO"},
            format="json",
        )
        assert res_patch.status_code == status.HTTP_200_OK, res_patch.content
        prod_obj.refresh_from_db()
        assert prod_obj.origin == "Marpha Valley, Mustang"

        # Bulk CSV Template, Import (creates SUBMITTED), Export
        res_tpl = self.client.get("/api/v1/seller/products/bulk/template/?format=csv")
        assert res_tpl.status_code == status.HTTP_200_OK

        csv_body = (
            "name,category_slug,brand,sku,unit,origin,regular_price,selling_price,stock,description,image_url,is_organic,meta_title,meta_description\n"
            f"Jumla Beans,{self.cat.slug},Highland,{uuid.uuid4().hex[:6]},1kg,Jumla,250,220,18,Organic rajma,/uploads/beans.jpg,true,Jumla Beans,Healthy\n"
        ).encode("utf-8")
        res_imp = self.client.post(
            "/api/v1/seller/products/bulk/import/",
            {"file": SimpleUploadedFile("products.csv", csv_body, content_type="text/csv")},
            format="multipart",
        )
        assert res_imp.status_code == status.HTTP_201_CREATED, res_imp.content
        assert res_imp.json()["created"] == 1

        res_exp = self.client.get("/api/v1/seller/products/bulk/export/?format=csv")
        assert res_exp.status_code == status.HTTP_200_OK
        assert b"Mustang Marpha Brandy Apples" in res_exp.content

    def test_store_settings_withdrawals_pdf_crm_marketing_and_chat_attachments(self):
        self.client.force_authenticate(user=self.vendor_user)

        # Store settings update
        res_store = self.client.patch(
            "/api/v1/seller/store-profile/",
            {
                "whatsapp_number": "9801112233",
                "pickup_enabled": True,
                "is_closed_for_holiday": False,
                "service_areas": ["Thamel", "Lazimpat", "Baluwatar"],
                "holiday_schedule": ["2026-10-20"],
                "latitude": "27.7155",
                "longitude": "85.3111",
                "return_policy": "7 days sealed return.",
            },
            format="json",
        )
        assert res_store.status_code == status.HTTP_200_OK, res_store.content
        st = res_store.json()["store"]
        assert st["whatsapp_number"] == "9801112233"
        assert st["pickup_enabled"] is True
        assert "Thamel" in st["service_areas"]

        # Create delivered suborder for earnings, withdrawals, PDF statement & CRM
        prod = Product.objects.create(
            vendor=self.vendor, store=self.store, category=self.cat,
            name="Ghee Jar", slug=f"ghee-{uuid.uuid4().hex[:5]}",
            base_sku=f"SKU-G-{uuid.uuid4().hex[:5]}", status=ProductStatus.APPROVED,
        )
        var = ProductVariant.objects.create(
            product=prod, sku=f"VAR-G-{uuid.uuid4().hex[:5]}",
            regular_price=Decimal("1000.00"), selling_price=Decimal("1000.00"),
            is_default=True, is_active=True,
        )
        order = Order.objects.create(
            order_number=f"ORD-{uuid.uuid4().hex[:6]}",
            customer=self.customer_user,
            status=OrderStatus.DELIVERED,
            subtotal=Decimal("1000.00"),
            grand_total=Decimal("1000.00"),
            delivery_phone="9841009988",
        )
        sub = VendorSubOrder.objects.create(
            parent_order=order,
            sub_order_number=f"SUB-{uuid.uuid4().hex[:6]}",
            vendor=self.vendor,
            store=self.store,
            status=OrderStatus.DELIVERED,
            subtotal=Decimal("1000.00"),
            commission_rate=Decimal("10.00"),
            commission_amount=Decimal("100.00"),
            vendor_net_amount=Decimal("900.00"),
        )
        OrderItem.objects.create(
            sub_order=sub, store=self.store, variant=var,
            product_name=prod.name, variant_sku=var.sku,
            image_url="https://cdn.example.com/ghee.jpg",
            unit_price=Decimal("1000.00"), quantity=1, total_price=Decimal("1000.00"),
        )

        # Balance-locked withdrawal: reject > 900, allow 500
        res_over = self.client.post("/api/v1/seller/withdrawals/", {"amount": 2000}, format="json")
        assert res_over.status_code == status.HTTP_400_BAD_REQUEST
        res_ok = self.client.post("/api/v1/seller/withdrawals/", {"amount": 500}, format="json")
        assert res_ok.status_code == status.HTTP_201_CREATED
        assert VendorWithdrawalRequest.objects.filter(vendor=self.vendor, amount=Decimal("500.00")).exists()

        # PDF Financial statement
        res_pdf = self.client.get("/api/v1/seller/statements/export/?format=pdf")
        assert res_pdf.status_code == status.HTTP_200_OK
        assert res_pdf.content.startswith(b"%PDF")

        # CRM Customer list
        res_crm = self.client.get("/api/v1/seller/customers/")
        assert res_crm.status_code == status.HTTP_200_OK
        assert res_crm.json()["count"] == 1

        # Marketing Coupon & Featured request
        res_cp = self.client.post(
            "/api/v1/seller/marketing/",
            {"action": "create_coupon", "code": f"DASHAIN{uuid.uuid4().hex[:4].upper()}", "discount_type": "PERCENTAGE", "discount_value": 15},
            format="json",
        )
        assert res_cp.status_code == status.HTTP_201_CREATED
        res_camp = self.client.post(
            "/api/v1/seller/marketing/",
            {"request_type": "FEATURED_PRODUCT", "title": "Feature Ghee Jar", "product_id": str(prod.id)},
            format="json",
        )
        assert res_camp.status_code == status.HTTP_201_CREATED

        # Chat Attachment upload (Customer & Vendor)
        conv = Conversation.objects.create(customer=self.customer_user, vendor=self.vendor, store=self.store)
        with override_settings(MEDIA_ROOT="C:/Users/acer/.gemini/antigravity/brain/fe4f44d6-2a96-4ce3-a860-a2ec7622f369/scratch/test_media"):
            self.client.force_authenticate(user=self.customer_user)
            res_msg = self.client.post(
                f"/api/v1/messaging/conversations/{conv.id}/messages/",
                {
                    "content": "Here is my receipt",
                    "file": SimpleUploadedFile("receipt.pdf", b"%PDF-1.4\n%receipt", content_type="application/pdf"),
                },
                format="multipart",
            )
            assert res_msg.status_code == status.HTTP_201_CREATED, res_msg.content
            msg_data = res_msg.json()["data"]
            assert msg_data["attachment_url"]
            assert msg_data["attachment_name"] == "receipt.pdf"
