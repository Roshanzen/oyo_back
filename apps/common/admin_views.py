import uuid
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditAction, AuditLog
from apps.catalogue.models import Brand, Category, Product, ProductImage, ProductModerationLog, ProductStatus, ProductVariant
from apps.common.models import PlatformSetting
from apps.common.permissions import (
    IsFinanceOrSuperAdmin,
    IsPlatformAdmin,
    IsSupportAdmin,
)
from apps.common.utils import is_valid_uuid
from apps.delivery.models import DeliveryZone
from apps.orders.models import Order, OrderStatus, VendorSubOrder
from apps.payments.models import (
    DebitCredit,
    FinancialLedgerEntry,
    LedgerEntryType,
    Payment,
)
from apps.refunds.models import Refund, RefundStatus
from apps.settlements.models import (
    SettlementItem,
    SettlementStatus,
    VendorSettlement,
)
from apps.settlements.services import SettlementService
from apps.support.models import SupportTicket, TicketStatus
from apps.vendors.models import VendorProfile

User = get_user_model()

DEFAULT_PLATFORM_SETTINGS = {
    'delivery_fees': {
        'value': {
            'baseDeliveryFee': 0,
            'freeDeliveryThreshold': 0,
            'handlingFee': 0,
            'defaultEtaMins': 12,
        },
        'description': 'Default delivery & handling fees',
    },
    'commission_policy': {
        'value': {
            'defaultCommissionRate': 10,
            'newSellerZeroCommissionDays': 30,
        },
        'description': 'Default marketplace commission rules',
    },
    'store_support': {
        'value': {
            'brandName': 'OyoPasal',
            'tagline': 'Delivered in Minutes',
            'email': 'support@oyopasal.com',
            'phone': '9843118830',
            'address': 'Kathmandu, Nepal',
            'hours': '6:00 AM – 11:00 PM Daily',
        },
        'description': 'Storefront branding and support contact info',
    },
}


def get_platform_settings_dict():
    """Returns consolidated platform configuration dictionary with DB overrides."""
    result = {k: dict(v['value']) for k, v in DEFAULT_PLATFORM_SETTINGS.items()}
    try:
        for row in PlatformSetting.objects.all():
            if row.key in result and isinstance(row.value, dict):
                result[row.key] = {**result[row.key], **row.value}
            elif isinstance(row.value, dict):
                result[row.key] = row.value
    except Exception:
        pass
    return result


def _serialize_admin_product(product: Product) -> dict:
    variants = list(product.variants.all())
    active_var = next((v for v in variants if v.is_active), variants[0] if variants else None)
    price = float(active_var.selling_price or 0) if active_var else 0.0
    reg_val = getattr(active_var, 'regular_price', None) if active_var else None
    orig_price = float(reg_val if reg_val else price)
    discount_pct = int(round(((orig_price - price) / orig_price) * 100)) if orig_price > price > 0 else 0

    stock_count = 0
    low_stock_threshold = 5
    for v in variants:
        invs = list(v.inventory_records.all()) if hasattr(v, 'inventory_records') else []
        for inv in invs:
            stock_count += max(0, int(inv.quantity_available or 0))
            if getattr(inv, 'reorder_threshold', None) is not None:
                low_stock_threshold = int(inv.reorder_threshold)

    images = list(product.images.all()) if hasattr(product, 'images') else []
    primary_img = next((img for img in images if img.is_primary), None) or (images[0] if images else None)
    image_url = primary_img.image_url if primary_img else ''

    store_name = ''
    if getattr(product, 'store', None) and product.store.name:
        store_name = product.store.name
    elif getattr(product, 'vendor', None) and product.vendor.business_name:
        store_name = product.vendor.business_name

    st_upper = str(product.status or '').upper()
    approval_map = {
        ProductStatus.APPROVED: 'approved',
        ProductStatus.SUBMITTED: 'pending',
        ProductStatus.DRAFT: 'pending',
        ProductStatus.REJECTED: 'rejected',
        ProductStatus.SUSPENDED: 'rejected',
    }
    brand_name = product.brand.name if getattr(product, 'brand', None) else ''
    return {
        'id': str(product.id),
        'externalKey': product.base_sku,
        'base_sku': product.base_sku,
        'slug': product.slug,
        'name': product.name,
        'brand': brand_name,
        'origin': product.origin or '',
        'description': product.description or '',
        'category': product.category.name if getattr(product, 'category', None) else '',
        'category_slug': product.category.slug if getattr(product, 'category', None) else '',
        'price': price,
        'originalPrice': orig_price,
        'costPrice': float(active_var.cost_price or 0) if active_var else 0.0,
        'discountPercent': discount_pct,
        'unit': product.unit or 'piece',
        'inStock': stock_count > 0,
        'stockCount': stock_count,
        'lowStockThreshold': low_stock_threshold,
        'vendorId': str(product.vendor_id) if product.vendor_id else None,
        'storeId': str(product.store_id) if product.store_id else None,
        'vendorName': store_name or 'Local Store',
        'image': image_url,
        'gallery': [img.image_url for img in images if getattr(img, 'image_url', None)],
        'isFeatured': bool(product.is_featured),
        'isBestSelling': bool(getattr(product, 'is_best_selling', False)),
        'isNewArrival': bool(getattr(product, 'is_new_arrival', False)),
        'approvalStatus': approval_map.get(st_upper, 'pending'),
        'isActive': st_upper == ProductStatus.APPROVED,
        'status': st_upper,
        'createdAt': product.created_at.isoformat() if product.created_at else None,
    }


