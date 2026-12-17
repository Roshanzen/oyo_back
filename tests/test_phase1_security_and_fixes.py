from decimal import Decimal
import tempfile
from pathlib import Path
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import UserRole
from apps.catalogue.models import Category, Product, ProductStatus, ProductVariant
from apps.common.services.imagekit_service import ImageKitService
from apps.customers.models import Address, CustomerProfile
from apps.delivery.models import DeliveryAgent, DeliveryAssignment, RiderApplication, RiderDocument, RiderDocumentType, RiderVerificationStatus, RiderAccountStatus
from apps.orders.models import Order, OrderStatus, VendorSubOrder
from apps.refunds.models import Refund, RefundStatus
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse

User = get_user_model()


class Phase1SecurityAndEndpointFixesTests(APITestCase):
    def setUp(self):
        self.password = 'Phase1Pass123!'
        self.superuser = User.objects.create_superuser(
            email='p1_super@oyopasal.com',
            password=self.password,
        )
        self.customer = User.objects.create_user(
            email='p1_cust@oyopasal.com',
            password=self.password,
            role=UserRole.CUSTOMER,
            is_verified=True,
        )
        self.other_customer = User.objects.create_user(
            email='p1_other@oyopasal.com',
            password=self.password,
            role=UserRole.CUSTOMER,
            is_verified=True,
        )
        self.vendor_user1 = User.objects.create_user(
            email='p1_vendor1@oyopasal.com',
            password=self.password,
            role=UserRole.VENDOR_OWNER,
            is_verified=True,
        )
        self.vendor1 = VendorProfile.objects.create(
            user=self.vendor_user1,
            business_name='Phase1 Vendor One',
            slug='p1-vendor-one',
            status=VendorStatus.APPROVED,
        )
        self.store1 = Store.objects.create(
            vendor=self.vendor1,
            name='P1 Store One',
            slug='p1-store-one',
            is_active=True,
            is_verified=True,
        )
        self.vendor_user2 = User.objects.create_user(
            email='p1_vendor2@oyopasal.com',
            password=self.password,
            role=UserRole.VENDOR_OWNER,
            is_verified=True,
        )
        self.vendor2 = VendorProfile.objects.create(
            user=self.vendor_user2,
            business_name='Phase1 Vendor Two',
            slug='p1-vendor-two',
            status=VendorStatus.APPROVED,
        )
        self.store2 = Store.objects.create(
            vendor=self.vendor2,
            name='P1 Store Two',
            slug='p1-store-two',
            is_active=True,
            is_verified=True,
        )
        self.category = Category.objects.create(name='P1 Cat', slug='p1-cat', is_active=True)
        self.product2 = Product.objects.create(
            vendor=self.vendor2,
            store=self.store2,
            category=self.category,
            name='Vendor2 Product',
            slug='vendor2-product',
            base_sku='P1-V2-SKU',
            status=ProductStatus.APPROVED,
        )
        self.variant2 = ProductVariant.objects.create(
            product=self.product2,
            sku='P1-V2-VAR',
            selling_price=Decimal('250.00'),
            regular_price=Decimal('300.00'),
            is_active=True,
        )
        self.warehouse1 = Warehouse.objects.create(
            vendor=self.vendor1,
            name='Vendor1 Hub',
            code='P1-HUB-1',
            district='Kathmandu',
            city='Kathmandu',
            address_line='Patan',
        )

    def test_protected_media_cannot_be_accessed_under_public_media_url(self):
        with tempfile.TemporaryDirectory() as tmp_priv, tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(PRIVATE_STORAGE_ROOT=Path(tmp_priv), MEDIA_ROOT=Path(tmp_media)):
                app = RiderApplication.objects.create(
                    applicant_user=self.other_customer,
                    full_name='Private Rider',
                    phone='9841112233',
                    email='priv_rider@oyopasal.com',
                    vehicle_type='MOTORBIKE',
                    vehicle_number='BA-1-PA-9999',
                )
                doc = RiderDocument.objects.create(
                    application=app,
                    document_type=RiderDocumentType.IDENTITY,
                    file=SimpleUploadedFile('id_front.pdf', b'%PDF-1.4 sample', content_type='application/pdf'),
                    mime_type='application/pdf',
                )
                self.assertTrue(Path(doc.file.path).is_file())
                self.assertTrue(str(doc.file.path).startswith(tmp_priv))

                direct_res = self.client.get(f'/media/{doc.file.name}')
                self.assertEqual(direct_res.status_code, status.HTTP_403_FORBIDDEN)

                proof_direct_res = self.client.get('/media/protected_delivery_proofs/secret.jpg')
                self.assertEqual(proof_direct_res.status_code, status.HTTP_403_FORBIDDEN)

                # Unrelated customer denied via protected download view too
                self.client.force_authenticate(user=self.customer)
                dl_denied = self.client.get(f'/api/v1/delivery/documents/{doc.id}/download/')
                self.assertEqual(dl_denied.status_code, status.HTTP_403_FORBIDDEN)

                # Superuser permitted
                self.client.force_authenticate(user=self.superuser)
                dl_ok = self.client.get(f'/api/v1/delivery/documents/{doc.id}/download/')
                self.assertEqual(dl_ok.status_code, status.HTTP_200_OK)
                dl_ok.close()

    def test_warehouse_permissions_block_customers_and_isolate_vendors(self):
        self.client.force_authenticate(user=self.customer)
        get_res = self.client.get('/api/v1/warehouses/')
        self.assertEqual(get_res.status_code, status.HTTP_403_FORBIDDEN)

        post_res = self.client.post('/api/v1/warehouses/', {
            'name': 'Unauthorized Hub',
            'code': 'UNAUTH-01',
            'district': 'Kathmandu',
            'city': 'Kathmandu',
            'address_line': 'Thamel',
        })
        self.assertEqual(post_res.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(Warehouse.objects.filter(code='UNAUTH-01').exists())

        self.client.force_authenticate(user=self.vendor_user1)
        v_post = self.client.post('/api/v1/warehouses/', {
            'name': 'Vendor1 Depot',
            'code': 'V1-DEPOT-99',
            'district': 'Lalitpur',
            'city': 'Patan',
            'address_line': 'Jawalakhel',
        })
        self.assertEqual(v_post.status_code, status.HTTP_201_CREATED)
        created = Warehouse.objects.get(code='V1-DEPOT-99')
        self.assertEqual(created.vendor_id, self.vendor1.id)

    def test_vendor_inventory_create_rejects_other_vendors_variant(self):
        self.client.force_authenticate(user=self.vendor_user1)
        res = self.client.post('/api/v1/inventory/', {
            'warehouse': str(self.warehouse1.id),
            'variant': str(self.variant2.id),
            'quantity_on_hand': 10,
        })
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_customer_order_refund_endpoint_creates_refund_and_validates(self):
        order = Order.objects.create(
            order_number='ORD-P1-REF-01',
            customer=self.customer,
            status=OrderStatus.DELIVERED,
            subtotal=Decimal('500.00'),
            grand_total=Decimal('500.00'),
            payment_method='COD',
        )
        self.client.force_authenticate(user=self.customer)

        bad_amt = self.client.post(f'/api/v1/orders/{order.id}/refund/', {'reason': 'Damaged', 'amount': 9999})
        self.assertEqual(bad_amt.status_code, status.HTTP_400_BAD_REQUEST)

        ok = self.client.post(f'/api/v1/orders/{order.id}/refund/', {'reason': 'Item spoiled', 'amount': 500})
        self.assertEqual(ok.status_code, status.HTTP_201_CREATED)
        self.assertTrue(Refund.objects.filter(order=order, status=RefundStatus.PENDING, amount=Decimal('500.00')).exists())

        dup = self.client.post(f'/api/v1/orders/{order.id}/refund/', {'reason': 'Duplicate'})
        self.assertEqual(dup.status_code, status.HTTP_400_BAD_REQUEST)

    def test_admin_vendor_kyc_enforces_403_and_allows_superuser(self):
        self.client.force_authenticate(user=self.customer)
        res_list = self.client.get('/api/v1/vendors/admin/kyc/')
        self.assertEqual(res_list.status_code, status.HTTP_403_FORBIDDEN)

        res_post = self.client.post(f'/api/v1/vendors/admin/{self.vendor1.id}/verify-kyc/', {'status': 'APPROVED'})
        self.assertEqual(res_post.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.superuser)
        ok_list = self.client.get('/api/v1/vendors/admin/kyc/?status=APPROVED')
        self.assertEqual(ok_list.status_code, status.HTTP_200_OK)

    def test_imagekit_auth_settings_and_account_address_set_default_and_assign_rider(self):
        with override_settings(IMAGEKIT_PRIVATE_KEY='test-priv-key', IMAGEKIT_PUBLIC_KEY='test-pub-key'):
            auth = ImageKitService.get_client_upload_auth()
            self.assertEqual(auth['publicKey'], 'test-pub-key')
            self.assertTrue(auth['signature'])

        profile, _ = CustomerProfile.objects.get_or_create(user=self.customer)
        addr1 = Address.objects.create(
            customer=profile,
            title='Home',
            recipient_name='Customer',
            recipient_phone='9841234567',
            province='BAGMATI',
            district='Kathmandu',
            municipality='Kathmandu',
            tole_street='Baneshwor',
            is_default_shipping=True,
        )
        addr2 = Address.objects.create(
            customer=profile,
            title='Office',
            recipient_name='Customer',
            recipient_phone='9841234567',
            province='BAGMATI',
            district='Kathmandu',
            municipality='Kathmandu',
            tole_street='Thamel',
            is_default_shipping=False,
        )
        self.client.force_authenticate(user=self.customer)
        set_def = self.client.post(f'/api/v1/account/addresses/{addr2.id}/set-default/', {'type': 'shipping'})
        self.assertEqual(set_def.status_code, status.HTTP_200_OK)
        addr2.refresh_from_db()
        addr1.refresh_from_db()
        self.assertTrue(addr2.is_default_shipping)
        self.assertFalse(addr1.is_default_shipping)

        # Admin assign rider fallback endpoint
        rider_user = User.objects.create_user(
            email='p1_rider@oyopasal.com',
            password=self.password,
            role=UserRole.DELIVERY_RIDER,
            is_verified=True,
        )
        agent = DeliveryAgent.objects.create(
            user=rider_user,
            rider_code='RDR-P1-01',
            full_name='P1 Rider',
            phone='9841009988',
            email='p1_rider@oyopasal.com',
            vehicle_number='BA-9-PA-1234',
            verification_status=RiderVerificationStatus.APPROVED,
            account_status=RiderAccountStatus.ACTIVE,
            is_online=True,
        )
        order = Order.objects.create(
            order_number='ORD-P1-ASG-01',
            customer=self.customer,
            status=OrderStatus.PACKED,
            subtotal=Decimal('250.00'),
            grand_total=Decimal('250.00'),
            payment_method='COD',
        )
        sub = VendorSubOrder.objects.create(
            parent_order=order,
            sub_order_number='SUB-P1-ASG-01',
            vendor=self.vendor1,
            store=self.store1,
            store_name_snapshot='P1 Store One',
            subtotal=Decimal('250.00'),
            vendor_net_amount=Decimal('225.00'),
            status=OrderStatus.PACKED,
        )
        self.client.force_authenticate(user=self.superuser)
        assign_res = self.client.post(
            f'/api/v1/admin/orders/{order.id}/assign-rider/',
            {'agent_id': str(agent.id)},
        )
        self.assertEqual(assign_res.status_code, status.HTTP_200_OK)
        self.assertTrue(DeliveryAssignment.objects.filter(sub_order=sub, agent=agent).exists())
