import csv
import io
import uuid
from decimal import Decimal, InvalidOperation
from django.db import transaction
from django.db.models import Sum, Count, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalogue.bulk_io import (
    build_bulk_template_bytes,
    export_vendor_products_bytes,
    import_vendor_products_file,
)
from apps.catalogue.models import Product, ProductStatus
from apps.common.permissions import IsAuthenticatedVendor
from apps.orders.models import VendorSubOrder, OrderItem, OrderStatus
from apps.promotions.models import Coupon, CouponDiscountType, VendorCampaignRequest
from apps.reviews.models import ProductReview
from apps.settlements.models import (
    VendorSettlement,
    SettlementStatus,
    VendorWithdrawalRequest,
    WithdrawalStatus,
)
from apps.vendors.models import VendorProfile, VendorCustomerContact
from apps.vendors.seller_views import resolve_authenticated_vendor


def _render_simple_pdf_bytes(title: str, lines: list[str]) -> bytes:
    """
    Generate PDF statement bytes via fpdf2 when installed, or fall back to
    a clean minimal valid single-page PDF 1.4 stream without external dependencies.
    """
    try:
        from fpdf import FPDF
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font('Helvetica', 'B', 14)
        pdf.cell(0, 10, title[:90], ln=True)
        pdf.set_font('Helvetica', '', 10)
        for line in lines:
            safe_line = line.encode('latin-1', 'replace').decode('latin-1')
            pdf.cell(0, 6, safe_line[:110], ln=True)
        out = pdf.output(dest='S')
        return bytes(out) if isinstance(out, (bytes, bytearray)) else str(out).encode('latin-1')
    except ImportError:
        pass

    escaped_lines = []
    for line in [title] + lines[:42]:
        txt = ''.join(ch if 32 <= ord(ch) <= 126 else ' ' for ch in str(line))
        txt = txt.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
        escaped_lines.append(txt[:100])

    stream_cmds = ['BT', '/F1 11 Tf', '40 770 Td', '15 TL']
    for idx, txt in enumerate(escaped_lines):
        if idx == 0:
            stream_cmds.append(f'({txt}) Tj')
        else:
            stream_cmds.append(f'T* ({txt}) Tj')
    stream_cmds.append('ET')
    stream_bytes = '\n'.join(stream_cmds).encode('latin-1')

    objects = [
        b'1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n',
        b'2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n',
        b'3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n',
        b'4 0 obj << /Length ' + str(len(stream_bytes)).encode() + b' >> stream\n' + stream_bytes + b'\nendstream endobj\n',
        b'5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n',
    ]
    out = io.BytesIO()
    out.write(b'%PDF-1.4\n')
    offsets = [0]
    for obj in objects:
        offsets.append(out.tell())
        out.write(obj)
    xref_pos = out.tell()
    out.write(f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode())
    for off in offsets[1:]:
        out.write(f'{off:010d} 00000 n \n'.encode())
    out.write(f'trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF'.encode())
    return out.getvalue()


class _RawFileDownloadAPIView(APIView):
    """Bypass DRF ?format= override negotiation for direct binary CSV/XLSX/PDF downloads."""

    def perform_content_negotiation(self, request, force=False):
        renderer = self.get_renderers()[0]
        return (renderer, renderer.media_type)


class SellerBulkProductTemplateView(_RawFileDownloadAPIView):
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        fmt = request.query_params.get('file_format') or request.query_params.get('format') or 'csv'
        data, ctype, fname = build_bulk_template_bytes(fmt)
        resp = HttpResponse(data, content_type=ctype)
        resp['Content-Disposition'] = f'attachment; filename="{fname}"'
        return resp


