from decimal import Decimal
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalogue.models import Category, Product, ProductStatus, ProductVariant
from apps.inventory.models import InventoryItem
from apps.notifications.email import (
    is_real_notification_email,
    resolve_vendor_notification_email,
    send_vendor_order_notification,
)
from apps.orders.models import Order, OrderItem, OrderStatus, VendorSubOrder
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse

User = get_user_model()


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class VendorOrderEmailNotificationTests(APITestCase):
    def setUp(self):
        self.password = 'TestPass123!'
        self.customer = User.objects.create_user(
            email='customer_notif@example.com',
            phone_number='9841223344',
            password=self.password,
            role='CUSTOMER',
            first_name='Sita',
            last_name='Sharma',
        )
        self.username_vendor_user = User.objects.create_user(
            email='ramstore@seller.oyopasal.local',
            username='ramstore',
            password=self.password,
            role='VENDOR_OWNER',
        )
        self.vendor_no_email = VendorProfile.objects.create(
            user=self.username_vendor_user,
            business_name='Ram Kirana Pasal',
            slug='ram-kirana-pasal',
            status=VendorStatus.APPROVED,
        )
        self.store_no_email = Store.objects.create(
            vendor=self.vendor_no_email,
            name='Ram Kirana Store',
            slug='ram-kirana-store',
            contact_email='ramstore@temp.oyopasal.np',
            is_verified=True,
        )
        self.category = Category.objects.create(name='Daily Needs', slug='daily-needs', is_active=True)
        self.product = Product.objects.create(
            vendor=self.vendor_no_email,
            store=self.store_no_email,
            category=self.category,
            name='Mustard Oil 1L',
            slug='mustard-oil-1l',
            base_sku='OIL-1L-01',
            status=ProductStatus.APPROVED,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku='OIL-1L-01-V1',
            selling_price=Decimal('320.00'),
            regular_price=Decimal('350.00'),
            is_active=True,
        )
        self.warehouse = Warehouse.objects.create(
            vendor=self.vendor_no_email,
            name='Ram Warehouse',
            code='WH-RAM-1',
            district='Kathmandu',
            city='Kathmandu',
            address_line='Baneshwor',
        )
        InventoryItem.objects.create(
            warehouse=self.warehouse,
            variant=self.variant,
            quantity_on_hand=20,
            quantity_reserved=0,
        )

    def test_synthetic_email_detection_and_resolution(self):
        self.assertFalse(is_real_notification_email('ramstore@temp.oyopasal.np'))
        self.assertFalse(is_real_notification_email('9800000001@phone.oyopasal.com'))
        self.assertFalse(is_real_notification_email('ramstore@seller.oyopasal.local'))
        self.assertFalse(is_real_notification_email(''))
        self.assertTrue(is_real_notification_email('orders@ramkirana.com'))

        self.assertIsNone(resolve_vendor_notification_email(self.store_no_email, self.vendor_no_email))

        self.store_no_email.notification_email = 'alerts@ramkirana.com'
        self.store_no_email.save(update_fields=['notification_email'])
        self.assertEqual(
            resolve_vendor_notification_email(self.store_no_email, self.vendor_no_email),
            'alerts@ramkirana.com',
        )

    def test_send_vendor_order_notification_skips_cleanly_when_no_real_email(self):
        order = Order.objects.create(
            order_number='ORD-NOEMAIL-01',
            customer=self.customer,
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('320.00'),
            delivery_total=Decimal('0.00'),
            tax_total=Decimal('0.00'),
            grand_total=Decimal('320.00'),
            payment_method='COD',
            delivery_phone='9841223344',
            shipping_address_snapshot={
                'recipient_name': 'Sita Sharma',
                'recipient_phone': '9841223344',
                'tole_street': 'Baneshwor Chowk',
                'municipality': 'Kathmandu',
                'district': 'Kathmandu',
            },
        )
        sub = VendorSubOrder.objects.create(
            parent_order=order,
            sub_order_number='SUB-NOEMAIL-01',
            vendor=self.vendor_no_email,
            store=self.store_no_email,
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('320.00'),
            vendor_net_amount=Decimal('288.00'),
        )
        OrderItem.objects.create(
            sub_order=sub,
            store=self.store_no_email,
            variant=self.variant,
            product_name='Mustard Oil 1L',
            variant_sku='OIL-1L-01-V1',
            unit_price=Decimal('320.00'),
            quantity=1,
            total_price=Decimal('320.00'),
        )

        mail.outbox.clear()
        res = send_vendor_order_notification(order)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(res[0]['status'], 'SKIPPED_NO_EMAIL')

    def test_send_vendor_order_notification_dispatches_html_and_text_with_full_details(self):
        self.store_no_email.notification_email = 'orders@ramkirana.com'
        self.store_no_email.save(update_fields=['notification_email'])

        order = Order.objects.create(
            order_number='ORD-EMAIL-02',
            customer=self.customer,
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('640.00'),
            delivery_total=Decimal('0.00'),
            tax_total=Decimal('0.00'),
            grand_total=Decimal('640.00'),
            payment_method='COD',
            delivery_phone='9841223344',
            shipping_address_snapshot={
                'recipient_name': 'Sita Sharma',
                'recipient_phone': '9841223344',
                'tole_street': 'Koteshwor-32',
                'municipality': 'Kathmandu',
                'district': 'Kathmandu',
            },
        )
        sub = VendorSubOrder.objects.create(
            parent_order=order,
            sub_order_number='SUB-EMAIL-02',
            vendor=self.vendor_no_email,
            store=self.store_no_email,
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('640.00'),
            vendor_net_amount=Decimal('576.00'),
        )
        OrderItem.objects.create(
            sub_order=sub,
            store=self.store_no_email,
            variant=self.variant,
            product_name='Mustard Oil 1L',
            variant_sku='OIL-1L-01-V1',
            unit_price=Decimal('320.00'),
            quantity=2,
            total_price=Decimal('640.00'),
        )

        mail.outbox.clear()
        res = send_vendor_order_notification(order)
        self.assertEqual(res[0]['status'], 'SENT')
        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ['orders@ramkirana.com'])
        self.assertIn('SUB-EMAIL-02', sent.subject)
        self.assertIn('ORD-EMAIL-02', sent.body)
        self.assertIn('Mustard Oil 1L', sent.body)
        self.assertIn('640.00', sent.body)
        self.assertIn('Sita Sharma', sent.body)
        self.assertIn('9841223344', sent.body)
        self.assertIn('Koteshwor-32', sent.body)
        self.assertIn('/seller', sent.body)
        self.assertTrue(len(sent.alternatives) > 0 and sent.alternatives[0][1] == 'text/html')

    def test_store_profile_endpoint_persists_optional_notification_email(self):
        self.client.force_authenticate(user=self.username_vendor_user)

        resp_patch = self.client.patch(
            '/api/v1/seller/store-profile/',
            {'notification_email': 'owner@ramkirana.com'},
            format='json',
        )
        self.assertEqual(resp_patch.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_patch.data['store']['notification_email'], 'owner@ramkirana.com')

        resp_get = self.client.get('/api/v1/seller/store-profile/')
        self.assertEqual(resp_get.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_get.data['store']['notification_email'], 'owner@ramkirana.com')

        # Clearing optional notification_email back to blank succeeds cleanly
        resp_clear = self.client.patch(
            '/api/v1/seller/store-profile/',
            {'notification_email': ''},
            format='json',
        )
        self.assertEqual(resp_clear.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_clear.data['store']['notification_email'], '')

    def test_checkout_schedules_notification_safely_even_if_smtp_errors(self):
        self.store_no_email.notification_email = 'orders@ramkirana.com'
        self.store_no_email.save(update_fields=['notification_email'])

        self.client.force_authenticate(user=self.customer)
        self.client.post('/api/v1/cart/items/', {
            'variant_id': str(self.variant.id),
            'quantity': 1,
        })

        with patch('apps.notifications.email.schedule_vendor_order_notification') as mock_sched:
            resp = self.client.post('/api/v1/orders/checkout/', {
                'payment_method': 'COD',
                'delivery_phone': '9841223344',
                'shipping_address': {
                    'recipient_name': 'Sita Sharma',
                    'phone': '9841223344',
                    'street': 'Baneshwor',
                    'area': 'Kathmandu-10',
                    'city': 'Kathmandu',
                },
            }, format='json')
            self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
            self.assertTrue(mock_sched.called)
