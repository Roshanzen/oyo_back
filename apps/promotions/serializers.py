from datetime import datetime, time
from decimal import Decimal
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import serializers
from .models import Coupon, CouponDiscountType, CouponUsage, MarketingPromotion, Advertisement, HeroBanner


def _parse_flexible_datetime(val, end_of_day=False):
    if val in (None, ''):
        return None
    if isinstance(val, datetime):
        return timezone.make_aware(val) if timezone.is_naive(val) else val
    raw = str(val).strip()
    dt = parse_datetime(raw)
    if dt is not None:
        return timezone.make_aware(dt) if timezone.is_naive(dt) else dt
    d = parse_date(raw)
    if d is not None:
        t = time.max.replace(microsecond=0) if end_of_day else time.min
        return timezone.make_aware(datetime.combine(d, t), timezone.get_current_timezone())
    raise serializers.ValidationError(f"Invalid date/datetime format: '{raw}'. Use YYYY-MM-DD or ISO-8601.")


class CouponSerializer(serializers.ModelSerializer):
    discountType = serializers.SerializerMethodField()
    discountValue = serializers.SerializerMethodField()
    maxDiscountAmount = serializers.SerializerMethodField()
    minOrderAmount = serializers.SerializerMethodField()
    usedCount = serializers.IntegerField(source='usage_count', read_only=True)
    usageLimit = serializers.IntegerField(source='usage_limit', read_only=True)
    isActive = serializers.BooleanField(source='is_active', read_only=True)

    class Meta:
        model = Coupon
        fields = [
            'id',
            'code',
            'description',
            'discount_type',
            'discount_value',
            'max_discount_amount',
            'min_order_amount',
            'usage_limit',
            'usage_count',
            'is_active',
            'starts_at',
            'expires_at',
            'created_at',
            'discountType',
            'discountValue',
            'maxDiscountAmount',
            'minOrderAmount',
            'usedCount',
            'usageLimit',
            'isActive',
        ]
        read_only_fields = ['id', 'usage_count', 'created_at']

    def get_discountType(self, obj):
        return str(obj.discount_type or CouponDiscountType.PERCENTAGE).lower()

    def get_discountValue(self, obj):
        return float(obj.discount_value or 0)

    def get_maxDiscountAmount(self, obj):
        return float(obj.max_discount_amount) if obj.max_discount_amount is not None else None

    def get_minOrderAmount(self, obj):
        return float(obj.min_order_amount or 0)

    def to_internal_value(self, data):
        mutable = dict(data) if hasattr(data, 'items') else {}
        if 'discountType' in mutable and 'discount_type' not in mutable:
            mutable['discount_type'] = mutable.pop('discountType')
        if 'discountValue' in mutable and 'discount_value' not in mutable:
            mutable['discount_value'] = mutable.pop('discountValue')
        if 'maxDiscountAmount' in mutable and 'max_discount_amount' not in mutable:
            mutable['max_discount_amount'] = mutable.pop('maxDiscountAmount')
        if 'minOrderAmount' in mutable and 'min_order_amount' not in mutable:
            mutable['min_order_amount'] = mutable.pop('minOrderAmount')
        if 'usageLimit' in mutable and 'usage_limit' not in mutable:
            mutable['usage_limit'] = mutable.pop('usageLimit')
        if 'isActive' in mutable and 'is_active' not in mutable:
            mutable['is_active'] = mutable.pop('isActive')

        if 'code' in mutable and isinstance(mutable['code'], str):
            mutable['code'] = mutable['code'].strip().upper()
        if 'discount_type' in mutable and isinstance(mutable['discount_type'], str):
            dt_norm = mutable['discount_type'].strip().upper()
            if dt_norm in ('FLAT', 'AMOUNT'):
                dt_norm = CouponDiscountType.FIXED
            elif dt_norm in ('PERCENT', 'PCT'):
                dt_norm = CouponDiscountType.PERCENTAGE
            mutable['discount_type'] = dt_norm
        for dt_key, eod in (('starts_at', False), ('expires_at', True)):
            if dt_key in mutable:
                if mutable[dt_key] in ('', None):
                    if dt_key == 'expires_at':
                        mutable[dt_key] = None
                    else:
                        mutable.pop(dt_key, None)
                else:
                    parsed = _parse_flexible_datetime(mutable[dt_key], end_of_day=eod)
                    mutable[dt_key] = parsed.isoformat() if parsed else None
        return super().to_internal_value(mutable)

    def validate(self, attrs):
        discount_type = attrs.get('discount_type', getattr(self.instance, 'discount_type', CouponDiscountType.PERCENTAGE))
        discount_value = attrs.get('discount_value', getattr(self.instance, 'discount_value', None))
        if discount_value is not None:
            if discount_value <= Decimal('0.00'):
                raise serializers.ValidationError({'discount_value': 'Discount value must be greater than 0.'})
            if discount_type == CouponDiscountType.PERCENTAGE and discount_value > Decimal('100.00'):
                raise serializers.ValidationError({'discount_value': 'Percentage discount cannot exceed 100%.'})
        starts_at = attrs.get('starts_at', getattr(self.instance, 'starts_at', None))
        expires_at = attrs.get('expires_at', getattr(self.instance, 'expires_at', None))
        if starts_at and expires_at and expires_at < starts_at:
            raise serializers.ValidationError({'expires_at': 'Expiration date cannot be before start date.'})
        return attrs


class CouponValidateSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=40)
    subtotal = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'))


class CouponValidationResultSerializer(serializers.Serializer):
    code = serializers.CharField()
    is_valid = serializers.BooleanField()
    discount_amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    new_subtotal = serializers.DecimalField(max_digits=12, decimal_places=2)
    message = serializers.CharField()


class MarketingPromotionSerializer(serializers.ModelSerializer):
    db_id = serializers.SerializerMethodField()
    image_url = serializers.CharField(source='image', read_only=True)

    class Meta:
        model = MarketingPromotion
        fields = [
            'id', 'db_id', 'title', 'title_ne', 'subtitle', 'subtitle_ne',
            'badge', 'badge_ne', 'cta_text', 'cta_text_ne', 'cta_category',
            'destination_url', 'image', 'image_url', 'code', 'color_theme', 'placement',
            'sort_order', 'is_active', 'starts_at', 'ends_at'
        ]

    def get_db_id(self, obj):
        return str(obj.id)

    def to_internal_value(self, data):
        mutable = dict(data) if hasattr(data, 'items') else {}
        if 'image_url' in mutable and not mutable.get('image'):
            mutable['image'] = mutable.pop('image_url')
        for dt_key, eod in (('starts_at', False), ('ends_at', True)):
            if dt_key in mutable:
                if mutable[dt_key] in ('', None):
                    mutable[dt_key] = None if dt_key == 'ends_at' else timezone.now().isoformat()
                else:
                    parsed = _parse_flexible_datetime(mutable[dt_key], end_of_day=eod)
                    mutable[dt_key] = parsed.isoformat() if parsed else None
        return super().to_internal_value(mutable)

    def validate(self, attrs):
        starts_at = attrs.get('starts_at', getattr(self.instance, 'starts_at', None))
        ends_at = attrs.get('ends_at', getattr(self.instance, 'ends_at', None))
        if starts_at and ends_at and ends_at < starts_at:
            raise serializers.ValidationError({'ends_at': 'End date cannot be earlier than start date.'})
        return attrs


class AdvertisementSerializer(serializers.ModelSerializer):
    db_id = serializers.SerializerMethodField()

    class Meta:
        model = Advertisement
        fields = [
            'id', 'db_id', 'title', 'title_ne', 'subtitle', 'subtitle_ne',
            'image_url', 'destination_url', 'placement', 'priority',
            'is_active', 'starts_at', 'ends_at', 'clicks_count', 'impressions_count'
        ]
        read_only_fields = ['id', 'db_id', 'clicks_count', 'impressions_count']

    def get_db_id(self, obj):
        return str(obj.id)

    def to_internal_value(self, data):
        mutable = dict(data) if hasattr(data, 'items') else {}
        for dt_key, eod in (('starts_at', False), ('ends_at', True)):
            if dt_key in mutable:
                if mutable[dt_key] in ('', None):
                    mutable[dt_key] = None if dt_key == 'ends_at' else timezone.now().isoformat()
                else:
                    parsed = _parse_flexible_datetime(mutable[dt_key], end_of_day=eod)
                    mutable[dt_key] = parsed.isoformat() if parsed else None
        return super().to_internal_value(mutable)

    def validate(self, attrs):
        starts_at = attrs.get('starts_at', getattr(self.instance, 'starts_at', None))
        ends_at = attrs.get('ends_at', getattr(self.instance, 'ends_at', None))
        if starts_at and ends_at and ends_at < starts_at:
            raise serializers.ValidationError({'ends_at': 'End date cannot be earlier than start date.'})
        return attrs


class HeroBannerSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()

    class Meta:
        from .models import HeroBanner
        model = HeroBanner
        fields = [
            'id',
            'image',
            'image_url',
            'target_url',
            'alt_text',
            'display_order',
            'is_active',
            'created_at',
        ]
        read_only_fields = ['id', 'image_url', 'created_at']

    def get_image_url(self, obj):
        if not obj.image:
            return ''
        try:
            url = obj.image.url
        except Exception:
            return ''
        request = self.context.get('request')
        if request:
            return request.build_absolute_uri(url)
        return url



