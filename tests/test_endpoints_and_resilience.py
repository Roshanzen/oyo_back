from decimal import Decimal
import os
import subprocess
import sys
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from apps.cart.models import Cart, CartItem
from apps.catalogue.models import Brand, Category, Product, ProductStatus, ProductVariant
from apps.customers.models import WishlistItem
from apps.inventory.models import InventoryItem
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse

User = get_user_model()


class CoreEndpointsAndResilienceTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.customer = User.objects.create_user(
            email="cust_resilience@oyopasal.com",
            password="Password123!",
            role="CUSTOMER",
            first_name="Sita",
            last_name="Thapa",
        )
        self.vendor_user = User.objects.create_user(
            email="vendor_resilience@oyopasal.com",
            password="Password123!",
            role="VENDOR_OWNER",
            first_name="Ram",
            last_name="Shrestha",
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name="Resilience Mart",
            slug="resilience-mart",
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name="Resilience Mart",
            slug="resilience-mart-store",
            is_active=True,
            is_verified=True,
            latitude=Decimal("27.7172"),
            longitude=Decimal("85.3240"),
        )
        self.category = Category.objects.create(
            name="Resilience Groceries",
            slug="resilience-groceries",
            is_active=True,
            is_edible=True,
            category_group="fresh_food",
        )
        self.brand = Brand.objects.create(
            name="Resilience Brand",
            slug="resilience-brand",
            is_active=True,
        )
        self.product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.category,
            brand=self.brand,
            name="Organic Apple",
            slug="organic-apple",
            base_sku="RES-APP-1",
            status=ProductStatus.APPROVED,
            show_in_nearby=True,
            is_trending=True,
            is_new_arrival=True,
            is_hot_deal=True,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku="RES-APP-1-STD",
            regular_price=Decimal("250.00"),
            selling_price=Decimal("200.00"),
            is_default=True,
            is_active=True,
        )
        self.warehouse = Warehouse.objects.create(
            vendor=self.vendor,
            name="Resilience Warehouse",
            code="RES-WH-1",
            district="Kathmandu",
            city="Kathmandu",
            address_line="Thamel",
            is_active=True,
        )
        InventoryItem.objects.create(
            warehouse=self.warehouse,
            variant=self.variant,
            quantity_on_hand=20,
            quantity_reserved=0,
        )

    def test_all_15_core_endpoints_return_expected_non_500_responses(self):
        public_endpoints = [
            "/api/v1/categories/",
            "/api/v1/products/",
            "/api/v1/products/?page_size=50&ordering=popularity",
            "/api/v1/vendors/",
            "/api/v1/account/addresses/",
            "/api/v1/cart/",
            "/api/v1/wishlist/",
            "/api/v1/advertisements/",
            "/api/v1/brands/",
            "/api/v1/hero-banners/",
            "/api/v1/promotions/",
            "/api/v1/notifications/",
        ]
        for ep in public_endpoints:
            res = self.client.get(ep)
            self.assertEqual(res.status_code, status.HTTP_200_OK, f"Public GET {ep} failed with {res.status_code}")

        # Auth endpoints
        for ep in ["/api/v1/auth/me/", "/api/v1/auth/user/", "/api/v1/seller/store/", "/api/v1/messaging/unread-count/"]:
            self.assertEqual(self.client.get(ep).status_code, status.HTTP_401_UNAUTHORIZED)

        # Authenticated customer
        self.client.force_authenticate(user=self.customer)
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get("/api/v1/auth/user/").status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get("/api/v1/messaging/unread-count/").status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.get("/api/v1/seller/store/").status_code, status.HTTP_403_FORBIDDEN)

        # Authenticated vendor
        self.client.force_authenticate(user=self.vendor_user)
        self.assertEqual(self.client.get("/api/v1/seller/store/").status_code, status.HTTP_200_OK)

    def test_wishlist_and_cart_remain_200_when_product_is_soft_deleted(self):
        cart = Cart.objects.create(user=self.customer)
        CartItem.objects.create(cart=cart, variant=self.variant, quantity=1)
        WishlistItem.objects.create(user=self.customer, product=self.product)

        # Soft-delete the product
        self.product.delete()

        self.client.force_authenticate(user=self.customer)
        cart_res = self.client.get("/api/v1/cart/")
        self.assertEqual(cart_res.status_code, status.HTTP_200_OK)
        self.assertEqual(cart_res.json().get("items"), [])

        wish_res = self.client.get("/api/v1/wishlist/")
        self.assertEqual(wish_res.status_code, status.HTTP_200_OK)
        self.assertEqual(wish_res.json().get("results"), [])

    def test_production_settings_accepts_49_char_key_and_rejects_placeholder_key(self):
        backend_dir = Path(__file__).resolve().parent.parent
        env_ok = dict(os.environ)
        env_ok["SECRET_KEY"] = "x" * 49
        env_ok["DB_PASSWORD"] = "StrongTestPass123!"
        env_ok["DJANGO_SETTINGS_MODULE"] = "config.settings.production"
        proc_ok = subprocess.run(
            [sys.executable, "-c", "import config.settings.production; print('PROD_OK')"],
            cwd=str(backend_dir),
            env=env_ok,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        self.assertIn("PROD_OK", proc_ok.stdout)

        env_bad = dict(env_ok)
        env_bad["SECRET_KEY"] = "change-this-key-in-prod-" + ("y" * 45)
        proc_bad = subprocess.run(
            [sys.executable, "-c", "import config.settings.production"],
            cwd=str(backend_dir),
            env=env_bad,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc_bad.returncode, 0)
