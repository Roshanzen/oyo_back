import uuid
from decimal import Decimal
from django.db import transaction
from django.utils.text import slugify
from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field
from apps.catalogue.models import (
    Category,
    Brand,
    Product,
    ProductVariant,
    ProductImage,
    Product360Frame,
    ProductStatus,
    ProductModerationLog,
    is_edible_category,
)
from apps.stores.models import Store

class SubCategorySerializer(serializers.ModelSerializer):
    parent_id = serializers.UUIDField(source='parent.id', read_only=True, allow_null=True)
    parent = serializers.UUIDField(source='parent.id', read_only=True, allow_null=True)
    image_url = serializers.SerializerMethodField()
    image = serializers.SerializerMethodField()
    imageUrl = serializers.SerializerMethodField()
    item_count = serializers.SerializerMethodField()
    product_count = serializers.SerializerMethodField()
    is_edible = serializers.SerializerMethodField()
    subcategories = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = [
            'id', 'parent_id', 'parent', 'name', 'slug', 'description', 'icon_url',
            'image_url', 'image', 'imageUrl', 'is_edible', 'category_group',
            'ordering', 'is_active', 'item_count', 'product_count', 'subcategories'
        ]

    def get_is_edible(self, obj):
        return bool(getattr(obj, 'is_edible', False) or is_edible_category(obj))

    def get_image_url(self, obj):
        url = None
        if hasattr(obj, 'image') and obj.image:
            try:
                url = obj.image.url
            except Exception:
                url = None
        if not url:
            url = getattr(obj, 'image_url', None)
        if not url:
            return None
        url = str(url).strip()
        if not url:
            return None
        if not url.startswith('http') and not url.startswith('data:'):
            if not url.startswith('/'):
                url = f"/{url}"
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(url)
        return url

    def get_image(self, obj):
        if hasattr(obj, 'image') and obj.image:
            try:
                return obj.image.url
            except Exception:
                pass
        return self.get_image_url(obj)

    def get_imageUrl(self, obj):
        return self.get_image_url(obj)

    def get_product_count(self, obj):
        if hasattr(obj, 'product_count') and obj.product_count is not None:
            return obj.product_count
        from django.db.models import Q
        from apps.catalogue.models import Product, ProductStatus
        return Product.objects.filter(
            Q(category_id=obj.id) | Q(categories__id=obj.id),
            is_deleted=False,
            status=ProductStatus.APPROVED,
            store__is_active=True
        ).distinct().count()

    def get_item_count(self, obj):
        return self.get_product_count(obj)

    def get_subcategories(self, obj):
        depth = int(self.context.get('_depth', 0))
        if depth >= 3:
            return []
        prefetched = getattr(obj, '_prefetched_objects_cache', {}).get('subcategories')
        children = (
            list(prefetched)
            if prefetched is not None
            else list(obj.subcategories.filter(is_active=True, is_deleted=False).order_by('ordering', 'name'))
        )
        if not children:
            return []
        next_ctx = {**self.context, '_depth': depth + 1}
        return SubCategorySerializer(children, many=True, context=next_ctx).data


class CategoryCreateSerializer(serializers.ModelSerializer):
    parent_id = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    clear_image = serializers.BooleanField(required=False, default=False, write_only=True)

    class Meta:
        model = Category
        fields = [
            'id', 'parent_id', 'name', 'slug', 'description',
            'icon_url', 'image', 'image_url', 'clear_image', 'is_edible', 'category_group',
            'ordering', 'is_active'
        ]
        read_only_fields = ['id']
        extra_kwargs = {
            'slug': {'required': False, 'allow_blank': True},
            'is_active': {'required': False, 'default': True},
            'is_edible': {'required': False, 'default': False},
            'category_group': {'required': False, 'default': 'retail'},
            'ordering': {'required': False, 'default': 0},
            'description': {'required': False, 'allow_blank': True},
            'icon_url': {'required': False, 'allow_blank': True},
            'image': {'required': False, 'allow_null': True},
            'image_url': {'required': False, 'allow_blank': True},
        }

    def validate_image_url(self, value):
        if value is None:
            return ''
        trimmed = str(value).strip()
        if not trimmed:
            return ''
        lower = trimmed.lower()
        blocked_share_hosts = (
            'share.google',
            'photos.app.goo.gl',
            'google.com/imgres',
            'google.com/search',
        )
        if any(marker in lower for marker in blocked_share_hosts):
            raise serializers.ValidationError(
                'Please paste a direct image URL (not a Google or webpage share link).'
            )
        valid_prefixes = ('http://', 'https://', '/media/', 'media/', '/uploads/', 'uploads/', 'data:image/')
        if not lower.startswith(valid_prefixes):
            raise serializers.ValidationError(
                'Image URL must start with http://, https://, or a valid /media/ path.'
            )
        return trimmed

    def validate(self, attrs):
        has_parent_key = 'parent_id' in attrs or 'parent_id' in self.initial_data
        if has_parent_key:
            parent_id_val = attrs.get('parent_id') if 'parent_id' in attrs else self.initial_data.get('parent_id')
            if parent_id_val and str(parent_id_val).strip() and str(parent_id_val).strip().lower() not in ('none', 'null', ''):
                from apps.common.utils import is_valid_uuid
                pid = str(parent_id_val).strip()
                parent_cat = None
                if is_valid_uuid(pid):
                    parent_cat = Category.objects.filter(id=pid).first()
                if not parent_cat:
                    parent_cat = Category.objects.filter(slug=pid).first()
                if not parent_cat:
                    parent_cat = Category.objects.filter(name__iexact=pid).first()
                if self.instance and parent_cat and parent_cat.pk == self.instance.pk:
                    raise serializers.ValidationError({
                        'parent_id': 'A category cannot be its own parent.'
                    })
                attrs['parent'] = parent_cat
            else:
                attrs['parent'] = None

        name = attrs.get('name')
        if name is not None:
            attrs['name'] = name.strip()

        slug_val = str(attrs.get('slug') or '').strip()
        if slug_val:
            attrs['slug'] = slug_val
            slug_existing = Category.objects.filter(slug=slug_val)
            if self.instance:
                slug_existing = slug_existing.exclude(pk=self.instance.pk)
            if slug_existing.exists():
                raise serializers.ValidationError({
                    'slug': f"A category with slug '{slug_val}' already exists."
                })
            for old_cat in Category.all_objects.filter(is_deleted=True, slug=slug_val):
                suffix = f"-del-{uuid.uuid4().hex[:6]}"
                old_cat.name = f"{old_cat.name}{suffix}"[:150]
                old_cat.slug = f"{old_cat.slug}{suffix}"[:180]
                old_cat.save(update_fields=['name', 'slug'])

        effective_name = attrs.get('name', self.instance.name if self.instance else None)
        effective_parent = attrs['parent'] if 'parent' in attrs else (self.instance.parent if self.instance else None)
        if ('name' in attrs or has_parent_key) and effective_name and not effective_parent:
            existing = Category.objects.filter(
                parent__isnull=True,
                name__iexact=effective_name
            )
            if self.instance:
                existing = existing.exclude(pk=self.instance.pk)
            if existing.exists():
                raise serializers.ValidationError({
                    'name': f"A top-level category named '{effective_name}' already exists."
                })
            for old_cat in Category.all_objects.filter(
                is_deleted=True,
                parent__isnull=True,
                name__iexact=effective_name
            ):
                suffix = f"-del-{uuid.uuid4().hex[:6]}"
                old_cat.name = f"{old_cat.name}{suffix}"[:150]
                old_cat.slug = f"{old_cat.slug}{suffix}"[:180]
                old_cat.save(update_fields=['name', 'slug'])

        return attrs

    def create(self, validated_data):
        validated_data.pop('parent_id', None)
        clear_image = validated_data.pop('clear_image', False)
        if clear_image:
            validated_data['image'] = None
            validated_data['image_url'] = ''
        elif validated_data.get('image') and not validated_data.get('image_url'):
            validated_data['image_url'] = ''
        return super().create(validated_data)

    def update(self, instance, validated_data):
        validated_data.pop('parent_id', None)
        clear_image = validated_data.pop('clear_image', False)
        uploaded_file = validated_data.get('image')
        incoming_url = validated_data.get('image_url')

        if uploaded_file:
            if not incoming_url:
                validated_data['image_url'] = ''
        elif clear_image:
            validated_data['image'] = None
            validated_data['image_url'] = ''
        elif incoming_url:
            validated_data['image'] = None

        return super().update(instance, validated_data)


