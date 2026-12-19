import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from django.db import transaction
from django.db.models import Sum, Count, Avg, F, Q
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import generics, status, permissions
from rest_framework.views import APIView
from rest_framework.response import Response
from drf_spectacular.utils import extend_schema

from apps.accounts.models import UserRole
from apps.vendors.models import VendorProfile, VendorStatus
from apps.catalogue.models import Product, ProductVariant, ProductImage, Product360Frame, Brand, Category, ProductStatus, is_edible_category
from apps.catalogue.serializers import ProductListSerializer, ProductDetailSerializer
from apps.orders.models import Order, VendorSubOrder, OrderItem, OrderStatus
from apps.inventory.models import InventoryItem, StockMovement, StockMovementType
from apps.reviews.models import ProductReview
from apps.stores.models import Store
from apps.warehouse.models import Warehouse

from apps.common.utils import is_valid_uuid
from apps.common.services.image_resolver import resolve_image_url
from apps.common.permissions import IsAuthenticatedVendor


def _parse_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {'true', '1', 'yes', 'on'}
    return bool(value)


def _get_or_create_default_warehouse():
    warehouse = Warehouse.objects.filter(is_active=True).first()
    if not warehouse:
        warehouse = Warehouse.objects.create(
            name="Central KTM Hub",
            code="KTM-HUB-01",
            district="Kathmandu",
            city="Kathmandu",
            address_line="Kathmandu Valley",
            is_active=True,
            is_default=True,
        )
    return warehouse


def is_valid_image_url(url):
    """
    Validates whether a string is a legitimate image URL or relative media path.
    Rejects text blocks, prompts, debug prose, newlines, and non-image strings.
    """
    if not url or not isinstance(url, str):
        return False
    url = url.strip()
    if len(url) > 500:
        return False
    if '\n' in url or '\r' in url:
        return False
    valid_prefixes = (
        'http://',
        'https://',
        '/uploads/',
        '/media/',
        'data:image/',
        '/static/'
    )
    return any(url.startswith(p) for p in valid_prefixes)


ADMIN_ROLES = [
    UserRole.SUPER_ADMIN,
    UserRole.SUPPORT_ADMIN,
    UserRole.FINANCE_ADMIN,
    UserRole.OPERATIONS_ADMIN,
    'ADMIN',
    'OPS_MANAGER'
]


def resolve_authenticated_vendor(request, vendor_id=None):
    """
    Enforces authentication and strictly resolves the vendor profile owned by the user.
    - Unauthenticated callers -> UNAUTHENTICATED (HTTP 401).
    - Vendor Owners & Staff -> strictly their own request.user.vendor_profile.
      If vendor_id is supplied and does NOT match their own vendor profile -> FORBIDDEN (HTTP 403).
    - Super Admins / Staff -> can specify vendor_id, or manage active vendor.
    - Other users (e.g. CUSTOMER) -> FORBIDDEN (HTTP 403).
    Returns: (vendor_profile, error_response_or_None)
    """
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return None, Response({
            'success': False,
            'error': {
                'code': 'UNAUTHENTICATED',
                'message': 'Authentication credentials were not provided or are invalid.'
            }
        }, status=status.HTTP_401_UNAUTHORIZED)

    is_admin = getattr(user, 'role', '') in ADMIN_ROLES or user.is_staff or user.is_superuser
    user_vp = getattr(user, 'vendor_profile', None)

    if user_vp:
        if vendor_id:
            vid_str = str(vendor_id).strip()
            if str(user_vp.id) != vid_str and user_vp.slug != vid_str:
                if not is_admin:
                    return None, Response({
                        'success': False,
                        'error': {
                            'code': 'FORBIDDEN',
                            'message': 'You cannot access or modify another vendor’s data.'
                        }
                    }, status=status.HTTP_403_FORBIDDEN)
        return user_vp, None

    if is_admin:
        if vendor_id:
            target = VendorProfile.objects.filter(id=vendor_id).first() if is_valid_uuid(vendor_id) else VendorProfile.objects.filter(slug=vendor_id).first()
            if target:
                return target, None
            return None, Response({
                'success': False,
                'error': {'code': 'NOT_FOUND', 'message': f'Vendor {vendor_id} not found.'}
            }, status=status.HTTP_404_NOT_FOUND)
        target = VendorProfile.objects.first()
        if target:
            return target, None
        return None, Response({
            'success': False,
            'error': {'code': 'NOT_FOUND', 'message': 'No vendor profiles exist on the platform.'}
        }, status=status.HTTP_404_NOT_FOUND)

    return None, Response({
        'success': False,
        'error': {
            'code': 'FORBIDDEN',
            'message': 'You do not have vendor permissions to perform seller operations.'
        }
    }, status=status.HTTP_403_FORBIDDEN)


class SellerDashboardView(APIView):
    """
    Vendor store KPIs: daily orders, revenue, inventory health, store status.
    Requires authentication and vendor ownership.
    """
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor_id = request.query_params.get('vendor_id')
        vendor, err_resp = resolve_authenticated_vendor(request, vendor_id)
        if err_resp:
            return err_resp

        store = vendor.stores.filter(is_active=True).first()
        products_qs = Product.objects.filter(vendor=vendor)
        total_products = products_qs.count()

        # Low stock products (quantity on hand <= 5)
        low_stock_count = InventoryItem.objects.filter(
            variant__product__vendor=vendor,
            quantity_on_hand__lte=5
        ).count()

        suborders = VendorSubOrder.objects.filter(vendor=vendor)
        total_orders = suborders.count()
        pending_orders = suborders.filter(
            status__in=[OrderStatus.PENDING_PAYMENT, OrderStatus.CONFIRMED]
        ).count()
        processing_orders = suborders.filter(
            status__in=[OrderStatus.PROCESSING, OrderStatus.PACKED, OrderStatus.READY_FOR_DISPATCH, OrderStatus.SHIPPED, OrderStatus.OUT_FOR_DELIVERY]
        ).count()
        completed_orders = suborders.filter(status=OrderStatus.DELIVERED).count()
        cancelled_orders = suborders.filter(status__in=[OrderStatus.CANCELLED, OrderStatus.FAILED]).count()

        valid_suborders = suborders.exclude(status__in=[OrderStatus.CANCELLED, OrderStatus.FAILED])
        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = today_start.replace(day=1)

        today_sales = valid_suborders.filter(created_at__gte=today_start).aggregate(s=Sum('subtotal'))['s'] or Decimal('0.00')
        monthly_sales = valid_suborders.filter(created_at__gte=month_start).aggregate(s=Sum('subtotal'))['s'] or Decimal('0.00')
        total_sales = valid_suborders.aggregate(s=Sum('subtotal'))['s'] or Decimal('0.00')

        delivered_suborders = suborders.filter(status=OrderStatus.DELIVERED)
        total_revenue = delivered_suborders.aggregate(rev=Sum('vendor_net_amount'))['rev'] or Decimal('0.00')
        total_commission = delivered_suborders.aggregate(c=Sum('commission_amount'))['c'] or Decimal('0.00')

        from apps.settlements.models import VendorSettlement, SettlementStatus, VendorWithdrawalRequest, WithdrawalStatus
        paid_out = VendorSettlement.objects.filter(
            vendor=vendor, status=SettlementStatus.PAID
        ).aggregate(p=Sum('net_payout'))['p'] or Decimal('0.00')
        requested_withdrawals = VendorWithdrawalRequest.objects.filter(
            vendor=vendor, status__in=[WithdrawalStatus.PENDING, WithdrawalStatus.APPROVED, WithdrawalStatus.PAID]
        ).aggregate(w=Sum('amount'))['w'] or Decimal('0.00')
        available_balance = max(Decimal('0.00'), total_revenue - paid_out - requested_withdrawals)
        pending_payout = VendorWithdrawalRequest.objects.filter(
            vendor=vendor, status__in=[WithdrawalStatus.PENDING, WithdrawalStatus.APPROVED]
        ).aggregate(w=Sum('amount'))['w'] or Decimal('0.00')

        stats = {
            'today_sales': float(today_sales),
            'monthly_sales': float(monthly_sales),
            'total_sales': float(total_sales),
            'total_orders': total_orders,
            'pending_orders': pending_orders,
            'processing_orders': processing_orders,
            'completed_orders': completed_orders,
            'cancelled_orders': cancelled_orders,
            'total_products': total_products,
            'low_stock_count': low_stock_count,
            'total_revenue': float(total_revenue),
            'total_earnings': float(total_revenue),
            'total_commission': float(total_commission),
            'available_balance': float(available_balance),
            'pending_payout': float(pending_payout),
            'withdrawable_balance': float(available_balance),
            'currency': 'NPR'
        }

        avg_rating = getattr(vendor, 'average_rating', None)
        if avg_rating is None:
            rev_agg = ProductReview.objects.filter(product__vendor=vendor).aggregate(avg=Avg('rating'))
            avg_rating = rev_agg.get('avg') or 4.8

        has_verified_store = bool(store and store.is_verified) or vendor.stores.filter(is_verified=True).exists()
        is_approved = (vendor.status == VendorStatus.APPROVED) or has_verified_store
        effective_status = 'APPROVED' if is_approved else (vendor.status or 'PENDING')
        approval_status = 'approved' if is_approved else effective_status.lower()

        resolved_logo = vendor.logo_url or (store.logo.url if store and store.logo else (store.logo_url if store else '')) or ''
        resolved_banner = getattr(vendor, 'banner_url', '') or (store.cover_banner.url if store and store.cover_banner else (store.banner_url if store else '')) or ''

        vendor_data = {
            'id': str(vendor.id),
            'name': vendor.business_name,
            'business_name': vendor.business_name,
            'slug': vendor.slug,
            'status': effective_status,
            'approval_status': approval_status,
            'is_approved': is_approved,
            'is_verified': is_approved,
            'verified': is_approved,
            'kyc_status': 'verified' if is_approved else 'pending',
            'is_online': store.is_active if store else True,
            'open_time': '06:00',
            'close_time': '22:00',
            'delivery_time_mins': '10-15 mins',
            'rating': round(float(avg_rating), 1),
            'description': vendor.store_description or (store.description if store else ''),
            'logo_url': resolved_logo,
            'cover_image_url': resolved_banner,
            'area': store.address if store else 'Kathmandu',
            'store': {
                'id': str(store.id) if store else '',
                'name': store.name if store else vendor.business_name,
                'slug': store.slug if store else vendor.slug,
                'is_verified': is_approved,
                'is_active': store.is_active if store else True,
            } if store else None
        }

        # Serialized product list for dashboard quick view
        products_serializer = ProductListSerializer(products_qs[:20], many=True)

        return Response({
            'success': True,
            'stats': stats,
            'vendor': vendor_data,
            'products': products_serializer.data
        }, status=status.HTTP_200_OK)


