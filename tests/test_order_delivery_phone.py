import uuid
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import User, UserRole
from apps.cart.models import Cart, CartItem
from apps.catalogue.models import Category, Product, ProductVariant
from apps.customers.models import CustomerProfile
from apps.inventory.models import InventoryItem
from apps.orders.models import Order
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse


class TestOrderDeliveryPhoneEnforcement(APITestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex[:6]
        self.vendor_user = User.objects.create_user(
            email=f"vendor_{suffix}@oyopasal.np",
            phone_number="9801112200",
            password="VendorPassword123!",
            role=UserRole.VENDOR,
            is_verified=True,
        )
        self.vendor = VendorProfile.objects.create(
            user=self.vendor_user,
            business_name=f"Fresh Mart {suffix}",
            slug=f"fresh-mart-{suffix}",
            status=VendorStatus.APPROVED,
        )
        self.store = Store.objects.create(
            vendor=self.vendor,
            name=self.vendor.business_name,
            contact_phone="9801112200",
            is_active=True,
            is_verified=True,
        )
        self.warehouse = Warehouse.objects.create(
            name=f"WH {suffix}",
            code=f"WH-{suffix.upper()}",
            district="Kathmandu",
            city="Kathmandu",
            address_line="Balwatar, Kathmandu",
        )
        self.cat = Category.objects.create(name=f"Cat {suffix}", slug=f"cat-{suffix}")
        self.product = Product.objects.create(
            vendor=self.vendor,
            store=self.store,
            category=self.cat,
            name=f"Organic Apple {suffix}",
            slug=f"apple-{suffix}",
            base_sku=f"SKU-{suffix}",
            status="APPROVED",
        )
        self.variant = ProductVariant.objects.create(
            product=self.product,
            sku=f"VAR-{suffix}",
            regular_price="200.00",
            selling_price="180.00",
            is_default=True,
            is_active=True,
        )
        InventoryItem.objects.create(
            variant=self.variant,
            warehouse=self.warehouse,
            quantity_on_hand=20,
            quantity_reserved=0,
        )

        # Google/Email customer with NO phone_number saved initially
        self.google_customer = User.objects.create_user(
            email=f"google_buyer_{suffix}@gmail.com",
            phone_number=None,
            first_name="Aarav",
            last_name="Gurung",
            password="CustomerPassword123!",
            role=UserRole.CUSTOMER,
        )
        CustomerProfile.objects.get_or_create(user=self.google_customer)
        self.cart = Cart.objects.create(user=self.google_customer)
        CartItem.objects.create(cart=self.cart, variant=self.variant, quantity=1)

    def test_google_customer_requires_valid_delivery_phone_and_auto_saves_to_user(self):
        self.client.force_authenticate(user=self.google_customer)

        # 1. checkout/validate/ with missing delivery phone fails with 400
        res_val_missing = self.client.post(
            '/api/v1/checkout/validate/',
            {'shipping_address': {'recipient_name': 'Aarav', 'street': 'Baneshwor'}},
            format='json',
        )
        assert res_val_missing.status_code == status.HTTP_400_BAD_REQUEST
        assert 'valid mobile number' in res_val_missing.json().get('message', '').lower()

        # 2. checkout/validate/ with invalid non-Nepal number fails with 400
        res_val_bad = self.client.post(
            '/api/v1/checkout/validate/',
            {'delivery_phone': '12345'},
            format='json',
        )
        assert res_val_bad.status_code == status.HTTP_400_BAD_REQUEST

        # 3. Order creation without valid phone fails with 400
        res_ord_missing = self.client.post(
            reverse('orders:checkout'),
            {
                'shipping_address': {'recipient_name': 'Aarav', 'street': 'Baneshwor', 'area': 'Kathmandu', 'city': 'Kathmandu'},
                'payment_method': 'COD',
            },
            format='json',
        )
        assert res_ord_missing.status_code == status.HTTP_400_BAD_REQUEST
        assert 'valid mobile number' in res_ord_missing.json().get('message', '').lower()

        # 4. Checkout with valid formatted Nepal mobile (+977 9841223344) succeeds
        res_val_ok = self.client.post(
            '/api/v1/checkout/validate/',
            {'delivery_phone': '+977 9841-223344'},
            format='json',
        )
        assert res_val_ok.status_code == status.HTTP_200_OK

        res_ord_ok = self.client.post(
            reverse('orders:checkout'),
            {
                'shipping_address': {
                    'recipient_name': 'Aarav Gurung',
                    'street': 'Baneshwor',
                    'area': 'Kathmandu',
                    'city': 'Kathmandu',
                },
                'delivery_phone': '+977 9841-223344',
                'payment_method': 'COD',
            },
            format='json',
        )
        assert res_ord_ok.status_code == status.HTTP_201_CREATED, res_ord_ok.content
        ord_data = res_ord_ok.json()['data']
        assert ord_data['delivery_phone'] == '9841223344'
        assert ord_data['customer_phone'] == '9841223344'

        order_obj = Order.objects.get(id=ord_data['id'])
        assert order_obj.delivery_phone == '9841223344'

        # Verify request.user.phone_number auto-saved for future checkouts
        self.google_customer.refresh_from_db()
        assert self.google_customer.phone_number == '9841223344'

        # 5. Seller Live Dispatch Orders exposes customer_phone cleanly
        self.client.force_authenticate(user=self.vendor_user)
        res_seller_orders = self.client.get('/api/v1/seller/orders/')
        assert res_seller_orders.status_code == status.HTTP_200_OK
        seller_orders = res_seller_orders.json()['results']
        assert len(seller_orders) >= 1
        assert seller_orders[0]['customer_phone'] == '9841223344'

    def test_express_checkout_accepts_phone_number_and_shipping_phone_and_jwt_refresh_persists_session(self):
        self.client.force_authenticate(user=self.google_customer)
        res_val_phone = self.client.post(
            '/api/v1/checkout/validate/',
            {'phone_number': '9807778303'},
            format='json',
        )
        assert res_val_phone.status_code == status.HTTP_200_OK

        res_val_nested = self.client.post(
            '/api/v1/checkout/validate/',
            {'shipping_address': {'recipient_name': 'Aarav', 'phone': '+977 980-7778303'}},
            format='json',
        )
        assert res_val_nested.status_code == status.HTTP_200_OK

        # Verify SimpleJWT refresh flow works cleanly for persisted sessions
        self.client.force_authenticate(user=None)
        res_login = self.client.post(
            '/api/v1/auth/login/',
            {'phone_or_email': self.google_customer.email, 'password': 'CustomerPassword123!'},
            format='json',
        )
        assert res_login.status_code == status.HTTP_200_OK
        login_data = res_login.json()
        assert login_data.get('access')
        assert login_data.get('refresh')

        res_refresh = self.client.post(
            '/api/v1/auth/token/refresh/',
            {'refresh': login_data['refresh']},
            format='json',
        )
        assert res_refresh.status_code == status.HTTP_200_OK
        refreshed_access = res_refresh.json()['access']

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {refreshed_access}")
        res_me = self.client.get('/api/v1/auth/me/')
        assert res_me.status_code == status.HTTP_200_OK
        assert res_me.json()['email'] == self.google_customer.email