class CategoryTreeSerializer(serializers.ModelSerializer):
    parent_id = serializers.UUIDField(source='parent.id', read_only=True, allow_null=True)
    parent = serializers.UUIDField(source='parent.id', read_only=True, allow_null=True)
    subcategories = SubCategorySerializer(many=True, read_only=True)
    breadcrumbs = serializers.SerializerMethodField()
    icon = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()
    image = serializers.SerializerMethodField()
    imageUrl = serializers.SerializerMethodField()
    item_count = serializers.SerializerMethodField()
    product_count = serializers.SerializerMethodField()
    is_edible = serializers.SerializerMethodField()
    accent = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = [
            'id', 'parent_id', 'parent', 'name', 'slug', 'description', 'icon_url', 'icon',
            'image_url', 'image', 'imageUrl', 'is_edible', 'category_group',
            'is_active', 'ordering', 'item_count', 'product_count', 'accent', 'subcategories', 'breadcrumbs'
        ]

    def get_is_edible(self, obj):
        return bool(getattr(obj, 'is_edible', False) or is_edible_category(obj))

    def get_image_url(self, obj):
        url = None
        if hasattr(obj, 'image') and obj.image:
            try:
                url = obj.image.url
            except Exception:
                url = None
        if not url:
            url = getattr(obj, 'image_url', None)
        if not url:
            return None
        url = str(url).strip()
        if not url:
            return None
        if not url.startswith('http') and not url.startswith('data:'):
            if not url.startswith('/'):
                url = f"/{url}"
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(url)
        return url

    def get_image(self, obj):
        if hasattr(obj, 'image') and obj.image:
            try:
                return obj.image.url
            except Exception:
                pass
        return self.get_image_url(obj)

    def get_imageUrl(self, obj):
        return self.get_image_url(obj)

    def get_breadcrumbs(self, obj):
        return [{'id': a.id, 'name': a.name, 'slug': a.slug} for a in obj.get_ancestors()]

    def get_icon(self, obj):
        # Map common slugs and names to Lucide icon identifiers
        slug_icons = {
            'fruits-vegetables': 'Apple',
            'dairy-bakery': 'Milk',
            'grocery-staples': 'Package',
            'snacks-beverages': 'Cookie',
            'consumer-electronics': 'Zap',
            'chargers-cables': 'Zap',
            'handicrafts-art': 'Palette',
            'fashion-apparel': 'Shirt',
            'health-wellness': 'HeartPulse',
            'home-kitchen': 'Home',
            'books': 'BookOpen',
            'stationary': 'PenTool',
            'stationery': 'PenTool',
        }
        if obj.slug in slug_icons:
            return slug_icons[obj.slug]
        slug_lower = (obj.slug or '').lower()
        name_lower = (obj.name or '').lower()
        if 'book' in slug_lower or 'book' in name_lower:
            return 'BookOpen'
        if 'station' in slug_lower or 'station' in name_lower or 'pen' in slug_lower:
            return 'PenTool'
        if 'craft' in slug_lower or 'art' in slug_lower or 'craft' in name_lower or 'art' in name_lower:
            return 'Palette'
        if 'electr' in slug_lower or 'tech' in slug_lower or 'electr' in name_lower:
            return 'Zap'
        return 'Package'

    def get_product_count(self, obj):
        if hasattr(obj, 'product_count') and obj.product_count is not None:
            return obj.product_count
        cat_ids = obj.get_descendant_ids()
        from django.db.models import Q
        from apps.catalogue.models import Product, ProductStatus
        return Product.objects.filter(
            Q(category_id__in=cat_ids) | Q(categories__id__in=cat_ids),
            is_deleted=False,
            status=ProductStatus.APPROVED,
            store__is_active=True
        ).distinct().count()

    def get_item_count(self, obj):
        return self.get_product_count(obj)

    def get_subcategories(self, obj):
        depth = int(self.context.get('_depth', 0))
        if depth >= 3:
            return []
        prefetched = getattr(obj, '_prefetched_objects_cache', {}).get('subcategories')
        children = (
            list(prefetched)
            if prefetched is not None
            else list(obj.subcategories.filter(is_active=True, is_deleted=False).order_by('ordering', 'name'))
        )
        if not children:
            return []
        next_ctx = {**self.context, '_depth': depth + 1}
        return SubCategorySerializer(children, many=True, context=next_ctx).data

    def get_accent(self, obj):
        accents = ['#059669', '#16A34A', '#0D9488', '#EA580C', '#2563EB', '#7C3AED', '#DB2777']
        return accents[abs(hash(str(obj.slug))) % len(accents)]


# Canonical alias for CategoryTreeSerializer
CategorySerializer = CategoryTreeSerializer


class BrandSerializer(serializers.ModelSerializer):
    product_count = serializers.SerializerMethodField()

    class Meta:
        model = Brand
        fields = ['id', 'name', 'slug', 'logo_url', 'website', 'is_active', 'product_count']
        read_only_fields = ['id', 'slug']

    def get_product_count(self, obj):
        if hasattr(obj, 'product_count') and obj.product_count is not None:
            return int(obj.product_count)
        return Product.objects.filter(
            brand_id=obj.id,
            is_deleted=False,
            status=ProductStatus.APPROVED,
            store__is_active=True,
        ).count()


class ProductImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductImage
        fields = ['id', 'variant', 'image_url', 'alt_text', 'is_primary', 'ordering']
        read_only_fields = ['id']


class Product360FrameSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()

    class Meta:
        model = Product360Frame
        fields = ['id', 'image_url', 'frame_order']
        read_only_fields = ['id']

    def get_image_url(self, obj):
        if getattr(obj, 'image', None):
            try:
                if obj.image and obj.image.url:
                    return obj.image.url
            except Exception:
                pass
        return getattr(obj, 'image_url', '') or ''


class ProductVariantSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(required=False)
    discount_percentage = serializers.FloatField(read_only=True)
    is_in_stock = serializers.SerializerMethodField()
    stock_quantity = serializers.IntegerField(required=False, default=50)

    class Meta:
        model = ProductVariant
        fields = [
            'id', 'sku', 'barcode', 'regular_price', 'selling_price',
            'discount_percentage', 'attributes', 'weight', 'image_url',
            'is_default', 'is_active', 'is_in_stock', 'stock_quantity'
        ]
        read_only_fields = ['is_in_stock']
        extra_kwargs = {
            'sku': {'validators': []}
        }

    def validate_sku(self, value):
        qs = ProductVariant.objects.filter(sku=value)
        product_instance = getattr(self.root, 'instance', None)
        if product_instance and hasattr(product_instance, 'variants'):
            qs = qs.exclude(product=product_instance)
        elif self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("Product Variant with this sku already exists.")
        return value

    def validate(self, attrs):
        reg = attrs.get('regular_price')
        sell = attrs.get('selling_price')
        if reg is None and self.instance:
            reg = self.instance.regular_price
        if sell is None and self.instance:
            sell = self.instance.selling_price

        if reg is not None and sell is not None and reg < sell:
            if 'regular_price' not in attrs:
                attrs['regular_price'] = sell
            else:
                raise serializers.ValidationError({
                    'selling_price': 'Selling price cannot exceed regular price (MSRP).'
                })
        return attrs

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        inv_records = getattr(instance, 'inventory_records', None)
        if inv_records is not None and hasattr(inv_records, 'all'):
            total = sum(inv.quantity_on_hand - inv.quantity_reserved for inv in inv_records.all())
        else:
            from apps.inventory.models import InventoryItem
            from django.db.models import Sum, F
            total = InventoryItem.objects.filter(
                variant=instance
            ).aggregate(avail=Sum(F('quantity_on_hand') - F('quantity_reserved')))['avail']
        stock_qty = max(0, total) if total is not None else 0
        ret['stock_quantity'] = stock_qty
        sel_price = float(instance.selling_price) if instance.selling_price else 0.0
        reg_price = float(instance.regular_price) if instance.regular_price else sel_price
        ret['price'] = sel_price
        ret['original_price'] = reg_price
        ret['stock'] = stock_qty
        ret['in_stock'] = bool(stock_qty > 0 and instance.is_active)
        ret['is_available'] = bool(stock_qty > 0 and instance.is_active)

        attrs = dict(instance.attributes or {})
        ret['attributes'] = attrs
        ret['weight'] = getattr(instance, 'weight', '') or attrs.get('weight') or attrs.get('Weight') or ''
        ret['name'] = attrs.get('name') or instance.sku or 'Standard'
        ret['unit'] = attrs.get('unit') or getattr(instance.product, 'unit', 'piece')
        ret['color'] = attrs.get('color') or attrs.get('color_name') or attrs.get('Color') or attrs.get('Colour') or ''
        ret['color_name'] = attrs.get('color_name') or attrs.get('color') or attrs.get('Color') or attrs.get('Colour') or ''
        ret['color_code'] = attrs.get('color_code') or attrs.get('color_value') or ''
        ret['size'] = attrs.get('size') or attrs.get('Size') or ''

        # Variant specific image
        var_img = None
        var_imgs = list(instance.images.all())
        var_img_obj = var_imgs[0] if var_imgs else None
        if var_img_obj:
            var_img = var_img_obj.image_url
        elif getattr(instance, 'image_url', ''):
            var_img = instance.image_url
        elif attrs.get('image_url'):
            var_img = attrs.get('image_url')
        ret['image_url'] = var_img
        return ret

    @extend_schema_field(serializers.BooleanField())
    def get_is_in_stock(self, obj):
        inv_records = getattr(obj, 'inventory_records', None)
        if inv_records is not None and hasattr(inv_records, 'all'):
            return any(inv.quantity_on_hand > inv.quantity_reserved for inv in inv_records.all())
        from apps.inventory.models import InventoryItem
        from django.db.models import F
        return InventoryItem.objects.filter(
            variant=obj,
            quantity_on_hand__gt=F('quantity_reserved')
        ).exists()


def _to_float(val, default=0.0):
    if val is None or val == '':
        return default
    try:
        import math
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _resolve_product_store_coords(obj):
    store = getattr(obj, 'store', None)
    vendor = getattr(obj, 'vendor', None)
    if store and getattr(store, 'latitude', None) is not None and getattr(store, 'longitude', None) is not None:
        lat = _to_float(store.latitude, None)
        lng = _to_float(store.longitude, None)
        if lat is not None and lng is not None:
            return lat, lng
    if vendor:
        alt_store = vendor.stores.filter(latitude__isnull=False, longitude__isnull=False).first()
        if alt_store:
            lat = _to_float(alt_store.latitude, None)
            lng = _to_float(alt_store.longitude, None)
            if lat is not None and lng is not None:
                return lat, lng
    return None, None


def _serialize_product_categories(instance):
    cats = []
    seen = set()
    if instance.category_id and instance.category:
        seen.add(str(instance.category.id))
        cats.append({
            'id': str(instance.category.id),
            'name': instance.category.name,
            'slug': instance.category.slug,
            'parent_slug': instance.category.parent.slug if instance.category.parent else None,
            'parent_name': instance.category.parent.name if instance.category.parent else None,
        })
    extra_mgr = getattr(instance, 'categories', None)
    if extra_mgr is not None:
        for c in extra_mgr.all():
            cid = str(c.id)
            if cid in seen or not c.is_active or c.is_deleted:
                continue
            seen.add(cid)
            cats.append({
                'id': cid,
                'name': c.name,
                'slug': c.slug,
                'parent_slug': c.parent.slug if c.parent else None,
                'parent_name': c.parent.name if c.parent else None,
            })
    return cats


def _resolve_product_rating_summary(instance):
    prefetched = getattr(instance, '_prefetched_objects_cache', {}).get('customer_reviews')
    if prefetched is not None:
        approved = [r for r in prefetched if getattr(r, 'is_approved', True) and getattr(r, 'rating', None) is not None]
        cnt = len(approved)
        if cnt == 0:
            return 0.0, 0
        avg = round(sum(float(r.rating) for r in approved) / cnt, 1)
        return avg, cnt
    from django.db.models import Avg, Count
    mgr = getattr(instance, 'customer_reviews', None)
    if mgr is None:
        return 0.0, 0
    agg = mgr.filter(is_approved=True).aggregate(avg=Avg('rating'), cnt=Count('id'))
    cnt = int(agg.get('cnt') or 0)
    avg = round(float(agg.get('avg')), 1) if cnt > 0 and agg.get('avg') is not None else 0.0
    return avg, cnt


def _serialize_specifications(instance, ret):
    custom_specs = getattr(instance, 'specifications', None) or []
    rows = []
    if isinstance(custom_specs, list):
        for item in custom_specs:
            if isinstance(item, dict) and (item.get('label') or item.get('name')) and item.get('value') not in (None, ''):
                rows.append({
                    'label': str(item.get('label') or item.get('name')).strip(),
                    'value': str(item.get('value')).strip(),
                })
    elif isinstance(custom_specs, dict):
        for k, v in custom_specs.items():
            if v not in (None, ''):
                rows.append({'label': str(k).strip(), 'value': str(v).strip()})

    spec_dict = {
        'sku': instance.base_sku,
        'brand': instance.brand.name if instance.brand else '',
        'category': instance.category.name if instance.category else '',
        'unit': ret.get('unit') or getattr(instance, 'unit', '') or '',
        'origin': getattr(instance, 'origin', '') or '',
        'returnable': bool(getattr(instance, 'is_returnable', True)),
        'warranty': getattr(instance, 'warranty_info', '') or '',
        'items': rows,
    }
    return spec_dict


def _attach_product_distance(ret, instance, request):
    from apps.common.distance import compute_road_distance_and_eta, parse_request_coords

    cust_lat, cust_lng = parse_request_coords(request)
    st_lat, st_lng = _resolve_product_store_coords(instance)
    ret['store_latitude'] = st_lat
    ret['store_longitude'] = st_lng
    dist_info = compute_road_distance_and_eta(cust_lat, cust_lng, st_lat, st_lng)
    ret['distance_km'] = dist_info['distance_km'] if dist_info else None
    ret['estimated_minutes'] = dist_info['estimated_minutes'] if dist_info else None
    ret['delivery_time'] = dist_info['delivery_time'] if dist_info else None
    if isinstance(ret.get('vendor'), dict):
        ret['vendor']['delivery_time_mins'] = dist_info['delivery_time'] if dist_info else None


class ProductListSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source='category.name', read_only=True, default=None)
    category_slug = serializers.CharField(source='category.slug', read_only=True, default=None)
    is_edible = serializers.SerializerMethodField()
    brand_name = serializers.CharField(source='brand.name', read_only=True, default=None)
    brand_slug = serializers.CharField(source='brand.slug', read_only=True, default=None)
    vendor_name = serializers.CharField(source='vendor.business_name', read_only=True, default='')
    vendor_slug = serializers.CharField(source='vendor.slug', read_only=True, default='')
    store_name = serializers.CharField(source='store.name', read_only=True, default='')
    store_slug = serializers.CharField(source='store.slug', read_only=True, default='')
    store_address = serializers.CharField(source='store.address', read_only=True, default='')
    store_latitude = serializers.SerializerMethodField()
    store_longitude = serializers.SerializerMethodField()
    
    primary_image = serializers.SerializerMethodField()
    price_range = serializers.SerializerMethodField()
    selling_price = serializers.SerializerMethodField()
    regular_price = serializers.SerializerMethodField()
    discount_percentage = serializers.SerializerMethodField()
    default_variant_id = serializers.SerializerMethodField()
    is_in_stock = serializers.SerializerMethodField()
    stock_quantity = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            'id', 'name', 'slug', 'base_sku', 'short_description', 'unit', 'unit_label',
            'origin', 'catalog_group_key', 'product_type', 'variation_attributes', 'specifications',
            'is_organic', 'is_veg', 'prep_or_harvest_note',
            'is_edible', 'sections', 'status',
            'category_name', 'category_slug', 'brand_name', 'brand_slug',
            'vendor_name', 'vendor_slug', 'store_name', 'store_slug', 'store_address',
            'store_latitude', 'store_longitude',
            'primary_image', 'price_range', 'selling_price',
            'regular_price', 'discount_percentage', 'default_variant_id',
            'is_in_stock', 'stock_quantity',
            'show_in_nearby', 'is_trending', 'is_featured',
            'is_best_selling', 'is_new_arrival', 'is_hot_deal', 'created_at'
        ]

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        # Ensure category object & full multi-category list
        cat_list = _serialize_product_categories(instance)
        ret['category'] = cat_list[0] if cat_list else {
            'id': '',
            'name': 'General',
            'slug': 'general',
            'parent_slug': None,
            'parent_name': None,
        }
        ret['categories'] = cat_list
        ret['category_ids'] = [c['id'] for c in cat_list]
        ret['category_slugs'] = [c['slug'] for c in cat_list]
        # Ensure vendor object
        vendor_name = instance.vendor.business_name if instance.vendor else 'Local Mart'
        vendor_phone = ''
        store = getattr(instance, 'store', None)
        if store and getattr(store, 'contact_phone', None) and ''.join(c for c in store.contact_phone if c.isdigit()) not in {'9800000000', '0000000000', '015544332', '15544332'}:
            vendor_phone = store.contact_phone.strip()
        elif instance.vendor and getattr(instance.vendor, 'user', None) and getattr(instance.vendor.user, 'phone_number', None):
            u_phone = instance.vendor.user.phone_number.strip()
            if ''.join(c for c in u_phone if c.isdigit()) not in {'9800000000', '0000000000', '015544332', '15544332'}:
                vendor_phone = u_phone
        elif instance.vendor:
            try:
                app = instance.vendor.seller_applications.order_by('-created_at').first()
                if app:
                    vendor_phone = (app.business_contact_phone or app.phone or '').strip()
            except Exception:
                pass
        ret['vendor'] = {
            'id': str(instance.vendor.slug if instance.vendor else 'v-local'),
            'slug': str(instance.vendor.slug if instance.vendor else 'v-local'),
            'name': (store.store_name or store.name) if store and (store.store_name or store.name) else vendor_name,
            'phone': vendor_phone,
            'rating': 4.8,
            'delivery_time_mins': None,
            'verified': bool(instance.vendor and instance.vendor.status == 'APPROVED'),
            'is_online': bool(store.is_active) if store else bool(instance.vendor and instance.vendor.status == 'APPROVED'),
            'max_local_delivery_km': _to_float(getattr(store, 'max_local_delivery_km', 15.0), 15.0) or 15.0,
        }
        _attach_product_distance(ret, instance, self.context.get('request'))
        # Prices
        sel_price = _to_float(ret.get('selling_price'), 0.0)
        reg_price = _to_float(ret.get('regular_price'), sel_price)
        ret['discounted_price'] = sel_price
        ret['original_price'] = reg_price
        ret['price'] = sel_price
        # Image
        img = ret.get('primary_image') or ''
        ret['image_url'] = img
        ret['image'] = img
        images = [im for im in instance.images.all() if getattr(im, 'image_url', None)]
        ret['gallery'] = [im.image_url for im in images] if images else ([img] if img else [])
        ret['images'] = [ProductImageSerializer(im).data for im in images] if images else []
        # Stock & real review ratings
        ret['in_stock'] = bool(ret.get('is_in_stock', False))
        ret['stock'] = int(ret.get('stock_quantity') or 0)
        avg_r, cnt_r = _resolve_product_rating_summary(instance)
        ret['rating'] = avg_r
        ret['reviews_count'] = cnt_r
        ret['unit'] = getattr(instance, 'unit', None) or ''
        ret['unit_label'] = getattr(instance, 'unit_label', None) or ''
        ret['order_count'] = int(getattr(instance, 'order_count', 0) or 0)
        ret['is_edible'] = bool(is_edible_category(getattr(instance, 'category', None)))
        ret['is_organic'] = bool(getattr(instance, 'is_organic', False) and ret['is_edible'])
        ret['is_veg'] = getattr(instance, 'is_veg', None)
        ret['prep_or_harvest_note'] = getattr(instance, 'prep_or_harvest_note', '') or ''
        ret['description'] = instance.short_description or getattr(instance, 'description', '') or ''
        # Sections & explicit storefront placement flags
        from apps.catalogue.placement import build_sections_from_flags, extract_canonical_sections
        ret['show_in_nearby'] = bool(getattr(instance, 'show_in_nearby', True))
        ret['is_trending'] = bool(getattr(instance, 'is_trending', False))
        ret['is_new_arrival'] = bool(getattr(instance, 'is_new_arrival', True))
        ret['is_hot_deal'] = bool(getattr(instance, 'is_hot_deal', False))
        ret['storefront_sections'] = extract_canonical_sections(instance)
        raw_sec = getattr(instance, 'sections', None)
        sec = list(raw_sec) if isinstance(raw_sec, (list, tuple)) else []
        if not sec:
            sec = build_sections_from_flags(
                show_in_nearby=ret['show_in_nearby'],
                is_trending=ret['is_trending'],
                is_new_arrival=ret['is_new_arrival'],
                is_hot_deal=ret['is_hot_deal'],
            )
            if instance.is_featured and 'best_sellers' not in sec:
                sec.append('best_sellers')
            if _to_float(ret.get('discount_percentage'), 0.0) > 10 and 'top_deals' not in sec:
                sec.append('top_deals')
        ret['sections'] = sec

        # Variants, Colors and Sizes for vendor and catalog lists
        active_variants = [v for v in instance.variants.all() if v.is_active]
        if active_variants:
            var_data_list = [ProductVariantSerializer(v, context=self.context).data for v in active_variants]
            ret['variants'] = var_data_list
            colors = []
            sizes = []
            color_seen = set()
            size_seen = set()
            for vd in var_data_list:
                c_name = str(vd.get('color') or vd.get('color_name') or '').strip()
                if c_name and c_name not in color_seen:
                    color_seen.add(c_name)
                    colors.append({
                        'name': c_name,
                        'color_code': vd.get('color_code') or '',
                        'image_url': vd.get('image_url'),
                        'in_stock': vd.get('in_stock', True),
                    })
                s_name = str(vd.get('size') or '').strip()
                if s_name and s_name not in size_seen:
                    size_seen.add(s_name)
                    sizes.append(s_name)

            has_real_variants = len(var_data_list) > 1 or any(
                str(c.get('name') or '').lower() not in ['standard', 'default', 'none', 'n/a', ''] for c in colors
            ) or any(
                str(s or '').lower() not in ['standard', 'default', 'one size', 'free size', 'none', 'n/a', ''] for s in sizes
            )
            ret['has_variants'] = has_real_variants
            ret['available_colors'] = colors if has_real_variants else []
            ret['available_sizes'] = sizes if has_real_variants else []
        else:
            ret['variants'] = []
            ret['has_variants'] = False
            ret['available_colors'] = []
            ret['available_sizes'] = []

        return ret

    @extend_schema_field(serializers.BooleanField())
    def get_is_edible(self, obj):
        return bool(is_edible_category(getattr(obj, 'category', None)))

    @extend_schema_field(serializers.BooleanField())
    def get_is_in_stock(self, obj):
        variants_cache = getattr(obj, '_prefetched_objects_cache', {}).get('variants')
        if variants_cache is not None:
            for v in variants_cache:
                if not v.is_active:
                    continue
                inv_cache = getattr(v, '_prefetched_objects_cache', {}).get('inventory_records')
                if inv_cache is not None:
                    if any(inv.quantity_on_hand > inv.quantity_reserved for inv in inv_cache):
                        return True
        from apps.inventory.models import InventoryItem
        from django.db.models import F
        return InventoryItem.objects.filter(
            variant__product=obj,
            quantity_on_hand__gt=F('quantity_reserved')
        ).exists()

    @extend_schema_field(serializers.IntegerField())
    def get_stock_quantity(self, obj):
        variants_cache = getattr(obj, '_prefetched_objects_cache', {}).get('variants')
        if variants_cache is not None:
            all_cached = all(
                getattr(v, '_prefetched_objects_cache', {}).get('inventory_records') is not None
                for v in variants_cache
            )
            if all_cached:
                total = sum(
                    max(0, (inv.quantity_on_hand or 0) - (inv.quantity_reserved or 0))
                    for v in variants_cache
                    for inv in getattr(v, '_prefetched_objects_cache', {}).get('inventory_records', [])
                )
                return max(0, total)
        from apps.inventory.models import InventoryItem
        from django.db.models import Sum, F
        total = InventoryItem.objects.filter(
            variant__product=obj
        ).aggregate(avail=Sum(F('quantity_on_hand') - F('quantity_reserved')))['avail']
        return max(0, total) if total is not None else 0

    @extend_schema_field(serializers.FloatField(allow_null=True))
    def get_store_latitude(self, obj):
        lat, _ = _resolve_product_store_coords(obj)
        return lat

    @extend_schema_field(serializers.FloatField(allow_null=True))
    def get_store_longitude(self, obj):
        _, lng = _resolve_product_store_coords(obj)
        return lng

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_primary_image(self, obj):
        imgs = list(obj.images.all())
        first_img = next((img for img in imgs if img.is_primary), None) or (imgs[0] if imgs else None)
        return first_img.image_url if first_img else None

    @extend_schema_field(serializers.DictField())
    def get_price_range(self, obj):
        active_variants = [v for v in obj.variants.all() if v.is_active and v.selling_price is not None]
        if not active_variants:
            return {'min_price': '0.00', 'max_price': '0.00'}
        prices = [v.selling_price for v in active_variants]
        return {
            'min_price': str(min(prices)),
            'max_price': str(max(prices)),
            'has_discount': any(v.discount_percentage > 0 for v in active_variants)
        }

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_selling_price(self, obj):
        active_variants = [v for v in obj.variants.all() if v.is_active]
        if not active_variants:
            return '0.00'
        default_v = next((v for v in active_variants if v.is_default), active_variants[0])
        return str(default_v.selling_price)

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_regular_price(self, obj):
        active_variants = [v for v in obj.variants.all() if v.is_active]
        if not active_variants:
            return '0.00'
        default_v = next((v for v in active_variants if v.is_default), active_variants[0])
        return str(default_v.regular_price)

    @extend_schema_field(serializers.FloatField(allow_null=True))
    def get_discount_percentage(self, obj):
        active_variants = [v for v in obj.variants.all() if v.is_active]
        if not active_variants:
            return 0.0
        default_v = next((v for v in active_variants if v.is_default), active_variants[0])
        return float(default_v.discount_percentage)

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_default_variant_id(self, obj):
        active_variants = [v for v in obj.variants.all() if v.is_active]
        if not active_variants:
            return None
        default_v = next((v for v in active_variants if v.is_default), active_variants[0])
        return str(default_v.id)


