from decimal import Decimal
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from apps.accounts.models import UserRole
from apps.vendors.models import VendorProfile, VendorStatus
from apps.stores.models import Store
from apps.warehouse.models import Warehouse
from apps.catalogue.models import Category, Brand, Product, ProductVariant, ProductStatus
from apps.inventory.models import InventoryItem
from apps.orders.models import Order, VendorSubOrder, OrderItem, OrderStatus

User = get_user_model()

class AIEngineAndForecastingTests(APITestCase):
    def setUp(self):
        # 1. Super Admin & Customer
        self.superadmin = User.objects.create_superuser(
            email='superadmin@oyopasal.com',
            password='AdminPassword123!',
            role=UserRole.SUPER_ADMIN,
            is_verified=True
        )
        self.customer = User.objects.create_user(
            email='buyer@gmail.com',
            password='BuyerPassword123!',
            role=UserRole.CUSTOMER,
            is_verified=True
        )

        # 2. Vendor, Store & Warehouse
        self.vendor_user = User.objects.create_user(
            email='merchant@techzone.com',
            password='MerchantPass123!',
            role=UserRole.VENDOR_OWNER,
            is_verified=True
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name='TechZone Nepal',
            slug='techzone-nepal',
            status=VendorStatus.APPROVED
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name='TechZone Flagship Store',
            slug='techzone-flagship-store'
        )
        self.warehouse = Warehouse.objects.create(
            name='Kathmandu Central Logistics',
            code='KTM-LOG-01',
            district='Kathmandu',
            city='Kathmandu'
        )

        # 3. Categories & Products
        self.category = Category.objects.create(name='Computers & Accessories', slug='computers-accessories')
        self.brand = Brand.objects.create(name='LogiTech Nepal', slug='logitech-nepal')

        # Product A: Mechanical Keyboard
        self.product_a = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.category,
            brand=self.brand,
            name='RGB Mechanical Keyboard',
            slug='rgb-mechanical-keyboard',
            base_sku='PROD-KEY-001',
            status=ProductStatus.APPROVED
        )
        self.variant_a = ProductVariant.objects.create(
            product=self.product_a,
            sku='KEY-RGB-01',
            regular_price=Decimal('5000.00'),
            selling_price=Decimal('4500.00'),
            is_default=True
        )
        self.inv_a = InventoryItem.objects.create(
            warehouse=self.warehouse,
            variant=self.variant_a,
            quantity_on_hand=20,
            quantity_reserved=0,
            reorder_threshold=10
        )

        # Product B: Ergonomic Mouse (Frequently bought with Keyboard)
        self.product_b = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.category,
            brand=self.brand,
            name='Wireless Ergonomic Mouse',
            slug='wireless-ergonomic-mouse',
            base_sku='PROD-MOU-002',
            status=ProductStatus.APPROVED
        )
        self.variant_b = ProductVariant.objects.create(
            product=self.product_b,
            sku='MOU-ERGO-01',
            regular_price=Decimal('2500.00'),
            selling_price=Decimal('2200.00'),
            is_default=True
        )
        self.inv_b = InventoryItem.objects.create(
            warehouse=self.warehouse,
            variant=self.variant_b,
            quantity_on_hand=50,
            quantity_reserved=0,
            reorder_threshold=15
        )

        # 4. Create Historical Co-Purchases
        self.order = Order.objects.create(
            customer=self.customer,
            order_number='ORD-AI-CO-001',
            subtotal=Decimal('6700.00'),
            delivery_total=Decimal('100.00'),
            tax_total=Decimal('871.00'),
            grand_total=Decimal('7671.00'),
            status=OrderStatus.DELIVERED
        )
        self.suborder = VendorSubOrder.objects.create(
            parent_order=self.order,
            vendor=self.vendor,
            store=self.store,
            sub_order_number='ORD-AI-CO-001-SUB-1',
            subtotal=Decimal('6700.00'),
            delivery_fee=Decimal('100.00'),
            commission_rate=Decimal('10.00'),
            commission_amount=Decimal('670.00'),
            vendor_net_amount=Decimal('6030.00'),
            status=OrderStatus.DELIVERED
        )
        # Add both Product A and Product B to same suborder
        OrderItem.objects.create(
            sub_order=self.suborder,
            variant=self.variant_a,
            product_name=self.product_a.name,
            variant_sku=self.variant_a.sku,
            unit_price=Decimal('4500.00'),
            quantity=1,
            tax_rate=Decimal('13.00'),
            tax_amount=Decimal('585.00'),
            total_price=Decimal('5085.00')
        )
        OrderItem.objects.create(
            sub_order=self.suborder,
            variant=self.variant_b,
            product_name=self.product_b.name,
            variant_sku=self.variant_b.sku,
            unit_price=Decimal('2200.00'),
            quantity=1,
            tax_rate=Decimal('13.00'),
            tax_amount=Decimal('286.00'),
            total_price=Decimal('2486.00')
        )

    def test_frequently_bought_together_affinity(self):
        """Calling recommendations for Product A returns Product B with high confidence."""
        url = reverse('ai:frequently_bought_together', kwargs={'product_id': self.product_a.id})
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        data = res.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]['product_id'], str(self.product_b.id))
        self.assertEqual(data[0]['name'], 'Wireless Ergonomic Mouse')
        self.assertGreaterEqual(data[0]['confidence_score'], 0.5)

    def test_trending_products_velocity(self):
        """Trending endpoint ranks products by recent units sold."""
        url = reverse('ai:trending_products')
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        data = res.json()
        self.assertGreaterEqual(len(data), 1)
        prod_names = [p['name'] for p in data]
        self.assertIn('RGB Mechanical Keyboard', prod_names)

    def test_personalized_recommendations(self):
        """Personalized feed matches user's historical category affinities."""
        self.client.force_authenticate(user=self.customer)
        url = reverse('ai:personalized_recommendations')
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        data = res.json()
        self.assertGreaterEqual(len(data), 1)
        self.assertEqual(data[0]['category_name'], 'Computers & Accessories')

    def test_predictive_demand_forecast_calculation(self):
        """Computes run-rate, days to stockout, and procurement suggestions."""
        self.client.force_authenticate(user=self.vendor_user)
        url = reverse('ai:demand_forecast', kwargs={'variant_id': self.variant_a.id})
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        data = res.json()
        self.assertEqual(data['sku'], 'KEY-RGB-01')
        self.assertEqual(data['current_available_stock'], 20)
        self.assertIn('daily_run_rate_velocity', data)
        self.assertIn('days_until_stockout', data)
        self.assertIn('stockout_risk_level', data)
        self.assertIn('recommended_reorder_units', data)

    def test_fraud_risk_scoring_signals(self):
        """High-value or velocity anomalies trigger risk flags for manual review."""
        self.client.force_authenticate(user=self.superadmin)

        # Create high-value order (> NPR 50,000)
        high_risk_order = Order.objects.create(
            customer=self.customer,
            order_number='ORD-HIGH-RISK-001',
            subtotal=Decimal('60000.00'),
            delivery_total=Decimal('100.00'),
            tax_total=Decimal('7800.00'),
            grand_total=Decimal('67900.00'),
            payment_method='COD',
            status=OrderStatus.CONFIRMED
        )

        url = reverse('ai:order_risk_score', kwargs={'order_id': high_risk_order.id})
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        data = res.json()
        self.assertGreaterEqual(data['risk_score'], 25)
        self.assertIn('HIGH_TRANSACTION_VALUE_ABOVE_NPR_50K', data['risk_signals'])

    def test_oyo_ai_assistant_grounding_romanized_nepali_gps_and_fallbacks(self):
        """Verify OYO AI Assistant prioritizes nearest GPS store, matches Romanized Nepali, uses real stock/prices, and handles out-of-stock fallbacks."""
        from unittest.mock import MagicMock, patch
        from apps.ai.concierge_service import OYO_AI_ASSISTANT_SYSTEM_PROMPT

        # Pin store GPS near Patan vs another store in Maharajgunj
        self.store.latitude = Decimal('27.6730')
        self.store.longitude = Decimal('85.3250')
        self.store.save(update_fields=['latitude', 'longitude'])

        near_vendor_user = User.objects.create_user(
            email='near_dairy@oyopasal.np',
            password='VendorPass123!',
            role=UserRole.VENDOR_OWNER,
            is_verified=True,
        )
        near_vendor = VendorProfile.objects.create(
            user=near_vendor_user,
            business_name='Baneshwor Fresh Dairy',
            slug='baneshwor-fresh-dairy',
            status=VendorStatus.APPROVED,
        )
        near_store = Store.objects.create(
            vendor=near_vendor,
            name='Baneshwor Fresh Dairy',
            slug='baneshwor-fresh-dairy-store',
            is_active=True,
            is_verified=True,
            latitude=Decimal('27.6900'),
            longitude=Decimal('85.3420'),
        )
        dairy_cat = Category.objects.create(name='Dairy & Milk', slug='dairy-milk')
        milk_prod = Product.objects.create(
            vendor=near_vendor,
            store=near_store,
            category=dairy_cat,
            name='Fresh Cow Milk 1L',
            slug='fresh-cow-milk-1l',
            base_sku='MILK-1L',
            status=ProductStatus.APPROVED,
        )
        milk_var = ProductVariant.objects.create(
            product=milk_prod,
            sku='MILK-1L-VAR',
            regular_price=Decimal('120.00'),
            selling_price=Decimal('105.00'),
            is_default=True,
        )
        InventoryItem.objects.create(
            warehouse=self.warehouse,
            variant=milk_var,
            quantity_on_hand=9,
            quantity_reserved=2,
        )

        # Out-of-stock Honey product should trigger closest alternative instead of fake stock
        oos_prod = Product.objects.create(
            vendor=near_vendor,
            store=near_store,
            category=dairy_cat,
            name='Wild Forest Honey',
            slug='wild-forest-honey',
            base_sku='HONEY-OOS',
            status=ProductStatus.APPROVED,
        )
        oos_var = ProductVariant.objects.create(
            product=oos_prod,
            sku='HONEY-OOS-VAR',
            regular_price=Decimal('900.00'),
            selling_price=Decimal('850.00'),
            is_default=True,
        )
        InventoryItem.objects.create(
            warehouse=self.warehouse,
            variant=oos_var,
            quantity_on_hand=0,
            quantity_reserved=0,
        )

        # 1. Romanized Nepali query with pinned GPS near Baneshwor -> real Rs. 105, real stock 7, store ETA & conversion ask
        res = self.client.post(
            '/api/v1/chat/',
            {
                'messages': [{'role': 'user', 'content': 'sasto dudh kata cha?'}],
                'userLocation': {'latitude': 27.6910, 'longitude': 85.3410, 'area': 'New Baneshwor'},
                'language': 'en',
            },
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.content)
        body = res.json()
        self.assertGreaterEqual(len(body['recommendedOffers']), 1)
        self.assertLessEqual(len(body['recommendedOffers']), 4)
        top = body['recommendedOffers'][0]
        self.assertEqual(top['name'], 'Fresh Cow Milk 1L')
        self.assertEqual(top['price'], 105.0)
        self.assertEqual(top['stock'], 7)
        self.assertLess(top['distance_km'], 1.0)
        self.assertIn('cart', body['reply'].lower())
        self.assertIn('compare', body['reply'].lower())

        # 2. Out-of-stock query suggests closest in-stock alternative in same category
        oos_res = self.client.post(
            '/api/v1/assistant/chat/',
            {
                'message': 'wild forest honey',
                'location': {'latitude': 27.6910, 'longitude': 85.3410, 'area': 'New Baneshwor'},
            },
            format='json',
        )
        self.assertEqual(oos_res.status_code, status.HTTP_200_OK, oos_res.content)
        oos_data = oos_res.json()['data']
        self.assertIn('out of stock', oos_data['message'].lower())
        self.assertTrue(any(p['name'] == 'Fresh Cow Milk 1L' for p in oos_data['products']))

        # 3. OpenAI path sends OYO_AI_ASSISTANT_SYSTEM_PROMPT and live DB JSON context
        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = MagicMock(
            choices=[MagicMock(message=MagicMock(content='Grounded OpenAI reply: Rs. 105 Milk'))]
        )
        with patch('apps.ai.concierge_service.is_openai_configured', return_value=True), patch(
            'apps.ai.concierge_service.get_openai_client', return_value=mock_client
        ):
            ai_res = self.client.post(
                '/api/v1/chat/',
                {'messages': [{'role': 'user', 'content': 'milk'}]},
                format='json',
            )
        self.assertEqual(ai_res.status_code, status.HTTP_200_OK)
        self.assertIn('Grounded OpenAI reply', ai_res.json()['reply'])
        sent_messages = mock_client.chat.completions.create.call_args.kwargs['messages']
        self.assertEqual(sent_messages[0]['content'], OYO_AI_ASSISTANT_SYSTEM_PROMPT)
        # Never guesses personal address when unprovided
        self.assertEqual(ai_res.json()['assignedLocation']['area'], '')
