from decimal import Decimal
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalogue.models import Category, Product, ProductStatus, ProductVariant
from apps.inventory.models import InventoryItem
from apps.orders.models import Order, OrderStatus, VendorSubOrder
from apps.payments.models import Payment, PaymentProvider, PaymentStatus
from apps.stores.models import Store
from apps.support.models import SupportTicket
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse

User = get_user_model()


class AdminConsoleEndpointsTests(APITestCase):
    def setUp(self):
        self.password = 'AdminTestPass123!'
        self.admin_user = User.objects.create_user(
            email='console_admin@oyopasal.np',
            password=self.password,
            role='ADMIN',
            is_staff=True,
        )
        self.customer_user = User.objects.create_user(
            email='buyer@oyopasal.np',
            password=self.password,
            role='CUSTOMER',
        )
        self.vendor_user = User.objects.create_user(
            email='seller@oyopasal.np',
            password=self.password,
            role='VENDOR_OWNER',
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name='Fresh Mart KTM',
            slug='fresh-mart-ktm',
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name='Fresh Mart Store',
            slug='fresh-mart-store',
        )
        self.category = Category.objects.create(
            name='Groceries',
            slug='groceries',
            is_active=True,
        )
        self.product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.category,
            name='Organic Rice',
            slug='organic-rice',
            base_sku='SKU-RICE-01',
            status=ProductStatus.APPROVED,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku='SKU-RICE-01-V1',
            selling_price=Decimal('450.00'),
            regular_price=Decimal('500.00'),
            is_active=True,
        )
        self.warehouse = Warehouse.objects.create(
            vendor=self.vendor,
            name='Main Hub',
            code='HUB-KTM-1',
            district='Kathmandu',
            city='Kathmandu',
            address_line='Baneshwor',
        )
        InventoryItem.objects.create(
            warehouse=self.warehouse,
            variant=self.variant,
            quantity_on_hand=15,
            quantity_reserved=0,
        )
        self.order = Order.objects.create(
            order_number='ORD-TEST-001',
            customer=self.customer_user,
            status=OrderStatus.DELIVERED,
            subtotal=Decimal('450.00'),
            delivery_total=Decimal('0.00'),
            tax_total=Decimal('0.00'),
            grand_total=Decimal('450.00'),
            payment_method='COD',
            payment_status='UNPAID',
        )
        self.suborder = VendorSubOrder.objects.create(
            parent_order=self.order,
            sub_order_number='SUB-TEST-001',
            vendor=self.vendor,
            store=self.store,
            status=OrderStatus.DELIVERED,
            subtotal=Decimal('450.00'),
            commission_rate=Decimal('10.00'),
            commission_amount=Decimal('45.00'),
            vendor_net_amount=Decimal('405.00'),
        )

    def test_admin_endpoints_reject_unauthenticated_and_non_admin(self):
        endpoints = [
            '/api/v1/admin/products/',
            '/api/v1/admin/payments/',
            '/api/v1/admin/refunds/',
            '/api/v1/admin/zones/',
            '/api/v1/admin/users/',
            '/api/v1/admin/settlements/',
            '/api/v1/admin/settings/',
            '/api/v1/admin/tickets/',
            '/api/v1/admin/audit-logs/',
        ]
        for url in endpoints:
            self.client.force_authenticate(user=None)
            unauth = self.client.get(url)
            self.assertEqual(unauth.status_code, status.HTTP_401_UNAUTHORIZED, f'Expected 401 on {url}')

            self.client.force_authenticate(user=self.customer_user)
            cust = self.client.get(url)
            self.assertEqual(cust.status_code, status.HTTP_403_FORBIDDEN, f'Expected 403 for customer on {url}')

            self.client.force_authenticate(user=self.vendor_user)
            vend = self.client.get(url)
            self.assertEqual(vend.status_code, status.HTTP_403_FORBIDDEN, f'Expected 403 for vendor on {url}')

    def test_all_admin_console_endpoints_return_200_with_expected_schemas(self):
        self.client.force_authenticate(user=self.admin_user)

        # 1. Products & Moderation
        prod_resp = self.client.get('/api/v1/admin/products/')
        self.assertEqual(prod_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(prod_resp.data['count'], 1)
        p_row = prod_resp.data['results'][0]
        self.assertEqual(p_row['name'], 'Organic Rice')
        self.assertEqual(p_row['stockCount'], 15)
        self.assertTrue(p_row['isActive'])

        mod_resp = self.client.patch(
            f"/api/v1/admin/products/{self.product.id}/moderation/",
            {'is_active': False},
            format='json',
        )
        self.assertEqual(mod_resp.status_code, status.HTTP_200_OK)
        self.assertFalse(mod_resp.data['product']['isActive'])

        # 2. Payments
        pay_resp = self.client.get('/api/v1/admin/payments/')
        self.assertEqual(pay_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(pay_resp.data['count'], 1)
        self.assertEqual(pay_resp.data['results'][0]['order_number'], 'ORD-TEST-001')
        self.assertEqual(pay_resp.data['results'][0]['status'], 'pending')

        # 3. Refunds (empty list 200 OK)
        ref_resp = self.client.get('/api/v1/admin/refunds/')
        self.assertEqual(ref_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(ref_resp.data['results'], [])

        # 4. Delivery Zones GET & POST + Users GET
        zones_get = self.client.get('/api/v1/admin/zones/')
        self.assertEqual(zones_get.status_code, status.HTTP_200_OK)

        zones_post = self.client.post(
            '/api/v1/admin/zones/',
            {'name': 'Kathmandu Core', 'slug': 'ktm-core'},
            format='json',
        )
        self.assertEqual(zones_post.status_code, status.HTTP_201_CREATED)
        self.assertEqual(zones_post.data['zone']['name'], 'Kathmandu Core')
        self.assertEqual(zones_post.data['zone']['slug'], 'KTM_CORE')

        users_get = self.client.get('/api/v1/admin/users/')
        self.assertEqual(users_get.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(users_get.data['count'], 3)

        # 5. Settlements GET, generate & pay
        set_resp = self.client.get('/api/v1/admin/settlements/')
        self.assertEqual(set_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(set_resp.data['vendor_balances']), 1)
        self.assertEqual(set_resp.data['vendor_balances'][0]['net_balance'], 405.0)
        self.assertEqual(set_resp.data['settlements'], [])

        gen_resp = self.client.post(
            '/api/v1/admin/settlements/generate/',
            {'vendor_id': str(self.vendor.id)},
            format='json',
        )
        self.assertEqual(gen_resp.status_code, status.HTTP_201_CREATED)
        settle_id = gen_resp.data['settlement']['id']

        pay_settle = self.client.patch(
            f'/api/v1/admin/settlements/{settle_id}/pay/',
            {'payout_reference': 'NEPALPAY-9988'},
            format='json',
        )
        self.assertEqual(pay_settle.status_code, status.HTTP_200_OK)
        self.assertEqual(pay_settle.data['settlement']['status'], 'paid')

        # 6. Platform Settings GET, PUT & PATCH + Public Settings sync
        cfg_get = self.client.get('/api/v1/admin/settings/')
        self.assertEqual(cfg_get.status_code, status.HTTP_200_OK)
        keys = {row['key'] for row in cfg_get.data['results']}
        self.assertTrue({'delivery_fees', 'commission_policy', 'store_support'}.issubset(keys))

        cfg_patch = self.client.patch(
            '/api/v1/admin/settings/',
            {
                'key': 'commission_policy',
                'value': {'defaultCommissionRate': 8, 'newSellerZeroCommissionDays': 45},
            },
            format='json',
        )
        self.assertEqual(cfg_patch.status_code, status.HTTP_200_OK)
        pub_cfg = self.client.get('/api/v1/settings/public/')
        self.assertEqual(pub_cfg.status_code, status.HTTP_200_OK)
        self.assertEqual(pub_cfg.data['commission_policy']['defaultCommissionRate'], 8)

        # 7. Support Tickets (empty -> populated)
        tkt_empty = self.client.get('/api/v1/admin/tickets/')
        self.assertEqual(tkt_empty.status_code, status.HTTP_200_OK)
        self.assertEqual(tkt_empty.data['results'], [])

        ticket = SupportTicket.objects.create(
            user=self.customer_user,
            subject='Delivery inquiry',
        )
        tkt_list = self.client.get('/api/v1/admin/tickets/')
        self.assertEqual(tkt_list.status_code, status.HTTP_200_OK)
        self.assertEqual(tkt_list.data['count'], 1)
        self.assertEqual(tkt_list.data['results'][0]['status'], 'open')

        tkt_patch = self.client.patch(
            f'/api/v1/admin/tickets/{ticket.id}/',
            {'status': 'resolved'},
            format='json',
        )
        self.assertEqual(tkt_patch.status_code, status.HTTP_200_OK)
        self.assertEqual(tkt_patch.data['ticket']['status'], 'resolved')

        # 8. Audit Logs
        audit_resp = self.client.get('/api/v1/admin/audit-logs/')
        self.assertEqual(audit_resp.status_code, status.HTTP_200_OK)
        self.assertGreaterEqual(audit_resp.data['count'], 2)