class ProductDetailSerializer(serializers.ModelSerializer):
    category = CategoryTreeSerializer(read_only=True)
    brand = BrandSerializer(read_only=True)
    brand_slug = serializers.CharField(source='brand.slug', read_only=True, default=None)
    vendor_name = serializers.CharField(source='vendor.business_name', read_only=True, default='')
    vendor_slug = serializers.CharField(source='vendor.slug', read_only=True, default='')
    store_name = serializers.CharField(source='store.name', read_only=True, default='')
    store_slug = serializers.CharField(source='store.slug', read_only=True, default='')
    store_address = serializers.CharField(source='store.address', read_only=True, default='')
    store_latitude = serializers.SerializerMethodField()
    store_longitude = serializers.SerializerMethodField()
    variants = ProductVariantSerializer(many=True, read_only=True)
    images = ProductImageSerializer(many=True, read_only=True)
    frames_360 = Product360FrameSerializer(many=True, read_only=True)
    is_edible = serializers.SerializerMethodField()
    is_in_stock = serializers.SerializerMethodField()
    stock_quantity = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            'id', 'name', 'slug', 'base_sku', 'short_description', 'description',
            'unit', 'unit_label', 'origin', 'catalog_group_key', 'meta_title', 'meta_description',
            'product_type', 'variation_attributes', 'specifications',
            'video_url', 'is_organic', 'is_veg', 'prep_or_harvest_note', 'is_edible', 'sections',
            'status', 'category', 'brand', 'brand_slug', 'vendor_name', 'vendor_slug',
            'store_name', 'store_slug', 'store_address', 'store_latitude', 'store_longitude',
            'tax_rate', 'show_in_nearby', 'is_trending', 'is_featured',
            'is_best_selling', 'is_new_arrival', 'is_hot_deal',
            'is_returnable', 'warranty_info',
            'variants', 'images', 'frames_360', 'is_in_stock', 'stock_quantity', 'created_at'
        ]
        read_only_fields = ['id', 'slug', 'status', 'created_at']

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        cat_list = _serialize_product_categories(instance)
        ret['category'] = cat_list[0] if cat_list else {
            'id': '',
            'name': 'General',
            'slug': 'general',
            'parent_slug': None,
            'parent_name': None,
        }
        ret['categories'] = cat_list
        ret['category_ids'] = [c['id'] for c in cat_list]
        ret['category_slugs'] = [c['slug'] for c in cat_list]
        # Ensure vendor object
        vendor_name = instance.vendor.business_name if instance.vendor else 'Local Mart'
        vendor_phone = ''
        store = getattr(instance, 'store', None)
        if store and getattr(store, 'contact_phone', None) and ''.join(c for c in store.contact_phone if c.isdigit()) not in {'9800000000', '0000000000', '015544332', '15544332'}:
            vendor_phone = store.contact_phone.strip()
        elif instance.vendor and getattr(instance.vendor, 'user', None) and getattr(instance.vendor.user, 'phone_number', None):
            u_phone = instance.vendor.user.phone_number.strip()
            if ''.join(c for c in u_phone if c.isdigit()) not in {'9800000000', '0000000000', '015544332', '15544332'}:
                vendor_phone = u_phone
        elif instance.vendor:
            try:
                app = instance.vendor.seller_applications.order_by('-created_at').first()
                if app:
                    vendor_phone = (app.business_contact_phone or app.phone or '').strip()
            except Exception:
                pass
        ret['vendor'] = {
            'id': str(instance.vendor.slug if instance.vendor else 'v-local'),
            'slug': str(instance.vendor.slug if instance.vendor else 'v-local'),
            'name': (store.store_name or store.name) if store and (store.store_name or store.name) else vendor_name,
            'phone': vendor_phone,
            'rating': 4.8,
            'delivery_time_mins': None,
            'verified': bool(instance.vendor and instance.vendor.status == 'APPROVED'),
            'is_online': bool(store.is_active) if store else bool(instance.vendor and instance.vendor.status == 'APPROVED'),
            'max_local_delivery_km': _to_float(getattr(store, 'max_local_delivery_km', 15.0), 15.0) or 15.0,
        }
        _attach_product_distance(ret, instance, self.context.get('request'))
        # Prices from variants
        active_variants = [v for v in instance.variants.all() if v.is_active]
        default_v = next((v for v in active_variants if v.is_default), active_variants[0] if active_variants else None)
        sel_price = _to_float(getattr(default_v, 'selling_price', None), 0.0) if default_v else 0.0
        reg_price = _to_float(getattr(default_v, 'regular_price', None), sel_price) if default_v else sel_price
        ret['selling_price'] = sel_price
        ret['regular_price'] = reg_price
        ret['discounted_price'] = sel_price
        ret['original_price'] = reg_price
        ret['price'] = sel_price
        ret['discount_percentage'] = float(default_v.discount_percentage) if default_v else 0.0
        ret['default_variant_id'] = str(default_v.id) if default_v else None

        # Images & Gallery
        images = list(instance.images.all())
        primary_img = next((img for img in images if img.is_primary), images[0] if images else None)
        img_url = primary_img.image_url if primary_img else ''
        ret['primary_image'] = img_url
        ret['image_url'] = img_url
        ret['image'] = img_url
        ret['gallery'] = [img.image_url for img in images] if images else ([img_url] if img_url else [])

        # Stock & real review ratings
        ret['in_stock'] = bool(ret.get('is_in_stock', True))
        ret['stock'] = ret.get('stock_quantity', 0)
        avg_r, cnt_r = _resolve_product_rating_summary(instance)
        ret['rating'] = avg_r
        ret['reviews_count'] = cnt_r
        ret['unit'] = getattr(instance, 'unit', None) or ''
        ret['unit_label'] = getattr(instance, 'unit_label', None) or ''
        ret['order_count'] = int(getattr(instance, 'order_count', 0) or 0)
        ret['is_edible'] = bool(is_edible_category(getattr(instance, 'category', None)))
        ret['is_organic'] = bool(getattr(instance, 'is_organic', False) and ret['is_edible'])
        ret['is_veg'] = getattr(instance, 'is_veg', None)
        ret['prep_or_harvest_note'] = getattr(instance, 'prep_or_harvest_note', '') or ''
        from apps.catalogue.placement import extract_canonical_sections
        ret['show_in_nearby'] = bool(getattr(instance, 'show_in_nearby', True))
        ret['is_trending'] = bool(getattr(instance, 'is_trending', False))
        ret['is_new_arrival'] = bool(getattr(instance, 'is_new_arrival', True))
        ret['is_hot_deal'] = bool(getattr(instance, 'is_hot_deal', False))
        ret['storefront_sections'] = extract_canonical_sections(instance)
        ret['description'] = getattr(instance, 'description', '') or instance.short_description or ''
        ret['origin'] = getattr(instance, 'origin', '') or 'Kathmandu Valley'

        resolved_video = ''
        if getattr(instance, 'video', None):
            try:
                if instance.video and instance.video.url:
                    resolved_video = instance.video.url
            except Exception:
                pass
        if not resolved_video:
            resolved_video = getattr(instance, 'video_url', '') or ''
        ret['video_url'] = resolved_video
        ret['specifications'] = _serialize_specifications(instance, ret)

        if self.context.get('include_recommendations'):
            base_qs = Product.objects.filter(
                status=ProductStatus.APPROVED,
                store__is_active=True,
                vendor__status='APPROVED',
                is_deleted=False,
            ).exclude(id=instance.id).select_related('category', 'brand', 'vendor', 'store').prefetch_related(
                'categories', 'variants', 'variants__images', 'variants__inventory_records', 'images'
            )

            # 1. Frequently Bought Together: real OrderItem co-occurrence only (no fake fallback)
            from apps.orders.models import OrderItem
            from django.db.models import Count, Q
            suborder_ids = list(
                OrderItem.objects.filter(variant__product_id=instance.id)
                .values_list('sub_order_id', flat=True)[:200]
            )
            fbt_qs = []
            if suborder_ids:
                co_prod_ids = list(
                    OrderItem.objects.filter(sub_order_id__in=suborder_ids)
                    .exclude(variant__product_id=instance.id)
                    .values('variant__product_id')
                    .annotate(co_cnt=Count('id'))
                    .order_by('-co_cnt')
                    .values_list('variant__product_id', flat=True)[:4]
                )
                if co_prod_ids:
                    prod_map = {p.id: p for p in base_qs.filter(id__in=co_prod_ids)}
                    fbt_qs = [prod_map[pid] for pid in co_prod_ids if pid in prod_map]
            ret['frequently_bought_together'] = ProductListSerializer(fbt_qs, many=True, context=self.context).data

            # 2. More Products from Same Store (excluding current product)
            if instance.store_id:
                same_store_qs = list(base_qs.filter(store_id=instance.store_id).order_by('-created_at')[:8])
            elif instance.vendor_id:
                same_store_qs = list(base_qs.filter(vendor_id=instance.vendor_id).order_by('-created_at')[:8])
            else:
                same_store_qs = []
            ret['same_store_products'] = ProductListSerializer(same_store_qs, many=True, context=self.context).data

            # 3. Similar Items: same category / M2M categories or parent descendants, deduplicated
            fbt_ids = {p.id for p in fbt_qs}
            cat_ids = list({
                *( [instance.category_id] if instance.category_id else [] ),
                *[c.id for c in instance.categories.all()]
            })
            sim_qs = (
                list(
                    base_qs.filter(Q(category_id__in=cat_ids) | Q(categories__id__in=cat_ids))
                    .exclude(id__in=fbt_ids)
                    .distinct()
                    .order_by('-created_at')[:12]
                )
                if cat_ids
                else []
            )
            if len(sim_qs) < 6 and instance.category and instance.category.parent_id:
                parent_ids = instance.category.parent.get_descendant_ids()
                seen_sim = fbt_ids | {p.id for p in sim_qs}
                extra_sim = list(
                    base_qs.filter(Q(category_id__in=parent_ids) | Q(categories__id__in=parent_ids))
                    .exclude(id__in=seen_sim)
                    .distinct()
                    .order_by('-created_at')[: max(0, 12 - len(sim_qs))]
                )
                sim_qs.extend(extra_sim)
            ret['similar_items'] = ProductListSerializer(sim_qs, many=True, context=self.context).data

            # 4. You might also like: distinct cross-category recommendations
            used_ids = {instance.id} | fbt_ids | {p.id for p in sim_qs} | {p.id for p in same_store_qs}
            like_qs = list(base_qs.exclude(id__in=used_ids).order_by('-is_featured', '-created_at')[:12])
            if not like_qs:
                fallback_excl = {instance.id} | {p.id for p in sim_qs}
                like_qs = list(base_qs.exclude(id__in=fallback_excl).order_by('-is_featured', '-created_at')[:12])
            ret['you_might_also_like'] = ProductListSerializer(like_qs, many=True, context=self.context).data

        # Enriched Variants & Helpers
        active_variants = [v for v in instance.variants.all() if v.is_active]
        var_data_list = [ProductVariantSerializer(v, context=self.context).data for v in active_variants]
        ret['variants'] = var_data_list

        colors = []
        sizes = []
        color_seen = set()
        size_seen = set()
        for vd in var_data_list:
            c_name = vd.get('color') or vd.get('color_name')
            if c_name and c_name not in color_seen:
                color_seen.add(c_name)
                colors.append({
                    'name': c_name,
                    'color_code': vd.get('color_code') or '',
                    'image_url': vd.get('image_url'),
                    'in_stock': vd.get('in_stock', True),
                })
            s_name = vd.get('size')
            if s_name and s_name not in size_seen:
                size_seen.add(s_name)
                sizes.append(s_name)

        has_real_variants = len(var_data_list) > 1 or any(
            c['name'].lower() not in ['standard', 'default', 'none', 'n/a', ''] for c in colors
        ) or any(
            s.lower() not in ['standard', 'default', 'one size', 'free size', 'none', 'n/a', ''] for s in sizes
        )
        ret['has_variants'] = has_real_variants
        ret['available_colors'] = colors if has_real_variants else []
        ret['available_sizes'] = sizes if has_real_variants else []
        return ret

    @extend_schema_field(serializers.BooleanField())
    def get_is_edible(self, obj):
        return bool(is_edible_category(getattr(obj, 'category', None)))

    @extend_schema_field(serializers.BooleanField())
    def get_is_in_stock(self, obj):
        variants_cache = getattr(obj, '_prefetched_objects_cache', {}).get('variants')
        if variants_cache is not None:
            for v in variants_cache:
                if not v.is_active:
                    continue
                inv_cache = getattr(v, '_prefetched_objects_cache', {}).get('inventory_records')
                if inv_cache is not None:
                    if any(inv.quantity_on_hand > inv.quantity_reserved for inv in inv_cache):
                        return True
        from apps.inventory.models import InventoryItem
        from django.db.models import F
        return InventoryItem.objects.filter(
            variant__product=obj,
            quantity_on_hand__gt=F('quantity_reserved')
        ).exists()

    @extend_schema_field(serializers.IntegerField())
    def get_stock_quantity(self, obj):
        variants_cache = getattr(obj, '_prefetched_objects_cache', {}).get('variants')
        if variants_cache is not None:
            all_cached = all(
                getattr(v, '_prefetched_objects_cache', {}).get('inventory_records') is not None
                for v in variants_cache
            )
            if all_cached:
                total = sum(
                    max(0, (inv.quantity_on_hand or 0) - (inv.quantity_reserved or 0))
                    for v in variants_cache
                    for inv in getattr(v, '_prefetched_objects_cache', {}).get('inventory_records', [])
                )
                return max(0, total)
        from apps.inventory.models import InventoryItem
        from django.db.models import Sum, F
        total = InventoryItem.objects.filter(
            variant__product=obj
        ).aggregate(avail=Sum(F('quantity_on_hand') - F('quantity_reserved')))['avail']
        return max(0, total) if total is not None else 0

    @extend_schema_field(serializers.FloatField(allow_null=True))
    def get_store_latitude(self, obj):
        lat, _ = _resolve_product_store_coords(obj)
        return lat

    @extend_schema_field(serializers.FloatField(allow_null=True))
    def get_store_longitude(self, obj):
        _, lng = _resolve_product_store_coords(obj)
        return lng


