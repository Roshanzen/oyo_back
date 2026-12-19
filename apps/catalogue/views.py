import uuid
from django.db import transaction
from django.db.models import Q, Prefetch, Count
from django.utils import timezone
from rest_framework import generics, status, filters
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.parsers import JSONParser, MultiPartParser, FormParser
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema, OpenApiParameter

from apps.common.permissions import IsVendor, IsSuperAdmin, IsOperationsAdmin, CanManageCategories
from apps.catalogue.models import (
    Category,
    Brand,
    Product,
    ProductVariant,
    ProductStatus,
    ProductModerationLog
)
from apps.catalogue.serializers import (
    CategoryTreeSerializer,
    CategoryCreateSerializer,
    BrandSerializer,
    ProductListSerializer,
    ProductDetailSerializer,
    ProductCreateUpdateSerializer,
    ProductModerationActionSerializer,
)

# -------------------------------------------------------------
# Public Catalogue Views
# -------------------------------------------------------------

class PublicCategoryListView(generics.ListCreateAPIView):
    """
    GET: List root categories with their active subcategories ordered by ordering ascending.
    POST: Create a new category or subcategory with auto-generated slug and instant persistence.
    """
    queryset = Category.objects.filter(
        is_active=True,
        parent__isnull=True
    ).prefetch_related(
        Prefetch(
            'subcategories',
            queryset=Category.objects.filter(is_active=True).order_by('ordering', 'name').prefetch_related(
                Prefetch(
                    'subcategories',
                    queryset=Category.objects.filter(is_active=True).order_by('ordering', 'name'),
                )
            )
        )
    ).order_by('ordering', 'name')
    permission_classes = [CanManageCategories]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    pagination_class = None

    def get_queryset(self):
        qs = Category.objects.filter(
            is_active=True,
            parent__isnull=True
        ).prefetch_related(
            Prefetch(
                'subcategories',
                queryset=Category.objects.filter(is_active=True).order_by('ordering', 'name').prefetch_related(
                    Prefetch(
                        'subcategories',
                        queryset=Category.objects.filter(is_active=True).order_by('ordering', 'name'),
                    )
                )
            )
        )
        group_param = (self.request.query_params.get('group') or '').strip().lower()
        edible_param = (self.request.query_params.get('is_edible') or '').strip().lower()
        if group_param == 'fresh_food' or edible_param == 'true':
            qs = qs.filter(Q(is_edible=True) | Q(category_group='fresh_food'))
        elif group_param == 'retail' or edible_param == 'false':
            qs = qs.filter(is_edible=False).exclude(category_group='fresh_food')
        return qs.order_by('-is_edible', 'ordering', 'name').distinct()

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return CategoryCreateSerializer
        return CategoryTreeSerializer

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        categories = list(queryset)

        # Batch compute dynamic product counts across FK + M2M categories without double-counting
        cat_map = {c.id: c.get_descendant_ids() for c in categories}
        all_cat_ids = set()
        for ids in cat_map.values():
            all_cat_ids.update(ids)

        prod_cat_pairs = (
            Product.objects.filter(
                Q(category_id__in=all_cat_ids) | Q(categories__id__in=all_cat_ids),
                is_deleted=False,
                status=ProductStatus.APPROVED,
                store__is_active=True,
            )
            .values_list('id', 'category_id', 'categories__id')
        )
        cat_prod_sets = {}
        for pid, primary_cid, extra_cid in prod_cat_pairs:
            if primary_cid in all_cat_ids:
                cat_prod_sets.setdefault(primary_cid, set()).add(pid)
            if extra_cid in all_cat_ids:
                cat_prod_sets.setdefault(extra_cid, set()).add(pid)

        def _count_for(ids):
            seen_pids = set()
            for cid in ids:
                seen_pids.update(cat_prod_sets.get(cid, ()))
            return len(seen_pids)

        for c in categories:
            c.product_count = _count_for(cat_map.get(c.id, []))
            c.item_count = c.product_count
            subcategories = getattr(c, '_prefetched_objects_cache', {}).get('subcategories', [])
            for sub in subcategories:
                grandchildren = getattr(sub, '_prefetched_objects_cache', {}).get('subcategories', [])
                sub_ids = [sub.id]
                for gc in grandchildren:
                    gc.product_count = len(cat_prod_sets.get(gc.id, ()))
                    gc.item_count = gc.product_count
                    sub_ids.append(gc.id)
                sub.product_count = _count_for(sub_ids)
                sub.item_count = sub.product_count

        serializer = self.get_serializer(categories, many=True, context={'request': request})
        return Response(serializer.data)

    @extend_schema(summary="List or Create Categories")
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        category = serializer.save()
        out_serializer = CategoryTreeSerializer(category, context={'request': request})
        return Response({
            'success': True,
            'message': f"Category '{category.name}' created successfully.",
            'category': out_serializer.data
        }, status=status.HTTP_201_CREATED)


class PublicCategoryDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Retrieve, update, or delete category details with active subcategories."""
    queryset = Category.objects.all().prefetch_related('subcategories')
    serializer_class = CategoryTreeSerializer
    lookup_field = 'slug'
    permission_classes = [CanManageCategories]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_serializer_class(self):
        if self.request.method in ['PUT', 'PATCH']:
            return CategoryCreateSerializer
        return CategoryTreeSerializer

    def get_object(self):
        lookup = self.kwargs.get(self.lookup_field) or self.kwargs.get('slug')
        from apps.common.utils import is_valid_uuid
        cat = Category.objects.filter(slug=lookup).first()
        if not cat and is_valid_uuid(lookup):
            cat = Category.objects.filter(id=lookup).first()
        if not cat:
            from rest_framework.exceptions import NotFound
            raise NotFound("Category not found.")
        return cat

    @extend_schema(summary="Retrieve Category Details")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(summary="Update Category Details")
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        category = serializer.save()
        out_serializer = CategoryTreeSerializer(category, context={'request': request})
        return Response({
            'success': True,
            'message': f"Category '{category.name}' updated successfully.",
            'category': out_serializer.data,
        }, status=status.HTTP_200_OK)

    @extend_schema(summary="Delete or Archive Category")
    def delete(self, request, *args, **kwargs):
        lookup = self.kwargs.get(self.lookup_field) or self.kwargs.get('slug')
        from apps.common.utils import is_valid_uuid
        cat = Category.objects.filter(slug=lookup).first()
        if not cat and is_valid_uuid(lookup):
            cat = Category.objects.filter(id=lookup).first()
        if not cat:
            soft_deleted = Category.all_objects.filter(slug=lookup).first()
            if not soft_deleted and is_valid_uuid(lookup):
                soft_deleted = Category.all_objects.filter(id=lookup).first()
            if soft_deleted:
                return Response({
                    'success': True,
                    'already_deleted': True,
                    'message': f"Category '{soft_deleted.name}' was already removed."
                }, status=status.HTTP_200_OK)
            from rest_framework.exceptions import NotFound
            raise NotFound("Category not found.")

        cat_name = cat.name
        suffix = f"-del-{uuid.uuid4().hex[:6]}"
        for sub in cat.subcategories.all():
            sub.is_active = False
            sub.slug = f"{sub.slug}{suffix}"[:180]
            sub.name = f"{sub.name}{suffix}"[:150]
            sub.save(update_fields=['is_active', 'slug', 'name'])
            sub.delete()
        cat.is_active = False
        cat.slug = f"{cat.slug}{suffix}"[:180]
        cat.name = f"{cat.name}{suffix}"[:150]
        cat.save(update_fields=['is_active', 'slug', 'name'])
        cat.delete()
        return Response({
            'success': True,
            'message': f"Category '{cat_name}' removed."
        }, status=status.HTTP_200_OK)


class PublicBrandListView(generics.ListAPIView):
    """List all active brands with live approved product counts."""
    serializer_class = BrandSerializer
    permission_classes = [AllowAny]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['name']
    ordering_fields = ['name', 'product_count']

    def get_queryset(self):
        return Brand.objects.filter(is_active=True).annotate(
            product_count=Count(
                'products',
                filter=Q(
                    products__is_deleted=False,
                    products__status=ProductStatus.APPROVED,
                    products__store__is_active=True,
                ),
            )
        ).order_by('-product_count', 'name')

    @extend_schema(summary="List Public Brands")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class PublicProductListView(generics.ListAPIView):
    """
    Search, filter, and paginate approved marketplace products.
    Supports filtering by category, brand, vendor, store, price range, and featured status.
    """
    serializer_class = ProductListSerializer
    permission_classes = [AllowAny]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    search_fields = ['name', 'short_description', 'description', 'base_sku', 'brand__name', 'category__name']
    ordering_fields = ['created_at', 'name', 'popularity', 'price_asc', 'price_desc', 'nearest']

    def get_queryset(self):
        qs = Product.objects.filter(
            status=ProductStatus.APPROVED,
            store__is_active=True,
            vendor__status='APPROVED'
        ).select_related('category', 'brand', 'vendor', 'store').prefetch_related(
            'categories', 'variants', 'variants__images', 'variants__inventory_records', 'images', 'customer_reviews'
        )

        # Filter parameters
        target_cat = None
        is_edible_filter = False
        category_slug = self.request.query_params.get('category')
        if category_slug:
            target_cat = Category.objects.filter(slug=category_slug, is_active=True).first()
            if target_cat:
                from apps.catalogue.models import is_edible_category
                is_edible_filter = bool(target_cat.is_edible or is_edible_category(target_cat))
                desc_ids = target_cat.get_descendant_ids()
                qs = qs.filter(Q(category_id__in=desc_ids) | Q(categories__id__in=desc_ids))
            else:
                qs = qs.none()

        group_param = (self.request.query_params.get('group') or '').strip().lower()
        if group_param == 'fresh_food':
            is_edible_filter = True
            qs = qs.filter(
                Q(category__is_edible=True)
                | Q(category__category_group='fresh_food')
                | Q(category__parent__is_edible=True)
                | Q(categories__is_edible=True)
                | Q(categories__category_group='fresh_food')
            )

        is_organic_param = (self.request.query_params.get('is_organic') or '').strip().lower()
        if is_organic_param == 'true':
            qs = qs.filter(is_organic=True)

        is_veg_param = (self.request.query_params.get('is_veg') or '').strip().lower()
        if is_veg_param == 'true':
            qs = qs.filter(is_veg=True)
        elif is_veg_param == 'false':
            qs = qs.filter(is_veg=False)

        same_day_param = (self.request.query_params.get('same_day') or '').strip().lower()
        if same_day_param == 'true':
            qs = qs.filter(
                Q(prep_or_harvest_note__gt='')
                | Q(category__is_edible=True)
                | Q(category__category_group='fresh_food')
                | Q(categories__is_edible=True)
                | Q(categories__category_group='fresh_food')
            )

        brand_slug = (self.request.query_params.get('brand') or '').strip()
        if brand_slug:
            qs = qs.filter(Q(brand__slug__iexact=brand_slug) | Q(brand__name__iexact=brand_slug))

        store_slug = self.request.query_params.get('store')
        if store_slug:
            from apps.common.utils import is_valid_uuid
            if is_valid_uuid(store_slug):
                qs = qs.filter(Q(store_id=store_slug) | Q(store__slug=store_slug))
            else:
                qs = qs.filter(store__slug=store_slug)

        vendor_slug = self.request.query_params.get('vendor')
        if vendor_slug:
            from apps.common.utils import is_valid_uuid
            if is_valid_uuid(vendor_slug):
                qs = qs.filter(Q(vendor_id=vendor_slug) | Q(vendor__slug=vendor_slug) | Q(store_id=vendor_slug))
            else:
                qs = qs.filter(Q(vendor__slug=vendor_slug) | Q(store__slug=vendor_slug) | Q(vendor__business_name__iexact=vendor_slug))

        is_featured = self.request.query_params.get('is_featured')
        if is_featured is not None:
            qs = qs.filter(is_featured=is_featured.lower() == 'true')

        from decimal import Decimal, InvalidOperation
        min_price = self.request.query_params.get('min_price')
        if min_price not in (None, ''):
            try:
                qs = qs.filter(variants__selling_price__gte=Decimal(str(min_price)), variants__is_active=True)
            except (InvalidOperation, TypeError, ValueError):
                pass

        max_price = self.request.query_params.get('max_price')
        if max_price not in (None, ''):
            try:
                qs = qs.filter(variants__selling_price__lte=Decimal(str(max_price)), variants__is_active=True)
            except (InvalidOperation, TypeError, ValueError):
                pass

        in_stock = self.request.query_params.get('in_stock')
        if in_stock and in_stock.lower() == 'true':
            from apps.inventory.models import InventoryItem
            from django.db.models import F
            in_stock_variants = InventoryItem.objects.filter(
                quantity_on_hand__gt=F('quantity_reserved')
            ).values_list('variant_id', flat=True)
            qs = qs.filter(variants__id__in=in_stock_variants, variants__is_active=True)

        has_discount = self.request.query_params.get('has_discount')
        if has_discount and has_discount.lower() == 'true':
            from django.db.models import F
            qs = qs.filter(variants__regular_price__gt=F('variants__selling_price'), variants__is_active=True)

        # Storefront target section filter (`?section=nearby|trending|new_arrivals|hot_deals`)
        section_param = (self.request.query_params.get('section') or '').strip().lower()
        if section_param:
            from apps.inventory.models import InventoryItem
            from django.db.models import F
            in_stock_vars = InventoryItem.objects.filter(
                quantity_on_hand__gt=F('quantity_reserved')
            ).values_list('variant_id', flat=True)
            qs = qs.filter(variants__id__in=in_stock_vars, variants__is_active=True)
            if section_param == 'nearby':
                qs = qs.filter(show_in_nearby=True)
            elif section_param == 'trending':
                qs = qs.filter(is_trending=True)
            elif section_param in {'new_arrivals', 'fresh_arrivals'}:
                qs = qs.filter(is_new_arrival=True)
            elif section_param in {'hot_deals', 'top_deals'}:
                qs = qs.filter(is_hot_deal=True)

        # ETA / Fresh-radius filtering when customer lat/lng provided
        from apps.common.distance import compute_road_distance_and_eta, order_queryset_by_coords, parse_request_coords
        cust_lat, cust_lng = parse_request_coords(self.request)
        under_eta_raw = (self.request.query_params.get('under_eta') or '').strip()
        if under_eta_raw and cust_lat is not None and cust_lng is not None:
            try:
                max_eta = int(under_eta_raw)
                eligible_ids = []
                for pid, s_lat, s_lng in qs.distinct().values_list('id', 'store__latitude', 'store__longitude'):
                    calc = compute_road_distance_and_eta(cust_lat, cust_lng, s_lat, s_lng)
                    if calc and calc['estimated_minutes'] <= max_eta:
                        eligible_ids.append(pid)
                qs = qs.filter(id__in=eligible_ids)
            except (TypeError, ValueError):
                pass

        ordering = (self.request.query_params.get('ordering') or '').strip()
        if ordering == 'price_asc':
            from django.db.models import DecimalField, OuterRef, Subquery
            min_price_sq = (
                ProductVariant.objects.filter(product_id=OuterRef('pk'), is_active=True)
                .order_by('selling_price')
                .values('selling_price')[:1]
            )
            qs = qs.annotate(
                sort_selling_price=Subquery(min_price_sq, output_field=DecimalField(max_digits=12, decimal_places=2))
            ).order_by('sort_selling_price', '-created_at')
        elif ordering == 'price_desc':
            from django.db.models import DecimalField, OuterRef, Subquery
            max_price_sq = (
                ProductVariant.objects.filter(product_id=OuterRef('pk'), is_active=True)
                .order_by('-selling_price')
                .values('selling_price')[:1]
            )
            qs = qs.annotate(
                sort_selling_price=Subquery(max_price_sq, output_field=DecimalField(max_digits=12, decimal_places=2))
            ).order_by('-sort_selling_price', '-created_at')
        elif ordering in {'name', '-name', 'created_at', '-created_at'}:
            qs = qs.order_by(ordering)
        elif ordering in {'popularity', '-popularity'} or (not ordering and section_param == 'trending'):
            from django.db.models import Count, IntegerField, OuterRef, Subquery, Value
            from django.db.models.functions import Coalesce
            from apps.orders.models import OrderItem

            order_count_sq = (
                OrderItem.objects.filter(variant__product_id=OuterRef('pk'))
                .values('variant__product_id')
                .annotate(cnt=Count('id'))
                .values('cnt')[:1]
            )
            qs = qs.annotate(
                order_count=Coalesce(
                    Subquery(order_count_sq, output_field=IntegerField()),
                    Value(0),
                )
            )
            direction = 'order_count' if ordering == '-popularity' else '-order_count'
            qs = qs.order_by(direction, '-created_at')
        elif section_param in {'hot_deals', 'top_deals'} and not ordering:
            from django.db.models import ExpressionWrapper, F, FloatField, OuterRef, Subquery
            from django.db.models.functions import NullIf
            disc_sq = (
                ProductVariant.objects.filter(product_id=OuterRef('pk'), is_active=True)
                .annotate(
                    disc_pct=ExpressionWrapper(
                        (F('regular_price') - F('selling_price')) * 100.0 / NullIf(F('regular_price'), 0),
                        output_field=FloatField(),
                    )
                )
                .order_by('-disc_pct')
                .values('disc_pct')[:1]
            )
            qs = qs.annotate(
                max_disc_pct=Subquery(disc_sq, output_field=FloatField())
            ).order_by('-max_disc_pct', '-created_at')
        elif ordering == 'nearest' or (not ordering and (section_param == 'nearby' or is_edible_filter)):
            distinct_qs = qs.distinct()
            if cust_lat is not None and cust_lng is not None:
                coord_rows = [
                    (pid, s_lat if s_lat is not None else v_lat, s_lng if s_lng is not None else v_lng)
                    for pid, s_lat, s_lng, v_lat, v_lng in distinct_qs.values_list(
                        'id', 'store__latitude', 'store__longitude', 'vendor__stores__latitude', 'vendor__stores__longitude'
                    )
                ]
                return order_queryset_by_coords(distinct_qs, coord_rows, cust_lat, cust_lng)
            return distinct_qs.order_by('-created_at')
        else:
            qs = qs.order_by('-created_at')

        return qs.distinct()

    @extend_schema(
        summary="Search & Filter Public Products",
        parameters=[
            OpenApiParameter('category', str, description="Filter by Category Slug"),
            OpenApiParameter('brand', str, description="Filter by Brand Slug"),
            OpenApiParameter('store', str, description="Filter by Store Slug"),
            OpenApiParameter('is_featured', bool, description="Filter featured items"),
            OpenApiParameter('min_price', float, description="Minimum price filter"),
            OpenApiParameter('max_price', float, description="Maximum price filter"),
        ]
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class PublicProductDetailView(generics.RetrieveAPIView):
    """Retrieve full product details for approved items by UUID or slug."""
    serializer_class = ProductDetailSerializer
    lookup_field = 'slug'
    permission_classes = [AllowAny]

    def get_queryset(self):
        return Product.objects.filter(
            status=ProductStatus.APPROVED,
            store__is_active=True
        ).select_related('category', 'brand', 'vendor', 'store').prefetch_related(
            'variants', 'variants__images', 'variants__inventory_records', 'images', 'frames_360', 'categories'
        )

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['include_recommendations'] = True
        return ctx

    def get_object(self):
        lookup = self.kwargs.get(self.lookup_field)
        qs = self.get_queryset()
        obj = None
        try:
            import uuid
            uuid.UUID(str(lookup))
            obj = qs.filter(id=lookup).first()
        except (ValueError, AttributeError):
            pass
        if not obj:
            obj = qs.filter(slug=lookup).first()
        if not obj:
            from django.http import Http404
            raise Http404("No product found matching the given identifier.")
        self.check_object_permissions(self.request, obj)
        return obj

    @extend_schema(summary="Retrieve Product Details")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class ProductAutocompleteView(APIView):
    """Search autocomplete for navbar dropdown returning matching products and categories."""
    permission_classes = [AllowAny]

    @extend_schema(summary="Product Search Autocomplete Suggestions")
    def get(self, request):
        q = request.query_params.get('q', '').strip()
        if not q:
            return Response({'suggestions': [], 'categories': []})

        products = Product.objects.filter(
            status=ProductStatus.APPROVED,
            store__is_active=True,
            name__icontains=q
        ).select_related('category').prefetch_related('variants', 'images')[:8]

        suggestions = []
        for p in products:
            active_vars = [v for v in p.variants.all() if v.is_active]
            variant = active_vars[0] if active_vars else None
            imgs = list(p.images.all())
            img = next((i for i in imgs if i.is_primary), None) or (imgs[0] if imgs else None)
            img_url = (img.image_url if getattr(img, 'image_url', None) else (img.image.url if getattr(img, 'image', None) else '')) if img else ''
            suggestions.append({
                'id': str(p.id),
                'name': p.name,
                'category': p.category.name if p.category else 'General',
                'price': float(variant.selling_price) if variant else 0.0,
                'image_url': img_url,
                'unit': getattr(p, 'unit', 'piece') or 'piece'
            })

        categories = Category.objects.filter(
            is_active=True,
            name__icontains=q
        )[:5]
        categories_found = [{'id': str(c.id), 'name': c.name, 'slug': c.slug} for c in categories]

        return Response({
            'suggestions': suggestions,
            'categories': categories_found
        })


class SimilarProductsView(generics.ListAPIView):
    """Return similar products based on the requested product's category."""
    permission_classes = [AllowAny]
    serializer_class = ProductListSerializer

    def get_queryset(self):
        lookup = self.kwargs.get('pk') or self.kwargs.get('slug') or self.kwargs.get('id')
        base_product = None
        try:
            import uuid
            uuid.UUID(str(lookup))
            base_product = Product.objects.filter(id=lookup).first()
        except (ValueError, AttributeError):
            pass
        if not base_product:
            base_product = Product.objects.filter(slug=lookup).first()

        qs = Product.objects.filter(status=ProductStatus.APPROVED, store__is_active=True, is_deleted=False)
        if base_product and base_product.category_id:
            cat_ids = list({base_product.category_id, *[c.id for c in base_product.categories.all()]})
            qs = qs.filter(Q(category_id__in=cat_ids) | Q(categories__id__in=cat_ids)).exclude(id=base_product.id)

        return qs.select_related('category', 'brand', 'vendor', 'store').prefetch_related(
            'categories', 'variants', 'variants__images', 'variants__inventory_records', 'images'
        ).distinct()[:12]


