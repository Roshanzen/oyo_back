from decimal import Decimal
import base64
import uuid
from django.core.files.base import ContentFile
from django.db.models import F, Q
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from drf_spectacular.utils import extend_schema
from apps.common.pagination import StandardResultsSetPagination
from apps.common.permissions import IsSuperAdmin, IsPlatformAdmin
from .models import Coupon, MarketingPromotion, Advertisement, HeroBanner
from .serializers import (
    CouponSerializer,
    CouponValidateSerializer,
    CouponValidationResultSerializer,
    MarketingPromotionSerializer,
    AdvertisementSerializer,
    HeroBannerSerializer,
)

DEFAULT_PROMOTIONS = [
    {
        "id": "promo-1",
        "title": "Fast & Fresh in 10-15 Minutes",
        "title_ne": "१०-१५ मिनेटमै ताजा र छिटो डेलिभरी",
        "subtitle": "Free delivery on all orders over Rs. 499 from verified local neighborhood sellers.",
        "subtitle_ne": "रु. ४९९ माथिका सबै अर्डरमा प्रमाणित स्थानीय पसलबाट निःशुल्क डेलिभरी।",
        "badge": "SUPER SAVINGS",
        "badge_ne": "सुपर बचत",
        "cta_text": "Explore Fresh Produce",
        "cta_text_ne": "ताजा तरकारी हेर्नुहोस्",
        "cta_category": "fruits-vegetables",
        "image": "/src/assets/images/hero_groceries_fresh_1794407355931.jpg",
        "code": "FREEDELIVERY",
        "color_theme": "emerald",
        "placement": "hero",
        "sort_order": 1,
        "is_active": True
    },
    {
        "id": "promo-2",
        "title": "Farm Harvest Morning Festival",
        "title_ne": "फार्म ताजा बिहानी महोत्सव",
        "subtitle": "Directly sourced from Kavre & Dhading organic farms. Up to 30% off today.",
        "subtitle_ne": "काभ्रे र धादिङका अर्गानिक फार्मबाट सिधै। आज ३०% सम्म छुट।",
        "badge": "FARM DIRECT",
        "badge_ne": "सिधै फार्मबाट",
        "cta_text": "Order Farm Harvest",
        "cta_text_ne": "फार्म ताजा अर्डर गर्नुहोस्",
        "cta_category": "fruits-vegetables",
        "image": "/src/assets/images/promo_fresh_produce_1794407354982.jpg",
        "code": "FARMFRESH",
        "color_theme": "teal",
        "placement": "hero",
        "sort_order": 2,
        "is_active": True
    },
    {
        "id": "promo-3",
        "title": "Artisan Bakery & Daily Dairy Essentials",
        "title_ne": "कारीगरी बेकरी र दैनिक दुग्ध सामग्री",
        "subtitle": "Pure cow milk, artisan sourdoughs, fresh paneer & ghee delivered piping fresh.",
        "subtitle_ne": "शुद्ध गाईको दूध, ताजा पनीर, घ्यू र बेकरी उत्पादनहरू।",
        "badge": "DAILY ESSENTIALS",
        "badge_ne": "दैनिक आवश्यकता",
        "cta_text": "Shop Dairy & Bakery",
        "cta_text_ne": "दुध र बेकरी किन्नुहोस्",
        "cta_category": "dairy-bakery",
        "image": "/src/assets/images/vendor_bakery_dairy_1794407355670.jpg",
        "code": "DAIRY10",
        "color_theme": "amber",
        "placement": "hero",
        "sort_order": 3,
        "is_active": True
    },
    {
        "id": "promo-4",
        "title": "Crunchy Evening Snacks & Herbal Teas",
        "title_ne": "साँझको खाजा र जडीबुटी चिया",
        "subtitle": "Authentic Ilam orthodox tea, crunchy roasted chiura & healthy dry fruits.",
        "subtitle_ne": "इलामको चिया, भुटेको चिउरा र स्वस्थ ड्राई फ्रुट्स।",
        "badge": "NEPALI FLAVORS",
        "badge_ne": "नेपाली स्वाद",
        "cta_text": "Explore Tea & Snacks",
        "cta_text_ne": "चिया र खाजा हेर्नुहोस्",
        "cta_category": "snacks-beverages",
        "image": "/src/assets/images/promo_snacks_drinks_1794407356711.jpg",
        "code": "SNACKTIME",
        "color_theme": "rose",
        "placement": "hero",
        "sort_order": 4,
        "is_active": True
    }
]

