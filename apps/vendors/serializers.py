from rest_framework import serializers
from apps.vendors.models import VendorProfile, VendorDocument, VendorStatus, SellerApplication

class VendorDocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = VendorDocument
        fields = ('id', 'document_type', 'document_url', 'is_verified', 'verified_at', 'created_at')
        read_only_fields = ('id', 'is_verified', 'verified_at', 'created_at')


class VendorProfileSerializer(serializers.ModelSerializer):
    documents = VendorDocumentSerializer(many=True, read_only=True)
    store = serializers.SerializerMethodField()
    stores = serializers.SerializerMethodField()

    class Meta:
        model = VendorProfile
        fields = (
            'id', 'business_name', 'slug', 'pan_vat_number', 'registration_number',
            'business_category', 'store_description', 'recovery_email', 'status', 'rejection_reason',
            'commission_rate_override', 'bank_name', 'bank_account_name',
            'bank_account_number', 'bank_branch', 'logo_url', 'banner_url',
            'documents', 'store', 'stores', 'created_at', 'updated_at'
        )
        read_only_fields = ('id', 'slug', 'status', 'rejection_reason', 'commission_rate_override', 'store', 'stores', 'created_at', 'updated_at')

    def get_store(self, obj):
        from apps.stores.models import Store
        from apps.stores.serializers import StoreDetailSerializer
        store = obj.stores.filter(is_active=True).first() or obj.stores.first()
        if not store:
            from django.utils.text import slugify
            base_slug = slugify(obj.business_name) or f"store-{str(obj.id)[:8]}"
            slug = base_slug
            counter = 1
            while Store.objects.filter(slug=slug).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            store = Store.objects.create(
                vendor=obj,
                name=obj.business_name,
                slug=slug,
                description=obj.store_description or f"Official storefront of {obj.business_name}",
                contact_email=getattr(obj.user, 'email', ''),
                is_active=True,
                is_verified=False
            )
        return StoreDetailSerializer(store).data

    def get_stores(self, obj):
        from apps.stores.serializers import StoreDetailSerializer
        return StoreDetailSerializer(obj.stores.all(), many=True).data

    def to_representation(self, instance):
        data = super().to_representation(instance)
        has_verified_store = instance.stores.filter(is_verified=True).exists()
        is_approved = (instance.status == 'APPROVED') or has_verified_store
        effective_status = 'APPROVED' if is_approved else instance.status
        data['status'] = effective_status
        data['is_approved'] = is_approved
        data['is_verified'] = is_approved
        data['verified'] = is_approved
        data['approval_status'] = 'approved' if is_approved else str(effective_status).lower()
        return data


class VendorOverviewSalesSerializer(serializers.Serializer):
    today_sales = serializers.CharField()
    yesterday_sales = serializers.CharField()
    week_sales = serializers.CharField()
    month_sales = serializers.CharField()
    total_sales = serializers.CharField()
    average_order_value = serializers.CharField()


class VendorOverviewOrdersSerializer(serializers.Serializer):
    total_orders = serializers.IntegerField()
    today_orders = serializers.IntegerField()
    pending_orders = serializers.IntegerField()
    in_transit_orders = serializers.IntegerField()
    delivered_orders = serializers.IntegerField()
    cancelled_orders = serializers.IntegerField()


class VendorOverviewProductsSerializer(serializers.Serializer):
    total_products = serializers.IntegerField()
    active_products = serializers.IntegerField()
    out_of_stock_products = serializers.IntegerField()
    low_stock_products = serializers.IntegerField()


class VendorOverviewFinancialsSerializer(serializers.Serializer):
    platform_commission = serializers.CharField()
    vendor_net_earnings = serializers.CharField()
    pending_settlements = serializers.CharField()
    completed_settlements = serializers.CharField()


class VendorDashboardOverviewResponseSerializer(serializers.Serializer):
    sales = VendorOverviewSalesSerializer()
    orders = VendorOverviewOrdersSerializer()
    products = VendorOverviewProductsSerializer()
    financials = VendorOverviewFinancialsSerializer()


class VendorStaffMemberSerializer(serializers.ModelSerializer):
    user_email = serializers.EmailField(source='user.email', read_only=True)
    first_name = serializers.CharField(source='user.first_name', read_only=True)
    last_name = serializers.CharField(source='user.last_name', read_only=True)

    class Meta:
        from apps.vendors.models import VendorStaffMember
        model = VendorStaffMember
        fields = (
            'id', 'user', 'user_email', 'first_name', 'last_name',
            'can_manage_products', 'can_manage_orders', 'can_manage_inventory',
            'can_view_settlements', 'can_manage_staff', 'created_at'
        )
        read_only_fields = ('id', 'user_email', 'first_name', 'last_name', 'created_at')


class VendorKYCVerificationSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=['APPROVED', 'REJECTED'])
    rejection_reason = serializers.CharField(required=False, allow_blank=True)


class VendorSalesTrendItemSerializer(serializers.Serializer):
    date = serializers.CharField()
    gross_sales = serializers.CharField()
    net_earnings = serializers.CharField()
    order_count = serializers.IntegerField()


class VendorTopProductItemSerializer(serializers.Serializer):
    product_id = serializers.CharField()
    product_name = serializers.CharField()
    units_sold = serializers.IntegerField()
    revenue = serializers.CharField()


class PublicVendorSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source='business_name')
    rating = serializers.SerializerMethodField()
    delivery_time_mins = serializers.SerializerMethodField()
    verified = serializers.SerializerMethodField()
    approval_status = serializers.SerializerMethodField()
    is_online = serializers.SerializerMethodField()
    description = serializers.CharField(source='store_description', default='')
    distance_km = serializers.SerializerMethodField()
    location = serializers.SerializerMethodField()
    image = serializers.SerializerMethodField()
    logo_url = serializers.SerializerMethodField()
    cover_image_url = serializers.SerializerMethodField()
    max_local_delivery_km = serializers.SerializerMethodField()
    tags = serializers.SerializerMethodField()
    lat = serializers.SerializerMethodField()
    lng = serializers.SerializerMethodField()
    estimated_minutes = serializers.SerializerMethodField()
    delivery_time = serializers.SerializerMethodField()

    class Meta:
        model = VendorProfile
        fields = (
            'id', 'name', 'slug', 'rating', 'delivery_time_mins', 'delivery_time',
            'estimated_minutes', 'verified', 'approval_status', 'is_online',
            'description', 'distance_km', 'location', 'image', 'logo_url',
            'cover_image_url', 'max_local_delivery_km', 'tags', 'lat', 'lng'
        )

    def _primary_store(self, obj):
        if not hasattr(obj, 'stores'):
            return None
        return obj.stores.filter(is_active=True).first() or obj.stores.first()

    def _distance_info(self, obj):
        from apps.common.distance import compute_road_distance_and_eta, parse_request_coords
        cust_lat, cust_lng = parse_request_coords(self.context.get('request'))
        return compute_road_distance_and_eta(
            cust_lat,
            cust_lng,
            self.get_lat(obj),
            self.get_lng(obj),
        )

    def get_rating(self, obj):
        return 4.8

    def get_delivery_time_mins(self, obj):
        info = self._distance_info(obj)
        return info['delivery_time'] if info else None

    def get_delivery_time(self, obj):
        info = self._distance_info(obj)
        return info['delivery_time'] if info else None

    def get_estimated_minutes(self, obj):
        info = self._distance_info(obj)
        return info['estimated_minutes'] if info else None

    def get_verified(self, obj):
        return obj.status == 'APPROVED'

    def get_approval_status(self, obj):
        return obj.status.lower()

    def get_is_online(self, obj):
        if hasattr(obj, 'stores') and obj.stores.exists():
            return obj.stores.filter(is_active=True).exists()
        return obj.status == 'APPROVED'

    def get_distance_km(self, obj):
        info = self._distance_info(obj)
        return info['distance_km'] if info else None

    def get_location(self, obj):
        store = self._primary_store(obj)
        if store and store.address:
            return store.address
        return obj.business_category or 'Kathmandu'

    def get_logo_url(self, obj):
        store = self._primary_store(obj)
        return obj.logo_url or (store.logo_url if store and store.logo_url else '')

    def get_cover_image_url(self, obj):
        store = self._primary_store(obj)
        return obj.banner_url or (store.banner_url if store and store.banner_url else '') or self.get_logo_url(obj)

    def get_max_local_delivery_km(self, obj):
        store = self._primary_store(obj)
        return float(getattr(store, 'max_local_delivery_km', 15.0) or 15.0)

    def get_image(self, obj):
        return self.get_cover_image_url(obj) or self.get_logo_url(obj)

    def get_tags(self, obj):
        if obj.business_category:
            return [t.strip() for t in obj.business_category.split(',') if t.strip()]
        return []

    def get_lat(self, obj):
        store = self._primary_store(obj)
        if store and store.latitude is not None:
            return float(store.latitude)
        if getattr(obj, 'latitude', None) is not None:
            return float(obj.latitude)
        return None

    def get_lng(self, obj):
        store = self._primary_store(obj)
        if store and store.longitude is not None:
            return float(store.longitude)
        if getattr(obj, 'longitude', None) is not None:
            return float(obj.longitude)
        return None


