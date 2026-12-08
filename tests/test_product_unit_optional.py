from decimal import Decimal
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User, UserRole
from apps.catalogue.models import Category, Product, ProductStatus
from apps.catalogue.serializers import ProductDetailSerializer, ProductListSerializer
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus


class ProductUnitOptionalTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='unit_test_seller@oyopasal.com',
            username='unit_test_seller',
            password='Password123!',
            role=UserRole.VENDOR_OWNER,
            is_active=True,
        )
        self.vendor = VendorProfile.objects.create(
            user=self.user,
            business_name='Unit Test Store',
            slug='unit-test-store',
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name='Unit Test Store',
            slug='unit-test-store',
            is_active=True,
        )
        self.electronics_cat, _ = Category.objects.get_or_create(
            slug='consumer-electronics',
            defaults={'name': 'Consumer Electronics', 'is_active': True},
        )
        self.grocery_cat, _ = Category.objects.get_or_create(
            slug='groceries',
            defaults={'name': 'Groceries', 'is_active': True},
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_product_unit_defaults_to_blank_and_serializers_preserve_blank(self):
        product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.electronics_cat,
            name='Helmet Visor Clear',
            slug='helmet-visor-clear',
            base_sku='SKU-VISOR-1',
            status=ProductStatus.APPROVED,
        )
        self.assertEqual(product.unit, '')
        self.assertEqual(ProductListSerializer(product).data['unit'], '')
        self.assertEqual(ProductDetailSerializer(product).data['unit'], '')

    def test_seller_create_allows_blank_unit_for_non_grocery_and_preserves_750ml(self):
        res_non_grocery = self.client.post(
            '/api/v1/seller/products/',
            {
                'vendor_id': str(self.vendor.id),
                'name': 'Gaming Headset',
                'category_slug': self.electronics_cat.slug,
                'original_price': Decimal('2500.00'),
                'discounted_price': Decimal('1999.00'),
                'stock': 12,
                'image_url': '/uploads/headset.jpg',
            },
            format='json',
        )
        self.assertEqual(res_non_grocery.status_code, 201, res_non_grocery.content)
        self.assertEqual(res_non_grocery.json()['product']['unit'], '')

        res_grocery = self.client.post(
            '/api/v1/seller/products/',
            {
                'vendor_id': str(self.vendor.id),
                'name': 'Cold Pressed Mustard Oil',
                'category_slug': self.grocery_cat.slug,
                'unit': '750ml',
                'original_price': Decimal('450.00'),
                'discounted_price': Decimal('390.00'),
                'stock': 15,
                'image_url': '/uploads/oil.jpg',
            },
            format='json',
        )
        self.assertEqual(res_grocery.status_code, 201, res_grocery.content)
        self.assertEqual(res_grocery.json()['product']['unit'], '750ml')