DEFAULT_ADVERTISEMENTS = [
    {
        "id": "ad-techzone",
        "db_id": 1,
        "title": "TechZone Nepal Electronics",
        "title_ne": "टेकजोन नेपाल इलेक्ट्रोनिक्स",
        "subtitle": "GaN Fast Chargers & Mechanical Keyboards with Local Warranty",
        "subtitle_ne": "फास्ट चार्जर र स्मार्ट ग्याजेटमा १ वर्षको स्थानीय वारेन्टी",
        "offer_text": "Up to 25% OFF",
        "offer_text_ne": "२५% सम्म छुट",
        "brand_name": "TechZone Nepal",
        "brand_logo": "",
        "image_url": "/src/assets/images/vendor_bakery_dairy_1794407355670.jpg",
        "destination_url": "/search?vendor=6fd88df8-bd73-42ff-b2be-5e58e7ccf757",
        "placement": "homepage_top",
        "cta_text": "Explore Collection",
        "cta_text_ne": "सामग्री हेर्नुहोस्",
        "badge": "Sponsored Brand",
        "badge_ne": "प्रायोजित ब्रान्ड",
        "priority": 1,
        "is_active": True,
        "clicks_count": 58
    },
    {
        "id": "ad-honey",
        "db_id": 2,
        "title": "Himalayan Organic Honey Store",
        "title_ne": "हिमालयन अर्गानिक मह पसल",
        "subtitle": "100% Raw Wild Forest Honey & Mountain Herbs",
        "subtitle_ne": "१००% शुद्ध जंगली मह र अर्गानिक हिमाली जडीबुटी",
        "offer_text": "Flat 15% OFF · Farm Direct",
        "offer_text_ne": "१५% छुट · सिधै फार्मबाट",
        "brand_name": "Himalayan Organic",
        "brand_logo": "",
        "image_url": "/src/assets/images/hero_groceries_fresh_1794407355931.jpg",
        "destination_url": "/search?vendor=7b757f41-7abf-49b3-9f1c-3b617540096a",
        "placement": "homepage_top",
        "cta_text": "Shop Now",
        "cta_text_ne": "अहिले किन्नुहोस्",
        "badge": "Featured Merchant",
        "badge_ne": "विशेष विक्रेता",
        "priority": 2,
        "is_active": True,
        "clicks_count": 46
    },
    {
        "id": "ad-handicrafts",
        "db_id": 3,
        "title": "Himalayan Handicrafts & Pashmina",
        "title_ne": "हिमालयन हस्तकला र पश्मिना",
        "subtitle": "Authentic Handwoven Cashmere & Patan Brass Singing Bowls",
        "subtitle_ne": "पाटनका कारीगरद्वारा निर्मित हस्तकला र शुद्ध पश्मिना",
        "offer_text": "Artisan Heritage · Free Delivery",
        "offer_text_ne": "कारीगरी सम्पदा · निःशुल्क डेलिभरी",
        "brand_name": "Himalayan Handicrafts",
        "brand_logo": "",
        "image_url": "/src/assets/images/promo_snacks_drinks_1794407356711.jpg",
        "destination_url": "/search?vendor=0665ec16-0b83-44ed-a086-98e53e8ac3a3",
        "placement": "homepage_top",
        "cta_text": "Explore Collection",
        "cta_text_ne": "संग्रह हेर्नुहोस्",
        "badge": "Sponsored Store",
        "badge_ne": "प्रायोजित पसल",
        "priority": 3,
        "is_active": True,
        "clicks_count": 39
    },
    {
        "id": "ad-1",
        "db_id": 4,
        "title": "Fast 10-Minute Delivery Guarantee",
        "title_ne": "१० मिनेट डेलिभरी ग्यारेन्टी",
        "subtitle": "Kathmandu Valley's fastest hyperlocal grocery dispatch",
        "subtitle_ne": "काठमाडौँ उपत्यकाको सबैभन्दा छिटो किराना सेवा",
        "image_url": "/src/assets/images/promo_fresh_produce_1794407354982.jpg",
        "destination_url": "/category/fruits-vegetables",
        "placement": "sidebar",
        "priority": 4,
        "is_active": True,
        "clicks_count": 42
    },
    {
        "id": "ad-2",
        "db_id": 5,
        "title": "0% Commission for Local Sellers",
        "title_ne": "स्थानीय विक्रेतालाई ०% कमिसन",
        "subtitle": "Join 450+ Kathmandu valley vendors today",
        "subtitle_ne": "आजै ४५०+ विक्रेताहरूसँग जोडिनुहोस्",
        "image_url": "/src/assets/images/vendor_bakery_dairy_1794407355670.jpg",
        "destination_url": "/seller",
        "placement": "sidebar",
        "priority": 5,
        "is_active": True,
        "clicks_count": 28
    },
    {
        "id": "ad-arrivals-deals-1",
        "db_id": 6,
        "title": "Mid-Day Fresh Harvest & Super Savers",
        "title_ne": "ताजा फसल र महा-बचत अफर",
        "subtitle": "Up to 30% OFF on organic vegetables, dairy, and pantry essentials delivered in 15 minutes",
        "subtitle_ne": "अर्गानिक तरकारी, दुग्ध र दैनिक सामग्रीमा ३०% सम्म छुट — १५ मिनेटमै डेलिभरी",
        "image_url": "/src/assets/images/promo_fresh_produce_1794407354982.jpg",
        "destination_url": "/search?section=top_deals",
        "placement": "homepage_between_arrivals_deals",
        "priority": 1,
        "is_active": True,
        "clicks_count": 35
    }
]