def _user_display_name(user, fallback='Customer') -> str:
    if not user:
        return fallback
    full = (getattr(user, 'full_name', '') or '').strip()
    if not full:
        full = f"{getattr(user, 'first_name', '') or ''} {getattr(user, 'last_name', '') or ''}".strip()
    return full or getattr(user, 'username', '') or getattr(user, 'email', '') or fallback


def _serialize_admin_refund(refund: Refund) -> dict:
    status_map = {
        RefundStatus.PENDING: 'requested',
        RefundStatus.APPROVED: 'approved',
        RefundStatus.PROCESSED: 'processed',
        RefundStatus.REJECTED: 'rejected',
    }
    customer = getattr(refund, 'customer', None)
    cust_name = _user_display_name(customer, 'Customer')
    return {
        'id': str(refund.id),
        'refund_number': refund.refund_number,
        'order_id': str(refund.order_id),
        'order_number': refund.order.order_number if getattr(refund, 'order', None) else '',
        'customer_name': cust_name or 'Customer',
        'customer_email': customer.email if customer else '',
        'amount': float(refund.amount or 0),
        'reason': refund.reason or '',
        'status': status_map.get(refund.status, str(refund.status or 'requested').lower()),
        'admin_note': refund.rejection_reason or None,
        'created_at': refund.created_at.isoformat() if refund.created_at else None,
    }


def _serialize_admin_zone(zone: DeliveryZone) -> dict:
    districts = zone.districts if isinstance(zone.districts, list) else []
    city = districts[0] if districts else (zone.province or 'Nepal')
    est_days = int(zone.estimated_delivery_days_min or 1)
    return {
        'id': str(zone.id),
        'name': zone.name,
        'slug': zone.code,
        'code': zone.code,
        'city': city,
        'province': zone.province or '',
        'baseDeliveryFee': float(zone.base_shipping_charge or 0),
        'freeDeliveryThreshold': 0,
        'estimatedMins': max(12, est_days * 15),
        'radiusKm': '15.0',
        'isActive': bool(zone.is_active),
    }


def _serialize_admin_ticket(ticket: SupportTicket) -> dict:
    user = getattr(ticket, 'user', None)
    cust_name = _user_display_name(user, 'Customer')
    msgs = []
    for m in ticket.messages.all():
        msgs.append({
            'id': str(m.id),
            'ticketId': str(ticket.id),
            'senderRole': 'admin' if m.is_staff_reply else 'customer',
            'message': m.message,
            'createdAt': m.created_at.isoformat() if m.created_at else None,
        })
    return {
        'id': str(ticket.id),
        'ticketNumber': ticket.ticket_number,
        'category': ticket.category,
        'subject': ticket.subject,
        'status': str(ticket.status or 'OPEN').lower(),
        'priority': str(ticket.priority or 'MEDIUM').lower(),
        'orderId': str(ticket.related_order_id) if ticket.related_order_id else None,
        'customer_name': cust_name,
        'customer_email': user.email if user else '',
        'createdAt': ticket.created_at.isoformat() if ticket.created_at else None,
        'updatedAt': ticket.updated_at.isoformat() if ticket.updated_at else None,
        'messages': msgs,
    }


def _serialize_admin_setting(row: PlatformSetting) -> dict:
    return {
        'id': row.id,
        'key': row.key,
        'value': row.value if isinstance(row.value, dict) else {},
        'description': row.description or '',
        'updatedAt': row.updated_at.isoformat() if row.updated_at else None,
    }


