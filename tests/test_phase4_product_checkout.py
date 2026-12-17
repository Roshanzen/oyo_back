import uuid
from datetime import timedelta
from decimal import Decimal
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import User, UserRole
from apps.cart.models import Cart, CartItem
from apps.catalogue.models import (
    Category,
    Brand,
    Product,
    ProductVariant,
    ProductImage,
    Product360Frame,
    ProductStatus,
)
from apps.customers.models import CustomerProfile
from apps.inventory.models import InventoryItem
from apps.orders.models import Order, OrderItem
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse


class TestPhase4ProductDetailAndCheckout(APITestCase):
    """Verify Phase 4 backend features: 360 frames, video, recommendations, compare-stores, scheduled delivery, alternate phone, and OrderItem thumbnails."""

    def setUp(self):
        suffix = uuid.uuid4().hex[:6]
        self.cat = Category.objects.create(name=f"Electronics {suffix}", slug=f"elec-{suffix}")
        self.brand = Brand.objects.create(name=f"AudioTech {suffix}", slug=f"audiotech-{suffix}")
        self.wh = Warehouse.objects.create(
            name=f"WH {suffix}",
            code=f"WH-{suffix.upper()}",
            district="Kathmandu",
            city="Kathmandu",
            address_line="Thamel",
        )

        # Vendor A (nearest to 27.7172, 85.3240)
        u1 = User.objects.create_user(
            email=f"v1_{suffix}@oyopasal.np",
            phone_number="9801112201",
            password="VendorPassword123!",
            role=UserRole.VENDOR,
        )
        vp1 = VendorProfile.objects.create(
            user=u1,
            business_name=f"Thamel Store {suffix}",
            slug=f"thamel-store-{suffix}",
            status=VendorStatus.APPROVED,
        )
        self.store1 = Store.objects.create(
            vendor=vp1,
            name=vp1.business_name,
            slug=f"thamel-{suffix}",
            contact_phone="9801112201",
            is_active=True,
            is_verified=True,
            latitude=Decimal("27.7150"),
            longitude=Decimal("85.3120"),
        )

        # Vendor B (further away, lower price)
        u2 = User.objects.create_user(
            email=f"v2_{suffix}@oyopasal.np",
            phone_number="9801112202",
            password="VendorPassword123!",
            role=UserRole.VENDOR,
        )
        vp2 = VendorProfile.objects.create(
            user=u2,
            business_name=f"Patan Store {suffix}",
            slug=f"patan-store-{suffix}",
            status=VendorStatus.APPROVED,
        )
        self.store2 = Store.objects.create(
            vendor=vp2,
            name=vp2.business_name,
            slug=f"patan-{suffix}",
            contact_phone="9801112202",
            is_active=True,
            is_verified=True,
            latitude=Decimal("27.6730"),
            longitude=Decimal("85.3250"),
        )

        self.group_key = f"grp-earbuds-{suffix}"
        self.prod1 = Product.objects.create(
            vendor=vp1,
            store=self.store1,
            category=self.cat,
            brand=self.brand,
            name="Pro Wireless Earbuds",
            slug=f"pro-earbuds-thamel-{suffix}",
            base_sku=f"SKU-1-{suffix}",
            catalog_group_key=self.group_key,
            origin="Kathmandu Authorized Import",
            video_url="https://cdn.example.com/earbuds-demo.mp4",
            status=ProductStatus.APPROVED,
        )
        ProductImage.objects.create(
            product=self.prod1,
            image_url="https://cdn.example.com/earbuds-main.jpg",
            is_primary=True,
        )
        Product360Frame.objects.create(
            product=self.prod1,
            image_url="https://cdn.example.com/earbuds-360-1.jpg",
            frame_order=0,
        )
        Product360Frame.objects.create(
            product=self.prod1,
            image_url="https://cdn.example.com/earbuds-360-2.jpg",
            frame_order=1,
        )
        self.var1 = ProductVariant.objects.create(
            product=self.prod1,
            sku=f"VAR-1-{suffix}",
            regular_price=Decimal("3000.00"),
            selling_price=Decimal("2500.00"),
            is_default=True,
            is_active=True,
        )
        InventoryItem.objects.create(variant=self.var1, warehouse=self.wh, quantity_on_hand=10)

        self.prod2 = Product.objects.create(
            vendor=vp2,
            store=self.store2,
            category=self.cat,
            brand=self.brand,
            name="Pro Wireless Earbuds",
            slug=f"pro-earbuds-patan-{suffix}",
            base_sku=f"SKU-2-{suffix}",
            catalog_group_key=self.group_key,
            status=ProductStatus.APPROVED,
        )
        self.var2 = ProductVariant.objects.create(
            product=self.prod2,
            sku=f"VAR-2-{suffix}",
            regular_price=Decimal("2800.00"),
            selling_price=Decimal("2200.00"),
            is_default=True,
            is_active=True,
        )
        InventoryItem.objects.create(variant=self.var2, warehouse=self.wh, quantity_on_hand=6)

        # Companion co-item in same store/category for cross-sell
        self.prod3 = Product.objects.create(
            vendor=vp1,
            store=self.store1,
            category=self.cat,
            brand=self.brand,
            name="Fast Charging Cable",
            slug=f"fast-cable-{suffix}",
            base_sku=f"SKU-3-{suffix}",
            status=ProductStatus.APPROVED,
        )
        var3 = ProductVariant.objects.create(
            product=self.prod3,
            sku=f"VAR-3-{suffix}",
            regular_price=Decimal("500.00"),
            selling_price=Decimal("400.00"),
            is_default=True,
            is_active=True,
        )
        InventoryItem.objects.create(variant=var3, warehouse=self.wh, quantity_on_hand=15)

        self.customer = User.objects.create_user(
            email=f"cust_{suffix}@oyopasal.np",
            phone_number="9841000001",
            password="CustPassword123!",
            role=UserRole.CUSTOMER,
        )
        CustomerProfile.objects.get_or_create(user=self.customer)

    def test_product_detail_media_specs_recommendations_and_compare_stores(self):
        # Product detail by slug returns 360 frames, video_url, origin, specs & cross-sell sections
        res_detail = self.client.get(f"/api/v1/products/{self.prod1.slug}/")
        assert res_detail.status_code == status.HTTP_200_OK, res_detail.content
        body = res_detail.json()
        assert body["video_url"] == "https://cdn.example.com/earbuds-demo.mp4"
        assert len(body["frames_360"]) == 2
        assert body["origin"] == "Kathmandu Authorized Import"
        assert body["specifications"]["origin"] == "Kathmandu Authorized Import"
        assert len(body.get("frequently_bought_together", [])) >= 1
        assert len(body.get("similar_items", [])) >= 1

        # Compare stores returns both stores with best price vs nearest store badges
        res_cmp = self.client.get(f"/api/v1/products/{self.prod1.slug}/compare-stores/?lat=27.7172&lng=85.3130")
        assert res_cmp.status_code == status.HTTP_200_OK, res_cmp.content
        offers = res_cmp.json()["offers"]
        assert len(offers) == 2

        best_price_offer = next(o for o in offers if o["is_best_price"])
        nearest_offer = next(o for o in offers if o["is_nearest_store"])
        assert best_price_offer["product_slug"] == self.prod2.slug
        assert best_price_offer["price"] == 2200.0
        assert nearest_offer["product_slug"] == self.prod1.slug

    def test_checkout_scheduled_delivery_alternate_phone_and_order_item_thumbnail(self):
        cart = Cart.objects.create(user=self.customer)
        CartItem.objects.create(cart=cart, variant=self.var1, quantity=1)
        self.client.force_authenticate(user=self.customer)

        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        yesterday = (timezone.localdate() - timedelta(days=1)).isoformat()

        # Past scheduled date rejected
        res_past = self.client.post(
            "/api/v1/checkout/validate/",
            {
                "delivery_phone": "9841000001",
                "delivery_option": "SCHEDULED_DELIVERY",
                "scheduled_date": yesterday,
                "scheduled_time_slot": "10:00 AM - 12:00 PM",
            },
            format="json",
        )
        assert res_past.status_code == status.HTTP_400_BAD_REQUEST

        # Invalid alternate phone rejected
        res_alt_bad = self.client.post(
            "/api/v1/checkout/validate/",
            {
                "delivery_phone": "9841000001",
                "alternate_phone": "123",
                "delivery_option": "SCHEDULED_DELIVERY",
                "scheduled_date": tomorrow,
                "scheduled_time_slot": "10:00 AM - 12:00 PM",
            },
            format="json",
        )
        assert res_alt_bad.status_code == status.HTTP_400_BAD_REQUEST

        # Valid scheduled delivery checkout
        res_order = self.client.post(
            "/api/v1/orders/",
            {
                "shipping_address": {
                    "recipient_name": "Bikash Lama",
                    "phone": "9841000001",
                    "street": "Thamel Marg",
                    "area": "Thamel",
                    "city": "Kathmandu",
                    "lat": 27.715,
                    "lng": 85.312,
                },
                "delivery_phone": "9841000001",
                "alternate_phone": "9807778899",
                "delivery_option": "SCHEDULED_DELIVERY",
                "scheduled_date": tomorrow,
                "scheduled_time_slot": "02:00 PM - 04:00 PM",
                "payment_method": "COD",
            },
            format="json",
        )
        assert res_order.status_code == status.HTTP_201_CREATED, res_order.content
        ord_data = res_order.json()["data"]
        assert ord_data["delivery_option"] == "SCHEDULED_DELIVERY"
        assert ord_data["scheduled_date"] == tomorrow
        assert ord_data["scheduled_time_slot"] == "02:00 PM - 04:00 PM"
        assert ord_data["alternate_phone"].endswith("9807778899")
        items = ord_data["items_by_vendor"][0]["items"]
        assert items[0]["image_url"] == "https://cdn.example.com/earbuds-main.jpg"

        # Persisted on DB models
        order_obj = Order.objects.get(id=ord_data["id"])
        assert str(order_obj.scheduled_date) == tomorrow
        assert OrderItem.objects.filter(sub_order__parent_order=order_obj, image_url="https://cdn.example.com/earbuds-main.jpg").exists()