class PublicPromotionListView(APIView):
    """List active, in-schedule marketing banner promotions for hero carousel & deals."""
    permission_classes = [AllowAny]

    def get(self, request):
        placement = request.query_params.get('placement')
        now = timezone.now()
        try:
            has_db_promos = MarketingPromotion.objects.exists()
            qs = MarketingPromotion.objects.filter(is_active=True).filter(
                Q(starts_at__isnull=True) | Q(starts_at__lte=now)
            ).filter(
                Q(ends_at__isnull=True) | Q(ends_at__gte=now)
            )
            if placement:
                qs = qs.filter(placement=placement)
            promos = list(MarketingPromotionSerializer(qs, many=True).data)
        except Exception:
            has_db_promos = False
            promos = []

        if not has_db_promos and not promos:
            promos = [p for p in DEFAULT_PROMOTIONS if not placement or p.get('placement') == placement]

        return Response({
            'count': len(promos),
            'next': None,
            'previous': None,
            'results': promos,
            'data': promos,
            'success': True
        })


class PublicAdvertisementListView(APIView):
    """List active, in-schedule banner advertisements."""
    permission_classes = [AllowAny]

    def get(self, request):
        placement = request.query_params.get('placement')
        now = timezone.now()
        try:
            has_db_ads = Advertisement.objects.exists()
            qs = Advertisement.objects.filter(is_active=True).filter(
                Q(starts_at__isnull=True) | Q(starts_at__lte=now)
            ).filter(
                Q(ends_at__isnull=True) | Q(ends_at__gte=now)
            )
            if placement:
                qs = qs.filter(placement=placement)
            ads = list(AdvertisementSerializer(qs, many=True).data)
        except Exception:
            has_db_ads = False
            ads = []

        if not has_db_ads and not ads:
            ads = [a for a in DEFAULT_ADVERTISEMENTS if not placement or a.get('placement') == placement]

        return Response({
            'count': len(ads),
            'results': ads,
            'data': ads,
            'success': True
        })


class AdvertisementClickView(APIView):
    """Track advertisement click event."""
    permission_classes = [AllowAny]

    def post(self, request, id):
        try:
            ad = Advertisement.objects.filter(id=id).first()
            if ad:
                ad.clicks_count += 1
                ad.save(update_fields=['clicks_count'])
        except Exception:
            pass
        return Response({'success': True})