class ProductCompareStoresView(APIView):
    """
    Compare identical or equivalent products carried across active approved partner stores.
    Computes live price, stock availability, distancekm/ETA when lat/lng provided,
    and flags is_best_price and is_nearest_store.
    """
    permission_classes = [AllowAny]

    @extend_schema(summary="Compare Product Across Vendor Stores")
    def get(self, request, slug):
        qs = Product.objects.filter(
            status=ProductStatus.APPROVED,
            store__is_active=True,
            vendor__status='APPROVED',
            is_deleted=False,
        ).select_related('category', 'brand', 'vendor', 'store').prefetch_related(
            'variants', 'variants__inventory_records', 'images'
        )

        target = None
        try:
            uuid.UUID(str(slug))
            target = qs.filter(id=slug).first()
        except (ValueError, AttributeError):
            pass
        if not target:
            target = qs.filter(slug=slug).first()
        if not target:
            return Response({'success': False, 'message': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)

        group_key = (getattr(target, 'catalog_group_key', '') or '').strip()
        if group_key:
            match_q = Q(catalog_group_key=group_key) | Q(id=target.id)
        else:
            match_q = Q(name__iexact=(target.name or '').strip())
            if target.brand_id:
                match_q &= Q(brand_id=target.brand_id)
            match_q |= Q(id=target.id)

        candidates = list(qs.filter(match_q).distinct())
        if not candidates:
            candidates = [target]

        from apps.common.distance import compute_road_distance_and_eta, parse_request_coords
        from apps.inventory.models import InventoryItem
        from django.db.models import Sum, F

        cust_lat, cust_lng = parse_request_coords(request)

        offers = []
        for p in candidates:
            active_vars = [v for v in p.variants.all() if v.is_active]
            default_v = next((v for v in active_vars if v.is_default), active_vars[0] if active_vars else None)
            price = float(default_v.selling_price) if default_v and default_v.selling_price else 0.0
            original_price = float(default_v.regular_price) if default_v and default_v.regular_price else price

            stock_val = InventoryItem.objects.filter(
                variant__product=p
            ).aggregate(avail=Sum(F('quantity_on_hand') - F('quantity_reserved')))['avail']
            stock_qty = max(0, int(stock_val or 0))
            in_stock = bool(stock_qty > 0 and default_v is not None)

            st = p.store
            vp = p.vendor
            st_lat = float(st.latitude) if (st and st.latitude is not None) else (float(vp.latitude) if getattr(vp, 'latitude', None) is not None else None)
            st_lng = float(st.longitude) if (st and st.longitude is not None) else (float(vp.longitude) if getattr(vp, 'longitude', None) is not None else None)

            dist_info = compute_road_distance_and_eta(cust_lat, cust_lng, st_lat, st_lng)
            distance_km = dist_info['distance_km'] if dist_info else None
            estimated_minutes = dist_info['estimated_minutes'] if dist_info else None
            delivery_time = dist_info['delivery_time'] if dist_info else None

            offers.append({
                'product_id': str(p.id),
                'product_slug': p.slug,
                'product_name': p.name,
                'store_id': str(st.id) if st else '',
                'store_name': (st.store_name or st.name) if st else (vp.business_name if vp else 'Local Store'),
                'store_slug': st.slug if st else '',
                'store_address': (st.address or st.area_ward or '') if st else '',
                'store_latitude': st_lat,
                'store_longitude': st_lng,
                'vendor_name': vp.business_name if vp else '',
                'vendor_slug': vp.slug if vp else '',
                'default_variant_id': str(default_v.id) if default_v else None,
                'price': price,
                'original_price': original_price,
                'discount_percentage': float(default_v.discount_percentage) if default_v else 0.0,
                'stock_quantity': stock_qty,
                'in_stock': in_stock,
                'distance_km': distance_km,
                'estimated_minutes': estimated_minutes,
                'delivery_time': delivery_time,
                'is_current_product': str(p.id) == str(target.id),
                'is_best_price': False,
                'is_nearest_store': False,
            })

        in_stock_offers = [o for o in offers if o['in_stock'] and o['price'] > 0]
        price_pool = in_stock_offers or [o for o in offers if o['price'] > 0]
        if price_pool:
            min_price = min(o['price'] for o in price_pool)
            for o in offers:
                if o['price'] == min_price and o in price_pool:
                    o['is_best_price'] = True

        dist_pool = [o for o in (in_stock_offers or offers) if o['distance_km'] is not None]
        if dist_pool:
            min_dist = min(o['distance_km'] for o in dist_pool)
            for o in offers:
                if o['distance_km'] == min_dist and o in dist_pool:
                    o['is_nearest_store'] = True

        offers.sort(key=lambda o: (0 if o['in_stock'] else 1, o['price'], o['distance_km'] if o['distance_km'] is not None else 9999))

        return Response({
            'product_id': str(target.id),
            'product_slug': target.slug,
            'count': len(offers),
            'offers': offers,
        }, status=status.HTTP_200_OK)


class ProductReviewsCombinedView(APIView):
    """Fetch reviews for a product or submit a new review."""
    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated()]
        return [AllowAny()]

    def get(self, request, product_id):
        from apps.reviews.models import ProductReview
        from apps.reviews.serializers import ProductReviewSerializer
        from django.db.models import Avg

        reviews = ProductReview.objects.filter(
            Q(product__id=product_id) | Q(product__slug=product_id),
            is_approved=True
        ).select_related('user').order_by('-created_at')

        avg = reviews.aggregate(a=Avg('rating'))['a'] or 5.0
        serializer = ProductReviewSerializer(reviews, many=True)
        return Response({
            'count': len(serializer.data),
            'average_rating': round(float(avg), 1),
            'results': serializer.data
        })

    def post(self, request, product_id):
        from apps.reviews.models import ProductReview
        from apps.reviews.serializers import CreateReviewSerializer, ProductReviewSerializer
        from apps.common.utils import is_valid_uuid
        product = Product.objects.filter(id=product_id).first() if is_valid_uuid(product_id) else Product.objects.filter(slug=product_id).first()
        if not product:
            return Response({'success': False, 'message': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = CreateReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = request.user
        review, _ = ProductReview.objects.update_or_create(
            user=user,
            product=product,
            defaults={
                'rating': serializer.validated_data['rating'],
                'comment': serializer.validated_data['comment'],
                'title': serializer.validated_data.get('title', ''),
                'is_approved': True
            }
        )
        return Response({
            'success': True,
            'review': ProductReviewSerializer(review).data
        }, status=status.HTTP_201_CREATED)


# -------------------------------------------------------------
# Vendor Product Management Views
# -------------------------------------------------------------

class VendorProductListCreateView(generics.ListCreateAPIView):
    """List own products or create a new draft product."""
    permission_classes = [IsVendor]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['name', 'base_sku']
    ordering_fields = ['created_at', 'name', 'status']

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return ProductCreateUpdateSerializer
        return ProductListSerializer

    def get_queryset(self):
        user = self.request.user
        if hasattr(user, 'vendor_profile'):
            qs = Product.objects.filter(vendor=user.vendor_profile).select_related(
                'category', 'brand', 'vendor', 'store'
            ).prefetch_related('variants', 'images')

            status_param = self.request.query_params.get('status')
            if status_param:
                qs = qs.filter(status=status_param.upper())
            return qs
        return Product.objects.none()

    @extend_schema(summary="List Vendor's Products")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(summary="Create Draft Product (Vendor)")
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


class VendorProductDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Retrieve, update, or soft-delete vendor's product."""
    permission_classes = [IsVendor]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    lookup_field = 'id'

    def get_serializer_class(self):
        if self.request.method in ['PUT', 'PATCH']:
            return ProductCreateUpdateSerializer
        return ProductDetailSerializer

    def get_queryset(self):
        user = self.request.user
        if hasattr(user, 'vendor_profile'):
            return Product.objects.filter(vendor=user.vendor_profile).select_related(
                'category', 'brand', 'vendor', 'store'
            ).prefetch_related('variants', 'images')
        return Product.objects.none()

    @extend_schema(summary="Retrieve Vendor Product Details")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @extend_schema(summary="Update Vendor Product")
    def patch(self, request, *args, **kwargs):
        return super().patch(request, *args, **kwargs)

    @extend_schema(summary="Delete Product")
    def delete(self, request, *args, **kwargs):
        return super().delete(request, *args, **kwargs)


class VendorProductSubmitView(APIView):
    """Submit a draft or rejected product for administrator review."""
    permission_classes = [IsVendor]

    @extend_schema(
        summary="Submit Product for Moderation",
        description="Transition product status from DRAFT or REJECTED to SUBMITTED for admin approval.",
        request=None,
        responses={200: dict}
    )
    def post(self, request, id):
        user = request.user
        if not hasattr(user, 'vendor_profile'):
            return Response({'success': False, 'error': {'code': 'FORBIDDEN', 'message': 'Vendor profile required.'}}, status=status.HTTP_403_FORBIDDEN)

        try:
            product = Product.objects.get(id=id, vendor=user.vendor_profile)
        except Product.DoesNotExist:
            return Response({'success': False, 'error': {'code': 'NOT_FOUND', 'message': 'Product not found.'}}, status=status.HTTP_404_NOT_FOUND)

        if product.status not in [ProductStatus.DRAFT, ProductStatus.REJECTED]:
            return Response({
                'success': False,
                'error': {
                    'code': 'INVALID_STATUS',
                    'message': f'Cannot submit product currently in {product.status} state.'
                }
            }, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            prev_status = product.status
            product.status = ProductStatus.SUBMITTED
            product.rejection_reason = ''
            product.save(update_fields=['status', 'rejection_reason', 'updated_at'])

            ProductModerationLog.objects.create(
                product=product,
                action='SUBMIT',
                previous_status=prev_status,
                new_status=ProductStatus.SUBMITTED,
                reason='Submitted by vendor for review',
                action_by=user
            )

        return Response({
            'success': True,
            'message': 'Product submitted successfully for administrator moderation.',
            'data': {'product_id': str(product.id), 'status': product.status}
        })


# -------------------------------------------------------------
# Admin Moderation Views
# -------------------------------------------------------------

class AdminProductModerationListView(generics.ListAPIView):
    """List products pending administrator approval (SUBMITTED)."""
    permission_classes = [IsOperationsAdmin | IsSuperAdmin]
    serializer_class = ProductListSerializer

    def get_queryset(self):
        return Product.objects.filter(status=ProductStatus.SUBMITTED).select_related(
            'category', 'brand', 'vendor', 'store'
        ).prefetch_related('variants', 'images')

    @extend_schema(summary="List Pending Products for Moderation (Admin)")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class AdminProductModerateView(APIView):
    """Approve, Reject, or Suspend a product."""
    permission_classes = [IsOperationsAdmin | IsSuperAdmin]

    @extend_schema(
        summary="Moderate Product (Approve / Reject / Suspend)",
        request=ProductModerationActionSerializer,
        responses={200: dict}
    )
    def post(self, request, id):
        serializer = ProductModerationActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            product = Product.objects.get(id=id)
        except Product.DoesNotExist:
            return Response({'success': False, 'error': {'code': 'NOT_FOUND', 'message': 'Product not found.'}}, status=status.HTTP_404_NOT_FOUND)

        action = serializer.validated_data['action']
        reason = serializer.validated_data.get('reason', '')
        prev_status = product.status

        target_status_map = {
            'APPROVE': ProductStatus.APPROVED,
            'REJECT': ProductStatus.REJECTED,
            'SUSPEND': ProductStatus.SUSPENDED,
        }
        new_status = target_status_map[action]

        with transaction.atomic():
            product.status = new_status
            if action == 'REJECT':
                product.rejection_reason = reason
            elif action == 'APPROVE':
                product.rejection_reason = ''
            product.moderated_by = request.user
            product.moderated_at = timezone.now()
            product.save(update_fields=['status', 'rejection_reason', 'moderated_by', 'moderated_at', 'updated_at'])

            ProductModerationLog.objects.create(
                product=product,
                action=action,
                previous_status=prev_status,
                new_status=new_status,
                reason=reason,
                action_by=request.user
            )

        return Response({
            'success': True,
            'message': f"Product {product.name} successfully updated to {new_status}.",
            'data': {
                'product_id': str(product.id),
                'status': product.status,
                'rejection_reason': product.rejection_reason
            }
        })
