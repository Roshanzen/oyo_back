import csv
import io
from datetime import timedelta
from decimal import Decimal
from django.db.models import Sum, Count
from django.utils import timezone

from apps.delivery.models import DeliveryAssignment
from apps.orders.models import Order, OrderItem, OrderStatus, VendorSubOrder
from apps.payments.models import (
    BankReconciliationEntry,
    ExpenseCategory,
    ExpenseRecord,
    FinancialLedgerEntry,
    Payment,
    PaymentProvider,
    PaymentStatus,
)
from apps.refunds.models import Refund, RefundStatus
from apps.settlements.models import SettlementStatus, VendorSettlement, VendorWithdrawalRequest, WithdrawalStatus
from apps.vendors.seller_phase5_views import _render_simple_pdf_bytes


class FinancialAccountingService:
    """
    Platform-wide Finance & Accounting reporting engine derived from real DB records:
    Orders, VendorSubOrders, ProductVariant cost_price, Payments, Refunds,
    Settlements, Withdrawals, DeliveryAssignments, Expenses, and Bank Reconciliation.
    """

    @classmethod
    def get_accounting_summary(cls, date_from=None, date_to=None) -> dict:
        orders = Order.objects.exclude(status=OrderStatus.CANCELLED)
        if date_from:
            orders = orders.filter(created_at__date__gte=date_from)
        if date_to:
            orders = orders.filter(created_at__date__lte=date_to)

        suborders = VendorSubOrder.objects.filter(parent_order__in=orders)
        order_items = OrderItem.objects.filter(sub_order__in=suborders)

        total_revenue = orders.aggregate(t=Sum('grand_total'))['t'] or Decimal('0.00')
        gross_sales = orders.aggregate(s=Sum('subtotal'))['s'] or Decimal('0.00')
        discounts_coupons = orders.aggregate(d=Sum('discount_total'))['d'] or Decimal('0.00')
        delivery_revenue = orders.aggregate(dl=Sum('delivery_total'))['dl'] or Decimal('0.00')
        tax_vat_collected = orders.aggregate(tx=Sum('tax_total'))['tx'] or round(gross_sales * Decimal('0.13'), 2)
        commission_revenue = suborders.aggregate(c=Sum('commission_amount'))['c'] or Decimal('0.00')

        cogs = Decimal('0.00')
        for qty, cost in order_items.values_list('quantity', 'variant__cost_price'):
            cogs += Decimal(str(qty or 0)) * Decimal(str(cost or 0))
        cogs = round(cogs, 2)

        refunds_qs = Refund.objects.filter(status__in=[RefundStatus.APPROVED, RefundStatus.PROCESSED])
        if date_from:
            refunds_qs = refunds_qs.filter(created_at__date__gte=date_from)
        if date_to:
            refunds_qs = refunds_qs.filter(created_at__date__lte=date_to)
        customer_refunds = refunds_qs.aggregate(r=Sum('amount'))['r'] or Decimal('0.00')
        pending_refunds_amt = Refund.objects.filter(status=RefundStatus.PENDING).aggregate(r=Sum('amount'))['r'] or Decimal('0.00')

        net_sales = round(gross_sales - discounts_coupons - customer_refunds, 2)
        gross_profit = round(net_sales - cogs, 2)

        expenses_qs = ExpenseRecord.objects.all()
        if date_from:
            expenses_qs = expenses_qs.filter(incurred_on__gte=date_from)
        if date_to:
            expenses_qs = expenses_qs.filter(incurred_on__lte=date_to)

        op_expenses = expenses_qs.filter(category=ExpenseCategory.OPERATIONAL).aggregate(a=Sum('amount'))['a'] or Decimal('0.00')
        purchase_expenses = expenses_qs.filter(category=ExpenseCategory.PURCHASE).aggregate(a=Sum('amount'))['a'] or Decimal('0.00')
        marketing_expenses = expenses_qs.filter(category=ExpenseCategory.MARKETING).aggregate(a=Sum('amount'))['a'] or Decimal('0.00')
        rider_exp_recorded = expenses_qs.filter(category=ExpenseCategory.RIDER_PAYOUT).aggregate(a=Sum('amount'))['a'] or Decimal('0.00')
        other_expenses = expenses_qs.filter(category=ExpenseCategory.OTHER).aggregate(a=Sum('amount'))['a'] or Decimal('0.00')

        # Estimated rider payout obligations on delivered assignments + explicit rider expense entries
        delivered_rides = DeliveryAssignment.objects.filter(status='DELIVERED').count()
        rider_payments = rider_exp_recorded + (Decimal(delivered_rides) * Decimal('50.00'))

        total_expenses = round(op_expenses + purchase_expenses + marketing_expenses + rider_payments + other_expenses, 2)
        net_profit = round(commission_revenue + delivery_revenue - customer_refunds - total_expenses, 2)

        # Vendor Payables & Payouts
        delivered_vendor_net = (
            VendorSubOrder.objects.filter(status=OrderStatus.DELIVERED).aggregate(n=Sum('vendor_net_amount'))['n']
            or Decimal('0.00')
        )
        vendor_payouts_paid = (
            VendorSettlement.objects.filter(status=SettlementStatus.PAID).aggregate(p=Sum('net_payout'))['p']
            or Decimal('0.00')
        )
        pending_withdrawals = (
            VendorWithdrawalRequest.objects.filter(status__in=[WithdrawalStatus.PENDING, WithdrawalStatus.APPROVED]).aggregate(w=Sum('amount'))['w']
            or Decimal('0.00')
        )
        vendor_payables = max(Decimal('0.00'), round(delivered_vendor_net - vendor_payouts_paid, 2))

        # Payment Gateway & COD Breakdown
        payments_qs = Payment.objects.all()
        if date_from:
            payments_qs = payments_qs.filter(created_at__date__gte=date_from)
        if date_to:
            payments_qs = payments_qs.filter(created_at__date__lte=date_to)

        gateway_breakdown = []
        for code, label in PaymentProvider.choices:
            p_sub = payments_qs.filter(provider=code)
            succ = p_sub.filter(status=PaymentStatus.SUCCESS).aggregate(a=Sum('amount'))['a'] or Decimal('0.00')
            pend = p_sub.filter(status__in=[PaymentStatus.INITIATED, PaymentStatus.PENDING]).aggregate(a=Sum('amount'))['a'] or Decimal('0.00')
            gateway_breakdown.append({
                'provider': code,
                'label': label,
                'count': p_sub.count(),
                'settled_amount': float(succ),
                'pending_amount': float(pend),
            })

        # Also incorporate Order.payment_method summary for orders without Payment rows
        cod_orders_total = orders.filter(payment_method__iexact='COD').aggregate(t=Sum('grand_total'))['t'] or Decimal('0.00')
        cod_collected = orders.filter(payment_method__iexact='COD', payment_status='PAID').aggregate(t=Sum('grand_total'))['t'] or Decimal('0.00')
        cod_pending = max(Decimal('0.00'), cod_orders_total - cod_collected)

        # Daily Cash Flow (up to 30 days)
        cash_inflow_paid = payments_qs.filter(status=PaymentStatus.SUCCESS).aggregate(a=Sum('amount'))['a'] or Decimal('0.00')
        if cash_inflow_paid == Decimal('0.00'):
            cash_inflow_paid = orders.filter(payment_status='PAID').aggregate(t=Sum('grand_total'))['t'] or Decimal('0.00')

        cash_buckets = {}
        for created_at, amt in orders.filter(payment_status='PAID').values_list('created_at', 'grand_total'):
            if created_at is None:
                continue
            dkey = timezone.localtime(created_at).date().isoformat()
            cash_buckets.setdefault(dkey, {'date': dkey, 'inflow': 0.0, 'outflow': 0.0})
            cash_buckets[dkey]['inflow'] = round(cash_buckets[dkey]['inflow'] + float(amt or 0), 2)
        for inc_on, amt in expenses_qs.values_list('incurred_on', 'amount'):
            dkey = inc_on.isoformat()
            cash_buckets.setdefault(dkey, {'date': dkey, 'inflow': 0.0, 'outflow': 0.0})
            cash_buckets[dkey]['outflow'] = round(cash_buckets[dkey]['outflow'] + float(amt or 0), 2)
        for s_dt, amt in VendorSettlement.objects.filter(status=SettlementStatus.PAID).values_list('paid_at', 'net_payout'):
            if s_dt is None:
                continue
            dkey = timezone.localtime(s_dt).date().isoformat()
            cash_buckets.setdefault(dkey, {'date': dkey, 'inflow': 0.0, 'outflow': 0.0})
            cash_buckets[dkey]['outflow'] = round(cash_buckets[dkey]['outflow'] + float(amt or 0), 2)

        daily_cash_flow = [
            {
                **row,
                'net_flow': round(row['inflow'] - row['outflow'], 2),
            }
            for row in sorted(cash_buckets.values(), key=lambda x: x['date'], reverse=True)[:30]
        ]

        # Balance Sheet Snapshot
        cash_and_bank = max(Decimal('0.00'), round(cash_inflow_paid - vendor_payouts_paid - customer_refunds - total_expenses, 2))
        accounts_receivable = cod_pending
        total_assets = round(cash_and_bank + accounts_receivable, 2)

        tax_payable = round(tax_vat_collected, 2)
        total_liabilities = round(vendor_payables + pending_refunds_amt + tax_payable, 2)
        retained_equity = round(total_assets - total_liabilities, 2)

        return {
            'kpis': {
                'total_revenue': float(total_revenue),
                'gross_sales': float(gross_sales),
                'net_sales': float(net_sales),
                'cogs': float(cogs),
                'gross_profit': float(gross_profit),
                'net_profit': float(net_profit),
                'vendor_payables': float(vendor_payables),
                'vendor_payouts': float(vendor_payouts_paid),
                'pending_withdrawals': float(pending_withdrawals),
                'rider_payments': float(rider_payments),
                'delivery_revenue': float(delivery_revenue),
                'commission_revenue': float(commission_revenue),
                'customer_refunds': float(customer_refunds),
                'discounts_coupons': float(discounts_coupons),
                'operational_expenses': float(op_expenses),
                'purchase_expenses': float(purchase_expenses),
                'marketing_expenses': float(marketing_expenses),
                'total_expenses': float(total_expenses),
                'tax_vat_collected': float(tax_vat_collected),
            },
            'pnl': {
                'revenue_total': float(total_revenue),
                'gross_sales': float(gross_sales),
                'discounts_and_coupons': float(discounts_coupons),
                'refunds': float(customer_refunds),
                'net_sales': float(net_sales),
                'cogs': float(cogs),
                'gross_profit': float(gross_profit),
                'commission_revenue': float(commission_revenue),
                'delivery_revenue': float(delivery_revenue),
                'operating_expenses': float(total_expenses),
                'net_profit': float(net_profit),
            },
            'balance_sheet': {
                'assets': {
                    'cash_and_bank': float(cash_and_bank),
                    'cod_receivables': float(accounts_receivable),
                    'total_assets': float(total_assets),
                },
                'liabilities': {
                    'vendor_payables': float(vendor_payables),
                    'pending_refunds': float(pending_refunds_amt),
                    'tax_vat_payable': float(tax_payable),
                    'total_liabilities': float(total_liabilities),
                },
                'equity': {
                    'retained_earnings': float(retained_equity),
                    'total_liabilities_and_equity': float(round(total_liabilities + retained_equity, 2)),
                },
            },
            'cod_reconciliation': {
                'total_cod_orders': float(cod_orders_total),
                'collected': float(cod_collected),
                'pending_collection': float(cod_pending),
            },
            'gateway_breakdown': gateway_breakdown,
            'daily_cash_flow': daily_cash_flow,
        }

    @classmethod
    def export_report_bytes(cls, report_type: str, file_format: str, date_from=None, date_to=None):
        """Export P&L, Balance Sheet, Cash Flow, Tax/VAT, or Ledger Audit in CSV, XLSX, or PDF."""
        summary = cls.get_accounting_summary(date_from=date_from, date_to=date_to)
        fmt = (file_format or 'csv').strip().lower()
        rtype = (report_type or 'pnl').strip().lower()

        rows = []
        title = 'OyoPasal Financial Statement'
        if rtype == 'balance_sheet':
            title = 'OyoPasal Balance Sheet'
            bs = summary['balance_sheet']
            rows = [
                ('Section', 'Line Item', 'Amount (NPR)'),
                ('Assets', 'Cash & Bank Balance', f"{bs['assets']['cash_and_bank']:.2f}"),
                ('Assets', 'COD Receivables', f"{bs['assets']['cod_receivables']:.2f}"),
                ('Assets', 'Total Assets', f"{bs['assets']['total_assets']:.2f}"),
                ('Liabilities', 'Vendor Payables', f"{bs['liabilities']['vendor_payables']:.2f}"),
                ('Liabilities', 'Pending Customer Refunds', f"{bs['liabilities']['pending_refunds']:.2f}"),
                ('Liabilities', 'Tax / VAT Payable', f"{bs['liabilities']['tax_vat_payable']:.2f}"),
                ('Liabilities', 'Total Liabilities', f"{bs['liabilities']['total_liabilities']:.2f}"),
                ('Equity', 'Retained Earnings', f"{bs['equity']['retained_earnings']:.2f}"),
            ]
        elif rtype == 'cash_flow':
            title = 'OyoPasal Daily Cash Flow Report'
            rows = [('Date', 'Cash Inflow (NPR)', 'Cash Outflow (NPR)', 'Net Flow (NPR)')]
            for cf in summary['daily_cash_flow']:
                rows.append((cf['date'], f"{cf['inflow']:.2f}", f"{cf['outflow']:.2f}", f"{cf['net_flow']:.2f}"))
        elif rtype == 'audit':
            title = 'OyoPasal Financial Ledger Audit'
            rows = [('Date', 'Entry Type', 'Direction', 'Reference', 'Amount (NPR)', 'Description')]
            for e in FinancialLedgerEntry.objects.order_by('-created_at')[:200]:
                rows.append((
                    e.created_at.strftime('%Y-%m-%d') if e.created_at else '',
                    e.entry_type,
                    e.direction,
                    e.reference_id,
                    f"{e.amount:.2f}",
                    e.description,
                ))
        elif rtype == 'tax_vat':
            title = 'OyoPasal Tax & VAT Report'
            rows = [('Metric', 'Value (NPR)')]
            rows.append(('Gross Taxable Sales', f"{summary['kpis']['gross_sales']:.2f}"))
            rows.append(('Estimated / Collected VAT (13%)', f"{summary['kpis']['tax_vat_collected']:.2f}"))
            rows.append(('Platform Commission Revenue', f"{summary['kpis']['commission_revenue']:.2f}"))
        else:
            title = 'OyoPasal Profit & Loss Statement (P&L)'
            pnl = summary['pnl']
            rows = [
                ('Line Item', 'Amount (NPR)'),
                ('Total Revenue', f"{pnl['revenue_total']:.2f}"),
                ('Gross Sales', f"{pnl['gross_sales']:.2f}"),
                ('Less: Discounts & Coupons Expense', f"{pnl['discounts_and_coupons']:.2f}"),
                ('Less: Customer Refunds', f"{pnl['refunds']:.2f}"),
                ('Net Sales', f"{pnl['net_sales']:.2f}"),
                ('Less: Cost of Goods Sold (COGS)', f"{pnl['cogs']:.2f}"),
                ('Gross Profit', f"{pnl['gross_profit']:.2f}"),
                ('Platform Commission Revenue', f"{pnl['commission_revenue']:.2f}"),
                ('Delivery Revenue', f"{pnl['delivery_revenue']:.2f}"),
                ('Less: Total Operating & Purchase Expenses', f"{pnl['operating_expenses']:.2f}"),
                ('Net Profit', f"{pnl['net_profit']:.2f}"),
            ]

        if fmt == 'xlsx':
            try:
                import openpyxl
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = rtype[:25]
                for r in rows:
                    ws.append(list(r))
                bio = io.BytesIO()
                wb.save(bio)
                return (
                    bio.getvalue(),
                    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    f"oyopasal-{rtype}.xlsx",
                )
            except ImportError:
                fmt = 'csv'

        if fmt == 'pdf':
            lines = [' | '.join(str(c) for c in r) for r in rows]
            pdf_bytes = _render_simple_pdf_bytes(title, lines)
            return pdf_bytes, 'application/pdf', f"oyopasal-{rtype}.pdf"

        buf = io.StringIO()
        writer = csv.writer(buf)
        for r in rows:
            writer.writerow(r)
        return buf.getvalue().encode('utf-8'), 'text/csv; charset=utf-8', f"oyopasal-{rtype}.csv"
