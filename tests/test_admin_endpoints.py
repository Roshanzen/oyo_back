from decimal import Decimal
from django.urls import reverse
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase
from apps.accounts.models import UserRole
from apps.vendors.models import (
    VendorProfile,
    VendorStatus,
    SellerApplication,
    SellerApplicationStatus,
)
from apps.stores.models import Store
from apps.catalogue.models import Category, Brand, Product, ProductVariant, ProductStatus
from apps.orders.models import Order, VendorSubOrder, OrderItem, OrderStatus

User = get_user_model()


class AdminConsoleEndpointsTests(APITestCase):
    def setUp(self):
        self.superadmin = User.objects.create_superuser(
            email='superadmin-endpoints@oyopasal.com',
            password='AdminPassword123!',
            first_name='Super',
            last_name='Admin',
            role=UserRole.SUPER_ADMIN,
            is_verified=True,
        )
        self.customer = User.objects.create_user(
            email='customer-endpoints@oyopasal.com',
            password='CustomerPass123!',
            first_name='Sita',
            last_name='Shrestha',
            phone_number='9801112233',
            role=UserRole.CUSTOMER,
            is_verified=True,
        )
        self.vendor_user_1 = User.objects.create_user(
            email='vendor1-endpoints@oyopasal.com',
            password='VendorPass123!',
            first_name='Rahul',
            last_name='Gurung',
            phone_number='9802223344',
            role=UserRole.VENDOR_OWNER,
            is_verified=True,
        )
        self.vendor_1 = VendorProfile.objects.create(
            user=self.vendor_user_1,
            business_name='Rahul Organic Pasal',
            slug='rahul-organic-pasal',
            status=VendorStatus.APPROVED,
            business_category='Groceries',
        )
        self.store_1 = Store.objects.create(
            vendor=self.vendor_1,
            name='Rahul Superstore',
            slug='rahul-superstore',
            area_ward='Patan',
            contact_email='vendor1-endpoints@oyopasal.com',
            contact_phone='9802223344',
            is_active=True,
            is_verified=True,
        )

        self.vendor_user_2 = User.objects.create_user(
            email='vendor2-endpoints@oyopasal.com',
            password='VendorPass123!',
            first_name='Mina',
            last_name='Tamang',
            phone_number='9803334455',
            role=UserRole.VENDOR_OWNER,
            is_verified=True,
            is_active=False,
        )
        self.vendor_2 = VendorProfile.objects.create(
            user=self.vendor_user_2,
            business_name='Mina Artisans',
            slug='mina-artisans',
            status=VendorStatus.PENDING,
            business_category='Handicrafts',
        )
        self.store_2 = Store.objects.create(
            vendor=self.vendor_2,
            name='Mina Craft House',
            slug='mina-craft-house',
            area_ward='Thamel',
            contact_email='vendor2-endpoints@oyopasal.com',
            is_active=False,
            is_verified=False,
        )

        SellerApplication.objects.create(
            application_number='APP-2026-TEST1',
            applicant_user=self.vendor_user_2,
            full_name='Mina Tamang',
            email='vendor2-endpoints@oyopasal.com',
            phone='9803334455',
            business_name='Mina Artisans',
            business_category='Handicrafts',
            complete_address='Thamel, Kathmandu',
            status=SellerApplicationStatus.PENDING,
        )
        SellerApplication.objects.create(
            application_number='APP-2026-REJ1',
            full_name='Rejected Applicant',
            email='rejected@oyopasal.com',
            phone='9804445566',
            business_name='Blocked Shop',
            business_category='Electronics',
            complete_address='Pokhara',
            status=SellerApplicationStatus.REJECTED,
        )

        self.category = Category.objects.create(name='Spices', slug='spices')
        self.brand = Brand.objects.create(name='Himalayan Herbs', slug='himalayan-herbs')
        self.product = Product.objects.create(
            vendor=self.vendor_1,
            store=self.store_1,
            category=self.category,
            brand=self.brand,
            name='Organic Timur Pepper',
            slug='organic-timur-pepper',
            base_sku='TIMUR-001',
            status=ProductStatus.APPROVED,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku='TIMUR-001-100G',
            regular_price=Decimal('450.00'),
            selling_price=Decimal('400.00'),
            is_default=True,
        )

        self.order_1 = Order.objects.create(
            customer=self.customer,
            order_number='ORD-ADMIN-101',
            subtotal=Decimal('800.00'),
            delivery_total=Decimal('50.00'),
            grand_total=Decimal('850.00'),
            payment_method='COD',
            payment_status='PENDING',
            status=OrderStatus.CONFIRMED,
            shipping_address_snapshot={'recipient_name': 'Sita Shrestha', 'city': 'Kathmandu', 'area': 'Patan', 'street': 'Jawalakhel'},
        )
        self.suborder_1 = VendorSubOrder.objects.create(
            parent_order=self.order_1,
            vendor=self.vendor_1,
            store=self.store_1,
            sub_order_number='ORD-ADMIN-101-SUB-1',
            store_name_snapshot='Rahul Superstore',
            subtotal=Decimal('800.00'),
            delivery_fee=Decimal('50.00'),
            commission_rate=Decimal('10.00'),
            commission_amount=Decimal('80.00'),
            vendor_net_amount=Decimal('720.00'),
            status=OrderStatus.CONFIRMED,
        )
        OrderItem.objects.create(
            sub_order=self.suborder_1,
            variant=self.variant,
            store=self.store_1,
            product_name='Organic Timur Pepper',
            product_title_snapshot='Organic Timur Pepper',
            store_name_snapshot='Rahul Superstore',
            variant_sku='TIMUR-001-100G',
            unit_price=Decimal('400.00'),
            quantity=2,
            total_price=Decimal('800.00'),
        )

        self.order_cancelled = Order.objects.create(
            customer=self.customer,
            order_number='ORD-ADMIN-102',
            subtotal=Decimal('400.00'),
            delivery_total=Decimal('50.00'),
            grand_total=Decimal('450.00'),
            payment_method='ESEWA',
            payment_status='PAID',
            status=OrderStatus.CANCELLED,
            shipping_address_snapshot={'recipient_name': 'Sita Shrestha', 'city': 'Kathmandu', 'area': 'Baneshwor', 'street': 'New Baneshwor'},
        )

    def _assert_permissions(self, url):
        # 1. Unauthenticated -> 401
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(url).status_code, status.HTTP_401_UNAUTHORIZED)

        # 2. Customer -> 403
        self.client.force_authenticate(user=self.customer)
        self.assertEqual(self.client.get(url).status_code, status.HTTP_403_FORBIDDEN)

        # 3. Vendor -> 403
        self.client.force_authenticate(user=self.vendor_user_1)
        self.assertEqual(self.client.get(url).status_code, status.HTTP_403_FORBIDDEN)

    def test_admin_overview_permissions_and_complete_metrics(self):
        url = reverse('admin_overview_v1')
        self.assertEqual(url, '/api/v1/admin/overview/')
        self._assert_permissions(url)

        self.client.force_authenticate(user=self.superadmin)
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.json()

        kpis = data['kpis']
        self.assertEqual(kpis['total_customers'], 1)
        self.assertEqual(kpis['total_vendors'], 2)
        self.assertEqual(kpis['approved_vendors'], 1)
        self.assertEqual(kpis['pending_applications'], 1)
        self.assertEqual(kpis['rejected_applications'], 1)
        self.assertEqual(kpis['total_products'], 1)
        self.assertEqual(kpis['total_orders'], 2)
        self.assertEqual(kpis['pending_orders'], 1)
        self.assertEqual(kpis['completed_orders'], 0)
        self.assertEqual(kpis['cancelled_orders'], 1)
        self.assertEqual(Decimal(str(kpis['total_gmv'])), Decimal('850.0'))
        self.assertEqual(len(data['recent_orders']), 2)
        self.assertEqual(len(data['recent_applications']), 2)

    def test_admin_sellers_permissions_search_filters_pagination_and_approval(self):
        url = reverse('admin_sellers_v1')
        self.assertEqual(url, '/api/v1/admin/sellers/')
        self._assert_permissions(url)

        self.client.force_authenticate(user=self.superadmin)

        # Unfiltered paginated response
        res_all = self.client.get(url)
        self.assertEqual(res_all.status_code, status.HTTP_200_OK)
        body = res_all.json()
        self.assertEqual(body['count'], 2)
        self.assertEqual(len(body['results']), 2)
        self.assertIn('meta', body)

        # Search by store name, owner name, and email
        res_store = self.client.get(url, {'search': 'Rahul Superstore'})
        self.assertEqual(res_store.json()['count'], 1)
        self.assertEqual(res_store.json()['results'][0]['owner_name'], 'Rahul Gurung')

        res_email = self.client.get(url, {'search': 'vendor2-endpoints@oyopasal.com'})
        self.assertEqual(res_email.json()['count'], 1)
        self.assertEqual(res_email.json()['results'][0]['application_number'], 'APP-2026-TEST1')

        # Status & active filters
        res_pending = self.client.get(url, {'status': 'PENDING'})
        self.assertEqual(res_pending.json()['count'], 1)
        self.assertEqual(res_pending.json()['results'][0]['approval_status'], 'pending')

        res_active = self.client.get(url, {'is_active': 'true'})
        self.assertEqual(res_active.json()['count'], 1)
        self.assertEqual(res_active.json()['results'][0]['name'], 'Rahul Superstore')

        res_inactive = self.client.get(url, {'is_active': 'false'})
        self.assertEqual(res_inactive.json()['count'], 1)
        self.assertEqual(res_inactive.json()['results'][0]['name'], 'Mina Craft House')

        # Approval & commission update via PATCH
        approval_url = reverse('admin_seller_approval_v1', kwargs={'pk': self.vendor_2.id})
        res_patch = self.client.patch(
            approval_url,
            {'approval_status': 'approved', 'commission_rate': 12},
            format='json',
        )
        self.assertEqual(res_patch.status_code, status.HTTP_200_OK)
        self.assertEqual(res_patch.json()['vendor']['approval_status'], 'approved')
        self.assertEqual(res_patch.json()['vendor']['commission_rate'], 12.0)

    def test_admin_orders_permissions_search_filters_pagination_and_split_structure(self):
        url = reverse('admin_orders_v1')
        self.assertEqual(url, '/api/v1/admin/orders/')
        self._assert_permissions(url)

        self.client.force_authenticate(user=self.superadmin)
        res_all = self.client.get(url)
        self.assertEqual(res_all.status_code, status.HTTP_200_OK)
        body = res_all.json()
        self.assertEqual(body['count'], 2)
        self.assertIn('meta', body)

        # Locate ORD-ADMIN-101
        ord_101 = next(o for o in body['results'] if o['order_number'] == 'ORD-ADMIN-101')
        self.assertEqual(ord_101['customer']['email'], 'customer-endpoints@oyopasal.com')
        self.assertEqual(ord_101['customer']['full_name'], 'Sita Shrestha')
        self.assertEqual(ord_101['vendors'][0]['store_name'], 'Rahul Superstore')
        self.assertEqual(ord_101['items_by_vendor'][0]['items'][0]['product_name'], 'Organic Timur Pepper')
        self.assertEqual(ord_101['payment_method'], 'COD')
        self.assertEqual(ord_101['payment_status'], 'PENDING')
        self.assertEqual(ord_101['delivery_status'], 'CONFIRMED')

        # Search by store name & filter by status / payment_status
        res_search = self.client.get(url, {'search': 'Rahul Superstore'})
        self.assertEqual(res_search.json()['count'], 1)
        self.assertEqual(res_search.json()['results'][0]['order_number'], 'ORD-ADMIN-101')

        res_cancelled = self.client.get(url, {'status': 'CANCELLED'})
        self.assertEqual(res_cancelled.json()['count'], 1)
        self.assertEqual(res_cancelled.json()['results'][0]['order_number'], 'ORD-ADMIN-102')

        res_paid = self.client.get(url, {'payment_status': 'PAID'})
        self.assertEqual(res_paid.json()['count'], 1)
        self.assertEqual(res_paid.json()['results'][0]['order_number'], 'ORD-ADMIN-102')
