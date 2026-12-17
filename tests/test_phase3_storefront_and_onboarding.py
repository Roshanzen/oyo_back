import uuid
from decimal import Decimal
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase
from apps.accounts.models import User, UserRole
from apps.catalogue.models import Category, Brand, Product, ProductStatus, ProductVariant
from apps.vendors.models import (
    VendorProfile,
    VendorStatus,
    SellerApplication,
    SellerApplicationStatus,
)
from apps.stores.models import Store


class TestPhase3StorefrontAndOnboarding(APITestCase):
    """Phase 3 verification for 3-level Mega-Menu categories, Brand counts, email-only seller onboarding, Store geo coords, and document uploads."""

    def setUp(self):
        self.admin_user = User.objects.create_user(
            email=f"admin_{uuid.uuid4().hex[:6]}@oyopasal.np",
            password="AdminStrongPassword123!",
            role=UserRole.SUPER_ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        self.vendor_user = User.objects.create_user(
            email=f"vendor_{uuid.uuid4().hex[:6]}@oyopasal.np",
            password="VendorPassword123!",
            role=UserRole.VENDOR,
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name="Phase3 Active Mart",
            slug=f"phase3-mart-{uuid.uuid4().hex[:6]}",
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name="Phase3 Active Store",
            slug=f"phase3-store-{uuid.uuid4().hex[:6]}",
            contact_phone="+9779801112233",
            is_active=True,
            is_verified=True,
            latitude=Decimal("27.7172"),
            longitude=Decimal("85.3240"),
        )

    def test_3_level_category_hierarchy_and_brand_product_count(self):
        root = Category.objects.create(name="Groceries Root", slug=f"groceries-root-{uuid.uuid4().hex[:4]}", is_active=True)
        sub = Category.objects.create(name="Grains & Pulses", slug=f"grains-pulses-{uuid.uuid4().hex[:4]}", parent=root, is_active=True)
        leaf = Category.objects.create(name="Basmati Rice", slug=f"basmati-rice-{uuid.uuid4().hex[:4]}", parent=sub, is_active=True)

        brand = Brand.objects.create(name="Himalayan Harvest", slug=f"himalayan-harvest-{uuid.uuid4().hex[:4]}")
        product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=leaf,
            brand=brand,
            name="Premium Long Basmati",
            slug=f"premium-basmati-{uuid.uuid4().hex[:6]}",
            base_sku=f"SKU-BAS-{uuid.uuid4().hex[:6]}",
            status=ProductStatus.APPROVED,
        )
        ProductVariant.objects.create(
            product=product,
            sku=f"VAR-BAS-{uuid.uuid4().hex[:6]}",
            regular_price=Decimal("500.00"),
            selling_price=Decimal("450.00"),
            is_default=True,
            is_active=True,
        )

        # Verify 3-level nested categories in public list
        res_cats = self.client.get("/api/v1/categories/?parent=null")
        assert res_cats.status_code == 200, res_cats.content
        cats = res_cats.json() if isinstance(res_cats.json(), list) else res_cats.json().get("results", [])
        matched_root = next((c for c in cats if c["slug"] == root.slug), None)
        assert matched_root is not None
        assert len(matched_root.get("subcategories", [])) == 1
        assert matched_root["subcategories"][0]["slug"] == sub.slug
        assert len(matched_root["subcategories"][0].get("subcategories", [])) == 1
        assert matched_root["subcategories"][0]["subcategories"][0]["slug"] == leaf.slug

        # Verify Brand list includes product_count >= 1
        res_brands = self.client.get("/api/v1/brands/")
        assert res_brands.status_code == 200, res_brands.content
        brands = res_brands.json() if isinstance(res_brands.json(), list) else res_brands.json().get("results", [])
        matched_brand = next((b for b in brands if b["slug"] == brand.slug), None)
        assert matched_brand is not None
        assert matched_brand["product_count"] >= 1

    def test_email_based_seller_application_with_coords_and_immediate_login(self):
        suffix = uuid.uuid4().hex[:6]
        owner_email = f"owner_{suffix}@oyopasal.np"
        password = "SellerSecret2026!"

        res_apply = self.client.post(
            "/api/v1/seller/applications/apply/",
            {
                "full_name": "Sita Adhikari",
                "email": owner_email,
                "password": password,
                "confirm_password": password,
                "phone": "+9779802223344",
                "business_name": f"Baneshwor Fresh {suffix}",
                "business_category": "Grocery & Daily Staples",
                "province": "Bagmati Province",
                "district": "Kathmandu",
                "municipality": "Kathmandu Metropolitan",
                "complete_address": "New Baneshwor, Kathmandu",
                "latitude": "27.6915000",
                "longitude": "85.3420000",
                "declaration_confirmed": True,
            },
            format="json",
        )
        assert res_apply.status_code == 201, res_apply.content
        app_num = res_apply.json()["application_number"]
        app_obj = SellerApplication.objects.get(application_number=app_num)
        app_id = app_obj.id
        assert app_obj.email == owner_email
        assert app_obj.latitude is not None and abs(float(app_obj.latitude) - 27.6915) < 0.001
        assert app_obj.longitude is not None and abs(float(app_obj.longitude) - 85.3420) < 0.001

        # Admin approves -> activates Store with saved GPS coordinates
        self.client.force_authenticate(user=self.admin_user)
        res_approve = self.client.post(f"/api/v1/seller/admin/applications/{app_id}/approve/", {}, format="json")
        assert res_approve.status_code == 200, res_approve.content
        assert res_approve.json()["status"] == SellerApplicationStatus.ACTIVE

        seller_user = User.objects.get(email=owner_email)
        store = Store.objects.get(vendor__user=seller_user)
        assert abs(float(store.latitude) - 27.6915) < 0.001
        assert abs(float(store.longitude) - 85.3420) < 0.001

        # Seller logs into /seller using email + password
        self.client.force_authenticate(user=None)
        res_login = self.client.post(
            "/api/auth/login-vendor/",
            {"identifier": owner_email, "password": password},
            format="json",
        )
        assert res_login.status_code == 200, res_login.content
        assert res_login.json().get("access")

    @override_settings(MEDIA_ROOT="C:/Users/acer/.gemini/antigravity/brain/fe4f44d6-2a96-4ce3-a860-a2ec7622f369/scratch/test_media")
    def test_public_onboarding_document_upload_accepts_pdf_and_images_rejects_exe(self):
        pdf_file = SimpleUploadedFile("pan_cert.pdf", b"%PDF-1.4\n%test", content_type="application/pdf")
        res_pdf = self.client.post(
            "/api/v1/seller/applications/upload-document/",
            {"file": pdf_file, "folder": "seller_application"},
            format="multipart",
        )
        assert res_pdf.status_code == 201, res_pdf.content
        assert res_pdf.json()["asset"]["url"]

        docx_file = SimpleUploadedFile(
            "company_reg.docx",
            b"PK\x03\x04dummy-docx-content",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        res_doc = self.client.post(
            "/api/v1/seller/applications/upload-document/",
            {"file": docx_file, "folder": "seller_application"},
            format="multipart",
        )
        assert res_doc.status_code == 201, res_doc.content
        assert res_doc.json()["asset"]["url"]

        bad_file = SimpleUploadedFile("malware.exe", b"MZ...", content_type="application/x-msdownload")
        res_bad = self.client.post(
            "/api/v1/seller/applications/upload-document/",
            {"file": bad_file},
            format="multipart",
        )
        assert res_bad.status_code == 400

    def test_public_settings_defaults_match_phase3_contact(self):
        res = self.client.get("/api/v1/settings/public/")
        assert res.status_code == 200, res.content
        support = res.json()["store_support"]
        assert support["email"] == "support@oyopasal.com"
        assert support["phone"] == "9843118830"
        assert support["tagline"] == "Delivered in Minutes"