class AdminSellerListSerializer(serializers.ModelSerializer):
    """
    Comprehensive read-only serializer for Super Admin seller management,
    combining VendorProfile, primary Store, owner User, and SellerApplication metadata.
    """
    db_id = serializers.SerializerMethodField()
    name = serializers.SerializerMethodField()
    owner_name = serializers.SerializerMethodField()
    email = serializers.EmailField(source='user.email', read_only=True)
    phone = serializers.SerializerMethodField()
    area = serializers.SerializerMethodField()
    city = serializers.SerializerMethodField()
    verified = serializers.SerializerMethodField()
    approval_status = serializers.SerializerMethodField()
    application_status = serializers.SerializerMethodField()
    application_number = serializers.SerializerMethodField()
    commission_rate = serializers.SerializerMethodField()
    is_active = serializers.SerializerMethodField()
    is_online = serializers.SerializerMethodField()
    rating = serializers.SerializerMethodField()
    delivery_time_mins = serializers.SerializerMethodField()
    profile = serializers.SerializerMethodField()

    class Meta:
        model = VendorProfile
        fields = (
            'id', 'db_id', 'name', 'business_name', 'slug', 'owner_name',
            'email', 'phone', 'area', 'city', 'verified', 'approval_status',
            'application_status', 'application_number', 'commission_rate',
            'is_active', 'is_online', 'rating', 'delivery_time_mins',
            'business_category', 'pan_vat_number', 'registration_number',
            'created_at', 'profile',
        )

    def _primary_store(self, obj):
        stores = list(obj.stores.all()) if hasattr(obj, 'stores') else []
        if not stores:
            return None
        return next((s for s in stores if s.is_active), stores[0])

    def _latest_application(self, obj):
        apps = list(obj.user.seller_applications.all()) if getattr(obj, 'user', None) else []
        if apps:
            return sorted(apps, key=lambda a: a.created_at, reverse=True)[0]
        if getattr(obj, 'user', None) and obj.user.email:
            return SellerApplication.objects.filter(email__iexact=obj.user.email).order_by('-created_at').first()
        return None

    def get_db_id(self, obj):
        return str(obj.id)

    def get_name(self, obj):
        st = self._primary_store(obj)
        return (st.name if st and st.name else obj.business_name)

    def get_owner_name(self, obj):
        u = getattr(obj, 'user', None)
        if not u:
            return ''
        full = f"{u.first_name or ''} {u.last_name or ''}".strip()
        return full or u.email

    def get_phone(self, obj):
        u = getattr(obj, 'user', None)
        st = self._primary_store(obj)
        return (u.phone_number if u and u.phone_number else None) or (st.contact_phone if st and st.contact_phone else '')

    def get_area(self, obj):
        st = self._primary_store(obj)
        if st:
            return st.area_ward or st.address or obj.business_category or 'Kathmandu'
        return obj.business_category or 'Kathmandu'

    def get_city(self, obj):
        app = self._latest_application(obj)
        if app and app.district:
            return app.district
        return 'Kathmandu'

    def get_verified(self, obj):
        st = self._primary_store(obj)
        return obj.status == VendorStatus.APPROVED or bool(st and st.is_verified)

    def get_approval_status(self, obj):
        return str(obj.status or 'PENDING').lower()

    def get_application_status(self, obj):
        app = self._latest_application(obj)
        if app:
            return str(app.status).lower()
        return str(obj.status or 'PENDING').lower()

    def get_application_number(self, obj):
        app = self._latest_application(obj)
        return app.application_number if app else None

    def get_commission_rate(self, obj):
        return float(obj.commission_rate_override) if obj.commission_rate_override is not None else 10.0

    def get_is_active(self, obj):
        u = getattr(obj, 'user', None)
        st = self._primary_store(obj)
        user_active = bool(u.is_active) if u else False
        store_active = bool(st.is_active) if st else True
        return user_active and store_active

    def get_is_online(self, obj):
        return self.get_is_active(obj) and obj.status == VendorStatus.APPROVED

    def get_rating(self, obj):
        return 4.8

    def get_delivery_time_mins(self, obj):
        return '15-25 mins'

    def get_profile(self, obj):
        app = self._latest_application(obj)
        return {
            'id': str(obj.id),
            'vendorId': str(obj.id),
            'userId': str(obj.user_id),
            'businessName': obj.business_name,
            'contactPerson': self.get_owner_name(obj),
            'phone': self.get_phone(obj),
            'email': obj.user.email if getattr(obj, 'user', None) else '',
            'panVatNumber': obj.pan_vat_number or None,
            'dailyOrdersEstimate': None,
            'approvalStatus': self.get_approval_status(obj),
            'rejectionReason': obj.rejection_reason or None,
            'applicationNumber': app.application_number if app else None,
            'applicationStatus': str(app.status).lower() if app else None,
        }


class AdminSellerApprovalSerializer(serializers.Serializer):
    approval_status = serializers.CharField(required=False)
    status = serializers.CharField(required=False)
    commission_rate = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, min_value=0, max_value=100)
    rejection_reason = serializers.CharField(required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False)


