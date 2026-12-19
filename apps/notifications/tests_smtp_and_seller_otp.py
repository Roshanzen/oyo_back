import smtplib
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import SellerPasswordResetOTP
from apps.catalogue.models import Category, Product, ProductStatus, ProductVariant
from apps.inventory.models import InventoryItem
from apps.notifications.email import send_customer_order_confirmation
from apps.orders.models import Order, OrderItem, OrderStatus, VendorSubOrder
from apps.stores.models import Store
from apps.vendors.models import SellerProfile, VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse

User = get_user_model()


class EmailSettingsConfigurationTests(TestCase):
    def test_ssl_and_tls_mutual_exclusivity_and_defaults(self):
        self.assertFalse(getattr(settings, 'EMAIL_USE_SSL', False) and getattr(settings, 'EMAIL_USE_TLS', False))
        self.assertEqual(getattr(settings, 'EMAIL_TIMEOUT', None), 15)
        self.assertEqual(getattr(settings, 'SERVER_EMAIL', None), getattr(settings, 'DEFAULT_FROM_EMAIL', None))


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    DEFAULT_FROM_EMAIL='OyoPasal <support@oyopasal.com>',
    NOTIFICATION_ASYNC_THREAD=False,
)
class OrderEmailAndSellerOtpFlowTests(APITestCase):
    def setUp(self):
        self.password = 'InitialSellerPass#2026'
        self.customer = User.objects.create_user(
            email='buyer.real@example.com',
            phone_number='9841001122',
            password='BuyerPassword#123',
            role='CUSTOMER',
            first_name='Aarav',
            last_name='Shrestha',
        )
        self.seller_user = User.objects.create_user(
            email='freshmart@seller.oyopasal.local',
            username='freshmart_seller',
            phone_number='9801112233',
            password=self.password,
            role='VENDOR_OWNER',
            first_name='Fresh',
            last_name='Mart',
        )
        self.vendor = VendorProfile.objects.create(
            user=self.seller_user,
            business_name='Fresh Mart Store',
            slug='fresh-mart-store',
            recovery_email='oyopasal@gmail.com',
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name='Fresh Mart Kathmandu',
            slug='fresh-mart-kathmandu',
            contact_email='freshmart@temp.oyopasal.np',
            notification_email='oyopasal@gmail.com',
            is_verified=True,
        )
        self.category = Category.objects.create(name='Grocery', slug='grocery-email-test', is_active=True)
        self.product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.category,
            name='Basmati Rice 5kg',
            slug='basmati-rice-5kg-email-test',
            base_sku='RICE-5KG-01',
            status=ProductStatus.APPROVED,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku='RICE-5KG-V1',
            selling_price=Decimal('950.00'),
            regular_price=Decimal('1050.00'),
            is_active=True,
        )
        self.warehouse = Warehouse.objects.create(
            vendor=self.vendor,
            name='Main Hub',
            code='WH-EMAIL-1',
            district='Kathmandu',
            city='Kathmandu',
            address_line='New Baneshwor',
        )
        InventoryItem.objects.create(
            warehouse=self.warehouse,
            variant=self.variant,
            quantity_on_hand=25,
            quantity_reserved=0,
        )

    def test_seller_profile_alias_and_recovery_email_field(self):
        self.assertIs(SellerProfile, VendorProfile)
        self.assertEqual(self.vendor.recovery_email, 'oyopasal@gmail.com')

    def test_order_creation_sends_customer_and_vendor_emails_and_is_non_blocking_on_smtp_error(self):
        self.client.force_authenticate(user=self.customer)
        add_resp = self.client.post(
            '/api/v1/cart/items/',
            {'variant_id': str(self.variant.id), 'quantity': 2},
            format='json',
        )
        self.assertIn(add_resp.status_code, [status.HTTP_200_OK, status.HTTP_201_CREATED])

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            order_resp = self.client.post(
                '/api/v1/orders/',
                {
                    'payment_method': 'cod',
                    'delivery_phone': '9841001122',
                    'shipping_address': {
                        'recipient_name': 'Aarav Shrestha',
                        'phone': '9841001122',
                        'street': 'Baneshwor',
                        'area': 'Kathmandu-10',
                        'city': 'Kathmandu',
                    },
                },
                format='json',
            )
        self.assertEqual(order_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(mail.outbox), 2)
        recipients = {msg.to[0] for msg in mail.outbox}
        self.assertIn('oyopasal@gmail.com', recipients)
        self.assertIn('buyer.real@example.com', recipients)
        for sent in mail.outbox:
            self.assertEqual(sent.from_email, 'OyoPasal <support@oyopasal.com>')
            self.assertTrue(len(sent.alternatives) > 0 and sent.alternatives[0][1] == 'text/html')

        # Now verify an SMTP outage never causes POST /api/v1/orders/ to fail with 500
        self.client.post(
            '/api/v1/cart/items/',
            {'variant_id': str(self.variant.id), 'quantity': 1},
            format='json',
        )
        with patch('django.core.mail.EmailMultiAlternatives.send', side_effect=smtplib.SMTPException('Simulated SMTP outage')):
            with self.captureOnCommitCallbacks(execute=True):
                resilient_resp = self.client.post(
                    '/api/v1/orders/',
                    {
                        'payment_method': 'cod',
                        'delivery_phone': '9841001122',
                        'shipping_address': {
                            'recipient_name': 'Aarav Shrestha',
                            'phone': '9841001122',
                            'street': 'Baneshwor',
                            'area': 'Kathmandu-10',
                            'city': 'Kathmandu',
                        },
                    },
                    format='json',
                )
        self.assertEqual(resilient_resp.status_code, status.HTTP_201_CREATED)

    def test_customer_order_confirmation_handles_smtp_exception_gracefully(self):
        order = Order.objects.create(
            order_number='ORD-CUST-SAFE-01',
            customer=self.customer,
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('950.00'),
            delivery_total=Decimal('0.00'),
            tax_total=Decimal('0.00'),
            grand_total=Decimal('950.00'),
            payment_method='COD',
            delivery_phone='9841001122',
            shipping_address_snapshot={'recipient_name': 'Aarav Shrestha', 'city': 'Kathmandu'},
        )
        sub = VendorSubOrder.objects.create(
            parent_order=order,
            sub_order_number='SUB-CUST-SAFE-01',
            vendor=self.vendor,
            store=self.store,
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('950.00'),
            vendor_net_amount=Decimal('855.00'),
        )
        OrderItem.objects.create(
            sub_order=sub,
            store=self.store,
            variant=self.variant,
            product_name='Basmati Rice 5kg',
            variant_sku='RICE-5KG-V1',
            unit_price=Decimal('950.00'),
            quantity=1,
            total_price=Decimal('950.00'),
        )

        with patch('django.core.mail.EmailMultiAlternatives.send', side_effect=smtplib.SMTPConnectError(421, 'Down')):
            outcome = send_customer_order_confirmation(order)
        self.assertFalse(outcome.get('success'))
        self.assertIn('Down', outcome.get('error', ''))

    def test_seller_forgot_password_otp_request_and_confirm_via_username_and_recovery_email(self):
        mail.outbox.clear()
        req_resp = self.client.post(
            '/api/v1/auth/seller/forgot-password/request/',
            {'identifier': 'freshmart_seller'},
            format='json',
        )
        self.assertEqual(req_resp.status_code, status.HTTP_200_OK)
        self.assertTrue(req_resp.data['success'])
        self.assertEqual(req_resp.data['masked_email'], 'oy******@gmail.com')
        self.assertEqual(len(mail.outbox), 1)
        otp_email = mail.outbox[0]
        self.assertEqual(otp_email.to, ['oyopasal@gmail.com'])
        self.assertEqual(otp_email.from_email, 'OyoPasal <support@oyopasal.com>')

        otp_record = SellerPasswordResetOTP.objects.filter(user=self.seller_user, is_used=False).first()
        self.assertIsNotNone(otp_record)
        self.assertEqual(len(otp_record.otp_code), 6)
        self.assertIn(otp_record.otp_code, otp_email.body)

        # Wrong OTP rejected
        bad_resp = self.client.post(
            '/api/v1/auth/seller/forgot-password/confirm/',
            {'identifier': 'oyopasal@gmail.com', 'otp': '000000' if otp_record.otp_code != '000000' else '111111', 'new_password': 'NewStrongPassword#99'},
            format='json',
        )
        self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Valid OTP updates password via recovery_email identifier
        ok_resp = self.client.post(
            '/api/v1/auth/seller/forgot-password/confirm/',
            {'identifier': 'oyopasal@gmail.com', 'otp': otp_record.otp_code, 'new_password': 'NewStrongPassword#99'},
            format='json',
        )
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.seller_user.refresh_from_db()
        self.assertTrue(self.seller_user.check_password('NewStrongPassword#99'))

        # Replay of used OTP rejected
        replay_resp = self.client.post(
            '/api/v1/auth/seller/forgot-password/confirm/',
            {'identifier': 'freshmart_seller', 'otp': otp_record.otp_code, 'new_password': 'AnotherPassword#88'},
            format='json',
        )
        self.assertEqual(replay_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Expired OTP rejected
        SellerPasswordResetOTP.objects.create(
            user=self.seller_user,
            target_email='oyopasal@gmail.com',
            otp_code='654321',
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        exp_resp = self.client.post(
            '/api/v1/auth/seller/forgot-password/confirm/',
            {'identifier': 'freshmart_seller', 'otp': '654321', 'new_password': 'ExpiredPassword#77'},
            format='json',
        )
        self.assertEqual(exp_resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_management_command_test_email_success_and_smtp_error_diagnostics(self):
        mail.outbox.clear()
        out = StringIO()
        call_command('test_email', 'oyopasal@gmail.com', stdout=out)
        self.assertIn('SUCCESS:', out.getvalue())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['oyopasal@gmail.com'])
        self.assertEqual(mail.outbox[0].from_email, 'OyoPasal <support@oyopasal.com>')

        err = StringIO()
        with patch('django.core.mail.EmailMultiAlternatives.send', side_effect=smtplib.SMTPAuthenticationError(535, b'Bad credentials')):
            with self.assertRaises(CommandError) as ctx:
                call_command('test_email', 'oyopasal@gmail.com', stdout=StringIO(), stderr=err)
        self.assertIn('authentication failed', str(ctx.exception).lower())

    def test_password_reset_request_sends_link_and_confirm_accepts_uidb64_email_or_username(self):
        mail.outbox.clear()
        req_resp = self.client.post(
            '/api/v1/auth/password-reset/',
            {'email': 'buyer.real@example.com'},
            format='json',
        )
        self.assertEqual(req_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('/reset-password?uidb64=', mail.outbox[0].body)
        self.assertIn('&token=', mail.outbox[0].body)

        # 1. Confirm using base64-encoded user.pk
        uidb64 = urlsafe_base64_encode(force_bytes(self.customer.pk))
        token = default_token_generator.make_token(self.customer)
        ok_b64 = self.client.post(
            '/api/v1/auth/password-reset-confirm/',
            {'uidb64': uidb64, 'token': token, 'new_password': 'CustomerReset#2026A'},
            format='json',
        )
        self.assertEqual(ok_b64.status_code, status.HTTP_200_OK)
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.check_password('CustomerReset#2026A'))

        # 2. Confirm using raw email passed in uidb64 (fallback path)
        token_email_fallback = default_token_generator.make_token(self.customer)
        ok_raw_email = self.client.post(
            '/api/v1/auth/password-reset-confirm/',
            {'uidb64': 'buyer.real@example.com', 'token': token_email_fallback, 'new_password': 'CustomerReset#2026B'},
            format='json',
        )
        self.assertEqual(ok_raw_email.status_code, status.HTTP_200_OK)
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.check_password('CustomerReset#2026B'))

        # 3. Confirm using seller username or recovery email passed in uidb64
        seller_token = default_token_generator.make_token(self.seller_user)
        ok_seller_username = self.client.post(
            '/api/v1/auth/password-reset-confirm/',
            {'uidb64': 'freshmart_seller', 'token': seller_token, 'new_password': 'SellerReset#2026C'},
            format='json',
        )
        self.assertEqual(ok_seller_username.status_code, status.HTTP_200_OK)
        self.seller_user.refresh_from_db()
        self.assertTrue(self.seller_user.check_password('SellerReset#2026C'))

        # 4. Invalid token still rejected cleanly with INVALID_TOKEN
        bad_resp = self.client.post(
            '/api/v1/auth/password-reset-confirm/',
            {'uidb64': 'buyer.real@example.com', 'token': 'invalid-token-value', 'new_password': 'CustomerReset#2026D'},
            format='json',
        )
        self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_resp.data['error']['code'], 'INVALID_TOKEN')