class CouponValidateView(APIView):
    """
    Validate a promotional coupon code against an active shopping cart subtotal.
    Returns discounted amount and revised subtotal.
    """
    permission_classes = [AllowAny]

    @extend_schema(
        summary="Validate Promotional Coupon Code",
        request=CouponValidateSerializer,
        responses={200: CouponValidationResultSerializer}
    )
    def post(self, request):
        serializer = CouponValidateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        code = serializer.validated_data['code'].strip().upper()
        subtotal = serializer.validated_data['subtotal']

        try:
            coupon = Coupon.objects.get(code=code)
        except Coupon.DoesNotExist:
            return Response({
                'code': code,
                'is_valid': False,
                'discount_amount': '0.00',
                'new_subtotal': str(subtotal),
                'message': 'Invalid coupon code.',
            }, status=status.HTTP_400_BAD_REQUEST)

        is_valid, reason = coupon.is_valid(subtotal)
        if not is_valid:
            return Response({
                'code': code,
                'is_valid': False,
                'discount_amount': '0.00',
                'new_subtotal': str(subtotal),
                'message': reason,
            }, status=status.HTTP_400_BAD_REQUEST)

        discount = coupon.calculate_discount(subtotal)
        new_subtotal = max(Decimal('0.00'), subtotal - discount)

        return Response({
            'code': coupon.code,
            'is_valid': True,
            'discount_amount': str(discount.quantize(Decimal('0.01'))),
            'new_subtotal': str(new_subtotal.quantize(Decimal('0.01'))),
            'message': f"Coupon applied: NPR {discount:.2f} discount.",
        }, status=status.HTTP_200_OK)