class SellerProductsView(APIView):
    """List or create products for the authenticated vendor."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor_id = request.query_params.get('vendor_id')
        vendor, err_resp = resolve_authenticated_vendor(request, vendor_id)
        if err_resp:
            return err_resp

        qs = Product.objects.filter(vendor=vendor).select_related('category', 'brand').prefetch_related('variants', 'images').order_by('-created_at')
        serializer = ProductListSerializer(qs, many=True)
        return Response({
            'count': len(serializer.data),
            'results': serializer.data
        })

    def post(self, request):
        vendor_id = request.data.get('vendor_id') or request.query_params.get('vendor_id')
        vendor, err_resp = resolve_authenticated_vendor(request, vendor_id)
        if err_resp:
            return err_resp

        # 1. Product Name Validation
        name = request.data.get('name')
        if not name or not isinstance(name, str) or not name.strip():
            return Response({
                'success': False,
                'error': {'code': 'INVALID_NAME', 'message': 'Product name is required.'}
            }, status=status.HTTP_400_BAD_REQUEST)
        name = name.strip()
        if len(name) < 2 or len(name) > 255:
            return Response({
                'success': False,
                'error': {'code': 'INVALID_NAME', 'message': 'Product name must be between 2 and 255 characters.'}
            }, status=status.HTTP_400_BAD_REQUEST)

        # 2. Strict Category Validation (Must be an active, existing Admin-managed category)
        category_identifier = request.data.get('category_id') or request.data.get('category') or request.data.get('category_slug')
        if not category_identifier:
            return Response({
                'success': False,
                'error': {'code': 'CATEGORY_REQUIRED', 'message': 'A valid category is required for product creation.'}
            }, status=status.HTTP_400_BAD_REQUEST)

        # Disallow arbitrary objects without an id
        if isinstance(category_identifier, dict):
            category_identifier = category_identifier.get('id')
            if not category_identifier:
                return Response({
                    'success': False,
                    'error': {'code': 'INVALID_CATEGORY', 'message': 'Category must be specified by a valid ID or slug.'}
                }, status=status.HTTP_400_BAD_REQUEST)

        category_identifier = str(category_identifier).strip()
        category = None
        if is_valid_uuid(category_identifier):
            category = Category.objects.filter(id=category_identifier, is_active=True, is_deleted=False).first()
        if not category:
            category = Category.objects.filter(slug=category_identifier, is_active=True, is_deleted=False).first()

        if not category:
            return Response({
                'success': False,
                'error': {'code': 'INVALID_CATEGORY', 'message': 'Selected category does not exist, is inactive, or is not eligible for product assignment.'}
            }, status=status.HTTP_400_BAD_REQUEST)

        # 3. Prices Validation
        raw_disc_price = request.data.get('discounted_price')
        raw_orig_price = request.data.get('original_price', raw_disc_price)
        try:
            discounted_price = Decimal(str(raw_disc_price))
            if discounted_price <= 0:
                raise ValueError()
        except (TypeError, ValueError, InvalidOperation):
            return Response({
                'success': False,
                'error': {'code': 'INVALID_PRICE', 'message': 'Selling price must be a valid positive number.'}
            }, status=status.HTTP_400_BAD_REQUEST)

        try:
            original_price = Decimal(str(raw_orig_price))
            if original_price <= 0:
                original_price = discounted_price
        except (TypeError, ValueError, InvalidOperation):
            original_price = discounted_price

        # 4. Stock Validation
        raw_stock = request.data.get('stock', 25)
        try:
            stock = int(raw_stock)
            if stock < 0:
                raise ValueError()
        except (TypeError, ValueError):
            return Response({
                'success': False,
                'error': {'code': 'INVALID_STOCK', 'message': 'Stock quantity must be a non-negative integer.'}
            }, status=status.HTTP_400_BAD_REQUEST)

        # 5. Unit Validation (optional; defaults to blank for non-grocery items)
        raw_unit = request.data.get('unit')
        unit = str(raw_unit).strip() if raw_unit is not None else ''
        if len(unit) > 50:
            return Response({
                'success': False,
                'error': {'code': 'INVALID_UNIT', 'message': 'Unit must be 50 characters or fewer.'}
            }, status=status.HTTP_400_BAD_REQUEST)

        # 6. Main Image & Multi-Image Gallery Validation (Up to 6 images)
        images_payload = request.data.get('images')
        image_url = request.data.get('image_url')
        gallery_urls = request.data.get('gallery_urls', [])

        if images_payload and isinstance(images_payload, list) and len(images_payload) > 0:
            image_url = images_payload[0]
            gallery_urls = images_payload[1:6]

        clean_image_url = ''
        if image_url is not None:
            image_url_str = str(image_url).strip()
            if image_url_str:
                if not is_valid_image_url(image_url_str):
                    return Response({
                        'success': False,
                        'error': {
                            'code': 'INVALID_IMAGE_URL',
                            'message': 'Image URL must be a valid web URL or media path (e.g. https://... or /uploads/...). Plain text or debugging prompts are not permitted.'
                        }
                    }, status=status.HTTP_400_BAD_REQUEST)
                clean_image_url = image_url_str

        # 7. Gallery Images Validation
        valid_gallery_urls = []
        if gallery_urls:
            if not isinstance(gallery_urls, list):
                return Response({
                    'success': False,
                    'error': {'code': 'INVALID_GALLERY', 'message': 'Gallery URLs must be a list.'}
                }, status=status.HTTP_400_BAD_REQUEST)
            for g_url in gallery_urls[:5]:
                g_url_str = str(g_url).strip()
                if g_url_str:
                    if not is_valid_image_url(g_url_str):
                        return Response({
                            'success': False,
                            'error': {
                                'code': 'INVALID_IMAGE_URL',
                                'message': f'Invalid gallery image URL: {g_url_str[:60]}...'
                            }
                        }, status=status.HTTP_400_BAD_REQUEST)
                    valid_gallery_urls.append(g_url_str)

        # Resolve indirect URLs (e.g. Google share links, redirects)
        if clean_image_url:
            clean_image_url = resolve_image_url(clean_image_url)
        valid_gallery_urls = [resolve_image_url(g) for g in valid_gallery_urls]

        # 8. Organic Status, Edible Details, Placement Flags & Description
        from apps.catalogue.placement import resolve_placement_flags, has_valid_hot_deal_discount

        is_edible = is_edible_category(category)
        is_organic = _parse_bool(request.data.get('is_organic', False)) and is_edible
        unit_label = str(request.data.get('unit_label') or '').strip()[:60]
        raw_is_veg = request.data.get('is_veg', None)
        is_veg = None if (not is_edible or raw_is_veg in (None, '', 'null', 'None')) else _parse_bool(raw_is_veg)
        prep_or_harvest_note = str(request.data.get('prep_or_harvest_note') or '').strip()[:120] if is_edible else ''

        description = str(request.data.get('description', '')).strip()
        short_description = description[:490] if description else name[:490]

        placement = resolve_placement_flags(dict(request.data))
        if placement['is_hot_deal']:
            ok_deal, err_deal = has_valid_hot_deal_discount(
                selling_price=discounted_price,
                regular_price=original_price,
                variants=request.data.get('variants') if isinstance(request.data.get('variants'), list) else None,
            )
            if not ok_deal:
                return Response({
                    'success': False,
                    'error': {'code': 'INVALID_HOT_DEAL_DISCOUNT', 'message': err_deal}
                }, status=status.HTTP_400_BAD_REQUEST)

        sections = placement['sections']

        # 9. Atomic Transaction
        with transaction.atomic():
            store = vendor.stores.first()
            if not store:
                store = Store.objects.create(
                    vendor=vendor,
                    name=vendor.business_name,
                    slug=f"{vendor.slug}-{uuid.uuid4().hex[:4]}",
                    description=vendor.store_description,
                    is_active=True
                )

            base_slug = slugify(name) or f"prod-{uuid.uuid4().hex[:8]}"
            prod_slug = f"{base_slug}-{uuid.uuid4().hex[:6]}"
            raw_base_sku = str(request.data.get('base_sku') or request.data.get('sku') or '').strip()
            if raw_base_sku:
                base_sku = raw_base_sku[:90]
                if Product.objects.filter(base_sku=base_sku).exists():
                    base_sku = f"{base_sku[:75]}-{uuid.uuid4().hex[:6].upper()}"
            else:
                base_sku = f"SKU-{uuid.uuid4().hex[:8].upper()}"

            brand_obj = None
            raw_brand = str(request.data.get('brand') or request.data.get('brand_name') or '').strip()
            if raw_brand:
                if is_valid_uuid(raw_brand):
                    brand_obj = Brand.objects.filter(id=raw_brand).first()
                if not brand_obj:
                    b_slug = slugify(raw_brand) or f"brand-{uuid.uuid4().hex[:6]}"
                    brand_obj, _ = Brand.objects.get_or_create(slug=b_slug, defaults={'name': raw_brand[:150]})

            raw_status = str(request.data.get('status') or '').strip().upper()
            save_as_draft = _parse_bool(request.data.get('save_as_draft', False))
            # Moderation gate: newly submitted vendor products stay Pending (SUBMITTED) until Admin approval
            initial_prod_status = ProductStatus.DRAFT if (save_as_draft or raw_status == 'DRAFT') else ProductStatus.SUBMITTED

            is_featured = placement['is_featured']

            raw_ptype = str(request.data.get('product_type') or 'SIMPLE').strip().upper()
            product_type = raw_ptype if raw_ptype in {'SIMPLE', 'VARIABLE'} else 'SIMPLE'
            raw_var_attrs = request.data.get('variation_attributes')
            if isinstance(raw_var_attrs, str):
                import json
                try:
                    raw_var_attrs = json.loads(raw_var_attrs)
                except (ValueError, TypeError):
                    raw_var_attrs = []
            if not isinstance(raw_var_attrs, list):
                raw_var_attrs = []
            raw_specs = request.data.get('specifications')
            if isinstance(raw_specs, str):
                import json
                try:
                    raw_specs = json.loads(raw_specs)
                except (ValueError, TypeError):
                    raw_specs = []
            if not isinstance(raw_specs, list):
                raw_specs = []

            product = Product.objects.create(
                vendor=vendor,
                store=store,
                category=category,
                brand=brand_obj,
                name=name,
                slug=prod_slug,
                unit=unit or unit_label[:50],
                unit_label=unit_label or unit,
                origin=str(request.data.get('origin') or '').strip()[:150],
                meta_title=str(request.data.get('meta_title') or '').strip()[:255],
                meta_description=str(request.data.get('meta_description') or '').strip(),
                video_url=str(request.data.get('video_url') or '').strip()[:500],
                product_type=product_type,
                variation_attributes=raw_var_attrs,
                specifications=raw_specs,
                is_organic=is_organic,
                is_veg=is_veg,
                prep_or_harvest_note=prep_or_harvest_note,
                show_in_nearby=placement['show_in_nearby'],
                is_trending=placement['is_trending'],
                is_new_arrival=placement['is_new_arrival'],
                is_hot_deal=placement['is_hot_deal'],
                sections=sections,
                description=description,
                short_description=short_description,
                status=initial_prod_status,
                is_featured=is_featured,
                base_sku=base_sku
            )

            extra_cat_ids = request.data.get('categories') if 'categories' in request.data else (request.data.get('category_ids') or [])
            if isinstance(extra_cat_ids, list) and extra_cat_ids:
                uuid_tokens = [c for c in extra_cat_ids if is_valid_uuid(c)]
                slug_tokens = [str(c).strip() for c in extra_cat_ids if c and not is_valid_uuid(c)]
                valid_extra = Category.objects.filter(
                    Q(id__in=uuid_tokens) | Q(slug__in=slug_tokens),
                    is_active=True,
                    is_deleted=False,
                ).distinct()
                product.categories.set(valid_extra)

            frames_360_urls = request.data.get('frames_360') or request.data.get('frames_360_urls') or []
            if isinstance(frames_360_urls, list):
                for f_idx, f_url in enumerate(frames_360_urls[:24]):
                    f_str = str(f_url or '').strip()
                    if f_str and is_valid_image_url(f_str):
                        Product360Frame.objects.create(product=product, image_url=resolve_image_url(f_str), frame_order=f_idx)

            warehouse = Warehouse.objects.filter(is_active=True).first()
            if not warehouse:
                warehouse = Warehouse.objects.create(
                    name="Central KTM Hub",
                    code="KTM-HUB-01",
                    district="Kathmandu",
                    city="Kathmandu",
                    address_line="Kathmandu Valley",
                    is_active=True,
                    is_default=True,
                )

            variants_input = request.data.get('variants')
            if isinstance(variants_input, str):
                import json
                try:
                    variants_input = json.loads(variants_input)
                except (ValueError, TypeError):
                    variants_input = None

            created_variants = []
            if variants_input and isinstance(variants_input, list) and len(variants_input) > 0:
                for idx, v_item in enumerate(variants_input):
                    c_name = str(v_item.get('color') or v_item.get('color_name') or '').strip()
                    c_code = str(v_item.get('color_code') or v_item.get('color_value') or '').strip()
                    s_name = str(v_item.get('size') or '').strip()
                    w_val = str(v_item.get('weight') or '').strip()[:60]
                    raw_v_sell = v_item.get('price') if v_item.get('price') is not None else v_item.get('discounted_price')
                    v_sell = Decimal(str(raw_v_sell)) if raw_v_sell is not None and str(raw_v_sell).strip() != '' else discounted_price

                    raw_v_reg = v_item.get('original_price') if v_item.get('original_price') is not None else v_item.get('regular_price')
                    v_reg = Decimal(str(raw_v_reg)) if raw_v_reg is not None and str(raw_v_reg).strip() != '' else original_price
                    if v_reg < v_sell:
                        v_reg = v_sell

                    raw_v_stock = v_item.get('stock') if v_item.get('stock') is not None else v_item.get('stock_quantity')
                    v_stock = int(raw_v_stock) if raw_v_stock is not None and str(raw_v_stock).strip() != '' else stock
                    v_img = str(v_item.get('image_url') or '').strip()
                    v_sku = str(v_item.get('sku') or f"{base_sku}-V{idx+1}")

                    custom_attrs = dict(v_item.get('attributes') or {}) if isinstance(v_item.get('attributes'), dict) else {}
                    label_parts = []
                    for attr_k, attr_v in custom_attrs.items():
                        if attr_k not in {'name', 'unit', 'color', 'color_name', 'color_code', 'color_value', 'size', 'image_url'} and str(attr_v or '').strip():
                            label_parts.append(str(attr_v).strip())
                    default_name = (
                        ' / '.join(p for p in [c_name, s_name, w_val, *label_parts] if p)
                        or custom_attrs.get('name')
                        or f"Option {idx+1}"
                    )
                    attrs = {
                        **custom_attrs,
                        'name': str(v_item.get('name') or default_name).strip(),
                        'unit': unit,
                    }
                    if c_name:
                        attrs['color'] = c_name
                        attrs['color_name'] = c_name
                    if c_code:
                        attrs['color_code'] = c_code
                    if s_name:
                        attrs['size'] = s_name
                    if w_val:
                        attrs['weight'] = w_val
                    if v_img:
                        attrs['image_url'] = v_img

                    new_v = ProductVariant.objects.create(
                        product=product,
                        sku=v_sku,
                        regular_price=v_reg,
                        selling_price=v_sell,
                        attributes=attrs,
                        weight=w_val,
                        image_url=v_img[:500] if v_img else '',
                        is_default=(idx == 0),
                        is_active=bool(v_item.get('is_active', True))
                    )
                    if len(created_variants) == 0 and product_type != 'VARIABLE' and len(variants_input) > 1:
                        product.product_type = 'VARIABLE'
                        product.save(update_fields=['product_type'])
                    created_variants.append((new_v, v_stock, v_img))
            else:
                variant = ProductVariant.objects.create(
                    product=product,
                    sku=f"{base_sku}-STD",
                    regular_price=original_price,
                    selling_price=discounted_price,
                    attributes={"name": "Standard", "unit": unit},
                    is_default=True,
                    is_active=True
                )
                created_variants.append((variant, stock, clean_image_url))

            for v_obj, v_stk, v_pic in created_variants:
                inv_item, _ = InventoryItem.objects.get_or_create(
                    variant=v_obj,
                    warehouse=warehouse,
                    defaults={
                        'quantity_on_hand': v_stk,
                        'reorder_threshold': 5
                    }
                )
                if inv_item.quantity_on_hand != v_stk:
                    inv_item.quantity_on_hand = v_stk
                    inv_item.save(update_fields=['quantity_on_hand', 'updated_at'])

                if v_pic and is_valid_image_url(v_pic):
                    ProductImage.objects.create(
                        product=product,
                        variant=v_obj,
                        image_url=v_pic,
                        is_primary=v_obj.is_default and not clean_image_url,
                        ordering=10
                    )

            if clean_image_url:
                ProductImage.objects.create(
                    product=product,
                    variant=created_variants[0][0],
                    image_url=clean_image_url,
                    is_primary=True,
                    ordering=0
                )

            for idx, g_url in enumerate(valid_gallery_urls):
                if g_url != clean_image_url:
                    ProductImage.objects.create(
                        product=product,
                        variant=created_variants[0][0],
                        image_url=g_url,
                        is_primary=False,
                        ordering=idx + 1
                    )

        serialized = ProductListSerializer(product, context={'request': request}).data
        return Response({
            'success': True,
            'message': 'Product submitted for Admin approval.' if product.status == ProductStatus.SUBMITTED else 'Product saved as draft.',
            'product': serialized
        }, status=status.HTTP_201_CREATED)


class SellerProductDetailView(APIView):
    """Retrieve, update, or remove a vendor product."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request, id):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        product = Product.objects.filter(id=id).first() if is_valid_uuid(id) else Product.objects.filter(slug=id).first()
        if not product:
            return Response({'success': False, 'message': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)
        if product.vendor != vendor and getattr(request.user, 'role', '') not in ADMIN_ROLES and not request.user.is_staff:
            return Response({
                'success': False,
                'error': {'code': 'FORBIDDEN', 'message': 'You cannot view products of another vendor.'}
            }, status=status.HTTP_403_FORBIDDEN)
        return Response({
            'success': True,
            'product': ProductDetailSerializer(product, context={'request': request}).data
        })

    def patch(self, request, id):
        return self.put(request, id)

    def put(self, request, id):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        product = Product.objects.filter(id=id).first() if is_valid_uuid(id) else Product.objects.filter(slug=id).first()
        if not product:
            return Response({'success': False, 'message': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)

        # Enforce vendor ownership
        if product.vendor != vendor and getattr(request.user, 'role', '') not in ADMIN_ROLES and not request.user.is_staff:
            return Response({
                'success': False,
                'error': {'code': 'FORBIDDEN', 'message': 'You cannot edit products of another vendor.'}
            }, status=status.HTTP_403_FORBIDDEN)

        with transaction.atomic():
            category_identifier = request.data.get('category_id') or request.data.get('category') or request.data.get('category_slug')
            if category_identifier:
                if isinstance(category_identifier, dict):
                    category_identifier = category_identifier.get('id')
                if category_identifier:
                    category_identifier = str(category_identifier).strip()
                    cat = None
                    if is_valid_uuid(category_identifier):
                        cat = Category.objects.filter(id=category_identifier, is_active=True, is_deleted=False).first()
                    if not cat:
                        cat = Category.objects.filter(slug=category_identifier, is_active=True, is_deleted=False).first()
                    if not cat:
                        return Response({
                            'success': False,
                            'error': {'code': 'INVALID_CATEGORY', 'message': 'Selected category does not exist, is inactive, or is not eligible for product assignment.'}
                        }, status=status.HTTP_400_BAD_REQUEST)
                    product.category = cat

            if 'name' in request.data:
                product.name = str(request.data['name']).strip()
            if 'description' in request.data:
                product.description = str(request.data['description']).strip()
                product.short_description = product.description[:490]
            if 'unit' in request.data:
                product.unit = str(request.data['unit']).strip()
            if 'origin' in request.data:
                product.origin = str(request.data.get('origin') or '').strip()[:150]
            if 'meta_title' in request.data:
                product.meta_title = str(request.data.get('meta_title') or '').strip()[:255]
            if 'meta_description' in request.data:
                product.meta_description = str(request.data.get('meta_description') or '').strip()
            if 'video_url' in request.data:
                product.video_url = str(request.data.get('video_url') or '').strip()[:500]
            if 'product_type' in request.data:
                raw_ptype = str(request.data.get('product_type') or 'SIMPLE').strip().upper()
                if raw_ptype in {'SIMPLE', 'VARIABLE'}:
                    product.product_type = raw_ptype
            if 'variation_attributes' in request.data:
                raw_va = request.data.get('variation_attributes')
                if isinstance(raw_va, str):
                    import json
                    try:
                        raw_va = json.loads(raw_va)
                    except (ValueError, TypeError):
                        raw_va = []
                if isinstance(raw_va, list):
                    product.variation_attributes = raw_va
            if 'specifications' in request.data:
                raw_sp = request.data.get('specifications')
                if isinstance(raw_sp, str):
                    import json
                    try:
                        raw_sp = json.loads(raw_sp)
                    except (ValueError, TypeError):
                        raw_sp = []
                if isinstance(raw_sp, list):
                    product.specifications = raw_sp
            if 'base_sku' in request.data or 'sku' in request.data:
                candidate_sku = str(request.data.get('base_sku') or request.data.get('sku') or '').strip()[:100]
                if candidate_sku and not Product.objects.filter(base_sku=candidate_sku).exclude(id=product.id).exists():
                    product.base_sku = candidate_sku
            if 'brand' in request.data or 'brand_name' in request.data:
                raw_brand = str(request.data.get('brand') or request.data.get('brand_name') or '').strip()
                if raw_brand:
                    brand_obj = Brand.objects.filter(id=raw_brand).first() if is_valid_uuid(raw_brand) else None
                    if not brand_obj:
                        b_slug = slugify(raw_brand) or f"brand-{uuid.uuid4().hex[:6]}"
                        brand_obj, _ = Brand.objects.get_or_create(slug=b_slug, defaults={'name': raw_brand[:150]})
                    product.brand = brand_obj
                elif raw_brand == '':
                    product.brand = None
            if 'status' in request.data:
                req_status = str(request.data.get('status') or '').strip().upper()
                if req_status in {'DRAFT', 'SUBMITTED'}:
                    product.status = req_status
            if 'categories' in request.data or 'category_ids' in request.data:
                extra_cats = request.data.get('categories') if 'categories' in request.data else (request.data.get('category_ids') or [])
                if isinstance(extra_cats, list):
                    uuid_tokens = [c for c in extra_cats if is_valid_uuid(c)]
                    slug_tokens = [str(c).strip() for c in extra_cats if c and not is_valid_uuid(c)]
                    valid_extra = Category.objects.filter(
                        Q(id__in=uuid_tokens) | Q(slug__in=slug_tokens),
                        is_active=True,
                        is_deleted=False,
                    ).distinct()
                    product.categories.set(valid_extra)
            if 'is_organic' in request.data:
                product.is_organic = _parse_bool(request.data['is_organic'])
            if 'unit_label' in request.data:
                product.unit_label = str(request.data.get('unit_label') or '').strip()[:60]
            if 'prep_or_harvest_note' in request.data:
                product.prep_or_harvest_note = str(request.data.get('prep_or_harvest_note') or '').strip()[:120]
            if 'is_veg' in request.data:
                raw_is_veg = request.data.get('is_veg')
                product.is_veg = None if raw_is_veg in (None, '', 'null', 'None') else _parse_bool(raw_is_veg)
            if not is_edible_category(product.category):
                product.is_organic = False
                product.is_veg = None
                product.prep_or_harvest_note = ''

            from apps.catalogue.placement import resolve_placement_flags, has_valid_hot_deal_discount
            placement = resolve_placement_flags(dict(request.data), instance=product)
            product.show_in_nearby = placement['show_in_nearby']
            product.is_trending = placement['is_trending']
            product.is_new_arrival = placement['is_new_arrival']
            product.is_hot_deal = placement['is_hot_deal']
            product.sections = placement['sections']
            product.is_featured = placement['is_featured']

            if product.is_hot_deal:
                v_payload = request.data.get('variants') if isinstance(request.data.get('variants'), list) else None
                raw_sp = request.data.get('discounted_price')
                raw_rp = request.data.get('original_price')
                sp_dec = Decimal(str(raw_sp)) if raw_sp is not None and str(raw_sp).strip() != '' else None
                rp_dec = Decimal(str(raw_rp)) if raw_rp is not None and str(raw_rp).strip() != '' else None
                if sp_dec is not None and rp_dec is None and product.variants.exists():
                    first_v = product.variants.first()
                    rp_dec = first_v.regular_price if first_v else None
                elif rp_dec is not None and sp_dec is None and product.variants.exists():
                    first_v = product.variants.first()
                    sp_dec = first_v.selling_price if first_v else None
                ok_deal, err_deal = has_valid_hot_deal_discount(
                    selling_price=sp_dec,
                    regular_price=rp_dec,
                    variants=v_payload,
                    instance=product,
                )
                if not ok_deal:
                    transaction.set_rollback(True)
                    return Response({
                        'success': False,
                        'error': {'code': 'INVALID_HOT_DEAL_DISCOUNT', 'message': err_deal}
                    }, status=status.HTTP_400_BAD_REQUEST)

            product.save()

            variant = product.variants.first()
            variants_payload = request.data.get('variants')
            if variants_payload is not None and isinstance(variants_payload, list) and len(variants_payload) > 0:
                warehouse = _get_or_create_default_warehouse()
                incoming_ids = {str(v.get('id')) for v in variants_payload if v.get('id')}
                for old_v in product.variants.all():
                    if str(old_v.id) not in incoming_ids:
                        old_v.sku = f"{old_v.sku}-DEL-{uuid.uuid4().hex[:6]}"[:100]
                        old_v.save(update_fields=['sku'])
                        old_v.delete()

                for idx, v_item in enumerate(variants_payload):
                    c_name = str(v_item.get('color') or v_item.get('color_name') or '').strip()
                    c_code = str(v_item.get('color_code') or v_item.get('color_value') or '').strip()
                    s_name = str(v_item.get('size') or '').strip()
                    w_val = str(v_item.get('weight') or '').strip()[:60]

                    raw_v_sell = v_item.get('price') if v_item.get('price') is not None else v_item.get('discounted_price')
                    v_sell = Decimal(str(raw_v_sell)) if raw_v_sell is not None and str(raw_v_sell).strip() != '' else Decimal('100')

                    raw_v_reg = v_item.get('original_price') if v_item.get('original_price') is not None else v_item.get('regular_price')
                    v_reg = Decimal(str(raw_v_reg)) if raw_v_reg is not None and str(raw_v_reg).strip() != '' else v_sell
                    if v_reg < v_sell:
                        v_reg = v_sell

                    raw_v_stock = v_item.get('stock') if v_item.get('stock') is not None else v_item.get('stock_quantity')
                    v_stock = int(raw_v_stock) if raw_v_stock is not None and str(raw_v_stock).strip() != '' else 20

                    v_img = str(v_item.get('image_url') or '').strip()
                    v_sku = str(v_item.get('sku') or f"{product.base_sku}-V{idx+1}")

                    custom_attrs = dict(v_item.get('attributes') or {}) if isinstance(v_item.get('attributes'), dict) else {}
                    label_parts = []
                    for attr_k, attr_v in custom_attrs.items():
                        if attr_k not in {'name', 'unit', 'color', 'color_name', 'color_code', 'color_value', 'size', 'image_url'} and str(attr_v or '').strip():
                            label_parts.append(str(attr_v).strip())
                    default_name = (
                        ' / '.join(p for p in [c_name, s_name, w_val, *label_parts] if p)
                        or custom_attrs.get('name')
                        or f"Option {idx+1}"
                    )
                    attrs = {
                        **custom_attrs,
                        'name': str(v_item.get('name') or default_name).strip(),
                        'unit': product.unit,
                    }
                    if c_name:
                        attrs['color'] = c_name
                        attrs['color_name'] = c_name
                    if c_code:
                        attrs['color_code'] = c_code
                    if s_name:
                        attrs['size'] = s_name
                    if w_val:
                        attrs['weight'] = w_val
                    if v_img:
                        attrs['image_url'] = v_img

                    v_id = v_item.get('id')
                    existing_v = None
                    if v_id and is_valid_uuid(str(v_id)):
                        existing_v = ProductVariant.all_objects.filter(product=product, id=str(v_id)).first()
                    if not existing_v:
                        existing_v = ProductVariant.all_objects.filter(product=product, sku=v_sku).first()

                    orphan_qs = ProductVariant.all_objects.filter(sku=v_sku, is_deleted=True)
                    if existing_v:
                        orphan_qs = orphan_qs.exclude(id=existing_v.id)
                    for orphan in orphan_qs:
                        orphan.sku = f"{orphan.sku}-DEL-{uuid.uuid4().hex[:6]}"[:100]
                        orphan.save(update_fields=['sku'])

                    is_active_val = bool(v_item.get('is_active', True))
                    if existing_v:
                        if existing_v.is_deleted:
                            existing_v.is_deleted = False
                            existing_v.deleted_at = None
                        existing_v.sku = v_sku
                        existing_v.regular_price = v_reg
                        existing_v.selling_price = v_sell
                        existing_v.attributes = attrs
                        existing_v.weight = w_val
                        existing_v.image_url = v_img[:500] if v_img else ''
                        existing_v.is_default = (idx == 0)
                        existing_v.is_active = is_active_val
                        existing_v.save()
                        new_v = existing_v
                    else:
                        new_v = ProductVariant.objects.create(
                            product=product,
                            sku=v_sku,
                            regular_price=v_reg,
                            selling_price=v_sell,
                            attributes=attrs,
                            weight=w_val,
                            image_url=v_img[:500] if v_img else '',
                            is_default=(idx == 0),
                            is_active=is_active_val
                        )

                    inv_item, inv_created = InventoryItem.objects.get_or_create(
                        variant=new_v,
                        warehouse=warehouse,
                        defaults={
                            'quantity_on_hand': v_stock,
                            'reorder_threshold': 5
                        }
                    )
                    old_qty = 0 if inv_created else inv_item.quantity_on_hand
                    if inv_item.quantity_on_hand != v_stock:
                        inv_item.quantity_on_hand = v_stock
                        inv_item.save(update_fields=['quantity_on_hand', 'updated_at'])
                    delta = v_stock - old_qty
                    if delta != 0:
                        StockMovement.objects.create(
                            inventory_item=inv_item,
                            movement_type=StockMovementType.ADJUSTMENT,
                            quantity=delta,
                            balance_after=inv_item.quantity_on_hand,
                            notes=f"Variant stock adjusted during product update ({new_v.sku})",
                            created_by=request.user if request.user.is_authenticated else None,
                        )
                    if v_img and is_valid_image_url(v_img) and not ProductImage.objects.filter(product=product, variant=new_v, image_url=v_img).exists():
                        ProductImage.objects.create(
                            product=product,
                            variant=new_v,
                            image_url=v_img,
                            is_primary=False,
                            ordering=idx + 5
                        )
                variant = product.variants.filter(is_default=True).first() or product.variants.first()
            else:
                variant = product.variants.first()
                if variant:
                    if 'discounted_price' in request.data:
                        variant.selling_price = Decimal(str(request.data['discounted_price']))
                    if 'original_price' in request.data:
                        variant.regular_price = Decimal(str(request.data['original_price']))
                    if variant.regular_price and variant.selling_price and variant.regular_price < variant.selling_price:
                        variant.regular_price = variant.selling_price
                    if 'unit' in request.data:
                        attrs = variant.attributes or {}
                        attrs['unit'] = str(request.data['unit']).strip()
                        variant.attributes = attrs
                    variant.save()

                    if 'stock' in request.data:
                        inv = InventoryItem.objects.filter(variant=variant).first()
                        if inv:
                            inv.quantity_on_hand = int(request.data['stock'])
                            inv.save(update_fields=['quantity_on_hand', 'updated_at'])

            # Multi-image sync (up to 6 images)
            images_payload = request.data.get('images')
            if images_payload is not None and isinstance(images_payload, list):
                valid_imgs = [
                    resolve_image_url(str(u).strip())
                    for u in images_payload
                    if str(u).strip() and is_valid_image_url(str(u).strip())
                ][:6]
                if valid_imgs:
                    ProductImage.objects.filter(product=product).delete()
                    primary_img = valid_imgs[0]
                    ProductImage.objects.create(
                        product=product,
                        variant=variant,
                        image_url=primary_img,
                        is_primary=True,
                        ordering=0
                    )
                    for idx, g_url in enumerate(valid_imgs[1:]):
                        ProductImage.objects.create(
                            product=product,
                            variant=variant,
                            image_url=g_url,
                            is_primary=False,
                            ordering=idx + 1
                        )
            elif 'image_url' in request.data or 'gallery_urls' in request.data:
                p_url = str(request.data.get('image_url', '')).strip()
                g_urls = request.data.get('gallery_urls', [])
                if not isinstance(g_urls, list):
                    g_urls = []
                if p_url and is_valid_image_url(p_url):
                    ProductImage.objects.filter(product=product).delete()
                    primary_resolved = resolve_image_url(p_url)
                    ProductImage.objects.create(
                        product=product,
                        variant=variant,
                        image_url=primary_resolved,
                        is_primary=True,
                        ordering=0
                    )
                    for idx, g_u in enumerate(g_urls[:5]):
                        g_str = str(g_u).strip()
                        if g_str and g_str != p_url and is_valid_image_url(g_str):
                            ProductImage.objects.create(
                                product=product,
                                variant=variant,
                                image_url=resolve_image_url(g_str),
                                is_primary=False,
                                ordering=idx + 1
                            )

        product.refresh_from_db()
        return Response({
            'success': True,
            'message': 'Product updated successfully.',
            'product': ProductListSerializer(product, context={'request': request}).data
        })

    def delete(self, request, id):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        product = Product.objects.filter(id=id).first() if is_valid_uuid(id) else Product.objects.filter(slug=id).first()
        if not product:
            return Response({'success': False, 'message': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)
        if product.vendor != vendor and getattr(request.user, 'role', '') not in ADMIN_ROLES and not request.user.is_staff:
            return Response({
                'success': False,
                'error': {'code': 'FORBIDDEN', 'message': 'You cannot delete products of another vendor.'}
            }, status=status.HTTP_403_FORBIDDEN)
        product.delete()
        return Response({
            'success': True,
            'message': 'Product deleted successfully.'
        })


def _resolve_vendor_product(request, id, forbidden_msg='You cannot update products of another vendor.'):
    vendor, err_resp = resolve_authenticated_vendor(request)
    if err_resp:
        return None, None, err_resp
    product = Product.objects.filter(id=id).first() if is_valid_uuid(id) else Product.objects.filter(slug=id).first()
    if not product:
        return None, vendor, Response({'success': False, 'message': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)
    if product.vendor != vendor and getattr(request.user, 'role', '') not in ADMIN_ROLES and not request.user.is_staff:
        return None, vendor, Response({
            'success': False,
            'error': {'code': 'FORBIDDEN', 'message': forbidden_msg}
        }, status=status.HTTP_403_FORBIDDEN)
    return product, vendor, None


class SellerToggleStockView(APIView):
    """Quick toggle in_stock status for a product or variant."""
    permission_classes = [IsAuthenticatedVendor]

    def patch(self, request, id):
        product, _, err_resp = _resolve_vendor_product(request, id)
        if err_resp:
            return err_resp

        variant_id = request.data.get('variant_id')
        variant = product.variants.filter(id=variant_id).first() if variant_id else None
        if not variant:
            variant = product.variants.first()

        new_status = True
        if variant:
            warehouse = _get_or_create_default_warehouse()
            inv, inv_created = InventoryItem.objects.get_or_create(
                warehouse=warehouse,
                variant=variant,
                defaults={'quantity_on_hand': 0, 'reorder_threshold': 5}
            )
            old_qty = 0 if inv_created else inv.quantity_on_hand
            if old_qty > 0:
                new_qty = 0
                new_status = False
            else:
                new_qty = 25
                new_status = True
            inv.quantity_on_hand = new_qty
            inv.save(update_fields=['quantity_on_hand', 'updated_at'])
            delta = new_qty - old_qty
            if delta != 0:
                StockMovement.objects.create(
                    inventory_item=inv,
                    movement_type=StockMovementType.ADJUSTMENT,
                    quantity=delta,
                    balance_after=inv.quantity_on_hand,
                    notes=f"Stock toggled ({'In Stock' if new_status else 'Out of Stock'}) for {variant.sku}",
                    created_by=request.user if request.user.is_authenticated else None,
                )

        return Response({
            'success': True,
            'in_stock': new_status,
            'product': ProductListSerializer(product, context={'request': request}).data
        })


class SellerRestockView(APIView):
    """Add stock to product inventory or specific variant."""
    permission_classes = [IsAuthenticatedVendor]

    def patch(self, request, id):
        product, _, err_resp = _resolve_vendor_product(request, id)
        if err_resp:
            return err_resp

        add_stock = int(request.data.get('add_stock', 25))
        variant_id = request.data.get('variant_id')
        variant = product.variants.filter(id=variant_id).first() if variant_id else None
        if not variant:
            variant = product.variants.first()

        stock_val = add_stock
        if variant:
            warehouse = _get_or_create_default_warehouse()
            inv, inv_created = InventoryItem.objects.get_or_create(
                warehouse=warehouse,
                variant=variant,
                defaults={'quantity_on_hand': 0, 'reorder_threshold': 5}
            )
            old_qty = 0 if inv_created else inv.quantity_on_hand
            new_qty = old_qty + add_stock
            inv.quantity_on_hand = new_qty
            inv.save(update_fields=['quantity_on_hand', 'updated_at'])
            stock_val = inv.quantity_on_hand
            delta = new_qty - old_qty
            if delta != 0:
                StockMovement.objects.create(
                    inventory_item=inv,
                    movement_type=StockMovementType.ADJUSTMENT,
                    quantity=delta,
                    balance_after=inv.quantity_on_hand,
                    notes=f"Restocked {add_stock} units for {variant.sku}",
                    created_by=request.user if request.user.is_authenticated else None,
                )

        return Response({
            'success': True,
            'message': f'Added {add_stock} units to inventory.',
            'stock': stock_val,
            'in_stock': stock_val > 0,
            'product': ProductListSerializer(product, context={'request': request}).data
        })


class SellerProductImagesView(APIView):
    """Add or promote an image on a vendor product."""
    permission_classes = [IsAuthenticatedVendor]

    def post(self, request, id):
        product, _, err_resp = _resolve_vendor_product(request, id)
        if err_resp:
            return err_resp

        image_url = str(request.data.get('image_url') or '').strip()
        is_primary = _parse_bool(request.data.get('is_primary', False))
        if not image_url or not is_valid_image_url(image_url):
            return Response({
                'success': False,
                'error': {'code': 'INVALID_IMAGE_URL', 'message': 'Valid image URL or uploaded media path is required.'}
            }, status=status.HTTP_400_BAD_REQUEST)

        resolved_url = resolve_image_url(image_url)
        existing_img = product.images.filter(image_url__in=[resolved_url, image_url]).first()

        if not existing_img and product.images.count() >= 6:
            return Response({
                'success': False,
                'error': {'code': 'MAX_IMAGES_EXCEEDED', 'message': 'A maximum of 6 images is allowed per product.'}
            }, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            if is_primary:
                product.images.filter(is_primary=True).update(is_primary=False)
            if existing_img:
                if is_primary and not existing_img.is_primary:
                    existing_img.is_primary = True
                    existing_img.ordering = 0
                    existing_img.save(update_fields=['is_primary', 'ordering', 'updated_at'])
            else:
                make_primary = is_primary or not product.images.filter(is_primary=True).exists()
                ProductImage.objects.create(
                    product=product,
                    variant=product.variants.first(),
                    image_url=resolved_url,
                    is_primary=make_primary,
                    ordering=0 if make_primary else (product.images.count() + 1),
                )

        product.refresh_from_db()
        return Response({
            'success': True,
            'product': ProductListSerializer(product, context={'request': request}).data
        }, status=status.HTTP_201_CREATED)


class SellerProductImageDetailView(APIView):
    """Delete an image from a vendor product."""
    permission_classes = [IsAuthenticatedVendor]

    def delete(self, request, id, image_id):
        product, _, err_resp = _resolve_vendor_product(request, id)
        if err_resp:
            return err_resp

        img = product.images.filter(id=image_id).first() if is_valid_uuid(str(image_id)) else None
        if not img:
            return Response({'success': False, 'message': 'Product image not found.'}, status=status.HTTP_404_NOT_FOUND)

        with transaction.atomic():
            was_primary = img.is_primary
            img.delete()
            if was_primary or not product.images.filter(is_primary=True).exists():
                first_img = product.images.order_by('ordering', 'created_at').first()
                if first_img:
                    first_img.is_primary = True
                    first_img.save(update_fields=['is_primary', 'updated_at'])

        product.refresh_from_db()
        return Response({
            'success': True,
            'product': ProductListSerializer(product, context={'request': request}).data
        }, status=status.HTTP_200_OK)


def _serialize_seller_suborder(so, include_details: bool = False):
    parent = so.parent_order
    customer_name = 'Customer'
    customer_phone = ''
    customer_email = ''
    if parent and parent.customer:
        customer_name = getattr(parent.customer, 'first_name', '') or getattr(parent.customer, 'full_name', '') or 'Customer'
        customer_phone = getattr(parent.customer, 'phone_number', '') or ''
        customer_email = getattr(parent.customer, 'email', '') or ''

    snap = parent.shipping_address_snapshot if (parent and parent.shipping_address_snapshot) else {}
    customer_name = snap.get('recipient_name') or customer_name
    customer_phone = (getattr(parent, 'delivery_phone', '') if parent else '') or snap.get('recipient_phone') or snap.get('phone') or customer_phone
    customer_area = snap.get('municipality') or snap.get('area') or snap.get('district') or ''
    delivery_street = snap.get('tole_street') or snap.get('street', '')
    delivery_city = snap.get('district') or snap.get('city') or ''
    notes = (parent.customer_notes if parent else '') or snap.get('landmark', '')

    st = so.status
    if st == 'CONFIRMED':
        st = 'CONFIRMED_BY_VENDOR'

    subtotal_val = float(so.subtotal or 0.0)
    delivery_fee_val = float(getattr(so, 'delivery_fee', 0.0) or 0.0)
    net_val = float(so.vendor_net_amount or so.subtotal or 0.0)
    comm_val = float(so.commission_amount or 0.0)
    tax_val = 0.0

    items_list = []
    for item in so.items.all():
        prod = getattr(item.variant, 'product', None) if item.variant else None
        unit_str = getattr(prod, 'unit', 'piece') or 'piece' if prod else 'piece'
        u_price = float(item.unit_price or 0.0)
        t_price = float(item.total_price or (u_price * item.quantity))
        tax_val += float(getattr(item, 'tax_amount', 0.0) or 0.0)
        attrs = getattr(item, 'attributes_snapshot', None) or (getattr(item.variant, 'attributes', {}) if item.variant else {}) or {}
        color_val = attrs.get('color') or attrs.get('color_name') or attrs.get('Color') or ''
        size_val = attrs.get('size') or attrs.get('Size') or ''
        weight_val = attrs.get('weight') or attrs.get('Weight') or (getattr(item.variant, 'weight', '') if item.variant else '') or ''
        item_img = getattr(item, 'image_url', '') or ''
        if not item_img and item.variant:
            item_img = getattr(item.variant, 'image_url', '') or attrs.get('image_url') or ''
        if not item_img and prod and hasattr(prod, 'images'):
            p_imgs = list(prod.images.all())
            p_first = next((im for im in p_imgs if im.is_primary), None) or (p_imgs[0] if p_imgs else None)
            item_img = p_first.image_url if p_first else ''
        items_list.append({
            'id': str(item.id),
            'product_id': str(prod.id) if prod else '',
            'product_slug': getattr(prod, 'slug', '') if prod else '',
            'product_name': getattr(item, 'product_title_snapshot', '') or item.product_name,
            'sku': getattr(item, 'variant_sku', '') or (getattr(item.variant, 'sku', '') if item.variant else ''),
            'quantity': item.quantity,
            'price': u_price,
            'unit_price': u_price,
            'total': t_price,
            'unit': unit_str,
            'color': color_val,
            'size': size_val,
            'weight': weight_val,
            'attributes': attrs,
            'variant_name': attrs.get('name') or '',
            'image_url': item_img,
        })

    payload = {
        'fulfillment_id': str(so.id),
        'order_id': str(parent.id) if parent else str(so.id),
        'order_number': so.sub_order_number or (parent.order_number if parent else f'ORD-{so.id}'),
        'parent_order_number': parent.order_number if parent else '',
        'store_name': so.store_name_snapshot or (so.store.name if getattr(so, 'store', None) else ''),
        'status': st,
        'parent_order_status': parent.status if parent else st,
        'subtotal': subtotal_val,
        'delivery_fee': delivery_fee_val,
        'tax_amount': round(tax_val, 2),
        'discount_amount': float(getattr(parent, 'discount_total', 0.0) or 0.0) if parent else 0.0,
        'total_amount': round(subtotal_val + delivery_fee_val, 2),
        'commission_rate': float(so.commission_rate or 0.0),
        'commission_amount': comm_val,
        'net_payout': net_val,
        'created_at': so.created_at.isoformat() if so.created_at else None,
        'customer_name': customer_name,
        'customer_phone': customer_phone,
        'customer_email': customer_email,
        'alternate_phone': getattr(parent, 'alternate_phone', '') if parent else '',
        'delivery_option': getattr(parent, 'delivery_option', 'EXPRESS_12_MINS') if parent else 'EXPRESS_12_MINS',
        'scheduled_date': parent.scheduled_date.isoformat() if (parent and getattr(parent, 'scheduled_date', None)) else None,
        'scheduled_time_slot': getattr(parent, 'scheduled_time_slot', '') if parent else '',
        'customer_area': customer_area,
        'delivery_address': delivery_street,
        'delivery_city': delivery_city,
        'payment_method': getattr(parent, 'payment_method', 'COD') if parent else 'COD',
        'payment_status': getattr(parent, 'payment_status', 'UNPAID') if parent else 'UNPAID',
        'notes': notes,
        'items_count': len(items_list),
        'items': items_list,
    }
    if include_details:
        timeline_rows = []
        raw_timeline = list(so.timeline.all()) if hasattr(so, 'timeline') else []
        if parent and hasattr(parent, 'timeline'):
            raw_timeline.extend(list(parent.timeline.all()))
        raw_timeline.sort(key=lambda t: t.created_at or so.created_at)
        for hist in raw_timeline:
            timeline_rows.append({
                'id': str(hist.id),
                'previous_status': hist.previous_status,
                'new_status': hist.new_status,
                'remarks': hist.remarks,
                'created_at': hist.created_at.isoformat() if hist.created_at else None,
            })
        payload.update({
            'shipping_address_snapshot': snap,
            'tracking_number': getattr(so, 'tracking_number', '') or '',
            'delivery_provider': getattr(so, 'delivery_provider', '') or '',
            'cancellation_reason': getattr(so, 'cancellation_reason', '') or '',
            'shipped_at': so.shipped_at.isoformat() if getattr(so, 'shipped_at', None) else None,
            'delivered_at': so.delivered_at.isoformat() if getattr(so, 'delivered_at', None) else None,
            'timeline': timeline_rows,
        })
    return payload


class SellerOrdersView(APIView):
    """List orders and fulfillments for this vendor."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        if not vendor:
            return Response({'count': 0, 'results': []})

        suborders = VendorSubOrder.objects.filter(vendor=vendor).select_related(
            'parent_order', 'parent_order__customer', 'store'
        ).prefetch_related('items', 'items__variant', 'items__variant__product', 'items__variant__product__images').order_by('-created_at')

        status_filter = (request.query_params.get('status') or '').strip().upper()
        if status_filter and status_filter != 'ALL':
            if status_filter == 'PENDING':
                suborders = suborders.filter(status__in=[OrderStatus.PENDING_PAYMENT, OrderStatus.CONFIRMED])
            elif status_filter == 'PROCESSING':
                suborders = suborders.filter(status__in=[OrderStatus.PROCESSING, OrderStatus.PACKED, OrderStatus.READY_FOR_DISPATCH, OrderStatus.SHIPPED, OrderStatus.OUT_FOR_DELIVERY])
            elif status_filter == 'COMPLETED':
                suborders = suborders.filter(status=OrderStatus.DELIVERED)
            elif status_filter == 'CANCELLED':
                suborders = suborders.filter(status__in=[OrderStatus.CANCELLED, OrderStatus.FAILED])
            elif status_filter == 'REFUNDED':
                suborders = suborders.filter(status__in=[OrderStatus.REFUND_PENDING, OrderStatus.REFUNDED, OrderStatus.RETURN_REQUESTED, OrderStatus.RETURNED])
            else:
                suborders = suborders.filter(status=status_filter)

        search_q = (request.query_params.get('search') or '').strip()
        if search_q:
            suborders = suborders.filter(
                Q(sub_order_number__icontains=search_q)
                | Q(parent_order__order_number__icontains=search_q)
                | Q(parent_order__delivery_phone__icontains=search_q)
                | Q(parent_order__customer__first_name__icontains=search_q)
                | Q(parent_order__customer__email__icontains=search_q)
            ).distinct()

        results = [_serialize_seller_suborder(so, include_details=False) for so in suborders]
        return Response({
            'count': len(results),
            'results': results
        })


class SellerOrderDetailView(APIView):
    """Retrieve complete order detail for a vendor suborder with strict tenant isolation."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request, fulfillment_id):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        if not vendor:
            return Response({'success': False, 'message': 'Vendor profile required.'}, status=status.HTTP_403_FORBIDDEN)

        qs = VendorSubOrder.objects.filter(vendor=vendor).select_related(
            'parent_order', 'parent_order__customer', 'store'
        ).prefetch_related(
            'items', 'items__variant', 'items__variant__product', 'items__variant__product__images',
            'timeline', 'parent_order__timeline'
        )
        so = None
        if is_valid_uuid(fulfillment_id):
            so = qs.filter(Q(id=fulfillment_id) | Q(parent_order_id=fulfillment_id)).first()
        if not so:
            so = qs.filter(Q(sub_order_number=fulfillment_id) | Q(parent_order__order_number=fulfillment_id)).first()
        if not so:
            return Response({'success': False, 'message': 'Order not found for your store.'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'success': True,
            'order': _serialize_seller_suborder(so, include_details=True)
        })


class SellerOrderStatusView(APIView):
    """Update fulfillment status (e.g. PACKED_BY_VENDOR, READY_FOR_RIDER_PICKUP, SHIPPED, DELIVERED)."""
    permission_classes = [IsAuthenticatedVendor]

    def patch(self, request, fulfillment_id):
        vendor_id = request.query_params.get('vendor_id') or request.data.get('vendor_id')
        vendor, err_resp = resolve_authenticated_vendor(request, vendor_id=vendor_id)
        if err_resp:
            return err_resp

        raw_status = str(request.data.get('status') or request.data.get('new_status') or '').strip().upper()
        if not raw_status:
            return Response({
                'success': False,
                'error': {'code': 'INVALID_STATUS', 'message': 'Status field is required.'}
            }, status=status.HTTP_400_BAD_REQUEST)

        so = None
        if is_valid_uuid(fulfillment_id):
            so = VendorSubOrder.objects.filter(id=fulfillment_id).first()
        if not so:
            so = VendorSubOrder.objects.filter(sub_order_number=fulfillment_id).first()
        if not so:
            return Response({'success': False, 'message': 'Vendor sub-order not found.'}, status=status.HTTP_404_NOT_FOUND)
        if so.vendor != vendor and getattr(request.user, 'role', '') not in ADMIN_ROLES and not request.user.is_staff:
            return Response({
                'success': False,
                'error': {'code': 'FORBIDDEN', 'message': 'You cannot update orders of another vendor.'}
            }, status=status.HTTP_403_FORBIDDEN)

        STATUS_MAP = {
            'ORDER_PLACED': OrderStatus.CONFIRMED,
            'CONFIRMED_BY_VENDOR': OrderStatus.CONFIRMED,
            'CONFIRMED': OrderStatus.CONFIRMED,
            'PENDING': OrderStatus.CONFIRMED,
            'PROCESSING': OrderStatus.PROCESSING,
            'PACKED_BY_VENDOR': OrderStatus.PACKED,
            'PACKED': OrderStatus.PACKED,
            'READY_FOR_RIDER_PICKUP': OrderStatus.READY_FOR_DISPATCH,
            'READY_FOR_PICKUP': OrderStatus.READY_FOR_DISPATCH,
            'READY_FOR_DISPATCH': OrderStatus.READY_FOR_DISPATCH,
            'SHIPPED': OrderStatus.SHIPPED,
            'DISPATCHED': OrderStatus.OUT_FOR_DELIVERY,
            'OUT_FOR_DELIVERY': OrderStatus.OUT_FOR_DELIVERY,
            'DELIVERED': OrderStatus.DELIVERED,
            'COMPLETED': OrderStatus.DELIVERED,
            'REJECTED': OrderStatus.CANCELLED,
            'CANCELLED': OrderStatus.CANCELLED,
        }

        canonical_status = STATUS_MAP.get(raw_status, raw_status)
        if canonical_status not in OrderStatus.values:
            return Response({
                'success': False,
                'error': {
                    'code': 'INVALID_STATUS',
                    'message': f"Invalid status '{raw_status}' provided. Allowed statuses: {', '.join(STATUS_MAP.keys())}"
                }
            }, status=status.HTTP_400_BAD_REQUEST)

        # Idempotent: already at target status
        if so.status == canonical_status:
            return Response({
                'success': True,
                'status': so.status,
                'message': f'Fulfillment status already {so.status}'
            })

        from apps.orders.services import OrderService
        try:
            updated_so = OrderService.transition_suborder(
                sub_order_id=so.id,
                new_status=canonical_status,
                user=request.user,
                remarks=request.data.get('remarks', f'Status updated by vendor to {canonical_status}'),
                tracking_number=request.data.get('tracking_number', ''),
                delivery_provider=request.data.get('delivery_provider', '')
            )
            return Response({
                'success': True,
                'status': updated_so.status,
                'message': f'Fulfillment status updated to {updated_so.status}'
            })
        except ValueError as e:
            return Response({
                'success': False,
                'error': {'code': 'TRANSITION_ERROR', 'message': str(e)}
            }, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({
                'success': False,
                'error': {'code': 'UPDATE_FAILED', 'message': str(e)}
            }, status=status.HTTP_400_BAD_REQUEST)


class SellerStoreView(APIView):
    """Get or update vendor store profile."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        if not vendor:
            return Response({'vendor': {}, 'settlements': []})

        store = vendor.stores.first()
        avg_rating = getattr(vendor, 'average_rating', None)
        if avg_rating is None:
            rev_agg = ProductReview.objects.filter(product__vendor=vendor).aggregate(avg=Avg('rating'))
            avg_rating = rev_agg.get('avg') or 4.8

        has_verified_store = bool(store and store.is_verified) or vendor.stores.filter(is_verified=True).exists()
        is_approved = (vendor.status == VendorStatus.APPROVED) or has_verified_store
        effective_status = 'APPROVED' if is_approved else (vendor.status or 'PENDING')
        approval_status = 'approved' if is_approved else effective_status.lower()

        resolved_logo = getattr(vendor, 'logo_url', '') or (store.logo.url if store and store.logo else (store.logo_url if store else '')) or ''
        resolved_banner = getattr(vendor, 'banner_url', '') or (store.cover_banner.url if store and store.cover_banner else (store.banner_url if store else '')) or ''

        vendor_data = {
            'id': str(vendor.id),
            'name': vendor.business_name,
            'business_name': vendor.business_name,
            'slug': vendor.slug,
            'status': effective_status,
            'approval_status': approval_status,
            'is_approved': is_approved,
            'is_verified': is_approved,
            'verified': is_approved,
            'kyc_status': 'verified' if is_approved else 'pending',
            'description': vendor.store_description or (store.description if store else ''),
            'is_online': store.is_active if store else True,
            'open_time': store.opening_time.strftime('%H:%M') if store and store.opening_time else '06:00',
            'close_time': store.closing_time.strftime('%H:%M') if store and store.closing_time else '22:00',
            'delivery_time_mins': '10-15 mins',
            'rating': round(float(avg_rating), 1),
            'logo_url': resolved_logo,
            'cover_image_url': resolved_banner,
            'area': getattr(store, 'address', '') or 'Kathmandu',
            'phone': getattr(store, 'contact_phone', '') or (vendor.user.phone_number if hasattr(vendor, 'user') else ''),
            'email': getattr(store, 'contact_email', '') or (vendor.user.email if hasattr(vendor, 'user') else ''),
            'notification_email': (store.notification_email or '') if store else '',
            'store': {
                'id': str(store.id) if store else '',
                'name': store.name if store else vendor.business_name,
                'slug': store.slug if store else vendor.slug,
                'is_verified': is_approved,
                'is_active': store.is_active if store else True,
            } if store else None
        }
        return Response({
            'vendor': vendor_data,
            'settlements': []
        })

    def put(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        if not vendor:
            return Response({'success': False, 'message': 'Vendor profile not found.'}, status=status.HTTP_404_NOT_FOUND)

        if 'description' in request.data:
            vendor.store_description = request.data['description']
        if 'logo_url' in request.data:
            vendor.logo_url = request.data['logo_url']
        if 'cover_image_url' in request.data:
            vendor.banner_url = request.data['cover_image_url']
        vendor.save()

        store = vendor.stores.first()
        if store:
            if 'description' in request.data:
                store.description = request.data['description']
                store.short_description = str(request.data['description'])[:220]
            if 'logo_url' in request.data:
                store.logo_url = request.data['logo_url']
            if 'cover_image_url' in request.data:
                store.banner_url = request.data['cover_image_url']
            if 'is_online' in request.data:
                store.is_active = bool(request.data['is_online'])
            if 'phone' in request.data:
                store.contact_phone = request.data['phone']
            if 'area' in request.data:
                store.address = request.data['area']
            if 'notification_email' in request.data:
                raw_notif = str(request.data.get('notification_email') or '').strip()
                store.notification_email = raw_notif.lower() or None
            store.save()

        return Response({
            'success': True,
            'message': 'Store settings updated successfully.',
            'vendor': {
                'id': str(vendor.id),
                'name': vendor.business_name,
                'slug': vendor.slug,
                'description': vendor.store_description,
                'is_online': store.is_active if store else True,
                'rating': 4.8,
                'logo_url': getattr(vendor, 'logo_url', '') or '',
                'cover_image_url': getattr(vendor, 'banner_url', '') or '',
                'notification_email': (store.notification_email or '') if store else '',
            }
        })


class SellerAnalyticsView(APIView):
    """
    Dedicated vendor analytics endpoint calculating:
    - summary: total_revenue, total_orders, avg_order_value, pending_orders, completed_orders, total_products
    - monthly_trend: month-by-month sales, orders, net payout
    - top_products: best performing products by revenue & units
    - category_breakdown: category distribution
    """
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        if not vendor:
            return Response({
                'vendor_id': '',
                'period_months': 6,
                'summary': {'total_revenue': 0.0, 'total_orders': 0, 'avg_order_value': 0.0},
                'monthly_trend': [],
                'top_products': [],
                'category_breakdown': []
            })

        months = int(request.query_params.get('months', 6))
        
        # 1. Suborders query
        suborders = VendorSubOrder.objects.filter(vendor=vendor)
        valid_orders = suborders.exclude(status=OrderStatus.CANCELLED)

        # 2. Summary
        agg = valid_orders.aggregate(
            tot_rev=Sum('subtotal'),
            tot_cnt=Count('id'),
            avg_val=Avg('subtotal')
        )
        total_revenue = float(agg['tot_rev'] or 0.0)
        total_orders = agg['tot_cnt'] or 0
        avg_order_value = float(round(agg['avg_val'] or 0.0, 2))

        # 3. Monthly trend (last N months)
        now = timezone.now()
        monthly_trend = []
        for i in range(months - 1, -1, -1):
            m_date = (now.replace(day=1) - timedelta(days=i * 28)).replace(day=1)
            month_label = m_date.strftime('%b %Y')
            next_m = (m_date + timedelta(days=32)).replace(day=1)
            
            m_qs = valid_orders.filter(created_at__gte=m_date, created_at__lt=next_m)
            m_agg = m_qs.aggregate(
                rev=Sum('subtotal'),
                cnt=Count('id'),
                payout=Sum('vendor_net_amount')
            )
            monthly_trend.append({
                'month': month_label,
                'revenue': float(m_agg['rev'] or 0.0),
                'orders': m_agg['cnt'] or 0,
                'netPayout': float(m_agg['payout'] or 0.0)
            })

        # 4. Top products
        top_items = (
            OrderItem.objects.filter(sub_order__vendor=vendor)
            .values('product_name')
            .annotate(
                units=Sum('quantity'),
                revenue=Sum('total_price')
            )
            .order_by('-units')[:5]
        )
        top_products = [
            {
                'name': row['product_name'],
                'shortName': (row['product_name'][:18] + '...') if len(row['product_name']) > 18 else row['product_name'],
                'units': row['units'],
                'revenue': float(row['revenue'] or 0.0)
            }
            for row in top_items
        ]

        # 5. Category breakdown
        cat_items = (
            OrderItem.objects.filter(sub_order__vendor=vendor)
            .values('variant__product__category__name')
            .annotate(
                count=Count('id'),
                revenue=Sum('total_price')
            )
            .order_by('-revenue')[:6]
        )
        total_cat_rev = sum(float(r['revenue'] or 0.0) for r in cat_items) or 1.0
        category_breakdown = [
            {
                'name': row['variant__product__category__name'] or 'General',
                'category': row['variant__product__category__name'] or 'General',
                'count': row['count'],
                'units': row['count'],
                'revenue': float(row['revenue'] or 0.0),
                'sharePercent': round((float(row['revenue'] or 0.0) / total_cat_rev) * 100, 1)
            }
            for row in cat_items
        ]

        return Response({
            'vendor_id': str(vendor.id),
            'period_months': months,
            'summary': {
                'total_revenue': total_revenue,
                'total_orders': total_orders,
                'avg_order_value': avg_order_value,
            },
            'monthly_trend': monthly_trend,
            'top_products': top_products,
            'category_breakdown': category_breakdown,
            'success': True
        })


class SellerReviewsView(APIView):
    """Reviews received for products from this vendor."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        if not vendor:
            return Response({'count': 0, 'average_rating': 5.0, 'results': []})

        reviews = ProductReview.objects.filter(product__vendor=vendor).order_by('-created_at')
        avg_rating = reviews.aggregate(a=Avg('rating'))['a'] or 5.0
        results = [
            {
                'id': str(r.id),
                'product_name': r.product.name,
                'user_name': r.user.full_name if r.user else 'Customer',
                'rating': r.rating,
                'comment': r.comment,
                'created_at': r.created_at.isoformat()
            }
            for r in reviews[:50]
        ]
        return Response({
            'count': len(results),
            'average_rating': round(float(avg_rating), 1),
            'results': results
        })


class SellerInventoryMovementsView(APIView):
    """Inventory audit log for vendor products."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        if not vendor:
            return Response({'count': 0, 'results': []})

        movements = StockMovement.objects.filter(
            inventory_item__variant__product__vendor=vendor
        ).select_related('inventory_item__variant__product').order_by('-created_at')[:50]

        results = [
            {
                'id': str(m.id),
                'product_name': m.inventory_item.variant.product.name,
                'change_quantity': m.quantity,
                'movement_type': m.movement_type,
                'created_at': m.created_at.isoformat()
            }
            for m in movements
        ]
        return Response({
            'count': len(results),
            'results': results
        })
