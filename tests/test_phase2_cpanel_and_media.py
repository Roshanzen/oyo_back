import base64
from datetime import timedelta
from decimal import Decimal
import io
from pathlib import Path
import tempfile
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import UserRole
from apps.analytics.services import AnalyticsService
from apps.catalogue.models import Category, Product, ProductStatus, ProductVariant
from apps.inventory.models import InventoryItem, StockReservation
from apps.inventory.services import InventoryService
from apps.orders.models import Order, OrderStatus, VendorSubOrder
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.vendors.services import VendorDashboardService
from apps.warehouse.models import Warehouse
from config import ensure_mysql_driver

User = get_user_model()
VALID_PNG_BYTES = (
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
    b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00'
    b'\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82'
)


class Phase2CpanelAndMediaInfrastructureTests(APITestCase):
    def setUp(self):
        self.password = 'Phase2Pass123!'
        self.customer = User.objects.create_user(
            email='p2_cust@oyopasal.com',
            password=self.password,
            role=UserRole.CUSTOMER,
            is_verified=True,
        )
        self.vendor_user = User.objects.create_user(
            email='p2_vendor@oyopasal.com',
            password=self.password,
            role=UserRole.VENDOR_OWNER,
            is_verified=True,
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name='Phase2 Vendor',
            slug='p2-vendor',
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name='P2 Store',
            slug='p2-store',
            is_active=True,
            is_verified=True,
        )
        self.category = Category.objects.create(name='P2 Cat', slug='p2-cat', is_active=True)
        self.product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.category,
            name='P2 Rice',
            slug='p2-rice',
            base_sku='P2-RICE-01',
            status=ProductStatus.APPROVED,
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku='P2-RICE-01-V1',
            selling_price=Decimal('320.00'),
            regular_price=Decimal('350.00'),
            is_active=True,
        )
        self.warehouse = Warehouse.objects.create(
            vendor=self.vendor,
            name='P2 Hub',
            code='P2-HUB-01',
            district='Kathmandu',
            city='Kathmandu',
            address_line='Baneshwor',
        )
        self.inv_item = InventoryItem.objects.create(
            warehouse=self.warehouse,
            variant=self.variant,
            quantity_on_hand=30,
            quantity_reserved=0,
        )

    def test_mysql_driver_and_passenger_wsgi_importable(self):
        ensure_mysql_driver()
        wsgi_path = Path(__file__).resolve().parent.parent / 'passenger_wsgi.py'
        self.assertTrue(wsgi_path.is_file())
        content = wsgi_path.read_text(encoding='utf-8')
        self.assertIn("DJANGO_SETTINGS_MODULE", content)
        self.assertIn("get_wsgi_application", content)

    def test_media_upload_writes_to_media_root_and_supports_pdf_and_docx_documents(self):
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=Path(tmp_media)):
                self.client.force_authenticate(user=self.vendor_user)

                # Valid PNG image
                img_resp = self.client.post('/api/v1/media/upload/', {
                    'base64': base64.b64encode(VALID_PNG_BYTES).decode(),
                    'filename': 'banner.png',
                })
                self.assertEqual(img_resp.status_code, status.HTTP_201_CREATED)
                img_url = img_resp.data['asset']['url']
                self.assertTrue(img_url.startswith('/uploads/'))
                saved_name = img_url.split('/uploads/')[-1]
                self.assertTrue((Path(tmp_media) / 'uploads' / saved_name).is_file())

                # Serving both /uploads/... and /media/uploads/... works from MEDIA_ROOT
                r1 = self.client.get(img_url)
                r2 = self.client.get(f'/media{img_url}')
                self.assertEqual(r1.status_code, status.HTTP_200_OK)
                self.assertEqual(r2.status_code, status.HTTP_200_OK)
                r1.close()
                r2.close()

                # Valid PDF upload with document upload_kind
                pdf_file = SimpleUploadedFile('reg.pdf', b'%PDF-1.4\n1 0 obj\n', content_type='application/pdf')
                pdf_resp = self.client.post('/api/v1/media/upload/', {
                    'file': pdf_file,
                    'entity_type': 'vendor_document',
                })
                self.assertEqual(pdf_resp.status_code, status.HTTP_201_CREATED)
                self.assertTrue(pdf_resp.data['asset']['url'].startswith('/media/documents/'))
                self.assertEqual(pdf_resp.data['asset']['mime_type'], 'application/pdf')

                # Valid DOCX upload (ZIP magic PK\x03\x04 + .docx extension)
                docx_file = SimpleUploadedFile(
                    'tax_cert.docx',
                    b'PK\x03\x04\x14\x00\x00\x00docx-stub',
                    content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                )
                docx_resp = self.client.post('/api/v1/media/upload/', {
                    'file': docx_file,
                    'upload_kind': 'document',
                })
                self.assertEqual(docx_resp.status_code, status.HTTP_201_CREATED)
                self.assertTrue(docx_resp.data['asset']['url'].endswith('.docx'))

                # Spoofed HTML file disguised as .pdf must be rejected
                fake_pdf = SimpleUploadedFile('evil.pdf', b'<script>alert(1)</script>', content_type='application/pdf')
                bad_resp = self.client.post('/api/v1/media/upload/', {
                    'file': fake_pdf,
                    'upload_kind': 'document',
                })
                self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(bad_resp.data['error']['code'], 'UNSUPPORTED_FILE_TYPE')

                # PDF without document flag/entity_type still rejected cleanly
                plain_pdf = SimpleUploadedFile('raw.pdf', b'%PDF-1.4\n', content_type='application/pdf')
                strict_resp = self.client.post('/api/v1/media/upload/', {'file': plain_pdf})
                self.assertEqual(strict_resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_timezone_safe_sales_trends_without_truncdate(self):
        order = Order.objects.create(
            order_number='ORD-P2-TREND-01',
            customer=self.customer,
            status=OrderStatus.DELIVERED,
            subtotal=Decimal('320.00'),
            grand_total=Decimal('320.00'),
            payment_method='COD',
        )
        VendorSubOrder.objects.create(
            parent_order=order,
            sub_order_number='SUB-P2-TREND-01',
            vendor=self.vendor,
            store=self.store,
            store_name_snapshot='P2 Store',
            subtotal=Decimal('320.00'),
            vendor_net_amount=Decimal('288.00'),
            status=OrderStatus.DELIVERED,
        )

        admin_trends = AnalyticsService.get_sales_trends(days=30)
        vendor_trends = VendorDashboardService.get_sales_trends(self.vendor, days=30)
        self.assertEqual(len(admin_trends), 1)
        self.assertEqual(admin_trends[0]['gmv'], '320.00')
        self.assertEqual(len(vendor_trends), 1)
        self.assertEqual(vendor_trends[0]['gross_sales'], '320.00')
        self.assertEqual(vendor_trends[0]['net_earnings'], '288.00')

    def test_release_expired_reservations_cron_command_and_debounced_helper(self):
        expired = StockReservation.objects.create(
            inventory_item=self.inv_item,
            session_id='p2-expired-1',
            quantity=5,
            expires_at=timezone.now() - timedelta(minutes=15),
        )
        self.inv_item.quantity_reserved = 5
        self.inv_item.save()

        out = io.StringIO()
        call_command('release_expired_reservations', stdout=out)
        self.assertIn('Released 1 expired stock reservation', out.getvalue())

        self.inv_item.refresh_from_db()
        expired.refresh_from_db()
        self.assertEqual(self.inv_item.quantity_reserved, 0)
        self.assertTrue(expired.is_released)

        # Debounced lazy helper releases when cache key absent
        cache.delete('inventory:last_reservation_sweep')
        StockReservation.objects.create(
            inventory_item=self.inv_item,
            session_id='p2-expired-2',
            quantity=3,
            expires_at=timezone.now() - timedelta(minutes=10),
        )
        self.inv_item.quantity_reserved = 3
        self.inv_item.save()

        released_lazy = InventoryService.release_expired_reservations_if_due(min_interval_seconds=60)
        self.assertEqual(released_lazy, 1)
        # Second immediate call is debounced
        self.assertEqual(InventoryService.release_expired_reservations_if_due(min_interval_seconds=60), 0)