class AdminCouponListCreateView(generics.ListCreateAPIView):
    """Super Admin view to list, search, filter, and create discount coupons."""
    serializer_class = CouponSerializer
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        qs = Coupon.objects.all().order_by('-created_at')
        search = (self.request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(Q(code__icontains=search) | Q(description__icontains=search))
        is_active = (self.request.query_params.get('is_active') or '').strip().lower()
        if is_active in ('true', '1', 'yes'):
            qs = qs.filter(is_active=True)
        elif is_active in ('false', '0', 'no'):
            qs = qs.filter(is_active=False)
        discount_type = (self.request.query_params.get('discount_type') or '').strip().upper()
        if discount_type and discount_type != 'ALL':
            qs = qs.filter(discount_type=discount_type)
        return qs

    @extend_schema(summary="List Promotional Coupons (Admin)")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(summary="Create Promotional Coupon (Admin)")
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        data = serializer.data
        return Response({'success': True, 'coupon': data, **data}, status=status.HTTP_201_CREATED)


class AdminCouponDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Super Admin endpoint to retrieve, toggle/update, or delete a promotional coupon."""
    serializer_class = CouponSerializer
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    queryset = Coupon.objects.all()
    lookup_field = 'id'
    lookup_url_kwarg = 'pk'

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', True)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        data = serializer.data
        return Response({'success': True, 'coupon': data, **data}, status=status.HTTP_200_OK)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()
        return Response({'success': True, 'message': 'Coupon deleted successfully.'}, status=status.HTTP_200_OK)


class AdminPromotionListCreateView(generics.ListCreateAPIView):
    """Super Admin endpoint to list, search, filter, and create marketing promotions."""
    serializer_class = MarketingPromotionSerializer
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        qs = MarketingPromotion.objects.all().order_by('sort_order', '-created_at')
        search = (self.request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(subtitle__icontains=search)
                | Q(code__icontains=search)
                | Q(badge__icontains=search)
            )
        placement = (self.request.query_params.get('placement') or '').strip()
        if placement and placement.upper() != 'ALL':
            qs = qs.filter(placement=placement)
        is_active = (self.request.query_params.get('is_active') or '').strip().lower()
        if is_active in ('true', '1', 'yes'):
            qs = qs.filter(is_active=True)
        elif is_active in ('false', '0', 'no'):
            qs = qs.filter(is_active=False)
        return qs

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        data = serializer.data
        return Response({'success': True, 'promotion': data, **data}, status=status.HTTP_201_CREATED)


class AdminPromotionDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Super Admin endpoint to update, enable/disable, or delete a marketing promotion."""
    serializer_class = MarketingPromotionSerializer
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    queryset = MarketingPromotion.objects.all()
    lookup_field = 'id'
    lookup_url_kwarg = 'pk'

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', True)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        data = serializer.data
        return Response({'success': True, 'promotion': data, **data}, status=status.HTTP_200_OK)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()
        return Response({'success': True, 'message': 'Promotion deleted successfully.'}, status=status.HTTP_200_OK)


class AdminAdvertisementListCreateView(generics.ListCreateAPIView):
    """Super Admin endpoint to list, search, filter, and create storefront advertisements."""
    serializer_class = AdvertisementSerializer
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        qs = Advertisement.objects.all().order_by('priority', '-created_at')
        search = (self.request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(subtitle__icontains=search)
                | Q(placement__icontains=search)
            )
        placement = (self.request.query_params.get('placement') or '').strip()
        if placement and placement.upper() != 'ALL':
            qs = qs.filter(placement=placement)
        is_active = (self.request.query_params.get('is_active') or '').strip().lower()
        if is_active in ('true', '1', 'yes'):
            qs = qs.filter(is_active=True)
        elif is_active in ('false', '0', 'no'):
            qs = qs.filter(is_active=False)
        return qs

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        data = serializer.data
        return Response({'success': True, 'advertisement': data, **data}, status=status.HTTP_201_CREATED)


class AdminAdvertisementDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Super Admin endpoint to update, activate/pause, or delete an advertisement."""
    serializer_class = AdvertisementSerializer
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    queryset = Advertisement.objects.all()
    lookup_field = 'id'
    lookup_url_kwarg = 'pk'

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', True)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        data = serializer.data
        return Response({'success': True, 'advertisement': data, **data}, status=status.HTTP_200_OK)

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()
        return Response({'success': True, 'message': 'Advertisement deleted successfully.'}, status=status.HTTP_200_OK)


DEFAULT_COUPONS = [
    {
        'id': 'coupon-1',
        'code': 'WELCOME50',
        'description': 'Flat Rs. 50 OFF on orders above Rs. 299',
        'discount_type': 'FLAT',
        'discount_value': 50.0,
        'min_order_amount': 299.0,
        'max_discount_amount': 50.0,
        'is_active': True
    },
    {
        'id': 'coupon-2',
        'code': 'OYO100',
        'description': 'Flat Rs. 100 OFF on orders above Rs. 999',
        'discount_type': 'FLAT',
        'discount_value': 100.0,
        'min_order_amount': 999.0,
        'max_discount_amount': 100.0,
        'is_active': True
    },
    {
        'id': 'coupon-3',
        'code': 'FREEDELIVERY',
        'description': 'Free delivery on orders over Rs. 499',
        'discount_type': 'FREE_DELIVERY',
        'discount_value': 100.0,
        'min_order_amount': 499.0,
        'max_discount_amount': 100.0,
        'is_active': True
    }
]


class ActiveCouponsListView(APIView):
    """List currently active, non-expired, within-limit coupons for customers."""
    permission_classes = [AllowAny]

    def get(self, request):
        now = timezone.now()
        has_db_coupons = Coupon.objects.exists()
        coupons = (
            Coupon.objects.filter(is_active=True)
            .filter(Q(starts_at__isnull=True) | Q(starts_at__lte=now))
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gte=now))
            .filter(Q(usage_limit__isnull=True) | Q(usage_count__lt=F('usage_limit')))
            .order_by('-created_at')
        )
        if not has_db_coupons:
            return Response({
                'count': len(DEFAULT_COUPONS),
                'results': DEFAULT_COUPONS
            })

        results = [
            {
                'id': str(c.id),
                'code': c.code,
                'description': c.description or f"{c.get_discount_type_display()}: NPR {c.discount_value} off on min orders of NPR {c.min_order_amount}",
                'discount_type': c.discount_type,
                'discount_value': float(c.discount_value),
                'min_order_amount': float(c.min_order_amount or 0),
                'max_discount_amount': float(c.max_discount_amount) if c.max_discount_amount is not None else float(c.discount_value),
                'is_active': c.is_active,
            }
            for c in coupons
        ]
        return Response({
            'count': len(results),
            'results': results
        })


class CouponApplyView(APIView):
    """Validate and apply a coupon to the active shopping cart."""
    permission_classes = [AllowAny]

    def post(self, request):
        from apps.cart.views import get_or_create_cart
        from apps.cart.serializers import CartSerializer
        code = request.data.get('code', '').strip().upper()
        if not code:
            return Response({'success': False, 'message': 'Coupon code is required.'}, status=status.HTTP_400_BAD_REQUEST)

        cart = get_or_create_cart(request)
        cart_data = CartSerializer(cart).data
        subtotal = Decimal(str(cart_data['subtotal']))
        if subtotal <= 0:
            return Response({'success': False, 'message': 'Cart is empty.'}, status=status.HTTP_400_BAD_REQUEST)

        db_coupon = Coupon.objects.filter(code=code).first()
        discount = Decimal('0.0')
        desc = ""
        if db_coupon:
            is_valid, reason = db_coupon.is_valid(subtotal)
            if not is_valid:
                return Response({'success': False, 'message': reason}, status=status.HTTP_400_BAD_REQUEST)
            discount = db_coupon.calculate_discount(subtotal)
            desc = f"NPR {discount:.2f} discount applied."
        elif not Coupon.objects.exists():
            matching = next((c for c in DEFAULT_COUPONS if c['code'] == code), None)
            if not matching:
                return Response({'success': False, 'message': 'Invalid promotional coupon code.'}, status=status.HTTP_400_BAD_REQUEST)
            if subtotal < Decimal(str(matching['min_order_amount'])):
                return Response({
                    'success': False,
                    'message': f"Minimum order amount of NPR {matching['min_order_amount']} required for {code}."
                }, status=status.HTTP_400_BAD_REQUEST)
            discount = Decimal(str(matching['discount_value']))
            desc = matching['description']

        cart_data['coupon'] = {
            'id': code,
            'code': code,
            'description': desc,
            'discount_amount': float(discount)
        }
        cart_data['discount_amount'] = float(discount)
        cart_data['delivery_fee'] = 0.0
        cart_data['tax_total'] = 0.0
        cart_data['tax'] = 0.0
        cart_data['handling_fee'] = 0.0
        cart_data['total'] = max(0.0, float(subtotal - discount))

        return Response({
            'success': True,
            'coupon': cart_data['coupon'],
            'cart': cart_data
        }, status=status.HTTP_200_OK)


class CouponRemoveView(APIView):
    """Remove coupon and recalculate normal totals."""
    permission_classes = [AllowAny]

    def delete(self, request):
        from apps.cart.views import get_or_create_cart
        from apps.cart.serializers import CartSerializer
        cart = get_or_create_cart(request)
        cart_data = CartSerializer(cart).data
        cart_data['coupon'] = None
        cart_data['discount_amount'] = 0.0
        return Response({
            'success': True,
            'cart': cart_data
        }, status=status.HTTP_200_OK)


def get_image_file_from_request(request):
    """Extract uploaded image file from request.FILES or base64 data_url."""
    if 'image' in request.FILES:
        return request.FILES['image']
    data_url = request.data.get('data_url') or request.data.get('image')
    if isinstance(data_url, str) and data_url.startswith('data:'):
        try:
            format_part, img_str = data_url.split(';base64,')
            ext = format_part.split('/')[-1]
            if ext == 'jpeg':
                ext = 'jpg'
            filename = request.data.get('filename') or f"hero_{uuid.uuid4().hex[:10]}.{ext}"
            return ContentFile(base64.b64decode(img_str), name=filename)
        except Exception:
            pass
    return None


class HeroBannerPublicListView(APIView):
    """
    Public GET /api/hero-banners/
    Returns all active hero banners sorted by display_order ascending and -created_at descending.
    Each item contains an absolute image_url path.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        from django.db import DatabaseError
        try:
            banners = list(HeroBanner.objects.filter(is_active=True).order_by('display_order', '-created_at'))
            serializer = HeroBannerSerializer(banners, many=True, context={'request': request})
            return Response(serializer.data, status=status.HTTP_200_OK)
        except DatabaseError:
            return Response([], status=status.HTTP_200_OK)


class AdminHeroBannerListCreateView(APIView):
    """
    Admin GET & POST /api/admin/hero-banners/
    Supports listing all banners and uploading new hero banners via multipart or base64.
    """
    permission_classes = [IsAuthenticated, IsPlatformAdmin]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request):
        banners = HeroBanner.objects.all().order_by('display_order', '-created_at')
        serializer = HeroBannerSerializer(banners, many=True, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request):
        image_file = get_image_file_from_request(request)
        if not image_file:
            return Response({'error': 'Image file is required.'}, status=status.HTTP_400_BAD_REQUEST)

        target_url = (request.data.get('target_url') or '/').strip() or '/'
        alt_text = (request.data.get('alt_text') or 'OyoPasal Promotional Banner').strip() or 'OyoPasal Promotional Banner'
        try:
            display_order = int(request.data.get('display_order', 0))
        except (ValueError, TypeError):
            display_order = 0

        is_active_val = request.data.get('is_active', True)
        if isinstance(is_active_val, str):
            is_active = is_active_val.lower() not in ('false', '0', 'no')
        else:
            is_active = bool(is_active_val)

        banner = HeroBanner.objects.create(
            image=image_file,
            target_url=target_url,
            alt_text=alt_text,
            display_order=display_order,
            is_active=is_active
        )
        serializer = HeroBannerSerializer(banner, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class AdminHeroBannerDetailView(APIView):
    """
    Admin GET, PATCH, PUT, DELETE /api/admin/hero-banners/<int:pk>/
    """
    permission_classes = [IsAuthenticated, IsPlatformAdmin]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_object(self, pk):
        try:
            return HeroBanner.objects.get(pk=pk)
        except HeroBanner.DoesNotExist:
            return None

    def get(self, request, pk):
        banner = self.get_object(pk)
        if not banner:
            return Response({'error': 'Banner not found.'}, status=status.HTTP_404_NOT_FOUND)
        serializer = HeroBannerSerializer(banner, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    def patch(self, request, pk):
        banner = self.get_object(pk)
        if not banner:
            return Response({'error': 'Banner not found.'}, status=status.HTTP_404_NOT_FOUND)

        if 'target_url' in request.data:
            banner.target_url = (request.data.get('target_url') or '/').strip() or '/'
        if 'alt_text' in request.data:
            banner.alt_text = (request.data.get('alt_text') or 'OyoPasal Promotional Banner').strip()
        if 'display_order' in request.data:
            try:
                banner.display_order = int(request.data['display_order'])
            except (ValueError, TypeError):
                pass
        if 'is_active' in request.data:
            val = request.data['is_active']
            if isinstance(val, str):
                banner.is_active = val.lower() not in ('false', '0', 'no')
            else:
                banner.is_active = bool(val)

        new_image = get_image_file_from_request(request)
        if new_image:
            banner.image = new_image

        banner.save()
        serializer = HeroBannerSerializer(banner, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    def put(self, request, pk):
        return self.patch(request, pk)

    def delete(self, request, pk):
        banner = self.get_object(pk)
        if not banner:
            return Response({'error': 'Banner not found.'}, status=status.HTTP_404_NOT_FOUND)
        banner.delete()
        return Response({'success': True, 'message': 'Banner deleted successfully.'}, status=status.HTTP_200_OK)


class AdminHeroBannerReorderView(APIView):
    """
    POST /api/admin/hero-banners/reorder/
    Supports { banner_id: int, direction: 'up' | 'down' } or { order_ids: [id1, id2, ...] }
    """
    permission_classes = [IsAuthenticated, IsPlatformAdmin]

    def post(self, request):
        banner_id = request.data.get('banner_id')
        direction = request.data.get('direction')
        if banner_id and direction in ('up', 'down'):
            banners = list(HeroBanner.objects.all().order_by('display_order', '-created_at'))
            idx = next((i for i, b in enumerate(banners) if b.id == int(banner_id)), None)
            if idx is not None:
                swap_idx = idx - 1 if direction == 'up' else idx + 1
                if 0 <= swap_idx < len(banners):
                    # Ensure distinctive display orders
                    current = banners[idx]
                    target = banners[swap_idx]
                    if current.display_order == target.display_order:
                        for i, b in enumerate(banners):
                            b.display_order = i * 10
                            b.save(update_fields=['display_order'])
                        current.refresh_from_db()
                        target.refresh_from_db()

                    current_order = current.display_order
                    target_order = target.display_order
                    current.display_order = target_order
                    target.display_order = current_order
                    current.save(update_fields=['display_order'])
                    target.save(update_fields=['display_order'])

            banners = HeroBanner.objects.all().order_by('display_order', '-created_at')
            serializer = HeroBannerSerializer(banners, many=True, context={'request': request})
            return Response(serializer.data, status=status.HTTP_200_OK)

        order_ids = request.data.get('order_ids')
        if isinstance(order_ids, list):
            for i, b_id in enumerate(order_ids):
                HeroBanner.objects.filter(pk=b_id).update(display_order=i)
            banners = HeroBanner.objects.all().order_by('display_order', '-created_at')
            serializer = HeroBannerSerializer(banners, many=True, context={'request': request})
            return Response(serializer.data, status=status.HTTP_200_OK)

        return Response({'error': 'Invalid reorder parameters.'}, status=status.HTTP_400_BAD_REQUEST)



