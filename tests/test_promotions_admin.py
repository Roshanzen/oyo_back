from datetime import timedelta
from decimal import Decimal
from django.urls import reverse
from django.utils import timezone
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase
from apps.accounts.models import UserRole
from apps.vendors.models import VendorProfile, VendorStatus
from apps.stores.models import Store
from apps.catalogue.models import Category, Brand, Product, ProductVariant, ProductStatus
from apps.warehouse.models import Warehouse
from apps.inventory.models import InventoryItem
from apps.cart.models import Cart, CartItem
from apps.promotions.models import Coupon, MarketingPromotion, Advertisement

User = get_user_model()


class AdminPromotionsCouponsAdsTests(APITestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser(
            email='superadmin-promo@oyopasal.com',
            password='AdminPassword123!',
            role=UserRole.SUPER_ADMIN,
            is_verified=True,
        )
        self.customer = User.objects.create_user(
            email='customer-promo@oyopasal.com',
            password='CustomerPass123!',
            role=UserRole.CUSTOMER,
            is_verified=True,
        )
        self.vendor_user = User.objects.create_user(
            email='vendor-promo@oyopasal.com',
            password='VendorPass123!',
            role=UserRole.VENDOR_OWNER,
            is_verified=True,
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name='Promo Mart',
            slug='promo-mart',
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name='Promo Mart Store',
            slug='promo-mart-store',
            is_active=True,
            is_verified=True,
        )

    def _assert_role_guards(self, url):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(url).status_code, status.HTTP_401_UNAUTHORIZED)
        self.client.force_authenticate(user=self.customer)
        self.assertEqual(self.client.get(url).status_code, status.HTTP_403_FORBIDDEN)
        self.client.force_authenticate(user=self.vendor_user)
        self.assertEqual(self.client.get(url).status_code, status.HTTP_403_FORBIDDEN)

    def test_promotions_admin_crud_permissions_and_schedule(self):
        url = reverse('admin_promotions_v1')
        self.assertEqual(url, '/api/v1/admin/promotions/')
        self._assert_role_guards(url)

        self.client.force_authenticate(user=self.superadmin)
        today = timezone.now().date()
        future_start = (today + timedelta(days=5)).isoformat()
        future_end = (today + timedelta(days=10)).isoformat()

        # Invalid date order rejected
        res_bad_dates = self.client.post(
            url,
            {
                'title': 'Bad Promo',
                'image_url': '/img/bad.jpg',
                'starts_at': future_end,
                'ends_at': future_start,
            },
            format='json',
        )
        self.assertEqual(res_bad_dates.status_code, status.HTTP_400_BAD_REQUEST)

        # Create active in-window promo
        res_create = self.client.post(
            url,
            {
                'title': 'Dashain Fresh Deals',
                'subtitle': 'Save 20% on organic goods',
                'image_url': '/img/dashain.jpg',
                'destination_url': '/category/groceries',
                'starts_at': today.isoformat(),
                'ends_at': future_end,
            },
            format='json',
        )
        self.assertEqual(res_create.status_code, status.HTTP_201_CREATED)
        promo_id = res_create.json()['promotion']['db_id']

        # Create future scheduled promo (should be hidden publicly)
        self.client.post(
            url,
            {
                'title': 'Future Tihar Sale',
                'subtitle': 'Upcoming',
                'image_url': '/img/tihar.jpg',
                'starts_at': future_start,
                'ends_at': future_end,
            },
            format='json',
        )

        # Public endpoint returns ONLY currently active in-schedule promo
        self.client.force_authenticate(user=None)
        res_pub = self.client.get('/api/v1/promotions/')
        self.assertEqual(res_pub.status_code, status.HTTP_200_OK)
        titles = [p['title'] for p in res_pub.json()['results']]
        self.assertEqual(titles, ['Dashain Fresh Deals'])

        # Admin toggle disable + delete
        self.client.force_authenticate(user=self.superadmin)
        detail_url = reverse('admin_promotion_detail_v1', kwargs={'pk': promo_id})
        res_patch = self.client.patch(detail_url, {'is_active': False}, format='json')
        self.assertEqual(res_patch.status_code, status.HTTP_200_OK)
        self.assertFalse(res_patch.json()['promotion']['is_active'])

        res_del = self.client.delete(detail_url)
        self.assertEqual(res_del.status_code, status.HTTP_200_OK)
        self.assertFalse(MarketingPromotion.objects.filter(id=promo_id).exists())

    def test_coupons_admin_crud_active_listing_and_checkout_validation(self):
        url = reverse('admin_coupons_v1')
        self.assertEqual(url, '/api/v1/admin/coupons/')
        self._assert_role_guards(url)

        self.client.force_authenticate(user=self.superadmin)
        today = timezone.now().date()
        res_create = self.client.post(
            url,
            {
                'code': 'save100',
                'description': 'NPR 100 off',
                'discount_type': 'FIXED',
                'discount_value': 100,
                'min_order_amount': 300,
                'usage_limit': 1,
                'starts_at': today.isoformat(),
                'expires_at': (today + timedelta(days=5)).isoformat(),
            },
            format='json',
        )
        self.assertEqual(res_create.status_code, status.HTTP_201_CREATED)
        coupon = res_create.json()['coupon']
        self.assertEqual(coupon['code'], 'SAVE100')
        self.assertTrue(coupon['isActive'])
        self.assertEqual(coupon['discountType'], 'fixed')
        coupon_id = coupon['id']

        # Expired coupon should NOT appear on active coupons list
        self.client.post(
            url,
            {
                'code': 'OLD50',
                'description': 'Expired',
                'discount_type': 'PERCENTAGE',
                'discount_value': 50,
                'starts_at': (today - timedelta(days=10)).isoformat(),
                'expires_at': (today - timedelta(days=1)).isoformat(),
            },
            format='json',
        )

        res_active = self.client.get('/api/v1/coupons/active/')
        self.assertEqual(res_active.status_code, status.HTTP_200_OK)
        active_codes = [c['code'] for c in res_active.json()['results']]
        self.assertEqual(active_codes, ['SAVE100'])

        # Validate coupon enforcement on checkout
        cat = Category.objects.create(name='Tea', slug='tea')
        brand = Brand.objects.create(name='Ilam Tea', slug='ilam-tea')
        prod = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=cat,
            brand=brand,
            name='Ilam Green Tea',
            slug='ilam-green-tea',
            base_sku='TEA-01',
            status=ProductStatus.APPROVED,
        )
        var = ProductVariant.objects.create(
            product=prod,
            sku='TEA-01-PACK',
            regular_price=Decimal('600.00'),
            selling_price=Decimal('600.00'),
            is_default=True,
        )
        wh = Warehouse.objects.create(name='KTM Hub', code='KTM-01', district='Kathmandu', city='Kathmandu')
        InventoryItem.objects.create(warehouse=wh, variant=var, quantity_on_hand=10)
        cart = Cart.objects.create(user=self.customer)
        CartItem.objects.create(cart=cart, variant=var, quantity=1)

        self.client.force_authenticate(user=self.customer)
        # Expired coupon fails checkout
        res_exp_chk = self.client.post(
            '/api/v1/orders/',
            {
                'shipping_address': {'recipient_name': 'Cust', 'street': 'Patan', 'city': 'Kathmandu'},
                'payment_method': 'CASH_ON_DELIVERY',
                'coupon_code': 'OLD50',
            },
            format='json',
        )
        self.assertEqual(res_exp_chk.status_code, status.HTTP_400_BAD_REQUEST)

        # Valid coupon succeeds and decrements remaining usage_limit (1 -> exhausted)
        res_ok_chk = self.client.post(
            '/api/v1/orders/',
            {
                'shipping_address': {'recipient_name': 'Cust', 'street': 'Patan', 'city': 'Kathmandu'},
                'payment_method': 'CASH_ON_DELIVERY',
                'coupon_code': 'SAVE100',
            },
            format='json',
        )
        self.assertEqual(res_ok_chk.status_code, status.HTTP_201_CREATED)
        order_data = res_ok_chk.json()
        self.assertEqual(Decimal(str(order_data['subtotal'])), Decimal('600.00'))
        self.assertEqual(Decimal(str(order_data['tax_total'])), Decimal('78.00'))
        self.assertEqual(Decimal(str(order_data['grand_total'])), Decimal('578.00'))
        self.assertEqual(Coupon.objects.get(id=coupon_id).usage_count, 1)

        # Admin toggle disabled
        self.client.force_authenticate(user=self.superadmin)
        res_toggle = self.client.patch(
            reverse('admin_coupon_detail_v1', kwargs={'pk': coupon_id}),
            {'is_active': False},
            format='json',
        )
        self.assertEqual(res_toggle.status_code, status.HTTP_200_OK)
        self.assertFalse(res_toggle.json()['coupon']['isActive'])

    def test_advertisements_admin_crud_permissions_and_schedule(self):
        url = reverse('admin_advertisements_v1')
        self.assertEqual(url, '/api/v1/admin/advertisements/')
        self._assert_role_guards(url)

        self.client.force_authenticate(user=self.superadmin)
        today = timezone.now().date()
        res_create = self.client.post(
            url,
            {
                'title': 'Sponsor Highlight',
                'subtitle': 'Fresh dairy',
                'image_url': '/img/ad.jpg',
                'destination_url': '/category/dairy',
                'placement': 'homepage_mid',
                'priority': 1,
                'starts_at': today.isoformat(),
                'ends_at': (today + timedelta(days=3)).isoformat(),
            },
            format='json',
        )
        self.assertEqual(res_create.status_code, status.HTTP_201_CREATED)
        ad_id = res_create.json()['advertisement']['db_id']

        res_list = self.client.get(url)
        self.assertEqual(res_list.status_code, status.HTTP_200_OK)
        self.assertEqual(res_list.json()['count'], 1)

        detail_url = reverse('admin_advertisement_detail_v1', kwargs={'pk': ad_id})
        self.client.patch(detail_url, {'is_active': False}, format='json')
        self.client.force_authenticate(user=None)
        res_pub = self.client.get('/api/v1/advertisements/')
        self.assertEqual(res_pub.status_code, status.HTTP_200_OK)
        self.assertEqual(res_pub.json()['count'], 0)

        self.client.force_authenticate(user=self.superadmin)
        res_del = self.client.delete(detail_url)
        self.assertEqual(res_del.status_code, status.HTTP_200_OK)
        self.assertFalse(Advertisement.objects.filter(id=ad_id).exists())

    def test_docs_and_404_error_envelope(self):
        res_docs = self.client.get('/api/docs/')
        self.assertEqual(res_docs.status_code, status.HTTP_200_OK)
        res_schema = self.client.get('/api/schema/')
        self.assertEqual(res_schema.status_code, status.HTTP_200_OK)

        res_404 = self.client.get('/api/v1/nonexistent-endpoint-check/')
        self.assertEqual(res_404.status_code, status.HTTP_404_NOT_FOUND)
        payload = res_404.json()
        self.assertIn('not found', payload['error']['message'].lower())
        self.assertEqual(payload['error']['details']['documentation'], '/api/docs/')