class SellerBulkProductImportView(APIView):
    permission_classes = [IsAuthenticatedVendor]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        upload = request.FILES.get('file')
        if not upload:
            return Response({'success': False, 'message': 'Please upload a .csv or .xlsx product file.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            summary = import_vendor_products_file(vendor, upload, default_status=ProductStatus.SUBMITTED)
        except ValueError as exc:
            return Response({'success': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'success': True, **summary}, status=status.HTTP_201_CREATED if summary['created'] > 0 else status.HTTP_400_BAD_REQUEST)


class SellerBulkProductExportView(_RawFileDownloadAPIView):
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        fmt = request.query_params.get('file_format') or request.query_params.get('format') or 'csv'
        data, ctype, fname = export_vendor_products_bytes(vendor, fmt)
        resp = HttpResponse(data, content_type=ctype)
        resp['Content-Disposition'] = f'attachment; filename="{fname}"'
        return resp


class SellerEarningsWithdrawalsView(APIView):
    """
    Earnings metrics, bank details summary, settlement history, and balance-locked withdrawal requests.
    """
    permission_classes = [IsAuthenticatedVendor]

    def _compute_metrics(self, vendor):
        delivered = VendorSubOrder.objects.filter(vendor=vendor, status=OrderStatus.DELIVERED)
        gross = delivered.aggregate(s=Sum('subtotal'))['s'] or Decimal('0.00')
        commission = delivered.aggregate(c=Sum('commission_amount'))['c'] or Decimal('0.00')
        net_earnings = delivered.aggregate(n=Sum('vendor_net_amount'))['n'] or Decimal('0.00')

        paid_settlements = VendorSettlement.objects.filter(vendor=vendor, status=SettlementStatus.PAID).aggregate(p=Sum('net_payout'))['p'] or Decimal('0.00')
        reserved_withdrawals = VendorWithdrawalRequest.objects.filter(
            vendor=vendor,
            status__in=[WithdrawalStatus.PENDING, WithdrawalStatus.APPROVED, WithdrawalStatus.PAID],
        ).aggregate(w=Sum('amount'))['w'] or Decimal('0.00')
        pending_payout = VendorWithdrawalRequest.objects.filter(
            vendor=vendor,
            status__in=[WithdrawalStatus.PENDING, WithdrawalStatus.APPROVED],
        ).aggregate(w=Sum('amount'))['w'] or Decimal('0.00')

        available = max(Decimal('0.00'), net_earnings - paid_settlements - reserved_withdrawals)
        vat_estimate = round(gross * Decimal('0.13'), 2)
        return {
            'total_revenue': float(gross),
            'total_commission': float(commission),
            'net_earnings': float(net_earnings),
            'available_balance': float(available),
            'withdrawable_balance': float(available),
            'pending_payment': float(pending_payout),
            'vat_estimate': float(vat_estimate),
            'currency': 'NPR',
        }

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        metrics = self._compute_metrics(vendor)
        withdrawals = VendorWithdrawalRequest.objects.filter(vendor=vendor).order_by('-created_at')[:30]
        settlements = VendorSettlement.objects.filter(vendor=vendor).order_by('-created_at')[:30]
        return Response({
            'success': True,
            'metrics': metrics,
            'bank_details': {
                'bank_name': vendor.bank_name,
                'bank_account_name': vendor.bank_account_name,
                'bank_account_number': vendor.bank_account_number,
                'bank_branch': vendor.bank_branch,
                'pan_vat_number': vendor.pan_vat_number,
            },
            'withdrawals': [
                {
                    'id': str(w.id),
                    'request_number': w.request_number,
                    'amount': float(w.amount),
                    'status': w.status,
                    'reference': w.reference,
                    'remarks': w.remarks,
                    'created_at': w.created_at.isoformat(),
                }
                for w in withdrawals
            ],
            'settlements': [
                {
                    'id': str(s.id),
                    'settlement_number': s.settlement_number,
                    'gross_amount': float(s.gross_amount),
                    'platform_commission': float(s.platform_commission),
                    'net_payout': float(s.net_payout),
                    'status': s.status,
                    'bank_reference': s.bank_reference,
                    'paid_at': s.paid_at.isoformat() if s.paid_at else None,
                    'created_at': s.created_at.isoformat(),
                }
                for s in settlements
            ],
        })

    def post(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        try:
            req_amount = Decimal(str(request.data.get('amount') or '0'))
        except (InvalidOperation, TypeError):
            req_amount = Decimal('0.00')

        if req_amount <= Decimal('0.00'):
            return Response({'success': False, 'message': 'Withdrawal amount must be greater than NPR 0.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            locked_vendor = VendorProfile.objects.select_for_update().get(id=vendor.id)
            metrics = self._compute_metrics(locked_vendor)
            avail = Decimal(str(metrics['withdrawable_balance']))
            if req_amount > avail:
                return Response({
                    'success': False,
                    'message': f'Requested amount (NPR {req_amount}) exceeds withdrawable balance (NPR {avail}).'
                }, status=status.HTTP_400_BAD_REQUEST)

            bank_snap = {
                'bank_name': request.data.get('bank_name') or locked_vendor.bank_name,
                'bank_account_name': request.data.get('bank_account_name') or locked_vendor.bank_account_name,
                'bank_account_number': request.data.get('bank_account_number') or locked_vendor.bank_account_number,
                'bank_branch': request.data.get('bank_branch') or locked_vendor.bank_branch,
            }
            if not bank_snap['bank_account_number']:
                return Response({
                    'success': False,
                    'message': 'Please configure your bank account number before requesting a withdrawal.'
                }, status=status.HTTP_400_BAD_REQUEST)

            wr = VendorWithdrawalRequest.objects.create(
                request_number=f"WDR-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}",
                vendor=locked_vendor,
                amount=req_amount,
                bank_snapshot=bank_snap,
                remarks=str(request.data.get('remarks') or '').strip(),
                status=WithdrawalStatus.PENDING,
            )

        return Response({
            'success': True,
            'message': 'Withdrawal request submitted for Finance verification.',
            'withdrawal': {
                'id': str(wr.id),
                'request_number': wr.request_number,
                'amount': float(wr.amount),
                'status': wr.status,
                'created_at': wr.created_at.isoformat(),
            },
        }, status=status.HTTP_201_CREATED)

    def patch(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        for field in ('bank_name', 'bank_account_name', 'bank_account_number', 'bank_branch', 'pan_vat_number'):
            if field in request.data:
                setattr(vendor, field, str(request.data.get(field) or '').strip())
        vendor.save(update_fields=['bank_name', 'bank_account_name', 'bank_account_number', 'bank_branch', 'pan_vat_number', 'updated_at'])
        return Response({'success': True, 'message': 'Bank & tax details updated successfully.'})


class SellerFinancialStatementExportView(_RawFileDownloadAPIView):
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp
        fmt = (request.query_params.get('file_format') or request.query_params.get('format') or 'csv').strip().lower()
        suborders = VendorSubOrder.objects.filter(vendor=vendor, status=OrderStatus.DELIVERED).order_by('-created_at')[:200]

        if fmt == 'pdf':
            lines = [
                f"Merchant: {vendor.business_name} (PAN/VAT: {vendor.pan_vat_number or 'N/A'})",
                f"Generated: {timezone.now().strftime('%Y-%m-%d %H:%M')}",
                '----------------------------------------------------------------------',
                'SubOrder | Gross (NPR) | Commission (NPR) | Net Payout (NPR) | Date',
            ]
            for so in suborders:
                dt = so.created_at.strftime('%Y-%m-%d') if so.created_at else ''
                lines.append(f"{so.sub_order_number} | {so.subtotal} | {so.commission_amount} | {so.vendor_net_amount} | {dt}")
            pdf_bytes = _render_simple_pdf_bytes(f"OyoPasal Statement - {vendor.business_name}", lines)
            resp = HttpResponse(pdf_bytes, content_type='application/pdf')
            resp['Content-Disposition'] = f'attachment; filename="statement_{vendor.slug}.pdf"'
            return resp

        sio = io.StringIO()
        writer = csv.writer(sio)
        writer.writerow(['Sub-Order', 'Status', 'Gross Sales (NPR)', 'Commission Rate %', 'Commission (NPR)', 'Net Payout (NPR)', 'Date'])
        for so in suborders:
            writer.writerow([
                so.sub_order_number,
                so.status,
                str(so.subtotal),
                str(so.commission_rate),
                str(so.commission_amount),
                str(so.vendor_net_amount),
                so.created_at.strftime('%Y-%m-%d') if so.created_at else '',
            ])
        resp = HttpResponse(sio.getvalue().encode('utf-8-sig'), content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = f'attachment; filename="statement_{vendor.slug}.csv"'
        return resp


def _format_customer_delivery_address(snap: dict) -> str:
    if not isinstance(snap, dict):
        return ''
    parts = [
        snap.get('tole_street') or snap.get('street') or '',
        snap.get('ward_number') and f"Ward {snap.get('ward_number')}" or '',
        snap.get('municipality') or snap.get('area') or '',
        snap.get('district') or snap.get('city') or '',
        snap.get('landmark') or '',
    ]
    cleaned = [str(p).strip() for p in parts if p and str(p).strip()]
    return ', '.join(cleaned)


def _build_vendor_customers_list(vendor, search_q: str = '', repeat_only: bool = False):
    suborders = (
        VendorSubOrder.objects.filter(vendor=vendor)
        .select_related('parent_order', 'parent_order__customer')
        .order_by('-created_at')
    )
    complaints_qs = (
        ProductReview.objects.filter(product__vendor=vendor, rating__lte=3)
        .select_related('product', 'user')
        .order_by('-created_at')[:60]
    )
    complaints_by_user = {}
    serialized_complaints = []
    for r in complaints_qs:
        c_item = {
            'id': str(r.id),
            'customer_id': str(r.user_id) if r.user_id else '',
            'product_name': r.product.name if r.product else 'Product',
            'customer_name': r.user.full_name if r.user else 'Customer',
            'rating': r.rating,
            'title': getattr(r, 'title', '') or '',
            'comment': r.comment or '',
            'created_at': r.created_at.isoformat() if r.created_at else None,
        }
        serialized_complaints.append(c_item)
        if r.user_id:
            complaints_by_user.setdefault(str(r.user_id), []).append(c_item)

    cust_map = {}
    for so in suborders:
        parent = so.parent_order
        if not parent or not parent.customer:
            continue
        c_user = parent.customer
        cid = str(c_user.id)
        snap = parent.shipping_address_snapshot or {}
        formatted_addr = _format_customer_delivery_address(snap)
        if cid not in cust_map:
            resolved_name = snap.get('recipient_name') or c_user.full_name or c_user.email or 'Customer'
            reg_dt = getattr(c_user, 'date_joined', None) or getattr(c_user, 'created_at', None)
            reg_iso = reg_dt.isoformat() if reg_dt else None
            cust_map[cid] = {
                'customer_id': cid,
                'name': resolved_name,
                'full_name': resolved_name,
                'email': c_user.email or '',
                'phone': getattr(parent, 'delivery_phone', '') or c_user.phone_number or '',
                'delivery_address': formatted_addr,
                'registration_date': reg_iso,
                'date_joined': reg_iso,
                'orders_count': 0,
                'order_count': 0,
                'total_spent': 0.0,
                'last_order_at': so.created_at.isoformat() if so.created_at else None,
                'is_repeat': False,
                'is_repeat_customer': False,
                'recent_orders': [],
                'orders': [],
                'complaints': complaints_by_user.get(cid, []),
            }
        entry = cust_map[cid]
        if not entry.get('delivery_address') and formatted_addr:
            entry['delivery_address'] = formatted_addr
        entry['orders_count'] += 1
        entry['order_count'] = entry['orders_count']
        if so.status not in [OrderStatus.CANCELLED, OrderStatus.FAILED]:
            entry['total_spent'] = round(entry['total_spent'] + float(so.subtotal or 0), 2)
        entry['is_repeat'] = entry['orders_count'] > 1
        entry['is_repeat_customer'] = entry['is_repeat']
        if len(entry['recent_orders']) < 5:
            order_row = {
                'fulfillment_id': str(so.id),
                'order_id': str(parent.id),
                'sub_order_number': so.sub_order_number,
                'order_number': getattr(parent, 'order_number', None) or so.sub_order_number,
                'status': so.status,
                'amount': float(so.subtotal or 0),
                'total': float(so.subtotal or 0),
                'created_at': so.created_at.isoformat() if so.created_at else None,
            }
            entry['recent_orders'].append(order_row)
            entry['orders'].append(order_row)

    # Merge imported vendor CRM contacts without duplicating existing buyers
    phone_lookup = {}
    email_lookup = {}
    for cid, c_entry in cust_map.items():
        p_norm = ''.join(ch for ch in (c_entry.get('phone') or '') if ch.isdigit())[-10:]
        e_norm = (c_entry.get('email') or '').strip().lower()
        if p_norm:
            phone_lookup[p_norm] = cid
        if e_norm:
            email_lookup[e_norm] = cid

    for contact in VendorCustomerContact.objects.filter(vendor=vendor).order_by('-created_at'):
        p_norm = ''.join(ch for ch in (contact.phone or '') if ch.isdigit())[-10:]
        e_norm = (contact.email or '').strip().lower()
        matched_cid = email_lookup.get(e_norm) if e_norm else None
        if not matched_cid and p_norm:
            matched_cid = phone_lookup.get(p_norm)
        if matched_cid and matched_cid in cust_map:
            existing = cust_map[matched_cid]
            if not existing.get('phone') and contact.phone:
                existing['phone'] = contact.phone
            if not existing.get('email') and contact.email:
                existing['email'] = contact.email
            if not existing.get('delivery_address') and contact.delivery_address:
                existing['delivery_address'] = contact.delivery_address
            continue
        c_key = f"crm-{contact.id}"
        reg_iso = contact.created_at.isoformat() if contact.created_at else None
        cust_map[c_key] = {
            'customer_id': c_key,
            'name': contact.full_name or contact.email or contact.phone or 'Customer',
            'full_name': contact.full_name or contact.email or contact.phone or 'Customer',
            'email': contact.email or '',
            'phone': contact.phone or '',
            'delivery_address': contact.delivery_address or '',
            'registration_date': reg_iso,
            'date_joined': reg_iso,
            'orders_count': 0,
            'order_count': 0,
            'total_spent': 0.0,
            'last_order_at': None,
            'is_repeat': False,
            'is_repeat_customer': False,
            'recent_orders': [],
            'orders': [],
            'complaints': [],
            'source': contact.source or 'EXCEL_IMPORT',
        }
        if p_norm:
            phone_lookup[p_norm] = c_key
        if e_norm:
            email_lookup[e_norm] = c_key

    all_customers = sorted(cust_map.values(), key=lambda x: x['orders_count'], reverse=True)
    total_repeat_count = sum(1 for c in all_customers if c['is_repeat'])

    customers = all_customers
    if search_q:
        customers = [
            c for c in customers
            if search_q in (c.get('full_name') or '').lower()
            or search_q in (c.get('email') or '').lower()
            or search_q in (c.get('phone') or '').lower()
            or search_q in (c.get('delivery_address') or '').lower()
        ]
    if repeat_only:
        customers = [c for c in customers if c.get('is_repeat_customer')]
    return customers, total_repeat_count, serialized_complaints


class SellerCustomersCRMView(APIView):
    """Customer directory, repeat buyers, order history, and complaints/low-rating feedback tracker."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp

        search_q = (request.query_params.get('search') or '').strip().lower()
        repeat_only = str(request.query_params.get('repeat_only') or '').lower() == 'true'
        customers, total_repeat_count, serialized_complaints = _build_vendor_customers_list(
            vendor, search_q=search_q, repeat_only=repeat_only
        )
        total_count = len(customers)

        page_raw = request.query_params.get('page')
        page_size_raw = request.query_params.get('page_size')
        page = 1
        page_size = total_count or 1
        if page_raw is not None or page_size_raw is not None:
            try:
                page = max(1, int(page_raw or 1))
                page_size = max(1, min(200, int(page_size_raw or 20)))
            except (TypeError, ValueError):
                page = 1
                page_size = 20
            start = (page - 1) * page_size
            paged_customers = customers[start : start + page_size]
        else:
            paged_customers = customers

        return Response({
            'success': True,
            'count': total_count,
            'page': page,
            'page_size': page_size,
            'repeat_count': total_repeat_count,
            'customers': paged_customers,
            'complaints': serialized_complaints[:30],
        })


class SellerCustomersExportView(APIView):
    """Export filtered vendor CRM customers as genuine Excel (.xlsx) or CSV."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp

        search_q = (request.query_params.get('search') or '').strip().lower()
        repeat_only = str(request.query_params.get('repeat_only') or '').lower() == 'true'
        fmt = (request.query_params.get('file_format') or request.query_params.get('export_format') or 'xlsx').strip().lower()
        customers, _, _ = _build_vendor_customers_list(
            vendor, search_q=search_q, repeat_only=repeat_only
        )

        headers = [
            'Full Name',
            'Mobile / Phone',
            'Email Address',
            'Delivery Address',
            'Registration Date',
            'Order Count',
            'Total Spent (NPR)',
            'Repeat Customer',
            'Last Order Date',
        ]
        rows = []
        for c in customers:
            reg = (c.get('registration_date') or '')[:10] or 'Not provided'
            last_ord = (c.get('last_order_at') or '')[:10] or 'Not provided'
            rows.append([
                c.get('full_name') or 'Not provided',
                c.get('phone') or 'Not provided',
                c.get('email') or 'Not provided',
                c.get('delivery_address') or 'Not provided',
                reg,
                int(c.get('orders_count') or 0),
                float(c.get('total_spent') or 0.0),
                'Yes' if c.get('is_repeat_customer') else 'No',
                last_ord,
            ])

        if fmt == 'csv':
            import csv
            import io
            sio = io.StringIO()
            writer = csv.writer(sio)
            writer.writerow(headers)
            writer.writerows(rows)
            resp = HttpResponse(sio.getvalue().encode('utf-8-sig'), content_type='text/csv; charset=utf-8')
            resp['Content-Disposition'] = f'attachment; filename="oyopasal_customers_{vendor.slug}.csv"'
            return resp

        from apps.common.xlsx_utils import XLSX_MIME, build_xlsx_bytes
        xlsx_bytes = build_xlsx_bytes('Customers', headers, rows)
        resp = HttpResponse(xlsx_bytes, content_type=XLSX_MIME)
        resp['Content-Disposition'] = f'attachment; filename="oyopasal_customers_{vendor.slug}.xlsx"'
        return resp


def _parse_customer_import_rows(uploaded_file) -> list[dict]:
    """Parse .xlsx or .csv customer sheet into normalized row dicts using repo xlsx_utils."""
    filename = (getattr(uploaded_file, 'name', '') or '').lower()
    raw_bytes = uploaded_file.read()
    if not raw_bytes:
        raise ValueError('Uploaded file is empty.')

    row_dicts: list[dict[str, str]] = []
    if filename.endswith('.csv'):
        text = None
        for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError('Could not decode CSV file as UTF-8.')
        reader = csv.reader(io.StringIO(text))
        rows_raw = [[str(cell or '').strip() for cell in row] for row in reader if any(str(cell or '').strip() for cell in row)]
        if len(rows_raw) < 2:
            raise ValueError('File must include a header row and at least one customer row.')
        headers = [h.strip().lower() for h in rows_raw[0]]
        for row in rows_raw[1:]:
            row_dicts.append({
                headers[idx]: (row[idx].strip() if idx < len(row) else '')
                for idx in range(len(headers))
                if headers[idx]
            })
    elif filename.endswith('.xlsx') or filename.endswith('.xlsm'):
        from apps.common.xlsx_utils import parse_xlsx_rows
        row_dicts = parse_xlsx_rows(raw_bytes)
        if not row_dicts:
            raise ValueError('File must include a header row and at least one customer row.')
    else:
        raise ValueError('Unsupported file format. Please upload an Excel (.xlsx) or CSV (.csv) file.')

    all_headers = list(dict.fromkeys(k for d in row_dicts for k in d.keys()))

    def _find_col(aliases: tuple[str, ...], exclude: tuple[str, ...] = ()) -> str | None:
        normalized = [(h, h.replace('_', ' ').replace('-', ' ').strip()) for h in all_headers]
        for alias in aliases:
            for orig, norm in normalized:
                if norm == alias and not any(ex in norm for ex in exclude):
                    return orig
        for alias in aliases:
            for orig, norm in normalized:
                if alias in norm and not any(ex in norm for ex in exclude):
                    return orig
        return None

    name_col = _find_col(('full name', 'customer name', 'name'))
    phone_col = _find_col(('mobile / phone', 'mobile', 'phone', 'contact', 'tel'))
    email_col = _find_col(('email address', 'email', 'e-mail', 'mail'))
    addr_col = _find_col(('delivery address', 'street address', 'address', 'location', 'city'), exclude=('email', 'mail'))
    notes_col = _find_col(('notes', 'note', 'remarks', 'comment'))

    if name_col is None and phone_col is None and email_col is None:
        raise ValueError(
            'Could not detect customer columns. Expected headers like: Full Name, Mobile / Phone, Email Address, Delivery Address.'
        )

    parsed: list[dict] = []
    for row_num, rdict in enumerate(row_dicts, start=2):
        def _val(col: str | None) -> str:
            if not col:
                return ''
            v = str(rdict.get(col) or '').strip()
            return '' if v.lower() in {'not provided', 'n/a', 'none', '-'} else v

        parsed.append({
            'row_num': row_num,
            'full_name': _val(name_col)[:150],
            'phone': _val(phone_col)[:32],
            'email': _val(email_col)[:254],
            'delivery_address': _val(addr_col)[:255],
            'notes': _val(notes_col)[:500],
        })
    return parsed


class SellerCustomersImportTemplateView(APIView):
    """Download sample Excel (.xlsx) template for Vendor Customer CRM import."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp

        from apps.common.xlsx_utils import XLSX_MIME, build_xlsx_bytes
        headers = ['Full Name', 'Mobile / Phone', 'Email Address', 'Delivery Address', 'Notes']
        sample_rows = [
            ['Sita Sharma', '9841000001', 'sita@example.com', 'Koteshwor-32, Kathmandu', 'VIP Repeat Buyer'],
        ]
        xlsx_bytes = build_xlsx_bytes('Customer Import Template', headers, sample_rows)
        resp = HttpResponse(xlsx_bytes, content_type=XLSX_MIME)
        resp['Content-Disposition'] = f'attachment; filename="oyopasal_customer_import_template.xlsx"'
        return resp


class SellerCustomersImportView(APIView):
    """Import or update vendor CRM customer contacts from an Excel (.xlsx) or CSV (.csv) sheet."""
    permission_classes = [IsAuthenticatedVendor]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp

        uploaded = request.FILES.get('file')
        if not uploaded:
            return Response(
                {'success': False, 'message': 'Please attach an Excel (.xlsx) or CSV file.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if getattr(uploaded, 'size', 0) > 5 * 1024 * 1024:
            return Response(
                {'success': False, 'message': 'File size exceeds 5 MB limit.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            rows = _parse_customer_import_rows(uploaded)
        except Exception as exc:
            return Response(
                {'success': False, 'message': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from django.core.validators import validate_email
        from django.core.exceptions import ValidationError as DjangoValidationError

        imported_count = 0
        updated_count = 0
        skipped_count = 0
        errors: list[str] = []

        with transaction.atomic():
            for row in rows:
                full_name = row['full_name']
                phone = row['phone']
                email = row['email']
                address = row['delivery_address']
                notes = row['notes']

                if not (full_name or phone or email):
                    skipped_count += 1
                    continue

                if email:
                    try:
                        validate_email(email)
                    except DjangoValidationError:
                        errors.append(f"Row {row['row_num']}: invalid email '{email}' skipped.")
                        skipped_count += 1
                        continue

                if not full_name:
                    full_name = email.split('@')[0] if email else phone

                existing = None
                if email:
                    existing = VendorCustomerContact.objects.filter(
                        vendor=vendor, email__iexact=email
                    ).first()
                if not existing and phone:
                    existing = VendorCustomerContact.objects.filter(
                        vendor=vendor, phone=phone
                    ).first()

                if existing:
                    changed = []
                    if full_name and existing.full_name != full_name:
                        existing.full_name = full_name
                        changed.append('full_name')
                    if phone and existing.phone != phone:
                        existing.phone = phone
                        changed.append('phone')
                    if email and existing.email != email:
                        existing.email = email
                        changed.append('email')
                    if address and existing.delivery_address != address:
                        existing.delivery_address = address
                        changed.append('delivery_address')
                    if notes and existing.notes != notes:
                        existing.notes = notes
                        changed.append('notes')
                    if changed:
                        existing.save(update_fields=changed + ['updated_at'])
                    updated_count += 1
                else:
                    VendorCustomerContact.objects.create(
                        vendor=vendor,
                        full_name=full_name,
                        phone=phone,
                        email=email,
                        delivery_address=address,
                        notes=notes,
                        source='EXCEL_IMPORT',
                    )
                    imported_count += 1

        return Response(
            {
                'success': True,
                'imported_count': imported_count,
                'updated_count': updated_count,
                'skipped_count': skipped_count,
                'errors': errors[:20],
                'message': f'Imported {imported_count} new contact(s) and updated {updated_count} existing contact(s).',
            },
            status=status.HTTP_200_OK,
        )


class SellerMarketingView(APIView):
    """Manage vendor coupons, discount/festival offers, featured/banner requests, and best sellers report."""
    permission_classes = [IsAuthenticatedVendor]

    def get(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp

        coupons = Coupon.objects.filter(vendor=vendor).order_by('-created_at')
        campaigns = VendorCampaignRequest.objects.filter(vendor=vendor).select_related('product').order_by('-created_at')
        best_sellers = (
            OrderItem.objects.filter(sub_order__vendor=vendor)
            .exclude(sub_order__status=OrderStatus.CANCELLED)
            .values('variant__product_id', 'product_name')
            .annotate(units_sold=Sum('quantity'), revenue=Sum('total_price'))
            .order_by('-units_sold')[:10]
        )

        return Response({
            'success': True,
            'coupons': [
                {
                    'id': str(c.id),
                    'code': c.code,
                    'description': c.description,
                    'discount_type': c.discount_type,
                    'discount_value': float(c.discount_value),
                    'min_order_amount': float(c.min_order_amount),
                    'usage_count': c.usage_count,
                    'usage_limit': c.usage_limit,
                    'is_active': c.is_active,
                    'expires_at': c.expires_at.isoformat() if c.expires_at else None,
                }
                for c in coupons
            ],
            'campaigns': [
                {
                    'id': str(r.id),
                    'request_type': r.request_type,
                    'title': r.title,
                    'description': r.description,
                    'product_name': r.product.name if r.product else None,
                    'banner_image_url': r.banner_image_url,
                    'discount_percentage': float(r.discount_percentage),
                    'status': r.status,
                    'created_at': r.created_at.isoformat(),
                }
                for r in campaigns
            ],
            'best_selling_products': [
                {
                    'product_id': str(b['variant__product_id']),
                    'name': b['product_name'],
                    'units_sold': b['units_sold'],
                    'revenue': float(b['revenue'] or 0),
                }
                for b in best_sellers
            ],
        })

    def post(self, request):
        vendor, err_resp = resolve_authenticated_vendor(request)
        if err_resp:
            return err_resp

        action = (request.data.get('action') or 'create_campaign').strip().lower()
        if action == 'create_coupon':
            code = (request.data.get('code') or '').strip().upper()
            if len(code) < 3:
                return Response({'success': False, 'message': 'Coupon code must be at least 3 characters.'}, status=status.HTTP_400_BAD_REQUEST)
            if Coupon.objects.filter(code=code).exists():
                return Response({'success': False, 'message': f"Coupon code '{code}' already exists."}, status=status.HTTP_400_BAD_REQUEST)
            d_type = (request.data.get('discount_type') or CouponDiscountType.PERCENTAGE).upper()
            if d_type not in [CouponDiscountType.PERCENTAGE, CouponDiscountType.FIXED]:
                d_type = CouponDiscountType.PERCENTAGE
            try:
                d_val = Decimal(str(request.data.get('discount_value') or '0'))
                min_ord = Decimal(str(request.data.get('min_order_amount') or '0'))
                if d_val <= 0:
                    raise InvalidOperation()
            except (InvalidOperation, TypeError):
                return Response({'success': False, 'message': 'Discount value must be greater than 0.'}, status=status.HTTP_400_BAD_REQUEST)
            cp = Coupon.objects.create(
                vendor=vendor,
                code=code[:40],
                description=str(request.data.get('description') or '').strip()[:255],
                discount_type=d_type,
                discount_value=d_val,
                min_order_amount=min_ord,
                usage_limit=int(request.data['usage_limit']) if request.data.get('usage_limit') else None,
                is_active=True,
            )
            return Response({
                'success': True,
                'message': f"Coupon '{cp.code}' created.",
                'coupon': {'id': str(cp.id), 'code': cp.code},
            }, status=status.HTTP_201_CREATED)

        req_type = (request.data.get('request_type') or VendorCampaignRequest.RequestType.FEATURED_PRODUCT).upper()
        title = (request.data.get('title') or '').strip()
        if not title:
            return Response({'success': False, 'message': 'Campaign title is required.'}, status=status.HTTP_400_BAD_REQUEST)

        prod_obj = None
        if request.data.get('product_id'):
            prod_obj = Product.objects.filter(id=request.data.get('product_id'), vendor=vendor).first()

        camp = VendorCampaignRequest.objects.create(
            vendor=vendor,
            request_type=req_type,
            title=title[:255],
            description=str(request.data.get('description') or '').strip(),
            product=prod_obj,
            banner_image_url=str(request.data.get('banner_image_url') or '').strip()[:500],
            discount_percentage=Decimal(str(request.data.get('discount_percentage') or '0')),
            status='PENDING',
        )
        return Response({
            'success': True,
            'message': 'Marketing request submitted for Admin review.',
            'campaign_id': str(camp.id),
        }, status=status.HTTP_201_CREATED)
