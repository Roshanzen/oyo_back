import io
import zipfile
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from apps.catalogue.models import Brand, Category, Product, ProductImage, ProductStatus, ProductVariant
from apps.inventory.models import InventoryItem
from apps.orders.models import Order, OrderItem, OrderStatus, OrderStatusHistory, VendorSubOrder
from apps.reviews.models import ProductReview
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse

User = get_user_model()


class FinalEnhancementsRegressionTests(TestCase):
    def setUp(self):
        self.client = APIClient()

        self.seller_user = User.objects.create_user(
            username='seller_enh',
            email='seller_enh@oyopasal.com',
            password='Password123!',
            role='VENDOR',
            first_name='Sita',
            last_name='Shrestha',
            phone_number='9841111111',
        )
        self.vendor = VendorProfile.objects.create(
            user=self.seller_user,
            business_name='Himalayan Craft Mart',
            slug='himalayan-craft-mart',
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name='Himalayan Craft Mart Hub',
            slug='himalayan-craft-mart-hub',
            address='Patan Durbar Square, Lalitpur',
            latitude=Decimal('27.6722'),
            longitude=Decimal('85.3250'),
            is_active=True,
            is_verified=True,
        )

        self.other_seller_user = User.objects.create_user(
            username='other_seller_enh',
            email='other_enh@oyopasal.com',
            password='Password123!',
            role='VENDOR',
            phone_number='9842222222',
        )
        self.other_vendor = VendorProfile.objects.create(
            user=self.other_seller_user,
            business_name='Other Store',
            slug='other-store-enh',
            status=VendorStatus.APPROVED,
        )
        self.other_store = Store.objects.create(
            vendor=self.other_vendor,
            name='Other Store Hub',
            slug='other-store-enh-hub',
            is_active=True,
            is_verified=True,
        )

        self.customer = User.objects.create_user(
            username='cust_enh',
            email='cust_enh@oyopasal.com',
            password='Password123!',
            role='CUSTOMER',
            first_name='Ramesh',
            last_name='Adhikari',
            phone_number='9801234567',
        )

        self.warehouse = Warehouse.objects.create(
            name='Central Warehouse',
            code='WH-ENH-01',
            district='Kathmandu',
            city='Kathmandu',
            address_line='Thapathali',
            is_active=True,
            is_default=True,
        )

        self.cat_primary = Category.objects.create(name='Fashion', slug='fashion', is_active=True)
        self.cat_extra = Category.objects.create(name='Handicrafts', slug='handicrafts', is_active=True)
        self.cat_other = Category.objects.create(name='Electronics', slug='electronics', is_active=True)
        self.brand = Brand.objects.create(name='Dhaka Looms', slug='dhaka-looms', is_active=True)

        self.p_main = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.cat_primary,
            brand=self.brand,
            name='Handwoven Dhaka Shawl',
            slug='handwoven-dhaka-shawl',
            base_sku='SHAWL-001',
            description='Authentic handloom shawl.',
            origin='Palpa, Nepal',
            product_type='VARIABLE',
            specifications=[{'label': 'Material', 'value': '100% Cotton'}],
            status=ProductStatus.APPROVED,
        )
        self.p_main.categories.add(self.cat_extra)

        self.var_red_m = ProductVariant.objects.create(
            product=self.p_main,
            sku='SHAWL-RED-M',
            regular_price=Decimal('1800.00'),
            selling_price=Decimal('1500.00'),
            attributes={'color': 'Red', 'size': 'M', 'material': 'Cotton', 'name': 'Red / M'},
            weight='450 g',
            is_default=True,
            is_active=True,
        )
        self.var_blue_l = ProductVariant.objects.create(
            product=self.p_main,
            sku='SHAWL-BLUE-L',
            regular_price=Decimal('1900.00'),
            selling_price=Decimal('1600.00'),
            attributes={'color': 'Blue', 'size': 'L', 'material': 'Wool', 'name': 'Blue / L'},
            weight='600 g',
            is_default=False,
            is_active=True,
        )
        InventoryItem.objects.create(warehouse=self.warehouse, variant=self.var_red_m, quantity_on_hand=10)
        InventoryItem.objects.create(warehouse=self.warehouse, variant=self.var_blue_l, quantity_on_hand=4)
        ProductImage.objects.create(product=self.p_main, image_url='/uploads/shawl.jpg', is_primary=True)

        # Second product in same store & category
        self.p_same_store = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.cat_other,
            name='Copper Singing Bowl',
            slug='copper-singing-bowl',
            base_sku='BOWL-001',
            status=ProductStatus.APPROVED,
        )
        self.v_same_store = ProductVariant.objects.create(
            product=self.p_same_store,
            sku='BOWL-STD',
            regular_price=Decimal('2500.00'),
            selling_price=Decimal('2200.00'),
            is_default=True,
            is_active=True,
        )
        InventoryItem.objects.create(warehouse=self.warehouse, variant=self.v_same_store, quantity_on_hand=8)

        # Third product for similar & co-purchase in order
        self.p_similar = Product.objects.create(
            vendor=self.other_vendor,
            store=self.other_store,
            category=self.cat_primary,
            name='Pashmina Scarf',
            slug='pashmina-scarf',
            base_sku='SCARF-001',
            status=ProductStatus.APPROVED,
        )
        self.v_similar = ProductVariant.objects.create(
            product=self.p_similar,
            sku='SCARF-STD',
            regular_price=Decimal('1200.00'),
            selling_price=Decimal('990.00'),
            is_default=True,
            is_active=True,
        )
        InventoryItem.objects.create(warehouse=self.warehouse, variant=self.v_similar, quantity_on_hand=12)

        self.order = Order.objects.create(
            order_number='ORD-ENH-1001',
            customer=self.customer,
            delivery_phone='9801234567',
            alternate_phone='9851112233',
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('3700.00'),
            discount_total=Decimal('100.00'),
            delivery_total=Decimal('75.00'),
            tax_total=Decimal('50.00'),
            grand_total=Decimal('3725.00'),
            payment_method='COD',
            payment_status='PENDING',
            shipping_address_snapshot={
                'recipient_name': 'Ramesh Adhikari',
                'tole_street': 'Jhamsikhel Road',
                'municipality': 'Lalitpur',
                'district': 'Lalitpur',
            },
            customer_notes='Ring the bell twice.',
        )
        self.suborder = VendorSubOrder.objects.create(
            sub_order_number='SUB-ENH-1001',
            parent_order=self.order,
            vendor=self.vendor,
            store=self.store,
            store_name_snapshot='Himalayan Craft Mart Hub',
            status=OrderStatus.CONFIRMED,
            subtotal=Decimal('3700.00'),
            delivery_fee=Decimal('75.00'),
            vendor_net_amount=Decimal('3500.00'),
        )
        OrderItem.objects.create(
            sub_order=self.suborder,
            variant=self.var_red_m,
            store=self.store,
            product_name='Handwoven Dhaka Shawl',
            product_title_snapshot='Handwoven Dhaka Shawl',
            variant_sku='SHAWL-RED-M',
            attributes_snapshot={'color': 'Red', 'size': 'M', 'weight': '450 g'},
            unit_price=Decimal('1500.00'),
            quantity=1,
            total_price=Decimal('1500.00'),
            image_url='/uploads/shawl.jpg',
        )
        OrderItem.objects.create(
            sub_order=self.suborder,
            variant=self.v_same_store,
            store=self.store,
            product_name='Copper Singing Bowl',
            product_title_snapshot='Copper Singing Bowl',
            variant_sku='BOWL-STD',
            unit_price=Decimal('2200.00'),
            quantity=1,
            total_price=Decimal('2200.00'),
        )
        OrderStatusHistory.objects.create(
            order=self.order,
            sub_order=self.suborder,
            previous_status=OrderStatus.PENDING_PAYMENT,
            new_status=OrderStatus.CONFIRMED,
            remarks='Vendor confirmed order.',
        )
        ProductReview.objects.create(
            product=self.p_main,
            user=self.customer,
            rating=4,
            title='Nice weave',
            comment='Soft and warm.',
            is_approved=True,
        )

    def test_multi_category_product_filtering_and_counts(self):
        # Product has primary category 'fashion' and extra M2M 'handicrafts'
        res_extra = self.client.get('/api/v1/products/?category=handicrafts')
        self.assertEqual(res_extra.status_code, 200)
        ids = [item['id'] for item in res_extra.json().get('results', [])]
        self.assertIn(str(self.p_main.id), ids)

        res_cats = self.client.get('/api/v1/categories/')
        self.assertEqual(res_cats.status_code, 200)
        handicrafts = next((c for c in res_cats.json() if c['slug'] == 'handicrafts'), None)
        self.assertIsNotNone(handicrafts)
        self.assertGreaterEqual(handicrafts['product_count'], 1)

    def test_pdp_detail_recommendations_variants_and_specs(self):
        res = self.client.get(f'/api/v1/products/{self.p_main.slug}/')
        self.assertEqual(res.status_code, 200)
        data = res.json()

        self.assertEqual(data['product_type'], 'VARIABLE')
        self.assertEqual(len(data['variants']), 2)
        weights = {v.get('weight') for v in data['variants']}
        self.assertEqual(weights, {'450 g', '600 g'})
        self.assertEqual(data['reviews_count'], 1)
        self.assertEqual(data['rating'], 4.0)
        self.assertEqual(data['specifications']['items'], [{'label': 'Material', 'value': '100% Cotton'}])

        fbt_ids = [x['id'] for x in data.get('frequently_bought_together', [])]
        same_store_ids = [x['id'] for x in data.get('same_store_products', [])]
        sim_ids = [x['id'] for x in data.get('similar_items', [])]

        self.assertIn(str(self.p_same_store.id), fbt_ids)
        self.assertIn(str(self.p_same_store.id), same_store_ids)
        self.assertNotIn(str(self.p_main.id), same_store_ids)
        self.assertIn(str(self.p_similar.id), sim_ids)

    def test_seller_create_variable_multi_category_product(self):
        self.client.force_authenticate(user=self.seller_user)
        payload = {
            'name': 'Organic Assam Tea Pack',
            'category': str(self.cat_primary.id),
            'categories': [str(self.cat_extra.id), 'fashion', 'handicrafts'],
            'product_type': 'VARIABLE',
            'discounted_price': 400,
            'original_price': 500,
            'stock': 15,
            'specifications': [{'label': 'Origin', 'value': 'Ilam'}],
            'variants': [
                {
                    'sku': 'TEA-250G',
                    'weight': '250 g',
                    'price': 400,
                    'original_price': 500,
                    'stock': 10,
                    'attributes': {'packaging': 'Pouch'},
                    'is_active': True,
                },
                {
                    'sku': 'TEA-500G',
                    'weight': '500 g',
                    'price': 750,
                    'original_price': 900,
                    'stock': 5,
                    'attributes': {'packaging': 'Tin'},
                    'is_active': True,
                },
            ],
        }
        res = self.client.post('/api/v1/seller/products/', payload, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        prod_data = res.json()['product']
        self.assertEqual(prod_data['product_type'], 'VARIABLE')
        self.assertEqual(len(prod_data['variants']), 2)
        self.assertIn('handicrafts', prod_data['category_slugs'])

    def test_complete_order_detail_and_tenant_isolation(self):
        # Customer gets real delivery_fee, tax_total, variant info
        self.client.force_authenticate(user=self.customer)
        cust_res = self.client.get(f'/api/v1/orders/{self.order.id}/')
        self.assertEqual(cust_res.status_code, 200)
        cust_data = cust_res.json()
        self.assertEqual(cust_data['delivery_fee'], 75.0)
        self.assertEqual(cust_data['tax_total'], 50.0)
        self.assertEqual(cust_data['items_by_vendor'][0]['items'][0]['weight'], '450 g')

        # Owning vendor accesses dedicated SellerOrderDetailView
        self.client.force_authenticate(user=self.seller_user)
        seller_res = self.client.get(f'/api/v1/seller/orders/{self.suborder.id}/')
        self.assertEqual(seller_res.status_code, 200)
        order_obj = seller_res.json()['order']
        self.assertEqual(order_obj['delivery_fee'], 75.0)
        self.assertEqual(order_obj['items'][0]['color'], 'Red')
        self.assertGreaterEqual(len(order_obj['timeline']), 1)

        # Other vendor cannot inspect this order
        self.client.force_authenticate(user=self.other_seller_user)
        forbidden_res = self.client.get(f'/api/v1/seller/orders/{self.suborder.id}/')
        self.assertEqual(forbidden_res.status_code, 404)

    def test_seller_customers_crm_and_xlsx_export(self):
        self.client.force_authenticate(user=self.seller_user)
        crm_res = self.client.get('/api/v1/seller/customers/?page=1&page_size=10')
        self.assertEqual(crm_res.status_code, 200)
        crm_data = crm_res.json()
        self.assertEqual(crm_data['count'], 1)
        cust = crm_data['customers'][0]
        self.assertIn('Jhamsikhel Road', cust['delivery_address'])
        self.assertTrue(cust['registration_date'])

        exp_res = self.client.get('/api/v1/seller/customers/export/?file_format=xlsx')
        self.assertEqual(exp_res.status_code, 200)
        self.assertIn('spreadsheetml.sheet', exp_res['Content-Type'])
        with zipfile.ZipFile(io.BytesIO(exp_res.content), 'r') as zf:
            names = zf.namelist()
            self.assertIn('xl/worksheets/sheet1.xml', names)
            xml_text = zf.read('xl/worksheets/sheet1.xml').decode('utf-8')
            self.assertIn('Ramesh Adhikari', xml_text)
            self.assertIn('Jhamsikhel Road', xml_text)

        # Other vendor exports zero customer records of self.vendor
        self.client.force_authenticate(user=self.other_seller_user)
        other_exp = self.client.get('/api/v1/seller/customers/export/?file_format=xlsx')
        self.assertEqual(other_exp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(other_exp.content), 'r') as zf:
            xml_text = zf.read('xl/worksheets/sheet1.xml').decode('utf-8')
            self.assertNotIn('Ramesh Adhikari', xml_text)

    def test_seller_customers_excel_and_csv_import_and_isolation(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from apps.common.xlsx_utils import build_xlsx_bytes

        self.client.force_authenticate(user=self.seller_user)
        # 1. Template download
        tmpl_res = self.client.get('/api/v1/seller/customers/import-template/')
        self.assertEqual(tmpl_res.status_code, 200)
        self.assertIn('spreadsheetml.sheet', tmpl_res['Content-Type'])

        # 2. Import valid .xlsx file with 2 rows (1 valid, 1 invalid email)
        xlsx_bytes = build_xlsx_bytes(
            'Customers',
            ['Full Name', 'Mobile / Phone', 'Email Address', 'Delivery Address'],
            [
                ['Sita Rai', '9841009999', 'sita.rai@example.com', 'Koteshwor, Kathmandu'],
                ['Bad Email Row', '9841008888', 'not-an-email', 'Patan'],
            ],
        )
        upload = SimpleUploadedFile(
            'customers.xlsx',
            xlsx_bytes,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        imp_res = self.client.post('/api/v1/seller/customers/import/', {'file': upload}, format='multipart')
        self.assertEqual(imp_res.status_code, 200)
        imp_data = imp_res.json()
        self.assertEqual(imp_data['imported_count'], 1)
        self.assertEqual(imp_data['skipped_count'], 1)

        # 3. Verify imported contact appears in Seller CRM list and is isolated per vendor
        crm_res = self.client.get('/api/v1/seller/customers/?search=sita.rai')
        self.assertEqual(crm_res.status_code, 200)
        names = [c['full_name'] for c in crm_res.json()['customers']]
        self.assertIn('Sita Rai', names)

        self.client.force_authenticate(user=self.other_seller_user)
        other_crm = self.client.get('/api/v1/seller/customers/?search=sita.rai')
        self.assertEqual(other_crm.status_code, 200)
        self.assertEqual(other_crm.json()['count'], 0)