class AdminProductsConsoleView(APIView):
    """
    GET /api/v1/admin/products/ — List all marketplace products (filter by store, vendor, status, search).
    POST /api/v1/admin/products/ — Create a product directly from Admin Console.
    """
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        qs = (
            Product.objects.all()
            .select_related('category', 'vendor', 'store', 'brand')
            .prefetch_related('variants__inventory_records', 'images')
            .order_by('-created_at')
        )
        search = (request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(name__icontains=search)
                | Q(category__name__icontains=search)
                | Q(vendor__business_name__icontains=search)
                | Q(store__name__icontains=search)
                | Q(base_sku__icontains=search)
            )
        store_id = (request.query_params.get('store_id') or '').strip()
        if store_id and store_id != 'ALL' and is_valid_uuid(store_id):
            qs = qs.filter(store_id=store_id)
        vendor_id = (request.query_params.get('vendor_id') or '').strip()
        if vendor_id and vendor_id != 'ALL' and is_valid_uuid(vendor_id):
            qs = qs.filter(vendor_id=vendor_id)
        status_param = (request.query_params.get('status') or '').strip().upper()
        if status_param and status_param != 'ALL':
            if status_param == 'PENDING':
                qs = qs.filter(status__in=[ProductStatus.SUBMITTED, ProductStatus.DRAFT])
            elif status_param in ProductStatus.values:
                qs = qs.filter(status=status_param)

        results = [_serialize_admin_product(p) for p in qs[:300]]
        return Response({'count': len(results), 'results': results}, status=status.HTTP_200_OK)

    def post(self, request):
        from apps.inventory.models import InventoryItem
        from apps.stores.models import Store
        from apps.warehouse.models import Warehouse

        data = request.data or {}
        name = str(data.get('name') or '').strip()
        if not name:
            return Response({'success': False, 'message': 'Product name is required.'}, status=status.HTTP_400_BAD_REQUEST)

        cat_key = str(data.get('category_slug') or data.get('category') or '').strip()
        category = (
            Category.objects.filter(slug=cat_key, is_deleted=False).first()
            or Category.objects.filter(name__iexact=cat_key, is_deleted=False).first()
            or Category.objects.filter(is_active=True, is_deleted=False).first()
        )
        if not category:
            return Response({'success': False, 'message': 'Valid category is required.'}, status=status.HTTP_400_BAD_REQUEST)

        vendor = None
        store = None
        store_id = str(data.get('store_id') or '').strip()
        vendor_id = str(data.get('vendor_id') or '').strip()
        if store_id and is_valid_uuid(store_id):
            store = Store.objects.select_related('vendor').filter(id=store_id).first()
            if store:
                vendor = store.vendor
        if not vendor and vendor_id and is_valid_uuid(vendor_id):
            vendor = VendorProfile.objects.filter(id=vendor_id).first()
            if vendor:
                store = vendor.stores.first()
        if not vendor:
            vendor = VendorProfile.objects.first()
            store = vendor.stores.first() if vendor else None
        if not vendor:
            return Response({'success': False, 'message': 'No vendor available to own product.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            selling_price = Decimal(str(data.get('price') or data.get('selling_price') or '0'))
            original_price = Decimal(str(data.get('original_price') or selling_price))
            cost_price = Decimal(str(data.get('cost_price') or '0'))
        except Exception:
            return Response({'success': False, 'message': 'Invalid price values.'}, status=status.HTTP_400_BAD_REQUEST)

        if selling_price <= Decimal('0'):
            return Response({'success': False, 'message': 'Selling price must be positive.'}, status=status.HTTP_400_BAD_REQUEST)
        if original_price < selling_price:
            original_price = selling_price

        stock_qty = max(0, int(data.get('stock') or data.get('stock_count') or 0))
        brand_name = str(data.get('brand') or '').strip()
        brand_obj = None
        if brand_name:
            brand_obj, _ = Brand.objects.get_or_create(
                slug=slugify(brand_name) or f"brand-{uuid.uuid4().hex[:6]}",
                defaults={'name': brand_name},
            )

        base_sku = str(data.get('base_sku') or data.get('sku') or '').strip() or f"ADM-{uuid.uuid4().hex[:8].upper()}"
        if Product.objects.filter(base_sku=base_sku).exists():
            base_sku = f"{base_sku[:40]}-{uuid.uuid4().hex[:4].upper()}"

        status_val = str(data.get('status') or ProductStatus.APPROVED).strip().upper()
        if status_val not in ProductStatus.values:
            status_val = ProductStatus.APPROVED

        with transaction.atomic():
            product = Product.objects.create(
                vendor=vendor,
                store=store,
                category=category,
                brand=brand_obj,
                name=name[:255],
                slug=f"{slugify(name) or 'item'}-{uuid.uuid4().hex[:6]}",
                base_sku=base_sku,
                unit=str(data.get('unit') or 'piece')[:50],
                origin=str(data.get('origin') or '')[:150],
                description=str(data.get('description') or ''),
                short_description=str(data.get('description') or name)[:490],
                is_featured=bool(data.get('is_featured', False)),
                is_best_selling=bool(data.get('is_best_selling', False)),
                is_new_arrival=bool(data.get('is_new_arrival', False)),
                status=status_val,
                moderated_by=request.user,
                moderated_at=timezone.now(),
            )
            variant = ProductVariant.objects.create(
                product=product,
                sku=f"{base_sku}-STD",
                regular_price=original_price,
                selling_price=selling_price,
                cost_price=cost_price,
                is_default=True,
                is_active=True,
            )
            warehouse = Warehouse.objects.filter(vendor=vendor).first() or Warehouse.objects.first()
            if not warehouse:
                warehouse = Warehouse.objects.create(
                    vendor=vendor,
                    name=f"{vendor.business_name} Warehouse",
                    code=f"WH-{uuid.uuid4().hex[:6].upper()}",
                    city='Kathmandu',
                )
            InventoryItem.objects.create(
                variant=variant,
                warehouse=warehouse,
                quantity_on_hand=stock_qty,
                reorder_threshold=5,
            )
            img_url = str(data.get('image_url') or '').strip()
            if img_url:
                ProductImage.objects.create(product=product, image_url=img_url, is_primary=True, sort_order=0)

        product = Product.objects.select_related('category', 'vendor', 'store', 'brand').prefetch_related('variants__inventory_records', 'images').get(id=product.id)
        return Response({'success': True, 'product': _serialize_admin_product(product)}, status=status.HTTP_201_CREATED)


class AdminProductModerationConsoleView(APIView):
    """PATCH/POST /api/v1/admin/products/<id>/moderation/ — Toggle active or moderate product."""
    permission_classes = [IsPlatformAdmin]

    def _handle(self, request, pk):
        if not is_valid_uuid(pk):
            return Response(
                {'success': False, 'message': 'Invalid product id.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        product = (
            Product.all_objects.filter(id=pk)
            .select_related('category', 'vendor', 'store')
            .prefetch_related('variants__inventory_records', 'images')
            .first()
        )
        if not product:
            return Response(
                {'success': False, 'message': 'Product not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        prev_status = product.status
        data = request.data or {}
        if 'is_active' in data:
            new_status = ProductStatus.APPROVED if bool(data.get('is_active')) else ProductStatus.SUSPENDED
        elif data.get('approval_status'):
            raw_ap = str(data.get('approval_status')).strip().lower()
            map_ap = {
                'approved': ProductStatus.APPROVED,
                'rejected': ProductStatus.REJECTED,
                'pending': ProductStatus.SUBMITTED,
                'suspended': ProductStatus.SUSPENDED,
            }
            new_status = map_ap.get(raw_ap, ProductStatus.APPROVED)
        else:
            new_status = ProductStatus.SUSPENDED if product.status == ProductStatus.APPROVED else ProductStatus.APPROVED

        with transaction.atomic():
            product.status = new_status
            product.moderated_by = request.user
            product.moderated_at = timezone.now()
            product.save(update_fields=['status', 'moderated_by', 'moderated_at', 'updated_at'])
            ProductModerationLog.objects.create(
                product=product,
                action='APPROVE' if new_status == ProductStatus.APPROVED else 'SUSPEND',
                previous_status=prev_status,
                new_status=new_status,
                reason=str(data.get('reason') or ''),
                action_by=request.user,
            )

        return Response(
            {'success': True, 'product': _serialize_admin_product(product)},
            status=status.HTTP_200_OK,
        )

    def patch(self, request, pk):
        return self._handle(request, pk)

    def post(self, request, pk):
        return self._handle(request, pk)


class AdminPaymentsConsoleView(APIView):
    """GET /api/v1/admin/payments/ — List payment ledger transactions across gateways & COD orders."""
    permission_classes = [IsFinanceOrSuperAdmin | IsPlatformAdmin]

    def get(self, request):
        results = []
        paid_order_ids = set()

        for pay in Payment.objects.select_related('order', 'order__customer').order_by('-created_at')[:200]:
            ord_obj = pay.order
            if ord_obj:
                paid_order_ids.add(ord_obj.id)
            customer = getattr(ord_obj, 'customer', None) if ord_obj else None
            cust_name = _user_display_name(customer, 'Customer')
            st_upper = str(pay.status or '').upper()
            if st_upper == 'SUCCESS' or (ord_obj and ord_obj.payment_status == 'PAID'):
                norm_st = 'paid'
            elif st_upper == 'REFUNDED' or (ord_obj and ord_obj.status == OrderStatus.REFUNDED):
                norm_st = 'refunded'
            elif st_upper == 'FAILED':
                norm_st = 'failed'
            else:
                norm_st = 'pending'

            results.append({
                'id': str(pay.id),
                'order_id': str(ord_obj.id) if ord_obj else '',
                'order_number': ord_obj.order_number if ord_obj else '',
                'order_status': ord_obj.status if ord_obj else '',
                'customer_name': cust_name,
                'customer_email': customer.email if customer else '',
                'method': pay.provider or (ord_obj.payment_method if ord_obj else 'COD'),
                'provider': pay.provider or 'COD',
                'amount': float(pay.amount or 0),
                'currency': pay.currency or 'NPR',
                'status': norm_st,
                'gateway_ref_id': pay.gateway_reference or pay.transaction_reference or None,
                'created_at': pay.created_at.isoformat() if pay.created_at else None,
            })

        # Include COD / direct orders that do not yet have a Payment gateway row
        remaining_orders = (
            Order.objects.exclude(id__in=paid_order_ids)
            .select_related('customer')
            .order_by('-created_at')[:200]
        )
        for ord_obj in remaining_orders:
            customer = getattr(ord_obj, 'customer', None)
            cust_name = _user_display_name(customer, 'Customer')
            if ord_obj.status == OrderStatus.REFUNDED or ord_obj.payment_status == 'REFUNDED':
                norm_st = 'refunded'
            elif ord_obj.payment_status == 'PAID':
                norm_st = 'paid'
            else:
                norm_st = 'pending'

            results.append({
                'id': f"ord-{ord_obj.id}",
                'order_id': str(ord_obj.id),
                'order_number': ord_obj.order_number,
                'order_status': ord_obj.status,
                'customer_name': cust_name,
                'customer_email': customer.email if customer else '',
                'method': ord_obj.payment_method or 'COD',
                'provider': ord_obj.payment_method or 'COD',
                'amount': float(ord_obj.grand_total or 0),
                'currency': ord_obj.currency or 'NPR',
                'status': norm_st,
                'gateway_ref_id': None,
                'created_at': ord_obj.created_at.isoformat() if ord_obj.created_at else None,
            })

        results.sort(key=lambda r: r.get('created_at') or '', reverse=True)
        total_volume = round(sum(float(r['amount']) for r in results), 2)
        paid_count = sum(1 for r in results if r['status'] == 'paid')
        pending_count = sum(1 for r in results if r['status'] not in ('paid', 'refunded'))
        refunded_count = sum(1 for r in results if r['status'] == 'refunded')

        return Response(
            {
                'count': len(results),
                'results': results,
                'summary': {
                    'total_volume': total_volume,
                    'paid_count': paid_count,
                    'pending_count': pending_count,
                    'refunded_count': refunded_count,
                },
            },
            status=status.HTTP_200_OK,
        )


class AdminRefundsConsoleView(APIView):
    """GET /api/v1/admin/refunds/ — List customer refund requests."""
    permission_classes = [IsPlatformAdmin | IsFinanceOrSuperAdmin]

    def get(self, request):
        qs = Refund.objects.select_related('order', 'customer').order_by('-created_at')
        results = [_serialize_admin_refund(rf) for rf in qs[:200]]
        return Response({'count': len(results), 'results': results}, status=status.HTTP_200_OK)


class AdminRefundDetailConsoleView(APIView):
    """PATCH/POST /api/v1/admin/refunds/<id>/ — Approve, process, or reject a refund request."""
    permission_classes = [IsPlatformAdmin | IsFinanceOrSuperAdmin]

    def _handle(self, request, pk):
        if not is_valid_uuid(pk):
            return Response(
                {'success': False, 'message': 'Invalid refund id.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        refund = Refund.objects.select_related('order', 'sub_order', 'customer').filter(id=pk).first()
        if not refund:
            return Response(
                {'success': False, 'message': 'Refund request not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        data = request.data or {}
        raw_status = str(data.get('status') or data.get('action') or '').strip().lower()
        note = str(data.get('admin_note') or data.get('rejection_reason') or '')
        now = timezone.now()

        with transaction.atomic():
            if raw_status in ('processed', 'approved', 'approve'):
                refund.status = RefundStatus.PROCESSED if raw_status == 'processed' else RefundStatus.APPROVED
                refund.processed_by = request.user
                refund.processed_at = now
                if note:
                    refund.rejection_reason = note
                refund.save(update_fields=['status', 'processed_by', 'processed_at', 'rejection_reason', 'updated_at'])

                refund.order.status = OrderStatus.REFUNDED
                refund.order.payment_status = 'REFUNDED'
                refund.order.save(update_fields=['status', 'payment_status', 'updated_at'])

                FinancialLedgerEntry.objects.create(
                    entry_type=LedgerEntryType.REFUND,
                    direction=DebitCredit.DEBIT,
                    amount=refund.amount,
                    order=refund.order,
                    sub_order=refund.sub_order,
                    reference_id=refund.refund_number,
                    description=f"Admin refund {refund.refund_number} ({refund.status})",
                )
            elif raw_status in ('rejected', 'reject'):
                refund.status = RefundStatus.REJECTED
                refund.rejection_reason = note or 'Rejected after review'
                refund.processed_by = request.user
                refund.processed_at = now
                refund.save(update_fields=['status', 'rejection_reason', 'processed_by', 'processed_at', 'updated_at'])
            else:
                return Response(
                    {'success': False, 'message': 'Invalid refund status/action.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            AuditLog.objects.create(
                user=request.user,
                user_email=request.user.email,
                action=AuditAction.REFUND_DISBURSEMENT,
                target_model='Refund',
                target_id=str(refund.id),
                description=f"Refund {refund.refund_number} updated to {refund.status}",
                delta_changes={'status': refund.status, 'note': note},
            )

        return Response(
            {'success': True, 'refund': _serialize_admin_refund(refund)},
            status=status.HTTP_200_OK,
        )

    def patch(self, request, pk):
        return self._handle(request, pk)

    def post(self, request, pk):
        return self._handle(request, pk)


class AdminZonesConsoleView(APIView):
    """GET/POST /api/v1/admin/zones/ — List and create delivery zones."""
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        zones = DeliveryZone.objects.all().order_by('name')
        results = [_serialize_admin_zone(z) for z in zones]
        return Response({'count': len(results), 'results': results}, status=status.HTTP_200_OK)

    def post(self, request):
        data = request.data or {}
        name = str(data.get('name') or '').strip()
        if not name:
            return Response(
                {'success': False, 'message': 'Zone name is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        raw_slug = str(data.get('slug') or data.get('code') or '').strip()
        code = slugify(raw_slug or name).upper().replace('-', '_')[:50] or uuid.uuid4().hex[:8].upper()

        if DeliveryZone.objects.filter(Q(name__iexact=name) | Q(code__iexact=code)).exists():
            return Response(
                {'success': False, 'message': f"Delivery zone '{name}' already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        city = str(data.get('city') or '').strip()
        districts = [city] if city else []
        zone = DeliveryZone.objects.create(
            name=name,
            code=code,
            province=str(data.get('province') or ''),
            districts=districts,
            base_shipping_charge=Decimal(str(data.get('baseDeliveryFee', 0) or 0)),
            per_kg_charge=Decimal('0.00'),
            is_active=bool(data.get('isActive', True)),
        )
        return Response(
            {'success': True, 'zone': _serialize_admin_zone(zone)},
            status=status.HTTP_201_CREATED,
        )


class AdminUsersConsoleView(APIView):
    """GET /api/v1/admin/users/ — List platform users for Admin governance."""
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        users = User.objects.all().order_by('-created_at')[:200]
        results = []
        for u in users:
            full_name = _user_display_name(u, u.email)
            results.append({
                'id': str(u.id),
                'uid': str(u.id),
                'email': u.email,
                'full_name': full_name,
                'phone': u.phone_number or '',
                'role': str(u.role or 'CUSTOMER').lower(),
                'is_active': bool(u.is_active),
                'is_verified': bool(u.is_verified),
                'created_at': u.created_at.isoformat() if u.created_at else None,
            })
        return Response({'count': len(results), 'results': results}, status=status.HTTP_200_OK)


class AdminUserDetailConsoleView(APIView):
    """GET/PATCH /api/v1/admin/users/<id>/ — Inspect user details or update status/role."""
    permission_classes = [IsPlatformAdmin]

    def get(self, request, pk):
        if not is_valid_uuid(pk):
            return Response({'success': False, 'message': 'Invalid user id.'}, status=status.HTTP_404_NOT_FOUND)
        user = User.objects.filter(id=pk).first()
        if not user:
            return Response({'success': False, 'message': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)

        orders = Order.objects.filter(customer=user).order_by('-created_at')[:25]
        addresses = list(user.addresses.all()[:10]) if hasattr(user, 'addresses') else []
        tickets = SupportTicket.objects.filter(user=user).order_by('-created_at')[:10]

        return Response({
            'success': True,
            'user': {
                'id': str(user.id),
                'uid': str(user.id),
                'email': user.email,
                'username': getattr(user, 'username', ''),
                'full_name': _user_display_name(user, user.email),
                'phone': user.phone_number or '',
                'role': str(user.role or 'CUSTOMER').lower(),
                'is_active': bool(user.is_active),
                'is_verified': bool(user.is_verified),
                'created_at': user.created_at.isoformat() if user.created_at else None,
            },
            'orders': [
                {
                    'id': str(o.id),
                    'order_number': o.order_number,
                    'status': o.status,
                    'payment_status': o.payment_status,
                    'grand_total': float(o.grand_total or 0),
                    'created_at': o.created_at.isoformat() if o.created_at else None,
                }
                for o in orders
            ],
            'addresses': [
                {
                    'id': str(a.id),
                    'title': getattr(a, 'title', ''),
                    'street': getattr(a, 'street', ''),
                    'area': getattr(a, 'area', ''),
                    'city': getattr(a, 'city', ''),
                    'recipient_phone': getattr(a, 'recipient_phone', ''),
                }
                for a in addresses
            ],
            'tickets': [_serialize_admin_ticket(t) for t in tickets],
        }, status=status.HTTP_200_OK)

    def patch(self, request, pk):
        if not is_valid_uuid(pk):
            return Response({'success': False, 'message': 'Invalid user id.'}, status=status.HTTP_404_NOT_FOUND)
        user = User.objects.filter(id=pk).first()
        if not user:
            return Response({'success': False, 'message': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)

        data = request.data or {}
        if 'is_active' in data:
            user.is_active = bool(data.get('is_active'))
        if data.get('role'):
            user.role = str(data.get('role')).strip().upper()
        user.save()

        return Response({
            'success': True,
            'user': {
                'id': str(user.id),
                'uid': str(user.id),
                'email': user.email,
                'full_name': _user_display_name(user, user.email),
                'phone': user.phone_number or '',
                'role': str(user.role or 'CUSTOMER').lower(),
                'is_active': bool(user.is_active),
                'is_verified': bool(user.is_verified),
                'created_at': user.created_at.isoformat() if user.created_at else None,
            },
        }, status=status.HTTP_200_OK)


class AdminSettlementsConsoleView(APIView):
    """GET /api/v1/admin/settlements/ — Vendor unsettled balances & payout batches."""
    permission_classes = [IsFinanceOrSuperAdmin | IsPlatformAdmin]

    def get(self, request):
        settled_suborder_ids = set(SettlementItem.objects.values_list('sub_order_id', flat=True))
        delivered_subs = (
            VendorSubOrder.objects.filter(status=OrderStatus.DELIVERED)
            .exclude(id__in=settled_suborder_ids)
            .select_related('vendor')
        )

        by_vendor = {}
        for sub in delivered_subs:
            vendor = getattr(sub, 'vendor', None)
            if not vendor:
                continue
            vid = str(vendor.id)
            if vid not in by_vendor:
                rate = float(vendor.commission_rate_override if vendor.commission_rate_override is not None else 10.0)
                by_vendor[vid] = {
                    'vendor_id': vid,
                    'vendor_name': vendor.business_name,
                    'commission_rate': rate,
                    'gross_sales': 0.0,
                    'commission': 0.0,
                    'net_balance': 0.0,
                }
            sub_gross = float(sub.subtotal or 0)
            sub_comm = float(sub.commission_amount or round(sub_gross * (by_vendor[vid]['commission_rate'] / 100.0), 2))
            sub_net = float(sub.vendor_net_amount or round(sub_gross - sub_comm, 2))
            by_vendor[vid]['gross_sales'] = round(by_vendor[vid]['gross_sales'] + sub_gross, 2)
            by_vendor[vid]['commission'] = round(by_vendor[vid]['commission'] + sub_comm, 2)
            by_vendor[vid]['net_balance'] = round(by_vendor[vid]['net_balance'] + sub_net, 2)

        vendor_balances = list(by_vendor.values())

        settlements_qs = VendorSettlement.objects.select_related('vendor').order_by('-created_at')[:200]
        settlements = []
        for s in settlements_qs:
            st = 'pending' if s.status in (SettlementStatus.PENDING, SettlementStatus.APPROVED) else str(s.status).lower()
            settlements.append({
                'id': str(s.id),
                'settlement_number': s.settlement_number,
                'vendorId': str(s.vendor_id),
                'vendor_name': s.vendor.business_name if getattr(s, 'vendor', None) else 'Vendor',
                'grossSales': float(s.gross_amount or 0),
                'commissionTotal': float(s.platform_commission or 0),
                'netPayout': float(s.net_payout or 0),
                'status': st,
                'payoutReference': s.bank_reference or None,
                'paidAt': s.paid_at.isoformat() if s.paid_at else None,
                'createdAt': s.created_at.isoformat() if s.created_at else None,
            })

        return Response(
            {
                'vendor_balances': vendor_balances,
                'settlements': settlements,
                'count': len(settlements),
                'results': settlements,
            },
            status=status.HTTP_200_OK,
        )


class AdminSettlementGenerateConsoleView(APIView):
    """POST /api/v1/admin/settlements/generate/ — Generate payout batch for a vendor."""
    permission_classes = [IsFinanceOrSuperAdmin | IsPlatformAdmin]

    def post(self, request):
        vendor_id = request.data.get('vendor_id')
        if not vendor_id or not is_valid_uuid(vendor_id):
            return Response({'success': False, 'message': 'Valid vendor_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        vendor = VendorProfile.objects.filter(id=vendor_id).first()
        if not vendor:
            return Response({'success': False, 'message': 'Vendor profile not found.'}, status=status.HTTP_404_NOT_FOUND)

        settled_suborder_ids = set(SettlementItem.objects.values_list('sub_order_id', flat=True))
        unsettled = list(
            VendorSubOrder.objects.filter(vendor=vendor, status=OrderStatus.DELIVERED)
            .exclude(id__in=settled_suborder_ids)
        )
        if not unsettled:
            return Response(
                {'success': False, 'message': f'No unsettled delivered orders found for {vendor.business_name}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            gross_total = sum((s.subtotal or Decimal('0.00')) for s in unsettled)
            comm_total = sum((s.commission_amount or Decimal('0.00')) for s in unsettled)
            net_total = sum((s.vendor_net_amount or Decimal('0.00')) for s in unsettled)
            settlement = VendorSettlement.objects.create(
                settlement_number=f"SETTLE-{timezone.now().strftime('%Y%m')}-{uuid.uuid4().hex[:6].upper()}",
                vendor=vendor,
                status=SettlementStatus.APPROVED,
                gross_amount=gross_total,
                platform_commission=comm_total,
                net_payout=net_total,
                processed_by=request.user,
            )
            for sub in unsettled:
                SettlementItem.objects.create(
                    settlement=settlement,
                    sub_order=sub,
                    amount=sub.vendor_net_amount or Decimal('0.00'),
                )
            AuditLog.objects.create(
                user=request.user,
                user_email=request.user.email,
                action=AuditAction.SETTLEMENT_APPROVAL,
                target_model='VendorSettlement',
                target_id=str(settlement.id),
                description=f"Generated settlement {settlement.settlement_number} for {vendor.business_name}",
                delta_changes={'net_payout': float(net_total)},
            )

        return Response({
            'success': True,
            'settlement': {
                'id': str(settlement.id),
                'vendorId': str(vendor.id),
                'vendor_name': vendor.business_name,
                'grossSales': float(settlement.gross_amount),
                'commissionTotal': float(settlement.platform_commission),
                'netPayout': float(settlement.net_payout),
                'status': 'pending',
                'payoutReference': None,
                'paidAt': None,
                'createdAt': settlement.created_at.isoformat() if settlement.created_at else None,
            },
        }, status=status.HTTP_201_CREATED)


class AdminSettlementPayConsoleView(APIView):
    """PATCH/POST /api/v1/admin/settlements/<id>/pay/ — Mark settlement batch as paid."""
    permission_classes = [IsFinanceOrSuperAdmin | IsPlatformAdmin]

    def _handle(self, request, pk):
        if not is_valid_uuid(pk):
            return Response({'success': False, 'message': 'Invalid settlement id.'}, status=status.HTTP_404_NOT_FOUND)
        payout_ref = (
            str(request.data.get('payout_reference') or request.data.get('bank_reference') or '').strip()
            or f"PAY-{timezone.now().strftime('%Y%m%d%H%M')}"
        )
        try:
            settlement = SettlementService.mark_settlement_paid(
                settlement_id=pk,
                bank_reference=payout_ref,
                user=request.user,
            )
        except VendorSettlement.DoesNotExist:
            return Response({'success': False, 'message': 'Settlement not found.'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'success': True,
            'settlement': {
                'id': str(settlement.id),
                'vendorId': str(settlement.vendor_id),
                'vendor_name': settlement.vendor.business_name,
                'grossSales': float(settlement.gross_amount),
                'commissionTotal': float(settlement.platform_commission),
                'netPayout': float(settlement.net_payout),
                'status': 'paid',
                'payoutReference': settlement.bank_reference,
                'paidAt': settlement.paid_at.isoformat() if settlement.paid_at else None,
                'createdAt': settlement.created_at.isoformat() if settlement.created_at else None,
            },
        }, status=status.HTTP_200_OK)

    def patch(self, request, pk):
        return self._handle(request, pk)

    def post(self, request, pk):
        return self._handle(request, pk)


class AdminPlatformSettingsView(APIView):
    """GET/POST/PUT/PATCH /api/v1/admin/settings/ — Read and persist platform configuration."""
    permission_classes = [IsPlatformAdmin]

    def _ensure_defaults(self):
        rows = []
        for key, meta in DEFAULT_PLATFORM_SETTINGS.items():
            obj, _ = PlatformSetting.objects.get_or_create(
                key=key,
                defaults={'value': meta['value'], 'description': meta['description']},
            )
            rows.append(obj)
        extra = PlatformSetting.objects.exclude(key__in=DEFAULT_PLATFORM_SETTINGS.keys())
        rows.extend(list(extra))
        return rows

    def get(self, request):
        rows = self._ensure_defaults()
        results = [_serialize_admin_setting(r) for r in rows]
        return Response({'count': len(results), 'results': results}, status=status.HTTP_200_OK)

    def _upsert(self, request):
        data = request.data or {}
        key = str(data.get('key') or '').strip()
        value = data.get('value')
        description = str(data.get('description') or '').strip()

        if not key:
            # Support saving direct settings keys in a PATCH payload (e.g. {'delivery_fees': {...}})
            updated_rows = []
            for k in ('delivery_fees', 'commission_policy', 'store_support'):
                if isinstance(data.get(k), dict):
                    obj, _ = PlatformSetting.objects.update_or_create(
                        key=k,
                        defaults={
                            'value': data[k],
                            'description': DEFAULT_PLATFORM_SETTINGS[k]['description'],
                            'updated_by': request.user,
                        },
                    )
                    updated_rows.append(_serialize_admin_setting(obj))
            if updated_rows:
                return Response({'success': True, 'settings': updated_rows, 'setting': updated_rows[0]}, status=status.HTTP_200_OK)
            return Response({'success': False, 'message': 'Setting key is required.'}, status=status.HTTP_400_BAD_REQUEST)

        if not isinstance(value, dict):
            value = {}

        default_desc = DEFAULT_PLATFORM_SETTINGS.get(key, {}).get('description', '')
        obj, _ = PlatformSetting.objects.update_or_create(
            key=key,
            defaults={
                'value': value,
                'description': description or default_desc,
                'updated_by': request.user,
            },
        )
        AuditLog.objects.create(
            user=request.user,
            user_email=request.user.email,
            action=AuditAction.SYSTEM_CONFIG,
            target_model='PlatformSetting',
            target_id=key,
            description=f"Updated platform setting '{key}'",
            delta_changes=value,
        )
        return Response({'success': True, 'setting': _serialize_admin_setting(obj)}, status=status.HTTP_200_OK)

    def put(self, request):
        return self._upsert(request)

    def patch(self, request):
        return self._upsert(request)

    def post(self, request):
        return self._upsert(request)


class AdminTicketsConsoleView(APIView):
    """GET /api/v1/admin/tickets/ — List customer & vendor support tickets."""
    permission_classes = [IsPlatformAdmin | IsSupportAdmin]

    def get(self, request):
        tickets = (
            SupportTicket.objects.select_related('user', 'related_order')
            .prefetch_related('messages', 'messages__sender')
            .order_by('-created_at')[:200]
        )
        results = [_serialize_admin_ticket(t) for t in tickets]
        return Response({'count': len(results), 'results': results}, status=status.HTTP_200_OK)


class AdminTicketDetailConsoleView(APIView):
    """PATCH /api/v1/admin/tickets/<id>/ — Update support ticket status."""
    permission_classes = [IsPlatformAdmin | IsSupportAdmin]

    def patch(self, request, pk):
        if not is_valid_uuid(pk):
            return Response({'success': False, 'message': 'Invalid ticket id.'}, status=status.HTTP_404_NOT_FOUND)
        ticket = (
            SupportTicket.objects.select_related('user', 'related_order')
            .prefetch_related('messages', 'messages__sender')
            .filter(id=pk)
            .first()
        )
        if not ticket:
            return Response({'success': False, 'message': 'Ticket not found.'}, status=status.HTTP_404_NOT_FOUND)

        raw_st = str(request.data.get('status') or '').strip().upper().replace(' ', '_')
        if raw_st in TicketStatus.values:
            ticket.status = raw_st
            ticket.save(update_fields=['status', 'updated_at'])

        return Response({'success': True, 'ticket': _serialize_admin_ticket(ticket)}, status=status.HTTP_200_OK)


class AdminAuditLogsConsoleView(APIView):
    """GET /api/v1/admin/audit-logs/ — List Admin governance audit log entries."""
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        logs = AuditLog.objects.select_related('user').order_by('-created_at')[:200]
        results = []
        for log in logs:
            actor_role = (
                getattr(log.user, 'role', None)
                or log.user_email
                or 'SYSTEM'
            )
            details = log.delta_changes if isinstance(log.delta_changes, dict) else {}
            if log.description and 'description' not in details:
                details = {**details, 'description': log.description}
            results.append({
                'id': str(log.id),
                'actorUserId': str(log.user_id) if log.user_id else None,
                'actorRole': str(actor_role),
                'action': log.action,
                'entityType': log.target_model,
                'entityId': log.target_id or None,
                'details': details,
                'ipAddress': log.ip_address,
                'createdAt': log.created_at.isoformat() if log.created_at else None,
            })
        return Response({'count': len(results), 'results': results}, status=status.HTTP_200_OK)
