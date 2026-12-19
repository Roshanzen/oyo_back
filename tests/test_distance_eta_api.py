import uuid
from decimal import Decimal
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import User, UserRole
from apps.catalogue.models import Category, Brand, Product, ProductVariant, ProductStatus
from apps.common.distance import compute_road_distance_and_eta
from apps.stores.models import Store
from apps.vendors.models import VendorProfile, VendorStatus


class TestDynamicDistanceAndEtaApi(APITestCase):
    """Verify consistent Haversine * 1.32 road distance & ETA across products, stores, vendors, and compare-stores APIs."""

    def setUp(self):
        suffix = uuid.uuid4().hex[:6]
        self.cat = Category.objects.create(name=f"Grocery {suffix}", slug=f"groc-{suffix}")
        self.brand = Brand.objects.create(name=f"LocalBrand {suffix}", slug=f"lb-{suffix}")

        # Near store (~Thamel: 27.7150, 85.3120)
        u_near = User.objects.create_user(
            email=f"near_{suffix}@oyopasal.np",
            phone_number="9802221101",
            password="VendorPassword123!",
            role=UserRole.VENDOR,
        )
        vp_near = VendorProfile.objects.create(
            user=u_near,
            business_name=f"Near Mart {suffix}",
            slug=f"near-mart-{suffix}",
            status=VendorStatus.APPROVED,
        )
        self.store_near = Store.objects.create(
            vendor=vp_near,
            name=vp_near.business_name,
            slug=f"near-store-{suffix}",
            contact_phone="9802221101",
            is_active=True,
            is_verified=True,
            latitude=Decimal("27.7150"),
            longitude=Decimal("85.3120"),
        )

        # Far store (~Patan/Satdobato: 27.6550, 85.3250)
        u_far = User.objects.create_user(
            email=f"far_{suffix}@oyopasal.np",
            phone_number="9802221102",
            password="VendorPassword123!",
            role=UserRole.VENDOR,
        )
        vp_far = VendorProfile.objects.create(
            user=u_far,
            business_name=f"Far Mart {suffix}",
            slug=f"far-mart-{suffix}",
            status=VendorStatus.APPROVED,
        )
        self.store_far = Store.objects.create(
            vendor=vp_far,
            name=vp_far.business_name,
            slug=f"far-store-{suffix}",
            contact_phone="9802221102",
            is_active=True,
            is_verified=True,
            latitude=Decimal("27.6550"),
            longitude=Decimal("85.3250"),
        )

        # Store with missing coordinates (must return None, never fake coords or fake ETA)
        u_noc = User.objects.create_user(
            email=f"nocoord_{suffix}@oyopasal.np",
            phone_number="9802221103",
            password="VendorPassword123!",
            role=UserRole.VENDOR,
        )
        vp_noc = VendorProfile.objects.create(
            user=u_noc,
            business_name=f"NoCoord Mart {suffix}",
            slug=f"nocoord-mart-{suffix}",
            status=VendorStatus.APPROVED,
        )
        self.store_nocoord = Store.objects.create(
            vendor=vp_noc,
            name=vp_noc.business_name,
            slug=f"nocoord-store-{suffix}",
            contact_phone="9802221103",
            is_active=True,
            is_verified=True,
            latitude=None,
            longitude=None,
        )

        self.group_key = f"grp-rice-{suffix}"
        self.prod_near = self._make_product(vp_near, self.store_near, f"Rice Near {suffix}", f"rice-near-{suffix}", "500.00")
        self.prod_far = self._make_product(vp_far, self.store_far, f"Rice Far {suffix}", f"rice-far-{suffix}", "480.00")
        self.prod_nocoord = self._make_product(vp_noc, self.store_nocoord, f"Rice NoCoord {suffix}", f"rice-noc-{suffix}", "510.00")

    def _make_product(self, vendor, store, name, slug, price):
        p = Product.objects.create(
            vendor=vendor,
            store=store,
            category=self.cat,
            brand=self.brand,
            name=name,
            slug=slug,
            base_sku=f"SKU-{slug[:8].upper()}",
            catalog_group_key=self.group_key,
            status=ProductStatus.APPROVED,
        )
        ProductVariant.objects.create(
            product=p,
            sku=f"VAR-{slug[:8].upper()}",
            regular_price=Decimal(price),
            selling_price=Decimal(price),
            is_default=True,
            is_active=True,
        )
        return p

    def test_products_and_stores_omit_fake_coords_and_eta_without_customer_location(self):
        prod_resp = self.client.get('/api/v1/products/')
        self.assertEqual(prod_resp.status_code, status.HTTP_200_OK)
        rows = prod_resp.data.get('results', prod_resp.data)
        by_slug = {r['slug']: r for r in rows}

        self.assertIn(self.prod_near.slug, by_slug)
        self.assertAlmostEqual(by_slug[self.prod_near.slug]['store_latitude'], 27.7150, places=4)
        self.assertAlmostEqual(by_slug[self.prod_near.slug]['store_longitude'], 85.3120, places=4)
        self.assertIsNone(by_slug[self.prod_near.slug]['distance_km'])
        self.assertIsNone(by_slug[self.prod_near.slug]['delivery_time'])
        self.assertIsNone(by_slug[self.prod_near.slug]['vendor']['delivery_time_mins'])

        # Missing coords stay None rather than returning hardcoded 27.7033 / 85.3120
        self.assertIsNone(by_slug[self.prod_nocoord.slug]['store_latitude'])
        self.assertIsNone(by_slug[self.prod_nocoord.slug]['store_longitude'])

        store_resp = self.client.get('/api/v1/stores/')
        self.assertEqual(store_resp.status_code, status.HTTP_200_OK)
        store_rows = store_resp.data.get('results', store_resp.data)
        stores_by_slug = {s['slug']: s for s in store_rows}
        self.assertAlmostEqual(stores_by_slug[self.store_near.slug]['latitude'], 27.7150, places=4)
        self.assertIsNone(stores_by_slug[self.store_nocoord.slug]['latitude'])
        self.assertIsNone(stores_by_slug[self.store_near.slug]['distance_km'])
        self.assertIsNone(stores_by_slug[self.store_near.slug]['delivery_time_mins'])

    def test_products_stores_vendors_and_compare_compute_road_distance_and_sort_nearest(self):
        cust_lat, cust_lng = 27.7172, 85.3240
        expected_near = compute_road_distance_and_eta(cust_lat, cust_lng, 27.7150, 85.3120)
        expected_far = compute_road_distance_and_eta(cust_lat, cust_lng, 27.6550, 85.3250)
        self.assertIsNotNone(expected_near)
        self.assertIsNotNone(expected_far)
        self.assertLess(expected_near['distance_km'], expected_far['distance_km'])

        # Products ordered nearest
        prod_resp = self.client.get(f'/api/v1/products/?lat={cust_lat}&lng={cust_lng}&ordering=nearest')
        self.assertEqual(prod_resp.status_code, status.HTTP_200_OK)
        rows = prod_resp.data.get('results', prod_resp.data)
        slugs = [r['slug'] for r in rows]
        self.assertLess(slugs.index(self.prod_near.slug), slugs.index(self.prod_far.slug))
        self.assertLess(slugs.index(self.prod_far.slug), slugs.index(self.prod_nocoord.slug))

        by_slug = {r['slug']: r for r in rows}
        self.assertEqual(by_slug[self.prod_near.slug]['distance_km'], expected_near['distance_km'])
        self.assertEqual(by_slug[self.prod_near.slug]['estimated_minutes'], expected_near['estimated_minutes'])
        self.assertEqual(by_slug[self.prod_near.slug]['delivery_time'], expected_near['delivery_time'])
        self.assertIsNone(by_slug[self.prod_nocoord.slug]['distance_km'])

        # Stores sorted nearest
        store_resp = self.client.get(f'/api/v1/stores/?lat={cust_lat}&lng={cust_lng}')
        self.assertEqual(store_resp.status_code, status.HTTP_200_OK)
        s_rows = store_resp.data.get('results', store_resp.data)
        s_slugs = [s['slug'] for s in s_rows]
        self.assertLess(s_slugs.index(self.store_near.slug), s_slugs.index(self.store_far.slug))
        s_by_slug = {s['slug']: s for s in s_rows}
        self.assertEqual(s_by_slug[self.store_far.slug]['distance_km'], expected_far['distance_km'])
        self.assertEqual(s_by_slug[self.store_far.slug]['delivery_time_mins'], expected_far['delivery_time'])

        # Vendors sorted nearest
        vendor_resp = self.client.get(f'/api/v1/vendors/?lat={cust_lat}&lng={cust_lng}')
        self.assertEqual(vendor_resp.status_code, status.HTTP_200_OK)
        v_rows = vendor_resp.data.get('results', vendor_resp.data)
        v_slugs = [v['slug'] for v in v_rows]
        self.assertLess(v_slugs.index(self.store_near.vendor.slug), v_slugs.index(self.store_far.vendor.slug))

        # Compare-stores uses road factor and reports None for missing coords
        cmp_resp = self.client.get(f'/api/v1/products/{self.prod_near.slug}/compare-stores/?lat={cust_lat}&lng={cust_lng}')
        self.assertEqual(cmp_resp.status_code, status.HTTP_200_OK)
        offers = {o['store_slug']: o for o in cmp_resp.data['offers']}
        self.assertEqual(offers[self.store_near.slug]['distance_km'], expected_near['distance_km'])
        self.assertEqual(offers[self.store_near.slug]['delivery_time'], expected_near['delivery_time'])
        self.assertIsNone(offers[self.store_nocoord.slug]['distance_km'])
        self.assertIsNone(offers[self.store_nocoord.slug]['delivery_time'])

    def test_products_popularity_ordering_page_size_50_and_invalid_coords_safe(self):
        # Include numeric attribute in variant and missing brand/images
        numeric_var_prod = Product.objects.create(
            vendor=self.store_nocoord.vendor,
            store=self.store_nocoord,
            category=self.cat,
            name='Numeric Size Shoe',
            slug='numeric-size-shoe',
            base_sku='SHOE-NUM-42',
            status=ProductStatus.APPROVED,
        )
        ProductVariant.objects.create(
            product=numeric_var_prod,
            sku='SHOE-42-VAR',
            regular_price=Decimal('1500.00'),
            selling_price=Decimal('1200.00'),
            attributes={'size': 42, 'color': 'Black'},
            is_default=True,
            is_active=True,
        )

        # Exact failing query signature from production/storefront
        resp = self.client.get(
            '/api/v1/products/?page_size=50&ordering=popularity&lat=27.670679127575298&lng=85.35844693725895'
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        rows = resp.data.get('results', resp.data)
        self.assertGreaterEqual(len(rows), 4)
        by_slug = {r['slug']: r for r in rows}
        self.assertIn('numeric-size-shoe', by_slug)
        self.assertIsNone(by_slug['numeric-size-shoe']['distance_km'])
        self.assertIsNotNone(by_slug[self.prod_near.slug]['distance_km'])

        # Combined M2M/category filter + popularity + price ordering + invalid coords
        for query in [
            f'/api/v1/products/?category={self.cat.slug}&page_size=50&ordering=popularity&lat=27.6706&lng=85.3584',
            '/api/v1/products/?page_size=50&ordering=popularity&lat=not-a-float&lng=nan',
            '/api/v1/products/?page_size=50&ordering=nearest&lat=999&lng=-999',
            '/api/v1/products/?page_size=50&ordering=price_asc&lat=27.6706&lng=85.3584',
            '/api/v1/products/?page_size=50&ordering=price_desc&lat=27.6706&lng=85.3584',
            '/api/v1/products/?page_size=50&ordering=unknown_field',
        ]:
            r = self.client.get(query)
            self.assertEqual(r.status_code, status.HTTP_200_OK, f"Failed for {query}: {getattr(r, 'content', '')}")

        # Antipodal float precision guard in Haversine
        self.assertIsNotNone(compute_road_distance_and_eta(0.0, 0.0, 0.0, 180.0))
