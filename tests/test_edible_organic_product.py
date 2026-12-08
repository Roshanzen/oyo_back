from decimal import Decimal
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User, UserRole
from apps.catalogue.models import (
    Category,
    Product,
    ProductStatus,
    is_edible_category,
)
from apps.catalogue.serializers import (
    ProductCreateUpdateSerializer,
    ProductDetailSerializer,
    ProductListSerializer,
)
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus


class EdibleOrganicProductTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='organic_test_seller@oyopasal.com',
            username='organic_test_seller',
            password='Password123!',
            role=UserRole.VENDOR_OWNER,
            is_active=True,
        )
        self.vendor = VendorProfile.objects.create(
            user=self.user,
            business_name='Organic Test Mart',
            slug='organic-test-mart',
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name='Organic Test Store',
            slug='organic-test-store',
            is_active=True,
        )
        self.food_cat, _ = Category.objects.get_or_create(
            slug='fruits-vegetables',
            defaults={'name': 'Fruits & Vegetables', 'is_active': True},
        )
        self.produce_subcat, _ = Category.objects.get_or_create(
            slug='fresh-greens',
            defaults={'name': 'Fresh Greens', 'parent': self.food_cat, 'is_active': True},
        )
        self.fashion_cat, _ = Category.objects.get_or_create(
            slug='clothing',
            defaults={'name': 'Clothing', 'is_active': True},
        )
        self.electronics_cat, _ = Category.objects.get_or_create(
            slug='consumer-electronics',
            defaults={'name': 'Consumer Electronics', 'is_active': True},
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_is_edible_category_helper(self):
        for slug in [
            'groceries', 'fruits', 'vegetables', 'fruits-vegetables',
            'dairy', 'bakery', 'food', 'fresh-produce', 'spices', 'grains',
        ]:
            cat = Category(slug=slug, name=slug.title())
            self.assertTrue(is_edible_category(cat), f'{slug} should be edible')

        self.assertTrue(is_edible_category(self.produce_subcat))

        for slug, name in [
            ('clothing', 'Clothing'),
            ('consumer-electronics', 'Consumer Electronics'),
            ('books', 'Books'),
            ('bike-parts', 'Bike Parts'),
            ('liquor', 'Liquor'),
        ]:
            cat = Category(slug=slug, name=name)
            self.assertFalse(is_edible_category(cat), f'{slug} should not be edible')

        self.assertFalse(is_edible_category(None))

    def test_product_default_is_organic_false(self):
        product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.food_cat,
            name='Default Field Check',
            slug='default-field-check',
            base_sku='SKU-DEF-CHECK',
        )
        self.assertFalse(product.is_organic)

    def test_serializers_force_false_on_non_edible_categories(self):
        legacy_non_food = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.fashion_cat,
            name='Legacy Cotton Shirt',
            slug='legacy-cotton-shirt',
            base_sku='SKU-LEG-SHIRT',
            is_organic=True,
            status=ProductStatus.APPROVED,
        )
        self.assertFalse(ProductListSerializer(legacy_non_food).data['is_organic'])
        self.assertFalse(ProductDetailSerializer(legacy_non_food).data['is_organic'])

        edible_prod = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.produce_subcat,
            name='Fresh Mustang Apples',
            slug='fresh-mustang-apples',
            base_sku='SKU-EDIBLE-1',
            is_organic=True,
            status=ProductStatus.APPROVED,
        )
        self.assertTrue(ProductListSerializer(edible_prod).data['is_organic'])
        self.assertTrue(ProductDetailSerializer(edible_prod).data['is_organic'])

        cu_non_food = ProductCreateUpdateSerializer(data={
            'category': self.electronics_cat.id,
            'name': 'Bluetooth Earbuds',
            'base_sku': 'SKU-BT-1',
            'is_organic': True,
        })
        self.assertTrue(cu_non_food.is_valid(), cu_non_food.errors)
        self.assertFalse(cu_non_food.validated_data['is_organic'])

        cu_food = ProductCreateUpdateSerializer(data={
            'category': self.food_cat.id,
            'name': 'Organic Carrots',
            'base_sku': 'SKU-CARROT-1',
            'is_organic': True,
        })
        self.assertTrue(cu_food.is_valid(), cu_food.errors)
        self.assertTrue(cu_food.validated_data['is_organic'])

    def test_seller_endpoints_force_is_organic_false_for_non_food(self):
        res = self.client.post(
            '/api/v1/seller/products/',
            {
                'vendor_id': str(self.vendor.id),
                'name': 'Bike Helmet Visor',
                'category_slug': self.electronics_cat.slug,
                'unit': '1 pc',
                'original_price': Decimal('1500.00'),
                'discounted_price': Decimal('1299.00'),
                'stock': 10,
                'is_organic': True,
                'image_url': '/uploads/test_helmet.jpg',
            },
            format='json',
        )
        self.assertEqual(res.status_code, 201, res.content)
        created = res.json()['product']
        self.assertFalse(created['is_organic'])

        res_food = self.client.post(
            '/api/v1/seller/products/',
            {
                'vendor_id': str(self.vendor.id),
                'name': 'Jumla Fresh Spinach',
                'category_slug': self.produce_subcat.slug,
                'unit': '500g',
                'original_price': Decimal('120.00'),
                'discounted_price': Decimal('95.00'),
                'stock': 20,
                'is_organic': True,
                'image_url': '/uploads/test_spinach.jpg',
            },
            format='json',
        )
        self.assertEqual(res_food.status_code, 201, res_food.content)
        self.assertTrue(res_food.json()['product']['is_organic'])

        # Switching that product to clothing must reset is_organic to False
        res_patch = self.client.put(
            f"/api/v1/seller/products/{res_food.json()['product']['id']}/",
            {'category_slug': self.fashion_cat.slug, 'is_organic': True},
            format='json',
        )
        self.assertEqual(res_patch.status_code, 200, res_patch.content)
        self.assertFalse(res_patch.json()['product']['is_organic'])