class ProductCreateUpdateSerializer(serializers.ModelSerializer):
    variants = ProductVariantSerializer(many=True, required=False)
    images = ProductImageSerializer(many=True, required=False)
    store = serializers.PrimaryKeyRelatedField(queryset=Store.objects.all(), required=False)
    category = serializers.PrimaryKeyRelatedField(
        queryset=Category.objects.filter(is_active=True, is_deleted=False),
        required=False,
        error_messages={
            'does_not_exist': 'Selected category does not exist, is inactive, or is not eligible for product assignment.',
            'incorrect_type': 'Incorrect category type. Expected a valid category ID.'
        }
    )
    categories = serializers.PrimaryKeyRelatedField(
        queryset=Category.objects.filter(is_active=True, is_deleted=False),
        many=True,
        required=False,
    )

    class Meta:
        model = Product
        fields = [
            'id', 'slug', 'store', 'category', 'categories', 'brand', 'name', 'base_sku',
            'short_description', 'description', 'tax_rate', 'status',
            'unit', 'unit_label', 'product_type', 'variation_attributes', 'specifications',
            'is_organic', 'is_veg', 'prep_or_harvest_note',
            'is_returnable', 'warranty_info',
            'show_in_nearby', 'is_trending', 'is_featured',
            'is_best_selling', 'is_new_arrival', 'is_hot_deal',
            'sections', 'variants', 'images'
        ]
        read_only_fields = ['id', 'slug']

    def to_internal_value(self, data):
        if hasattr(data, 'dict'):
            raw_data = data.dict()
        elif isinstance(data, dict):
            raw_data = data.copy()
        else:
            raw_data = data

        if isinstance(raw_data, dict):
            # 1. Normalize brand: accept UUID string, dict with 'id', or empty string/None
            if 'brand' in raw_data:
                b_val = raw_data['brand']
                if isinstance(b_val, dict):
                    raw_data['brand'] = b_val.get('id')
                elif hasattr(b_val, 'id'):
                    raw_data['brand'] = str(b_val.id)
                elif b_val in ['', 'null', 'None', None]:
                    raw_data['brand'] = None

            # 2. Normalize category: accept UUID string, dict with 'id', or slug lookup to active category ID
            c_val = raw_data.get('category') or raw_data.get('category_id') or raw_data.get('category_slug')
            if isinstance(c_val, dict):
                c_val = c_val.get('id')
            if hasattr(c_val, 'id'):
                c_val = str(c_val.id)
            elif c_val in ['', 'null', 'None', None]:
                c_val = None

            if c_val:
                c_val = str(c_val).strip()
                from apps.common.utils import is_valid_uuid
                if not is_valid_uuid(c_val):
                    cat_obj = Category.objects.filter(slug=c_val, is_active=True, is_deleted=False).first()
                    if cat_obj:
                        c_val = str(cat_obj.id)
                raw_data['category'] = c_val
            elif self.instance and self.partial:
                raw_data.pop('category', None)

            # 2b. Normalize multi-categories list (UUIDs or slugs, deduplicated)
            if 'categories' in raw_data or 'category_ids' in raw_data:
                raw_cats = raw_data.pop('category_ids', None)
                if raw_cats is None:
                    raw_cats = raw_data.get('categories')
                if isinstance(raw_cats, str):
                    import json
                    try:
                        raw_cats = json.loads(raw_cats)
                    except (ValueError, TypeError):
                        raw_cats = [s.strip() for s in raw_cats.split(',') if s.strip()]
                if isinstance(raw_cats, list):
                    from apps.common.utils import is_valid_uuid
                    resolved_ids = []
                    seen_ids = set()
                    slug_tokens = []
                    for item in raw_cats:
                        val = item.get('id') or item.get('slug') if isinstance(item, dict) else item
                        val_str = str(val or '').strip()
                        if not val_str:
                            continue
                        if is_valid_uuid(val_str):
                            if val_str not in seen_ids:
                                seen_ids.add(val_str)
                                resolved_ids.append(val_str)
                        else:
                            slug_tokens.append(val_str)
                    if slug_tokens:
                        for c_id in Category.objects.filter(
                            slug__in=slug_tokens, is_active=True, is_deleted=False
                        ).values_list('id', flat=True):
                            c_str = str(c_id)
                            if c_str not in seen_ids:
                                seen_ids.add(c_str)
                                resolved_ids.append(c_str)
                    raw_data['categories'] = resolved_ids

            # 3. Normalize store: accept UUID string, dict with 'id', or preserve on partial
            if 'store' in raw_data:
                s_val = raw_data['store']
                if isinstance(s_val, dict):
                    raw_data['store'] = s_val.get('id')
                elif hasattr(s_val, 'id'):
                    raw_data['store'] = str(s_val.id)
                elif s_val in ['', 'null', 'None', None]:
                    if self.instance and self.partial:
                        raw_data.pop('store', None)

            # 4. Handle multipart/form-data stringified variants and images
            if 'variants' in raw_data and isinstance(raw_data['variants'], str):
                import json
                try:
                    raw_data['variants'] = json.loads(raw_data['variants'])
                except (ValueError, TypeError):
                    pass

            if 'images' in raw_data and isinstance(raw_data['images'], str):
                import json
                try:
                    raw_data['images'] = json.loads(raw_data['images'])
                except (ValueError, TypeError):
                    pass

            # 5. Handle images as simple list of string URLs and resolve indirect links
            if 'images' in raw_data and isinstance(raw_data['images'], list):
                from apps.common.services.image_resolver import resolve_image_url
                norm_images = []
                for idx, img in enumerate(raw_data['images']):
                    if isinstance(img, str) and img.strip():
                        norm_images.append({
                            'image_url': resolve_image_url(img.strip()),
                            'alt_text': raw_data.get('name', 'Product Image'),
                            'is_primary': idx == 0,
                            'ordering': idx
                        })
                    elif isinstance(img, dict):
                        img_dict = dict(img)
                        if 'image_url' in img_dict and isinstance(img_dict['image_url'], str):
                            img_dict['image_url'] = resolve_image_url(img_dict['image_url'].strip())
                        norm_images.append(img_dict)
                raw_data['images'] = norm_images

            # 6. Handle multipart/form-data file uploads from request.FILES
            request = self.context.get('request')
            if request and getattr(request, 'FILES', None):
                import os, uuid
                from django.core.files.storage import default_storage
                uploaded_media = []
                for file_key in ['images', 'image', 'primary_image', 'uploaded_images']:
                    for file_obj in request.FILES.getlist(file_key):
                        ext = os.path.splitext(file_obj.name)[1]
                        file_name = f"products/{uuid.uuid4()}{ext}"
                        saved_path = default_storage.save(file_name, file_obj)
                        url = default_storage.url(saved_path)
                        if not url.startswith('http') and request:
                            url = request.build_absolute_uri(url)
                        uploaded_media.append({
                            'image_url': url,
                            'alt_text': getattr(file_obj, 'name', 'Product Image'),
                            'is_primary': len(uploaded_media) == 0 and not raw_data.get('images'),
                            'ordering': len(uploaded_media)
                        })
                if uploaded_media:
                    existing = raw_data.get('images', [])
                    if isinstance(existing, list):
                        raw_data['images'] = existing + uploaded_media
                    else:
                        raw_data['images'] = uploaded_media

            # 7. Map root pricing and stock convenience fields into default variant if provided
            root_sell = raw_data.pop('selling_price', None)
            root_reg = raw_data.pop('regular_price', None)
            root_stock = raw_data.pop('stock_quantity', None)
            if root_sell is not None or root_reg is not None or root_stock is not None:
                if 'variants' not in raw_data or not raw_data['variants']:
                    v_dict = {}
                    if root_sell is not None:
                        v_dict['selling_price'] = root_sell
                    if root_reg is not None:
                        v_dict['regular_price'] = root_reg
                    if root_stock is not None:
                        v_dict['stock_quantity'] = int(root_stock)
                    raw_data['variants'] = [v_dict]
                elif isinstance(raw_data['variants'], list) and len(raw_data['variants']) > 0:
                    if root_sell is not None:
                        raw_data['variants'][0]['selling_price'] = root_sell
                    if root_reg is not None:
                        raw_data['variants'][0]['regular_price'] = root_reg
                    if root_stock is not None:
                        raw_data['variants'][0]['stock_quantity'] = int(root_stock)

        return super().to_internal_value(raw_data)

    def validate_store(self, value):
        if value:
            user = self.context['request'].user
            if not hasattr(user, 'vendor_profile') or value.vendor != user.vendor_profile:
                raise serializers.ValidationError("You can only create products in a store belonging to your vendor account.")
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        from apps.catalogue.placement import resolve_placement_flags, has_valid_hot_deal_discount

        category = attrs.get('category') or getattr(self.instance, 'category', None)
        if not is_edible_category(category):
            attrs['is_organic'] = False
            attrs['is_veg'] = None

        placement = resolve_placement_flags(dict(self.initial_data), instance=self.instance)
        attrs['show_in_nearby'] = placement['show_in_nearby']
        attrs['is_trending'] = placement['is_trending']
        attrs['is_new_arrival'] = placement['is_new_arrival']
        attrs['is_hot_deal'] = placement['is_hot_deal']
        attrs['sections'] = placement['sections']
        attrs['is_featured'] = placement['is_featured']

        if attrs['is_hot_deal']:
            ok, err_msg = has_valid_hot_deal_discount(
                variants=attrs.get('variants'),
                instance=self.instance,
            )
            if not ok:
                raise serializers.ValidationError({'is_hot_deal': err_msg})

        return attrs

    def create(self, validated_data):
        variants_data = validated_data.pop('variants', [])
        images_data = validated_data.pop('images', [])
        categories_data = validated_data.pop('categories', None)
        vendor = self.context['request'].user.vendor_profile

        if 'store' not in validated_data or not validated_data['store']:
            default_store = vendor.stores.filter(is_active=True).first() or vendor.stores.first()
            if not default_store:
                from apps.stores.models import Store
                from django.utils.text import slugify
                base_slug = slugify(vendor.business_name) or f"store-{str(vendor.id)[:8]}"
                slug = base_slug
                counter = 1
                while Store.objects.filter(slug=slug).exists():
                    slug = f"{base_slug}-{counter}"
                    counter += 1
                default_store = Store.objects.create(
                    vendor=vendor,
                    name=vendor.business_name,
                    slug=slug,
                    description=vendor.store_description or f"Official storefront of {vendor.business_name}",
                    contact_email=getattr(vendor.user, 'email', ''),
                    is_active=True,
                    is_verified=False
                )
            validated_data['store'] = default_store

        from apps.subscriptions.services import SubscriptionService, SubscriptionLimitExceededError
        try:
            SubscriptionService.enforce_product_limit(vendor)
        except SubscriptionLimitExceededError as e:
            raise serializers.ValidationError({'detail': str(e)})

        with transaction.atomic():
            explicit_status = validated_data.pop('status', None)
            from apps.vendors.models import VendorStatus
            if explicit_status:
                init_status = explicit_status
            elif getattr(vendor, 'status', '') in [VendorStatus.APPROVED, 'APPROVED']:
                init_status = ProductStatus.APPROVED
            else:
                init_status = ProductStatus.DRAFT
            product = Product.objects.create(
                vendor=vendor,
                status=init_status,
                **validated_data
            )

            from apps.warehouse.models import Warehouse
            from apps.inventory.models import InventoryItem
            default_warehouse = Warehouse.objects.filter(is_active=True).first()

            created_variants = []
            # Create default variant if none provided
            if not variants_data:
                v = ProductVariant.objects.create(
                    product=product,
                    sku=f"{product.base_sku}-DEF",
                    regular_price=Decimal('0.00'),
                    selling_price=Decimal('0.00'),
                    is_default=True
                )
                created_variants.append((v, 50))
            else:
                for idx, v_data in enumerate(variants_data):
                    is_def = v_data.pop('is_default', idx == 0)
                    stock_qty = v_data.pop('stock_quantity', 50)
                    v = ProductVariant.objects.create(
                        product=product,
                        is_default=is_def,
                        **v_data
                    )
                    created_variants.append((v, stock_qty))

            if default_warehouse:
                for variant, qty in created_variants:
                    InventoryItem.objects.get_or_create(
                        warehouse=default_warehouse,
                        variant=variant,
                        defaults={'quantity_on_hand': int(qty or 50), 'reorder_threshold': 5}
                    )

            for img_data in images_data:
                ProductImage.objects.create(product=product, **img_data)

            if categories_data is not None:
                product.categories.set(list(dict.fromkeys(categories_data)))

        return product

    def update(self, instance, validated_data):
        variants_data = validated_data.pop('variants', None)
        images_data = validated_data.pop('images', None)
        categories_data = validated_data.pop('categories', None)

        with transaction.atomic():
            for attr, val in validated_data.items():
                setattr(instance, attr, val)
            instance.save()
            if categories_data is not None:
                instance.categories.set(list(dict.fromkeys(categories_data)))

            from apps.warehouse.models import Warehouse
            from apps.inventory.models import InventoryItem
            default_warehouse = Warehouse.objects.filter(is_active=True).first()

            if variants_data is not None:
                default_variant = instance.variants.filter(is_default=True).first() or instance.variants.first()
                if default_variant and len(variants_data) == 1:
                    v_item = variants_data[0]
                    v_item.pop('id', None)
                    stock_val = v_item.pop('stock_quantity', None)
                    for v_k, v_v in v_item.items():
                        setattr(default_variant, v_k, v_v)
                    default_variant.save()

                    if stock_val is not None and default_warehouse:
                        inv, _ = InventoryItem.objects.get_or_create(
                            warehouse=default_warehouse,
                            variant=default_variant,
                            defaults={'quantity_on_hand': int(stock_val), 'reorder_threshold': 5}
                        )
                        inv.quantity_on_hand = int(stock_val)
                        inv.save(update_fields=['quantity_on_hand', 'updated_at'])
                else:
                    instance.variants.all().delete()
                    for idx, v_data in enumerate(variants_data):
                        v_data.pop('id', None)
                        is_def = v_data.pop('is_default', idx == 0)
                        stock_val = v_data.pop('stock_quantity', 50)
                        new_var = ProductVariant.objects.create(
                            product=instance,
                            is_default=is_def,
                            **v_data
                        )
                        if default_warehouse:
                            InventoryItem.objects.get_or_create(
                                warehouse=default_warehouse,
                                variant=new_var,
                                defaults={'quantity_on_hand': int(stock_val or 50), 'reorder_threshold': 5}
                            )

            if images_data is not None and len(images_data) > 0:
                instance.images.all().delete()
                for idx, img_data in enumerate(images_data):
                    img_data.pop('id', None)
                    if 'ordering' not in img_data:
                        img_data['ordering'] = idx
                    ProductImage.objects.create(product=instance, **img_data)

        return instance


class ProductModerationActionSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=['APPROVE', 'REJECT', 'SUSPEND'])
    reason = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        if attrs['action'] == 'REJECT' and not attrs.get('reason'):
            raise serializers.ValidationError({'reason': 'A reason is required when rejecting a product.'})
        return attrs

