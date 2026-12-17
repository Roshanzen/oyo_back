import uuid
from decimal import Decimal
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import User, UserRole
from apps.catalogue.models import Category, Product, ProductVariant, ProductStatus
from apps.inventory.models import InventoryItem
from apps.orders.models import Order, VendorSubOrder, OrderStatus
from apps.reviews.models import ProductReview
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse


class TestPlacementSectionsAndEdibleCategories(APITestCase):
    """Verify placement flags, Hot Deals discount rule, edible categories, fresh filters, and normalized seller CRM."""

    def setUp(self):
        suffix = uuid.uuid4().hex[:6]
        self.cat_veg = Category.objects.create(name=f"Vegetables {suffix}", slug=f"vegetables-{suffix}")
        self.cat_elec = Category.objects.create(name=f"Electronics {suffix}", slug=f"electronics-{suffix}")

        self.wh = Warehouse.objects.create(
            name=f"WH {suffix}",
            code=f"WH-{suffix.upper()}",
            district="Kathmandu",
            city="Kathmandu",
            address_line="Baluwatar",
        )

        self.vendor_user = User.objects.create_user(
            email=f"seller_{suffix}@oyopasal.np",
            phone_number="9803331100",
            password="VendorPassword123!",
            role=UserRole.VENDOR,
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name=f"Valley Farm {suffix}",
            slug=f"valley-farm-{suffix}",
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name=self.vendor.business_name,
            slug=f"valley-farm-store-{suffix}",
            contact_phone="9803331100",
            is_active=True,
            is_verified=True,
            latitude=Decimal("27.7172"),
            longitude=Decimal("85.3240"),
        )

        self.customer = User.objects.create_user(
            email=f"buyer_{suffix}@oyopasal.np",
            phone_number="9803332200",
            password="BuyerPassword123!",
            first_name="Aarav",
            last_name="Adhikari",
            role=UserRole.CUSTOMER,
        )

    def test_category_auto_flags_edible_and_admin_can_toggle(self):
        self.assertTrue(self.cat_veg.is_edible)
        self.assertEqual(self.cat_veg.category_group, 'fresh_food')
        self.assertFalse(self.cat_elec.is_edible)
        self.assertEqual(self.cat_elec.category_group, 'retail')

        resp = self.client.get('/api/v1/categories/?group=fresh_food')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        slugs = [c['slug'] for c in resp.data]
        self.assertIn(self.cat_veg.slug, slugs)
        self.assertNotIn(self.cat_elec.slug, slugs)

    def test_hot_deal_requires_valid_discount_and_section_filters_work(self):
        self.client.force_authenticate(user=self.vendor_user)

        # Reject Hot Deal without regular > selling price
        bad_resp = self.client.post(
            '/api/v1/seller/products/',
            {
                'name': 'Non Discounted Tomato',
                'category_slug': self.cat_veg.slug,
                'original_price': 100,
                'discounted_price': 100,
                'stock': 20,
                'is_hot_deal': True,
            },
            format='json',
        )
        self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Accept valid discounted Hot Deal with edible metadata & placements
        good_resp = self.client.post(
            '/api/v1/seller/products/',
            {
                'name': 'Organic Mustang Tomato',
                'category_slug': self.cat_veg.slug,
                'original_price': 150,
                'discounted_price': 120,
                'stock': 30,
                'unit_label': 'per 1 kg',
                'is_organic': True,
                'is_veg': True,
                'prep_or_harvest_note': 'Farm Fresh Today',
                'show_in_nearby': True,
                'is_trending': True,
                'is_new_arrival': True,
                'is_hot_deal': True,
            },
            format='json',
        )
        self.assertEqual(good_resp.status_code, status.HTTP_201_CREATED)
        prod_id = good_resp.data['product']['id']
        Product.objects.filter(id=prod_id).update(status=ProductStatus.APPROVED)

        # Non-deal product (only trending)
        p_elec = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.cat_elec,
            name='USB-C Cable',
            slug=f"usbc-{uuid.uuid4().hex[:5]}",
            base_sku=f"SKU-{uuid.uuid4().hex[:6]}",
            status=ProductStatus.APPROVED,
            show_in_nearby=False,
            is_trending=True,
            is_new_arrival=False,
            is_hot_deal=False,
        )
        v_e = ProductVariant.objects.create(
            product=p_elec,
            sku=f"VAR-{uuid.uuid4().hex[:6]}",
            regular_price=Decimal("400"),
            selling_price=Decimal("400"),
            is_default=True,
        )
        InventoryItem.objects.create(warehouse=self.wh, variant=v_e, quantity_on_hand=15)

        self.client.force_authenticate(user=None)

        # ?section=hot_deals returns tomato, excludes cable
        deals_resp = self.client.get('/api/v1/products/?section=hot_deals')
        self.assertEqual(deals_resp.status_code, status.HTTP_200_OK)
        deal_ids = {r['id'] for r in deals_resp.data['results']}
        self.assertIn(prod_id, deal_ids)
        self.assertNotIn(str(p_elec.id), deal_ids)

        # ?group=fresh_food&is_organic=true&is_veg=true returns organic veg tomato
        fresh_resp = self.client.get('/api/v1/products/?group=fresh_food&is_organic=true&is_veg=true')
        self.assertEqual(fresh_resp.status_code, status.HTTP_200_OK)
        fresh_ids = {r['id'] for r in fresh_resp.data['results']}
        self.assertIn(prod_id, fresh_ids)
        self.assertNotIn(str(p_elec.id), fresh_ids)

    def test_seller_customers_crm_returns_normalized_arrays_for_complaints_and_orders(self):
        p = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.cat_veg,
            name='Fresh Apple',
            slug=f"apple-{uuid.uuid4().hex[:5]}",
            base_sku=f"SKU-{uuid.uuid4().hex[:6]}",
            status=ProductStatus.APPROVED,
        )
        order = Order.objects.create(
            customer=self.customer,
            order_number=f"ORD-{uuid.uuid4().hex[:6].upper()}",
            delivery_phone="9803332200",
            shipping_address_snapshot={'recipient_name': 'Aarav Adhikari', 'area': 'Thamel'},
            subtotal=Decimal("250.00"),
            grand_total=Decimal("250.00"),
        )
        VendorSubOrder.objects.create(
            parent_order=order,
            vendor=self.vendor,
            sub_order_number=f"SUB-{uuid.uuid4().hex[:6].upper()}",
            subtotal=Decimal("250.00"),
            status=OrderStatus.DELIVERED,
        )
        ProductReview.objects.create(
            product=p,
            user=self.customer,
            rating=2,
            comment="Delivery took too long",
        )

        self.client.force_authenticate(user=self.vendor_user)
        crm_resp = self.client.get('/api/v1/seller/customers/?search=Aarav')
        self.assertEqual(crm_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(crm_resp.data['count'], 1)
        cust = crm_resp.data['customers'][0]
        self.assertEqual(cust['full_name'], 'Aarav Adhikari')
        self.assertIsInstance(cust['orders'], list)
        self.assertEqual(len(cust['orders']), 1)
        self.assertIsInstance(cust['complaints'], list)
        self.assertEqual(len(cust['complaints']), 1)
