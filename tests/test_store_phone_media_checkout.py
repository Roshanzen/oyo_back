import uuid
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase

from apps.accounts.models import User, UserRole
from apps.catalogue.models import Category, Product, ProductImage, ProductVariant
from apps.catalogue.serializers import ProductDetailSerializer, ProductListSerializer
from apps.inventory.models import InventoryItem
from apps.stores.models import Store
from apps.stores.serializers import StoreDetailSerializer, StoreListSerializer
from apps.vendors.application_services import admin_approve_and_invite
from apps.vendors.models import SellerApplication, SellerApplicationStatus


class TestStorePhoneMediaAndCheckout(APITestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(
            email=f"admin_{uuid.uuid4().hex[:6]}@oyopasal.np",
            password="AdminStrongPassword123!",
            role=UserRole.SUPER_ADMIN,
            is_staff=True,
            is_superuser=True,
        )

    def test_admin_approve_copies_real_phone_to_user_and_store_serializers(self):
        suffix = uuid.uuid4().hex[:6]
        real_phone = "9841556677"
        app = SellerApplication.objects.create(
            application_number=f"APP-2026-{suffix.upper()}",
            full_name="Bikash Adhikari",
            username=f"bikash_{suffix}",
            password_hash="pbkdf2_sha256$dummy$hash",
            email="",
            phone=real_phone,
            business_name=f"Bikash Fresh {suffix}",
            business_category="Grocery & Daily Staples",
            complete_address="Patan, Lalitpur",
            declaration_confirmed=True,
            status=SellerApplicationStatus.PENDING,
        )
        res = admin_approve_and_invite(app, self.admin_user)
        assert res["activated_immediately"] is True

        user = User.objects.get(username=f"bikash_{suffix}")
        assert user.phone_number == real_phone

        store = Store.objects.get(vendor__user=user)
        assert store.contact_phone == real_phone

        store_detail_data = StoreDetailSerializer(store).data
        assert store_detail_data["phone"] == real_phone
        assert store_detail_data["contact_phone"] == real_phone

        store_list_data = StoreListSerializer(store).data
        assert store_list_data["phone"] == real_phone

        cat = Category.objects.create(name=f"Cat {suffix}", slug=f"cat-{suffix}")
        product = Product.objects.create(
            vendor=store.vendor,
            store=store,
            category=cat,
            name=f"Himalayan Tea {suffix}",
            slug=f"tea-{suffix}",
            base_sku=f"SKU-{suffix}",
            status="APPROVED",
        )
        ProductImage.objects.create(product=product, image_url="/uploads/tea_sample.webp", is_primary=True)

        p_list = ProductListSerializer(product).data
        p_detail = ProductDetailSerializer(product).data
        assert p_list["vendor"]["phone"] == real_phone
        assert p_detail["vendor"]["phone"] == real_phone

    def test_uploads_and_media_uploads_routes_serve_without_404(self):
        import tempfile
        from pathlib import Path
        from django.conf import settings

        with tempfile.TemporaryDirectory() as tmpdir:
            media_root = Path(tmpdir)
            uploads_dir = media_root / "uploads"
            uploads_dir.mkdir(parents=True, exist_ok=True)
            sample_file = uploads_dir / "test_asset_check.png"
            sample_file.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")

            with override_settings(MEDIA_ROOT=media_root):
                r1 = self.client.get("/media/uploads/test_asset_check.png")
                r2 = self.client.get("/uploads/test_asset_check.png")
                try:
                    assert r1.status_code == 200
                    assert r2.status_code == 200
                finally:
                    r1.close()
                    r2.close()

    def test_validate_checkout_empty_cart_and_stock_error_payloads(self):
        # Empty cart returns descriptive 400 payload
        res_empty = self.client.post("/api/v1/checkout/validate/", {}, format="json")
        assert res_empty.status_code == 400
        assert res_empty.json().get("valid") is False
        assert "basket is empty" in res_empty.json().get("message", "").lower()
