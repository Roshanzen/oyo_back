from decimal import Decimal
from datetime import datetime, time, timedelta
from django.db.models import Sum, Count, Avg, F, Q, Case, When, Value, DecimalField
from django.db.models.functions import TruncDate
from django.utils import timezone
from apps.accounts.models import User, UserRole
from apps.vendors.models import (
    VendorProfile,
    VendorStatus,
    SellerApplication,
    SellerApplicationStatus,
)
from apps.stores.models import Store
from apps.catalogue.models import Product, ProductStatus
from apps.inventory.models import InventoryItem
from apps.orders.models import Order, VendorSubOrder, OrderItem, OrderStatus
from apps.payments.models import Payment, PaymentStatus, FinancialLedgerEntry, ExpenseRecord
from apps.commissions.models import CommissionRecord
from apps.settlements.models import VendorSettlement, SettlementStatus
from apps.refunds.models import Refund, RefundStatus
from apps.support.models import SupportTicket, TicketStatus
from apps.delivery.models import (
    DeliveryAgent,
    RiderAccountStatus,
    RiderAvailabilityStatus,
    RiderVerificationStatus,
)

class AnalyticsService:
    @classmethod
    def get_dashboard_kpis(cls) -> dict:
        now = timezone.now()
        today = now.date()
        yesterday = today - timedelta(days=1)
        start_of_month = today.replace(day=1)

        # 1. Business Overview
        total_vendors = VendorProfile.objects.count()
        active_vendors = VendorProfile.objects.filter(status=VendorStatus.APPROVED).count()
        pending_vendors = VendorProfile.objects.filter(status=VendorStatus.PENDING).count()
        suspended_vendors = VendorProfile.objects.filter(status=VendorStatus.SUSPENDED).count()

        total_customers = User.objects.filter(role=UserRole.CUSTOMER).count()
        customers_today = User.objects.filter(role=UserRole.CUSTOMER, created_at__date=today).count()

        total_stores = Store.objects.count()
        active_stores = Store.objects.filter(is_active=True).count()

        total_products = Product.objects.count()
        approved_products = Product.objects.filter(status=ProductStatus.APPROVED).count()
        pending_products = Product.objects.filter(status=ProductStatus.SUBMITTED).count()
        rejected_products = Product.objects.filter(status=ProductStatus.REJECTED).count()

        low_stock_count = InventoryItem.objects.filter(
            quantity_on_hand__lte=F('quantity_reserved') + F('reorder_threshold')
        ).count()

        # 2. Sales Overview
        valid_orders = Order.objects.exclude(status=OrderStatus.CANCELLED)

        # Today's sales
        today_orders = valid_orders.filter(created_at__date=today)
        today_sales_aggr = today_orders.aggregate(gross=Sum('grand_total'), count=Count('id'))
        today_gross_sales = today_sales_aggr['gross'] or Decimal('0.00')
        today_order_count = today_sales_aggr['count'] or 0

        # Yesterday's sales
        yesterday_sales = valid_orders.filter(created_at__date=yesterday).aggregate(gross=Sum('grand_total'))['gross'] or Decimal('0.00')

        # Monthly sales
        month_sales = valid_orders.filter(created_at__date__gte=start_of_month).aggregate(gross=Sum('grand_total'))['gross'] or Decimal('0.00')

        # Overall GMV & totals
        gmv_aggr = valid_orders.aggregate(
            gmv=Sum('grand_total'),
            total_count=Count('id'),
            aov=Avg('grand_total')
        )
        total_gmv = gmv_aggr['gmv'] or Decimal('0.00')
        all_time_orders = gmv_aggr['total_count'] or 0
        avg_order_value = round(gmv_aggr['aov'] or Decimal('0.00'), 2)

        completed_orders = Order.objects.filter(status=OrderStatus.DELIVERED).count()
        pending_orders = Order.objects.filter(status__in=[
            OrderStatus.CONFIRMED, OrderStatus.PROCESSING, OrderStatus.PACKED, OrderStatus.SHIPPED, OrderStatus.OUT_FOR_DELIVERY
        ]).count()
        cancelled_orders = Order.objects.filter(status=OrderStatus.CANCELLED).count()

        # 3. Financial Overview
        today_comm = CommissionRecord.objects.filter(created_at__date=today).aggregate(tot=Sum('commission_amount'))['tot'] or Decimal('0.00')
        month_comm = CommissionRecord.objects.filter(created_at__date__gte=start_of_month).aggregate(tot=Sum('commission_amount'))['tot'] or Decimal('0.00')
        total_comm = CommissionRecord.objects.aggregate(tot=Sum('commission_amount'))['tot'] or Decimal('0.00')

        pending_settlements = VendorSettlement.objects.filter(
            status__in=[SettlementStatus.PENDING, SettlementStatus.APPROVED]
        ).aggregate(tot=Sum('net_payout'))['tot'] or Decimal('0.00')

        completed_settlements = VendorSettlement.objects.filter(
            status=SettlementStatus.PAID
        ).aggregate(tot=Sum('net_payout'))['tot'] or Decimal('0.00')

        successful_payments = Payment.objects.filter(status=PaymentStatus.SUCCESS).count()
        failed_payments = Payment.objects.filter(status=PaymentStatus.FAILED).count()

        return {
            'business': {
                'total_vendors': total_vendors,
                'active_vendors': active_vendors,
                'pending_vendors': pending_vendors,
                'suspended_vendors': suspended_vendors,
                'total_suppliers': 0,
                'active_suppliers': 0,
                'pending_suppliers': 0,
                'total_customers': total_customers,
                'new_customers_today': customers_today,
                'total_stores': total_stores,
                'active_stores': active_stores,
                'total_products': total_products,
                'approved_products': approved_products,
                'pending_products': pending_products,
                'rejected_products': rejected_products,
                'low_stock_items': low_stock_count,
            },
            'sales': {
                'today_gross_sales': str(today_gross_sales),
                'yesterday_gross_sales': str(yesterday_sales),
                'month_gross_sales': str(month_sales),
                'total_gmv': str(total_gmv),
                'today_orders_count': today_order_count,
                'all_time_orders_count': all_time_orders,
                'average_order_value': str(avg_order_value),
                'completed_orders': completed_orders,
                'pending_orders': pending_orders,
                'cancelled_orders': cancelled_orders,
            },
            'financial': {
                'today_platform_commission': str(today_comm),
                'monthly_platform_commission': str(month_comm),
                'total_platform_revenue': str(total_comm),
                'pending_settlements_payable': str(pending_settlements),
                'completed_settlements_paid': str(completed_settlements),
                'successful_payments_count': successful_payments,
                'failed_payments_count': failed_payments,
            },
            'procurement': {
                'total_purchase_orders': 0,
                'in_transit_pos': 0,
                'delivered_pos': 0,
                'unpaid_supplier_invoices_count': 0,
                'unpaid_supplier_invoices_amount': '0.00',
            }
        }

    @classmethod
    def get_sales_trends(cls, days: int = 30) -> list:
        """Returns daily aggregated sales, GMV, and order volumes without relying on DB timezone tables."""
        since_dt = timezone.now() - timedelta(days=days)
        rows = (
            Order.objects.filter(created_at__gte=since_dt)
            .exclude(status=OrderStatus.CANCELLED)
            .values('created_at', 'grand_total', 'subtotal', 'tax_total')
            .order_by('created_at')
        )

        buckets = {}
        for row in rows:
            local_day = timezone.localtime(row['created_at']).date()
            day_key = str(local_day)
            if day_key not in buckets:
                buckets[day_key] = {
                    'date': day_key,
                    'gmv': Decimal('0.00'),
                    'subtotal': Decimal('0.00'),
                    'tax': Decimal('0.00'),
                    'order_count': 0,
                }
            buckets[day_key]['gmv'] += row['grand_total'] or Decimal('0.00')
            buckets[day_key]['subtotal'] += row['subtotal'] or Decimal('0.00')
            buckets[day_key]['tax'] += row['tax_total'] or Decimal('0.00')
            buckets[day_key]['order_count'] += 1

        return [
            {
                'date': b['date'],
                'gmv': str(b['gmv']),
                'subtotal': str(b['subtotal']),
                'tax': str(b['tax']),
                'order_count': b['order_count'],
            }
            for b in sorted(buckets.values(), key=lambda x: x['date'])
        ]

    @classmethod
    def get_top_performing_vendors(cls, limit: int = 10) -> list:
        """Ranks vendors by gross revenue and completed order volume."""
        vendors = (
            VendorSubOrder.objects.filter(status=OrderStatus.DELIVERED)
            .values('vendor__id', 'vendor__business_name')
            .annotate(
                total_sales=Sum('subtotal'),
                orders_fulfilled=Count('id'),
                platform_commission=Sum('commission_amount')
            )
            .order_by('-total_sales')[:limit]
        )

        return [
            {
                'vendor_id': str(row['vendor__id']),
                'business_name': row['vendor__business_name'],
                'total_sales': str(row['total_sales'] or Decimal('0.00')),
                'orders_fulfilled': row['orders_fulfilled'],
                'platform_commission': str(row['platform_commission'] or Decimal('0.00'))
            }
            for row in vendors
        ]

    @classmethod
    def get_top_selling_products(cls, limit: int = 10) -> list:
        """Ranks products by total units purchased."""
        products = (
            OrderItem.objects.values(
                'variant__product__id',
                'variant__product__name',
                'variant__product__vendor__business_name'
            )
            .annotate(
                total_units_sold=Sum('quantity'),
                total_revenue=Sum('total_price')
            )
            .order_by('-total_units_sold')[:limit]
        )

        return [
            {
                'product_id': str(row['variant__product__id']),
                'product_name': row['variant__product__name'],
                'vendor_name': row['variant__product__vendor__business_name'],
                'total_units_sold': row['total_units_sold'],
                'total_revenue': str(row['total_revenue'] or Decimal('0.00'))
            }
            for row in products
        ]

    @classmethod
    def _build_date_bounds(cls, date_from=None, date_to=None):
        start_dt = None
        end_dt = None
        current_tz = timezone.get_current_timezone()
        if date_from:
            start_dt = timezone.make_aware(datetime.combine(date_from, time.min), current_tz)
        if date_to:
            end_dt = timezone.make_aware(datetime.combine(date_to + timedelta(days=1), time.min), current_tz)
        return start_dt, end_dt

    @classmethod
    def get_admin_overview(cls, date_from=None, date_to=None) -> dict:
        """
        Consolidated platform overview telemetry for the Admin Console Overview workspace.
        Supports optional date_from / date_to filtering over orders, revenue series, commissions, and refunds.
        """
        start_dt, end_dt = cls._build_date_bounds(date_from=date_from, date_to=date_to)

        orders_qs = Order.objects.all()
        if start_dt:
            orders_qs = orders_qs.filter(created_at__gte=start_dt)
        if end_dt:
            orders_qs = orders_qs.filter(created_at__lt=end_dt)

        valid_orders = orders_qs.exclude(status=OrderStatus.CANCELLED)
        total_gmv = valid_orders.aggregate(tot=Sum('grand_total'))['tot'] or Decimal('0.00')
        total_orders = orders_qs.count()
        completed_orders = orders_qs.filter(status=OrderStatus.DELIVERED).count()
        pending_orders = orders_qs.filter(
            status__in=[
                OrderStatus.PENDING_PAYMENT,
                OrderStatus.PAYMENT_PROCESSING,
                OrderStatus.CONFIRMED,
                OrderStatus.PROCESSING,
                OrderStatus.PACKED,
                OrderStatus.READY_FOR_DISPATCH,
                OrderStatus.SHIPPED,
                OrderStatus.OUT_FOR_DELIVERY,
            ]
        ).count()

        # Commission revenue: prefer VendorSubOrder commission captured on valid orders, falling back to CommissionRecord
        suborder_comm = (
            VendorSubOrder.objects.filter(parent_order__in=valid_orders)
            .aggregate(tot=Sum('commission_amount'))['tot']
            or Decimal('0.00')
        )
        comm_records_qs = CommissionRecord.objects.all()
        if start_dt:
            comm_records_qs = comm_records_qs.filter(created_at__gte=start_dt)
        if end_dt:
            comm_records_qs = comm_records_qs.filter(created_at__lt=end_dt)
        comm_records_total = comm_records_qs.aggregate(tot=Sum('commission_amount'))['tot'] or Decimal('0.00')
        platform_commission = suborder_comm if suborder_comm > Decimal('0.00') else comm_records_total

        # Users, Vendors & Catalog
        total_users = User.objects.count()
        total_customers = User.objects.filter(role=UserRole.CUSTOMER).count()
        total_vendors = VendorProfile.objects.count()
        active_vendors = VendorProfile.objects.filter(status=VendorStatus.APPROVED).count()
        approved_vendors = active_vendors
        pending_vendors = VendorProfile.objects.filter(status=VendorStatus.PENDING).count()
        pending_applications = SellerApplication.objects.filter(
            status__in=[SellerApplicationStatus.PENDING, SellerApplicationStatus.UNDER_REVIEW]
        ).count()
        rejected_applications = SellerApplication.objects.filter(
            status=SellerApplicationStatus.REJECTED
        ).count()
        pending_seller_approvals = pending_vendors + pending_applications

        total_products = Product.objects.count()
        pending_products = Product.objects.filter(status=ProductStatus.SUBMITTED).count()
        cancelled_orders = orders_qs.filter(status=OrderStatus.CANCELLED).count()
        low_stock_products = (
            InventoryItem.objects.filter(
                quantity_on_hand__lte=F('quantity_reserved') + F('reorder_threshold')
            )
            .values('variant__product_id')
            .distinct()
            .count()
        )

        # Refunds
        refunds_qs = Refund.objects.all()
        if start_dt:
            refunds_qs = refunds_qs.filter(created_at__gte=start_dt)
        if end_dt:
            refunds_qs = refunds_qs.filter(created_at__lt=end_dt)
        total_refunds = (
            refunds_qs.filter(status=RefundStatus.PROCESSED).aggregate(tot=Sum('amount'))['tot']
            or Decimal('0.00')
        )
        pending_refunds = refunds_qs.filter(
            status__in=[RefundStatus.PENDING, RefundStatus.APPROVED]
        ).count()

        # Phase 6 KPIs: AOV, COGS, Gross & Net Profit, Sales Growth %, Top Vendors
        valid_count = valid_orders.count()
        average_order_value = round(total_gmv / Decimal(valid_count), 2) if valid_count > 0 else Decimal('0.00')

        cogs_total = Decimal('0.00')
        for item_qty, item_cost in (
            OrderItem.objects.filter(sub_order__parent_order__in=valid_orders)
            .values_list('quantity', 'variant__cost_price')
        ):
            cogs_total += Decimal(str(item_qty or 0)) * Decimal(str(item_cost or 0))

        delivery_revenue = valid_orders.aggregate(d=Sum('delivery_total'))['d'] or Decimal('0.00')
        expenses_qs = ExpenseRecord.objects.all()
        if date_from:
            expenses_qs = expenses_qs.filter(incurred_on__gte=date_from)
        if date_to:
            expenses_qs = expenses_qs.filter(incurred_on__lte=date_to)
        total_expenses = expenses_qs.aggregate(e=Sum('amount'))['e'] or Decimal('0.00')

        gross_profit = round(total_gmv - total_refunds - cogs_total, 2)
        net_profit = round(platform_commission + delivery_revenue - total_expenses, 2)

        # Sales Growth Percentage (last 30d vs preceding 30d, or filtered span vs prior span)
        if date_from and date_to:
            span_days = max(1, (date_to - date_from).days + 1)
            prev_to = date_from - timedelta(days=1)
            prev_from = prev_to - timedelta(days=span_days - 1)
            p_start, p_end = cls._build_date_bounds(date_from=prev_from, date_to=prev_to)
            prev_sales = (
                Order.objects.exclude(status=OrderStatus.CANCELLED)
                .filter(created_at__gte=p_start, created_at__lt=p_end)
                .aggregate(tot=Sum('grand_total'))['tot']
                or Decimal('0.00')
            )
            cur_sales = total_gmv
        else:
            now_dt = timezone.now()
            cur_start = now_dt - timedelta(days=30)
            prev_start = now_dt - timedelta(days=60)
            cur_sales = (
                Order.objects.exclude(status=OrderStatus.CANCELLED)
                .filter(created_at__gte=cur_start)
                .aggregate(tot=Sum('grand_total'))['tot']
                or Decimal('0.00')
            )
            prev_sales = (
                Order.objects.exclude(status=OrderStatus.CANCELLED)
                .filter(created_at__gte=prev_start, created_at__lt=cur_start)
                .aggregate(tot=Sum('grand_total'))['tot']
                or Decimal('0.00')
            )

        if prev_sales > Decimal('0.00'):
            sales_growth_percentage = float(round(((cur_sales - prev_sales) / prev_sales) * Decimal('100.00'), 1))
        elif cur_sales > Decimal('0.00'):
            sales_growth_percentage = 100.0
        else:
            sales_growth_percentage = 0.0

        top_performing_vendors = cls.get_top_performing_vendors(limit=5)

        # Support Tickets
        open_support_tickets = SupportTicket.objects.filter(
            status__in=[TicketStatus.OPEN, TicketStatus.IN_PROGRESS]
        ).count()

        # Fleet / Delivery Agents
        approved_agents = DeliveryAgent.objects.filter(
            verification_status=RiderVerificationStatus.APPROVED,
            account_status=RiderAccountStatus.ACTIVE,
        )
        delivery_agent_stats = {
            'total': DeliveryAgent.objects.count(),
            'approved': approved_agents.count(),
            'available': approved_agents.filter(
                availability_status=RiderAvailabilityStatus.AVAILABLE
            ).count(),
            'busy': approved_agents.filter(
                availability_status=RiderAvailabilityStatus.BUSY
            ).count(),
        }

        # Daily Revenue Series computed in active local timezone (avoids MySQL CONVERT_TZ NULL when tz tables are unloaded)
        daily_buckets = {}
        for created_at, grand_total in valid_orders.values_list('created_at', 'grand_total'):
            if created_at is None:
                continue
            local_dt = timezone.localtime(created_at) if timezone.is_aware(created_at) else created_at
            day_key = local_dt.date().isoformat()
            bucket = daily_buckets.setdefault(day_key, {'revenue': Decimal('0.00'), 'orders': 0})
            bucket['revenue'] += grand_total or Decimal('0.00')
            bucket['orders'] += 1

        revenue_series = [
            {
                'day': day_key,
                'revenue': float(daily_buckets[day_key]['revenue']),
                'orders': daily_buckets[day_key]['orders'],
            }
            for day_key in sorted(daily_buckets.keys())
        ]

        # Recent Orders & Recent Vendor Applications
        recent_orders_qs = (
            orders_qs.select_related('customer')
            .order_by('-created_at')[:5]
        )
        recent_orders = [
            {
                'id': str(o.id),
                'order_number': o.order_number,
                'customer_name': (
                    (f"{o.customer.first_name} {o.customer.last_name}".strip() or o.customer.email)
                    if o.customer else (o.shipping_address_snapshot or {}).get('recipient_name', 'Customer')
                ),
                'customer_email': o.customer.email if o.customer else '',
                'status': o.status,
                'payment_method': o.payment_method,
                'payment_status': o.payment_status,
                'grand_total': float(o.grand_total or Decimal('0.00')),
                'created_at': o.created_at.isoformat() if o.created_at else None,
            }
            for o in recent_orders_qs
        ]

        recent_apps_qs = SellerApplication.objects.order_by('-created_at')[:5]
        recent_applications = [
            {
                'id': str(app.id),
                'application_number': app.application_number,
                'business_name': app.business_name,
                'full_name': app.full_name,
                'email': app.email,
                'status': app.status,
                'created_at': app.created_at.isoformat() if app.created_at else None,
            }
            for app in recent_apps_qs
        ]

        return {
            'filter': {
                'from': date_from.isoformat() if date_from else None,
                'to': date_to.isoformat() if date_to else None,
            },
            'kpis': {
                'total_gmv': float(total_gmv),
                'total_orders': total_orders,
                'pending_orders': pending_orders,
                'completed_orders': completed_orders,
                'cancelled_orders': cancelled_orders,
                'total_users': total_users,
                'total_customers': total_customers,
                'total_vendors': total_vendors,
                'active_vendors': active_vendors,
                'approved_vendors': approved_vendors,
                'pending_applications': pending_applications,
                'rejected_applications': rejected_applications,
                'pending_seller_approvals': pending_seller_approvals,
                'total_products': total_products,
                'pending_products': pending_products,
                'platform_commission': float(platform_commission),
                'average_order_value': float(average_order_value),
                'gross_profit': float(gross_profit),
                'net_profit': float(net_profit),
                'sales_growth_percentage': sales_growth_percentage,
                'total_refunds': float(total_refunds),
                'pending_refunds': pending_refunds,
                'open_support_tickets': open_support_tickets,
                'low_stock_products': low_stock_products,
                'delivery_agent_stats': delivery_agent_stats,
            },
            'top_performing_vendors': top_performing_vendors,
            'revenue_series': revenue_series,
            'recent_orders': recent_orders,
            'recent_applications': recent_applications,
        }

