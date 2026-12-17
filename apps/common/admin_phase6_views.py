from datetime import timedelta
from decimal import Decimal
import uuid
from django.db import transaction
from django.db.models import Sum, Count, Q
from django.http import HttpResponse
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import status
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User, UserRole
from apps.audit.models import AuditAction, AuditLog
from apps.catalogue.bulk_io import (
    build_bulk_template_bytes,
    export_vendor_products_bytes,
    import_vendor_products_file,
)
from apps.catalogue.models import Brand, Category, Product, ProductImage, ProductStatus, ProductVariant
from apps.common.admin_views import _serialize_admin_product, _user_display_name
from apps.common.permissions import IsPlatformAdmin
from apps.common.utils import is_valid_uuid
from apps.inventory.models import InventoryItem
from apps.orders.models import Order, OrderItem, OrderStatus, VendorSubOrder
from apps.refunds.models import Refund
from apps.reviews.models import ProductReview
from apps.stores.models import Store
from apps.subscriptions.models import BillingInterval, SubscriptionPlan, SubscriptionStatus, TenantSubscription
from apps.vendors.models import VendorProfile, VendorStatus
from apps.warehouse.models import Warehouse


class AdminOrderDetailConsoleView(APIView):
    """GET/PATCH /api/v1/admin/orders/<pk>/ — Inspect full order or update status."""
    permission_classes = [IsPlatformAdmin]

    def _get_order(self, pk):
        qs = Order.objects.select_related('customer').prefetch_related(
            'suborders__vendor',
            'suborders__store',
            'suborders__items__variant__product__images',
            'payments',
            'refunds',
        )
        if is_valid_uuid(pk):
            return qs.filter(id=pk).first()
        return qs.filter(order_number=pk).first()

    def get(self, request, pk):
        order = self._get_order(pk)
        if not order:
            return Response({'success': False, 'message': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)

        snap = order.shipping_address_snapshot or {}
        suborders_data = []
        for sub in order.suborders.all():
            items_data = []
            for item in sub.items.all():
                img_url = item.image_url or ''
                if not img_url and getattr(item.variant, 'product', None):
                    first_img = item.variant.product.images.first()
                    if first_img:
                        img_url = first_img.image_url
                items_data.append({
                    'id': str(item.id),
                    'product_name': item.product_name,
                    'variant_sku': item.variant_sku,
                    'quantity': item.quantity,
                    'unit_price': float(item.unit_price or 0),
                    'total_price': float(item.total_price or 0),
                    'image_url': img_url,
                })
            suborders_data.append({
                'id': str(sub.id),
                'sub_order_number': sub.sub_order_number,
                'vendor_name': sub.vendor.business_name if sub.vendor else 'Vendor',
                'store_name': sub.store.name if sub.store else sub.store_name_snapshot,
                'status': sub.status,
                'subtotal': float(sub.subtotal or 0),
                'commission_rate': float(sub.commission_rate or 0),
                'commission_amount': float(sub.commission_amount or 0),
                'vendor_net_amount': float(sub.vendor_net_amount or 0),
                'items': items_data,
            })

        return Response({
            'success': True,
            'order': {
                'id': str(order.id),
                'order_number': order.order_number,
                'status': order.status,
                'payment_method': order.payment_method,
                'payment_status': order.payment_status,
                'subtotal': float(order.subtotal or 0),
                'delivery_fee': float(order.delivery_total or 0),
                'discount_total': float(order.discount_total or 0),
                'grand_total': float(order.grand_total or 0),
                'delivery_option': getattr(order, 'delivery_option', 'EXPRESS_12_MINS'),
                'scheduled_date': order.scheduled_date.isoformat() if getattr(order, 'scheduled_date', None) else None,
                'scheduled_time_slot': getattr(order, 'scheduled_time_slot', ''),
                'delivery_phone': getattr(order, 'delivery_phone', '') or snap.get('recipient_phone', ''),
                'alternate_phone': getattr(order, 'alternate_phone', ''),
                'customer_notes': order.customer_notes,
                'shipping_address': snap,
                'customer': {
                    'id': str(order.customer_id) if order.customer_id else None,
                    'full_name': _user_display_name(order.customer, snap.get('recipient_name', 'Customer')),
                    'email': order.customer.email if order.customer else '',
                    'phone': order.customer.phone_number if order.customer else snap.get('recipient_phone', ''),
                },
                'suborders': suborders_data,
                'payments': [
                    {
                        'id': str(p.id),
                        'provider': p.provider,
                        'status': p.status,
                        'amount': float(p.amount or 0),
                        'reference': p.transaction_reference,
                    }
                    for p in order.payments.all()
                ],
                'refunds': [
                    {
                        'id': str(r.id),
                        'refund_number': r.refund_number,
                        'amount': float(r.amount or 0),
                        'status': r.status,
                        'reason': r.reason,
                    }
                    for r in order.refunds.all()
                ],
                'created_at': order.created_at.isoformat() if order.created_at else None,
            },
        })

    def patch(self, request, pk):
        order = self._get_order(pk)
        if not order:
            return Response({'success': False, 'message': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        data = request.data or {}
        if data.get('status'):
            new_st = str(data['status']).strip().upper()
            if new_st in OrderStatus.values:
                order.status = new_st
                order.suborders.update(status=new_st)
        if data.get('payment_status'):
            order.payment_status = str(data['payment_status']).strip().upper()
        order.save()
        return self.get(request, str(order.id))


class AdminProductDetailConsoleView(APIView):
    """GET/PATCH/DELETE /api/v1/admin/products/<pk>/ — Edit or delete any catalog product."""
    permission_classes = [IsPlatformAdmin]

    def _get_product(self, pk):
        if not is_valid_uuid(pk):
            return None
        return (
            Product.all_objects.filter(id=pk, is_deleted=False)
            .select_related('category', 'vendor', 'store', 'brand')
            .prefetch_related('variants__inventory_records', 'images')
            .first()
        )

    def get(self, request, pk):
        prod = self._get_product(pk)
        if not prod:
            return Response({'success': False, 'message': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'success': True, 'product': _serialize_admin_product(prod)})

    def patch(self, request, pk):
        prod = self._get_product(pk)
        if not prod:
            return Response({'success': False, 'message': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)
        data = request.data or {}

        with transaction.atomic():
            if 'name' in data and str(data['name']).strip():
                prod.name = str(data['name']).strip()[:255]
            if 'unit' in data:
                prod.unit = str(data['unit'] or '')[:50]
            if 'origin' in data:
                prod.origin = str(data['origin'] or '')[:150]
            if 'description' in data:
                prod.description = str(data['description'] or '')
            if 'base_sku' in data and str(data['base_sku']).strip():
                prod.base_sku = str(data['base_sku']).strip()[:100]
            if 'is_featured' in data:
                prod.is_featured = bool(data['is_featured'])
            if 'is_best_selling' in data:
                prod.is_best_selling = bool(data['is_best_selling'])
            if 'is_new_arrival' in data:
                prod.is_new_arrival = bool(data['is_new_arrival'])
            if 'status' in data:
                st = str(data['status']).strip().upper()
                if st in ProductStatus.values:
                    prod.status = st
            if 'category_slug' in data and str(data['category_slug']).strip():
                cat = Category.objects.filter(slug=str(data['category_slug']).strip(), is_deleted=False).first()
                if cat:
                    prod.category = cat
            if 'brand' in data:
                bname = str(data['brand'] or '').strip()
                if bname:
                    bobj, _ = Brand.objects.get_or_create(
                        slug=slugify(bname) or f"brand-{uuid.uuid4().hex[:6]}",
                        defaults={'name': bname},
                    )
                    prod.brand = bobj
                else:
                    prod.brand = None
            prod.save()

            var = prod.variants.filter(is_active=True).first() or prod.variants.first()
            if var:
                if 'price' in data or 'selling_price' in data:
                    try:
                        var.selling_price = Decimal(str(data.get('price') if 'price' in data else data.get('selling_price')))
                    except Exception:
                        pass
                if 'original_price' in data or 'regular_price' in data:
                    try:
                        var.regular_price = Decimal(str(data.get('original_price') if 'original_price' in data else data.get('regular_price')))
                    except Exception:
                        pass
                if 'cost_price' in data:
                    try:
                        var.cost_price = Decimal(str(data['cost_price']))
                    except Exception:
                        pass
                var.save()

                if 'stock' in data or 'stock_count' in data:
                    qty = max(0, int(data.get('stock') if 'stock' in data else data.get('stock_count') or 0))
                    inv = var.inventory_records.first()
                    if inv:
                        inv.quantity_on_hand = qty
                        inv.save(update_fields=['quantity_on_hand', 'updated_at'])
                    else:
                        wh = Warehouse.objects.filter(vendor=prod.vendor).first() or Warehouse.objects.first()
                        if wh:
                            InventoryItem.objects.create(variant=var, warehouse=wh, quantity_on_hand=qty, reorder_threshold=5)

            if data.get('image_url'):
                img_url = str(data['image_url']).strip()
                primary = prod.images.filter(is_primary=True).first()
                if primary:
                    primary.image_url = img_url
                    primary.save(update_fields=['image_url', 'updated_at'])
                else:
                    ProductImage.objects.create(product=prod, image_url=img_url, is_primary=True, sort_order=0)

        prod = self._get_product(pk)
        return Response({'success': True, 'product': _serialize_admin_product(prod)})

    def delete(self, request, pk):
        prod = self._get_product(pk)
        if not prod:
            return Response({'success': False, 'message': 'Product not found.'}, status=status.HTTP_404_NOT_FOUND)
        prod.is_deleted = True
        prod.status = ProductStatus.SUSPENDED
        prod.save(update_fields=['is_deleted', 'status', 'updated_at'])
        return Response({'success': True, 'message': 'Product removed from catalog.'})


class AdminProductBulkConsoleView(APIView):
    """Admin bulk template, import, and export across stores (CSV/XLSX)."""
    permission_classes = [IsPlatformAdmin]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def perform_content_negotiation(self, request, force=False):
        renderer = self.get_renderers()[0]
        return (renderer, renderer.media_type)

    def get(self, request, action):
        fmt = request.query_params.get('file_format') or request.query_params.get('format') or 'csv'
        if action == 'template':
            data, ctype, fname = build_bulk_template_bytes(fmt)
            resp = HttpResponse(data, content_type=ctype)
            resp['Content-Disposition'] = f'attachment; filename="{fname}"'
            return resp
        if action == 'export':
            vendor_id = (request.query_params.get('vendor_id') or '').strip()
            vendor = VendorProfile.objects.filter(id=vendor_id).first() if (vendor_id and is_valid_uuid(vendor_id)) else VendorProfile.objects.first()
            if not vendor:
                data, ctype, fname = build_bulk_template_bytes(fmt)
            else:
                data, ctype, fname = export_vendor_products_bytes(vendor, fmt)
            resp = HttpResponse(data, content_type=ctype)
            resp['Content-Disposition'] = f'attachment; filename="{fname}"'
            return resp
        return Response({'success': False, 'message': 'Unknown bulk action.'}, status=status.HTTP_404_NOT_FOUND)

    def post(self, request, action):
        if action != 'import':
            return Response({'success': False, 'message': 'Unknown bulk action.'}, status=status.HTTP_404_NOT_FOUND)
        upload = request.FILES.get('file')
        if not upload:
            return Response({'success': False, 'message': 'CSV or XLSX file is required.'}, status=status.HTTP_400_BAD_REQUEST)
        vendor_id = str(request.data.get('vendor_id') or '').strip()
        vendor = VendorProfile.objects.filter(id=vendor_id).first() if (vendor_id and is_valid_uuid(vendor_id)) else VendorProfile.objects.first()
        if not vendor:
            return Response({'success': False, 'message': 'No target vendor found.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            summary = import_vendor_products_file(vendor, upload, default_status=ProductStatus.APPROVED)
        except ValueError as exc:
            return Response({'success': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'success': True, **summary}, status=status.HTTP_201_CREATED if summary['created'] > 0 else status.HTTP_400_BAD_REQUEST)


class AdminSellerSummaryConsoleView(APIView):
    """
    GET/PATCH /api/v1/admin/sellers/<uuid:pk>/summary/
    Full vendor governance dossier: KYC documents, sales & profitability, subscription plans, order history.
    """
    permission_classes = [IsPlatformAdmin]

    def get(self, request, pk):
        if not is_valid_uuid(pk):
            return Response({'success': False, 'message': 'Invalid seller id.'}, status=status.HTTP_404_NOT_FOUND)
        vendor = VendorProfile.objects.select_related('user').prefetch_related('stores', 'documents', 'user__seller_applications').filter(id=pk).first()
        if not vendor:
            return Response({'success': False, 'message': 'Seller not found.'}, status=status.HTTP_404_NOT_FOUND)

        suborders = VendorSubOrder.objects.filter(vendor=vendor).exclude(status=OrderStatus.CANCELLED)
        gross_sales = suborders.aggregate(s=Sum('subtotal'))['s'] or Decimal('0.00')
        total_commission = suborders.aggregate(c=Sum('commission_amount'))['c'] or Decimal('0.00')
        vendor_net = suborders.aggregate(n=Sum('vendor_net_amount'))['n'] or Decimal('0.00')
        order_count = suborders.count()

        cogs_est = Decimal('0.00')
        for qty, cost in OrderItem.objects.filter(sub_order__in=suborders).values_list('quantity', 'variant__cost_price'):
            cogs_est += Decimal(str(qty or 0)) * Decimal(str(cost or 0))

        sub = TenantSubscription.objects.select_related('plan').filter(vendor=vendor).first()
        plans = list(SubscriptionPlan.objects.filter(is_active=True).order_by('price_monthly'))

        docs = [
            {
                'id': str(d.id),
                'document_type': d.document_type,
                'document_number': d.document_number,
                'file_url': d.file_url,
                'is_verified': d.is_verified,
            }
            for d in vendor.documents.all()
        ]
        # Include any uploaded documents from seller application too
        app = vendor.user.seller_applications.order_by('-created_at').first() if vendor.user else None
        if app and getattr(app, 'citizenship_document_url', ''):
            docs.append({'id': 'app-doc-1', 'document_type': 'KYC Document', 'document_number': app.pan_vat_number or '', 'file_url': app.citizenship_document_url, 'is_verified': vendor.status == VendorStatus.APPROVED})

        return Response({
            'success': True,
            'vendor': {
                'id': str(vendor.id),
                'business_name': vendor.business_name,
                'slug': vendor.slug,
                'status': vendor.status,
                'owner_name': _user_display_name(vendor.user, 'Merchant'),
                'email': vendor.user.email if vendor.user else '',
                'phone': vendor.user.phone_number if vendor.user else '',
                'pan_vat_number': vendor.pan_vat_number,
                'commission_rate_override': float(vendor.commission_rate_override) if vendor.commission_rate_override is not None else None,
                'bank_name': vendor.bank_name,
                'bank_account_number': vendor.bank_account_number,
            },
            'profitability': {
                'order_count': order_count,
                'gross_sales': float(gross_sales),
                'platform_commission': float(total_commission),
                'vendor_net_payout': float(vendor_net),
                'estimated_cogs': float(cogs_est),
                'estimated_vendor_profit': float(vendor_net - cogs_est),
            },
            'subscription': {
                'plan_id': str(sub.plan_id),
                'plan_name': sub.plan.name,
                'tier': sub.plan.tier,
                'status': sub.status,
                'billing_interval': sub.billing_interval,
            } if sub else None,
            'available_plans': [
                {'id': str(p.id), 'name': p.name, 'tier': p.tier, 'price_monthly': float(p.price_monthly)}
                for p in plans
            ],
            'documents': docs,
            'recent_orders': [
                {
                    'sub_order_number': so.sub_order_number,
                    'status': so.status,
                    'subtotal': float(so.subtotal or 0),
                    'commission_amount': float(so.commission_amount or 0),
                    'net': float(so.vendor_net_amount or 0),
                    'created_at': so.created_at.isoformat() if so.created_at else None,
                }
                for so in suborders.order_by('-created_at')[:15]
            ],
        })

    def patch(self, request, pk):
        if not is_valid_uuid(pk):
            return Response({'success': False, 'message': 'Invalid seller id.'}, status=status.HTTP_404_NOT_FOUND)
        vendor = VendorProfile.objects.filter(id=pk).first()
        if not vendor:
            return Response({'success': False, 'message': 'Seller not found.'}, status=status.HTTP_404_NOT_FOUND)

        data = request.data or {}
        if 'plan_id' in data and is_valid_uuid(str(data['plan_id'])):
            plan = SubscriptionPlan.objects.filter(id=data['plan_id']).first()
            if plan:
                interval = str(data.get('billing_interval') or BillingInterval.MONTHLY).upper()
                days = 365 if interval == BillingInterval.ANNUAL else 30
                now = timezone.now()
                TenantSubscription.objects.update_or_create(
                    vendor=vendor,
                    defaults={
                        'plan': plan,
                        'status': str(data.get('subscription_status') or SubscriptionStatus.ACTIVE).upper(),
                        'billing_interval': interval,
                        'current_period_start': now,
                        'current_period_end': now + timedelta(days=days),
                    },
                )
        return self.get(request, pk)


class AdminCustomersConsoleView(APIView):
    """GET /api/v1/admin/customers/ — Customer CRM list, order counts, repeat status & reviews."""
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        search = (request.query_params.get('search') or '').strip()
        repeat_only = str(request.query_params.get('repeat_only') or '').lower() in {'1', 'true', 'yes'}

        qs = User.objects.filter(role=UserRole.CUSTOMER).order_by('-created_at')
        if search:
            qs = qs.filter(
                Q(email__icontains=search)
                | Q(first_name__icontains=search)
                | Q(last_name__icontains=search)
                | Q(phone_number__icontains=search)
            )

        customers = list(qs[:200])
        user_ids = [u.id for u in customers]
        orders = Order.objects.filter(customer_id__in=user_ids).order_by('-created_at')
        reviews = ProductReview.objects.filter(user_id__in=user_ids, rating__lte=2).select_related('product')

        orders_by_user = {}
        for o in orders:
            orders_by_user.setdefault(o.customer_id, []).append(o)
        complaints_by_user = {}
        for r in reviews:
            complaints_by_user.setdefault(r.user_id, []).append(r)

        results = []
        repeat_count = 0
        for u in customers:
            u_orders = orders_by_user.get(u.id, [])
            is_repeat = len(u_orders) >= 2
            if is_repeat:
                repeat_count += 1
            if repeat_only and not is_repeat:
                continue
            spent = sum(Decimal(str(o.grand_total or 0)) for o in u_orders if o.status != OrderStatus.CANCELLED)
            results.append({
                'id': str(u.id),
                'full_name': _user_display_name(u, u.email),
                'email': u.email,
                'phone': u.phone_number or '',
                'is_active': bool(u.is_active),
                'order_count': len(u_orders),
                'is_repeat_customer': is_repeat,
                'total_spent': float(spent),
                'last_order_at': u_orders[0].created_at.isoformat() if u_orders and u_orders[0].created_at else None,
                'complaints_count': len(complaints_by_user.get(u.id, [])),
                'orders': [
                    {
                        'id': str(o.id),
                        'order_number': o.order_number,
                        'status': o.status,
                        'grand_total': float(o.grand_total or 0),
                        'created_at': o.created_at.isoformat() if o.created_at else None,
                    }
                    for o in u_orders[:10]
                ],
            })

        return Response({
            'success': True,
            'count': len(results),
            'repeat_count': repeat_count,
            'customers': results,
        })
