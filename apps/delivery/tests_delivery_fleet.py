import io
import re
import uuid
from decimal import Decimal
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User, UserRole
from apps.catalogue.models import Category, Product, ProductStatus, ProductVariant
from apps.delivery.models import (
    CODSettlement,
    CODSettlementStatus,
    DeliveryAgent,
    DeliveryAssignment,
    DeliveryAssignmentStatus,
    DeliveryAttempt,
    DeliveryOTP,
    DeliveryProof,
    DeliverySettings,
    DeliveryZone,
    RiderApplication,
    RiderApplicationStatus,
    RiderDocument,
    RiderEarning,
    RiderLocation,
)
from apps.delivery.services import DeliveryDispatchService, RiderOnboardingService
from apps.inventory.models import InventoryItem
from apps.notifications.models import Notification
from apps.orders.models import Order, OrderItem, OrderStatus, VendorSubOrder
from apps.orders.services import OrderService
from apps.payments.models import FinancialLedgerEntry
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse


class CompleteDeliveryFleetSystemTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_superuser(
            email='fleet_admin@oyopasal.com',
            password='AdminPassword123!',
            first_name='Fleet',
            last_name='Admin',
        )
        self.customer = User.objects.create_user(
            email='cust_delivery@oyopasal.com',
            password='CustPassword123!',
            first_name='Sita',
            last_name='Thapa',
            phone_number='9841001122',
            role=UserRole.CUSTOMER,
        )

        # Vendor 1 + Store 1
        self.v_user1 = User.objects.create_user(
            email='vendor1_dlv@oyopasal.com',
            password='VendorPassword123!',
            first_name='Ram',
            last_name='Merchant',
            role=UserRole.VENDOR_OWNER,
        )
        self.vendor1 = VendorProfile.objects.create(
            user=self.v_user1,
            business_name='Himalayan Store 1',
            slug=f'himalayan-1-{uuid.uuid4().hex[:5]}',
            status=VendorStatus.APPROVED,
        )
        self.store1 = Store.objects.create(
            vendor=self.vendor1,
            name='Himalayan Store 1 Patan',
            slug=f'store1-{uuid.uuid4().hex[:5]}',
            address='Mangalbazar, Lalitpur',
            latitude=Decimal('27.6720000'),
            longitude=Decimal('85.3250000'),
            is_verified=True,
        )

        # Vendor 2 + Store 2
        self.v_user2 = User.objects.create_user(
            email='vendor2_dlv@oyopasal.com',
            password='VendorPassword123!',
            first_name='Hari',
            last_name='Tech',
            role=UserRole.VENDOR_OWNER,
        )
        self.vendor2 = VendorProfile.objects.create(
            user=self.v_user2,
            business_name='TechZone Store 2',
            slug=f'techzone-2-{uuid.uuid4().hex[:5]}',
            status=VendorStatus.APPROVED,
        )
        self.store2 = Store.objects.create(
            vendor=self.vendor2,
            name='TechZone New Road',
            slug=f'store2-{uuid.uuid4().hex[:5]}',
            address='New Road, Kathmandu',
            latitude=Decimal('27.7033000'),
            longitude=Decimal('85.3120000'),
            is_verified=True,
        )

        self.cat = Category.objects.create(name='Electronics Test', slug=f'elec-{uuid.uuid4().hex[:5]}')
        self.prod1 = Product.objects.create(
            vendor=self.vendor1, store=self.store1, category=self.cat,
            name='Craft Item', slug=f'craft-{uuid.uuid4().hex[:5]}',
            base_sku=f'SKU1-{uuid.uuid4().hex[:5]}', status=ProductStatus.APPROVED,
        )
        self.var1 = ProductVariant.objects.create(
            product=self.prod1, sku=f'V1-{uuid.uuid4().hex[:5]}',
            regular_price=Decimal('1000.00'), selling_price=Decimal('800.00'), is_active=True,
        )
        self.prod2 = Product.objects.create(
            vendor=self.vendor2, store=self.store2, category=self.cat,
            name='USB Cable', slug=f'usb-{uuid.uuid4().hex[:5]}',
            base_sku=f'SKU2-{uuid.uuid4().hex[:5]}', status=ProductStatus.APPROVED,
        )
        self.var2 = ProductVariant.objects.create(
            product=self.prod2, sku=f'V2-{uuid.uuid4().hex[:5]}',
            regular_price=Decimal('500.00'), selling_price=Decimal('400.00'), is_active=True,
        )

        DeliverySettings.objects.create(
            singleton_key='default',
            default_rider_base_fee=Decimal('60.00'),
            rider_commission_percentage=Decimal('80.00'),
            require_otp_for_delivery=True,
            require_photo_proof=False,
            max_active_assignments_per_rider=3,
        )

    def _create_approved_rider(self, email='rider1@oyopasal.com', phone='9801112233', online=True):
        u = User.objects.create_user(
            email=email,
            password='RiderPassword123!',
            first_name='Ramesh',
            last_name='Pandey',
            phone_number=phone,
            role=UserRole.DELIVERY_RIDER,
            is_verified=True,
        )
        agent = DeliveryAgent.objects.create(
            user=u,
            rider_code=f"OYO-RDR-{uuid.uuid4().hex[:4].upper()}",
            full_name=f"{u.first_name} {u.last_name}",
            phone=phone,
            email=email,
            vehicle_type='ELECTRIC_SCOOTER',
            vehicle_number='BA 2 PA 4455',
            license_number='LIC-9911',
            verification_status='APPROVED',
            account_status='ACTIVE',
            availability_status='AVAILABLE' if online else 'OFFLINE',
            is_online=online,
            current_lat=Decimal('27.6730000') if online else None,
            current_lng=Decimal('85.3240000') if online else None,
        )
        return u, agent

    def _create_split_order(self):
        order = Order.objects.create(
            order_number=f"ORD-TEST-{uuid.uuid4().hex[:6].upper()}",
            customer=self.customer,
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('1200.00'),
            delivery_total=Decimal('100.00'),
            tax_total=Decimal('0.00'),
            grand_total=Decimal('1300.00'),
            payment_method='COD',
            payment_status='UNPAID',
            shipping_address_snapshot={
                'recipient_name': 'Sita Thapa',
                'recipient_phone': '9841001122',
                'tole_street': 'Jhamsikhel',
                'municipality': 'Lalitpur',
                'district': 'Lalitpur',
                'latitude': 27.6805,
                'longitude': 85.3102,
            },
        )
        sub1 = VendorSubOrder.objects.create(
            parent_order=order,
            sub_order_number=f"SUB-{order.order_number}-V01",
            vendor=self.vendor1,
            store=self.store1,
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('800.00'),
            delivery_fee=Decimal('50.00'),
        )
        OrderItem.objects.create(
            sub_order=sub1, store=self.store1, variant=self.var1,
            product_name=self.prod1.name, variant_sku=self.var1.sku,
            unit_price=Decimal('800.00'), quantity=1, total_price=Decimal('800.00'),
        )
        sub2 = VendorSubOrder.objects.create(
            parent_order=order,
            sub_order_number=f"SUB-{order.order_number}-V02",
            vendor=self.vendor2,
            store=self.store2,
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('400.00'),
            delivery_fee=Decimal('50.00'),
        )
        OrderItem.objects.create(
            sub_order=sub2, store=self.store2, variant=self.var2,
            product_name=self.prod2.name, variant_sku=self.var2.sku,
            unit_price=Decimal('400.00'), quantity=1, total_price=Decimal('400.00'),
        )
        return order, sub1, sub2

    def test_01_rider_onboarding_approval_document_security_and_activation(self):
        id_file = SimpleUploadedFile('citizenship.png', b'\x89PNG\r\n\x1a\nfakebytes', content_type='image/png')
        lic_file = SimpleUploadedFile('license.png', b'\x89PNG\r\n\x1a\nfakebytes', content_type='image/png')
        resp = self.client.post(
            '/api/v1/delivery/applications/apply/',
            data={
                'full_name': 'Nabin Gurung',
                'email': 'nabin.rider@oyopasal.com',
                'phone': '9812345678',
                'address': 'Baneshwor, Kathmandu',
                'district': 'Kathmandu',
                'vehicle_type': 'ELECTRIC_SCOOTER',
                'vehicle_number': 'BA 9 PA 1234',
                'license_number': '01-99-001122',
                'identity_document': id_file,
                'driving_license': lic_file,
            },
            format='multipart',
        )
        self.assertEqual(resp.status_code, 201)
        app_id = resp.data['data']['id']
        app_num = resp.data['application_number']

        # Admin received notification
        self.assertTrue(Notification.objects.filter(recipient=self.admin, title__icontains='Nabin Gurung').exists())

        # Rider cannot log in before approval
        login_before = self.client.post(
            '/api/v1/auth/login-rider/',
            data={'identifier': 'nabin.rider@oyopasal.com', 'password': 'AnyPassword123!'},
            format='json',
        )
        self.assertIn(login_before.status_code, [401, 403])

        # Protected document access blocked for customer & anonymous
        doc = RiderDocument.objects.filter(application_id=app_id).first()
        self.assertIsNotNone(doc)
        anon_doc = self.client.get(f'/api/v1/delivery/documents/{doc.id}/download/')
        self.assertEqual(anon_doc.status_code, 401)
        self.client.force_authenticate(user=self.customer)
        cust_doc = self.client.get(f'/api/v1/delivery/documents/{doc.id}/download/')
        self.assertEqual(cust_doc.status_code, 403)

        # Admin verifies doc & approves application
        self.client.force_authenticate(user=self.admin)
        admin_doc = self.client.get(f'/api/v1/delivery/documents/{doc.id}/download/')
        self.assertEqual(admin_doc.status_code, 200)

        verif_resp = self.client.post(
            f'/api/v1/delivery/admin/documents/{doc.id}/verify/',
            data={'verification_status': 'VERIFIED'},
            format='json',
        )
        self.assertEqual(verif_resp.status_code, 200)

        approve_resp = self.client.post(
            f'/api/v1/delivery/admin/applications/{app_id}/approve/',
            data={'notes': 'KYC clean'},
            format='json',
        )
        self.assertEqual(approve_resp.status_code, 200)
        act_url = approve_resp.data.get('activation_url') or ''
        if 'token=' in act_url:
            token = act_url.split('token=')[1]
        else:
            # Extract secure invitation token from dispatched activation email
            email_body = mail.outbox[-1].body
            m = re.search(r'token=([A-Za-z0-9_\-]+)', email_body)
            self.assertIsNotNone(m)
            token = m.group(1)

        # Track application
        self.client.force_authenticate(user=None)
        track_resp = self.client.post(
            '/api/v1/delivery/applications/track/',
            data={'application_number': app_num, 'email': 'nabin.rider@oyopasal.com'},
            format='json',
        )
        self.assertEqual(track_resp.status_code, 200)
        self.assertEqual(track_resp.data['data']['status'], RiderApplicationStatus.INVITATION_SENT)

        # Activate with secure password
        act_resp = self.client.post(
            '/api/v1/delivery/activation/activate/',
            data={'token': token, 'password': 'StrongRiderPass123!', 'confirm_password': 'StrongRiderPass123!'},
            format='json',
        )
        self.assertEqual(act_resp.status_code, 200)

        # Login succeeds on /auth/login-rider/, fails on customer /auth/login/
        rider_login = self.client.post(
            '/api/v1/auth/login-rider/',
            data={'identifier': 'nabin.rider@oyopasal.com', 'password': 'StrongRiderPass123!'},
            format='json',
        )
        self.assertEqual(rider_login.status_code, 200)
        self.assertTrue(rider_login.data['user']['has_rider_access'])

        cust_portal_attempt = self.client.post(
            '/api/v1/auth/login/',
            data={'phone_or_email': 'nabin.rider@oyopasal.com', 'password': 'StrongRiderPass123!'},
            format='json',
        )
        self.assertEqual(cust_portal_attempt.status_code, 403)

    def test_02_permission_isolation_for_rider_and_admin_endpoints(self):
        rider1_user, rider1 = self._create_approved_rider('r1@oyopasal.com', '9800000011')
        rider2_user, rider2 = self._create_approved_rider('r2@oyopasal.com', '9800000022')
        order, sub1, _ = self._create_split_order()
        asg = DeliveryDispatchService.assign_rider(sub1.id, rider1.id, self.admin)

        # Customer blocked from admin & rider endpoints
        self.client.force_authenticate(user=self.customer)
        self.assertEqual(self.client.get('/api/v1/delivery/admin/dashboard/').status_code, 403)
        self.assertEqual(self.client.get('/api/v1/delivery/rider/dashboard/').status_code, 403)

        # Rider 2 blocked from Rider 1's assignment & admin dashboard
        self.client.force_authenticate(user=rider2_user)
        self.assertEqual(self.client.get('/api/v1/delivery/admin/dashboard/').status_code, 403)
        self.assertEqual(self.client.get(f'/api/v1/delivery/rider/assignments/{asg.id}/').status_code, 403)
        self.assertEqual(self.client.post(f'/api/v1/delivery/rider/assignments/{asg.id}/accept/').status_code, 403)

    def test_03_split_order_end_to_end_delivery_otp_cod_and_earnings(self):
        rider_user, rider = self._create_approved_rider('r_e2e@oyopasal.com', '9800000033', online=True)
        order, sub1, sub2 = self._create_split_order()

        # 1. Vendors pack and mark suborders ready for pickup -> creates 2 independent assignments
        OrderService.transition_suborder(sub1.id, OrderStatus.PACKED, self.v_user1)
        OrderService.transition_suborder(sub1.id, OrderStatus.READY_FOR_DISPATCH, self.v_user1)
        OrderService.transition_suborder(sub2.id, OrderStatus.PACKED, self.v_user2)
        OrderService.transition_suborder(sub2.id, OrderStatus.READY_FOR_DISPATCH, self.v_user2)

        self.assertEqual(DeliveryAssignment.objects.filter(parent_order=order).count(), 2)
        asg1 = DeliveryAssignment.objects.get(sub_order=sub1)
        asg2 = DeliveryAssignment.objects.get(sub_order=sub2)
        self.assertNotEqual(asg1.pickup_store_name, asg2.pickup_store_name)

        # Duplicate active assignment check
        asg1_dup_check = DeliveryDispatchService.ensure_assignment_for_suborder(sub1)
        self.assertEqual(asg1.id, asg1_dup_check.id)

        # 2. Admin auto-assigns suborder 1 and manually assigns suborder 2
        self.client.force_authenticate(user=self.admin)
        auto_resp = self.client.post(f'/api/v1/delivery/admin/assignments/{asg1.id}/auto-assign/', format='json')
        self.assertEqual(auto_resp.status_code, 200)
        asg1.refresh_from_db()
        self.assertEqual(asg1.agent_id, rider.id)
        self.assertEqual(asg1.status, DeliveryAssignmentStatus.ASSIGNED_TO_RIDER)

        # 3. Rider accepts, sends valid GPS, picks up, starts delivery, arrives at customer
        self.client.force_authenticate(user=rider_user)
        self.assertEqual(self.client.post(f'/api/v1/delivery/rider/assignments/{asg1.id}/accept/').status_code, 200)

        # Reject invalid (0,0) GPS
        bad_gps = self.client.post('/api/v1/delivery/rider/location/', data={'lat': 0, 'lng': 0}, format='json')
        self.assertEqual(bad_gps.status_code, 400)

        good_gps = self.client.post(
            '/api/v1/delivery/rider/location/',
            data={'lat': 27.6750, 'lng': 85.3200, 'speed_kmh': 24, 'assignment_id': str(asg1.id)},
            format='json',
        )
        self.assertEqual(good_gps.status_code, 200)
        self.assertTrue(RiderLocation.objects.filter(agent=rider).exists())

        self.assertEqual(self.client.post(f'/api/v1/delivery/rider/assignments/{asg1.id}/arrived-pickup/').status_code, 200)
        self.assertEqual(self.client.post(f'/api/v1/delivery/rider/assignments/{asg1.id}/pickup/').status_code, 200)
        self.assertEqual(self.client.post(f'/api/v1/delivery/rider/assignments/{asg1.id}/start-delivery/').status_code, 200)
        self.assertEqual(self.client.post(f'/api/v1/delivery/rider/assignments/{asg1.id}/arrived-customer/').status_code, 200)

        # Check live customer tracking telemetry reflects real assigned rider GPS
        self.client.force_authenticate(user=self.customer)
        track_resp = self.client.get(f'/api/v1/orders/{order.id}/tracking/')
        self.assertEqual(track_resp.status_code, 200)
        self.assertTrue(track_resp.data['is_live_telemetry'])
        self.assertEqual(track_resp.data['assignment']['agent']['rider_code'], rider.rider_code)

        # Grab issued OTP from customer notification metadata (never plaintext in DeliveryOTP table)
        otp_notif = Notification.objects.filter(
            recipient=self.customer,
            title__startswith='Delivery Verification OTP:',
        ).order_by('-created_at').first()
        self.assertIsNotNone(otp_notif)
        real_otp = otp_notif.metadata['otp_code']

        # Wrong OTP rejected
        self.client.force_authenticate(user=rider_user)
        wrong_complete = self.client.post(
            f'/api/v1/delivery/rider/assignments/{asg1.id}/complete/',
            data={'otp_code': '000000', 'cod_collected': True},
            format='json',
        )
        self.assertEqual(wrong_complete.status_code, 400)

        # Correct OTP completes delivery, syncs sub1 -> DELIVERED, creates RiderEarning
        ok_complete = self.client.post(
            f'/api/v1/delivery/rider/assignments/{asg1.id}/complete/',
            data={'otp_code': real_otp, 'recipient_name': 'Sita Thapa', 'cod_collected': True},
            format='json',
        )
        self.assertEqual(ok_complete.status_code, 200)

        sub1.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(sub1.status, OrderStatus.DELIVERED)
        # Parent order should NOT be DELIVERED yet because sub2 is still READY_FOR_DISPATCH!
        self.assertNotEqual(order.status, OrderStatus.DELIVERED)

        earning = RiderEarning.objects.get(assignment=asg1)
        self.assertEqual(earning.net_earning, Decimal('60.00'))

        # 4. COD Settlement Submission & Verification + Duplicate Prevention
        cod_submit = self.client.post(
            '/api/v1/delivery/rider/cod-settlements/',
            data={'assignment_ids': [str(asg1.id)], 'remarks': 'Handed cash'},
            format='json',
        )
        self.assertEqual(cod_submit.status_code, 201)
        settlement_id = cod_submit.data['settlement']['id']

        # Duplicate COD submission blocked
        cod_dup = self.client.post(
            '/api/v1/delivery/rider/cod-settlements/',
            data={'assignment_ids': [str(asg1.id)]},
            format='json',
        )
        self.assertEqual(cod_dup.status_code, 400)

        self.client.force_authenticate(user=self.admin)
        verify_cod = self.client.post(f'/api/v1/delivery/admin/cod-settlements/{settlement_id}/verify/', format='json')
        self.assertEqual(verify_cod.status_code, 200)
        self.assertEqual(verify_cod.data['settlement']['status'], CODSettlementStatus.VERIFIED)
        self.assertTrue(FinancialLedgerEntry.objects.filter(reference_id=verify_cod.data['settlement']['settlement_reference']).exists())

        # Admin earning payout separate from COD
        pay_earn = self.client.post(f'/api/v1/delivery/admin/earnings/{earning.id}/pay/', data={'payout_reference': 'ESW-991'}, format='json')
        self.assertEqual(pay_earn.status_code, 200)
        self.assertEqual(pay_earn.data['earning']['status'], 'PAID')

    def test_04_failed_delivery_cancel_with_reason_and_admin_dashboard_csv(self):
        rider_user, rider = self._create_approved_rider('r_fail@oyopasal.com', '9800000044', online=True)
        order, sub1, sub2 = self._create_split_order()
        asg1 = DeliveryDispatchService.assign_rider(sub1.id, rider.id, self.admin)
        asg2 = DeliveryDispatchService.assign_rider(sub2.id, rider.id, self.admin)

        # Rider reports failed delivery on asg1
        self.client.force_authenticate(user=rider_user)
        fail_resp = self.client.post(
            f'/api/v1/delivery/rider/assignments/{asg1.id}/failed/',
            data={'failure_reason': 'CUSTOMER_UNAVAILABLE', 'explanation': 'Phone switched off', 'return_to_vendor': True},
            format='json',
        )
        self.assertEqual(fail_resp.status_code, 200)
        asg1.refresh_from_db()
        self.assertEqual(asg1.status, DeliveryAssignmentStatus.RETURN_TO_VENDOR)
        self.assertTrue(DeliveryAttempt.objects.filter(assignment=asg1, failure_reason='CUSTOMER_UNAVAILABLE').exists())

        # Admin cancellation requires mandatory reason
        self.client.force_authenticate(user=self.admin)
        bad_cancel = self.client.post(f'/api/v1/delivery/admin/assignments/{asg2.id}/cancel/', data={'reason': ''}, format='json')
        self.assertEqual(bad_cancel.status_code, 400)
        ok_cancel = self.client.post(
            f'/api/v1/delivery/admin/assignments/{asg2.id}/cancel/',
            data={'reason': 'Customer requested store pickup instead'},
            format='json',
        )
        self.assertEqual(ok_cancel.status_code, 200)
        asg2.refresh_from_db()
        self.assertEqual(asg2.status, DeliveryAssignmentStatus.CANCELLED)

        # Dashboard & CSV Report reflect exact DB counts
        dash_resp = self.client.get('/api/v1/delivery/admin/dashboard/')
        self.assertEqual(dash_resp.status_code, 200)
        kpis = dash_resp.data['data']['kpis']
        self.assertEqual(kpis['total_registered_riders'], 1)
        self.assertEqual(kpis['failed_deliveries'], 1)
        self.assertEqual(kpis['cancelled_deliveries'], 1)

        csv_resp = self.client.get('/api/v1/delivery/admin/reports/?export=csv')
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn('text/csv', csv_resp['Content-Type'])
        self.assertIn(asg1.assignment_number, csv_resp.content.decode('utf-8'))
