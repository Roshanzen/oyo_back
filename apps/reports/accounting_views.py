from datetime import datetime
from decimal import Decimal, InvalidOperation
from django.http import HttpResponse
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.permissions import IsFinanceOrSuperAdmin
from apps.common.utils import is_valid_uuid
from apps.payments.models import (
    BankReconciliationEntry,
    ExpenseCategory,
    ExpenseRecord,
    FinancialLedgerEntry,
    ReconciliationStatus,
)
from apps.reports.accounting import FinancialAccountingService


class AdminAccountingOverviewView(APIView):
    """
    GET /api/v1/admin/accounting/overview/
    Returns full P&L, Balance Sheet, Cash Flow, Gateway/COD Reconciliation, Expenses, and Financial Audit summary.
    """
    permission_classes = [IsFinanceOrSuperAdmin]

    def get(self, request):
        date_from = parse_date((request.query_params.get('from') or '').strip()) or None
        date_to = parse_date((request.query_params.get('to') or '').strip()) or None
        summary = FinancialAccountingService.get_accounting_summary(date_from=date_from, date_to=date_to)
        ledger = [
            {
                'id': str(e.id),
                'entry_type': e.entry_type,
                'direction': e.direction,
                'amount': float(e.amount or 0),
                'reference_id': e.reference_id,
                'description': e.description,
                'created_at': e.created_at.isoformat() if e.created_at else None,
            }
            for e in FinancialLedgerEntry.objects.order_by('-created_at')[:100]
        ]
        return Response({'success': True, **summary, 'financial_audit_logs': ledger})


class AdminExpensesListCreateView(APIView):
    """GET/POST /api/v1/admin/accounting/expenses/"""
    permission_classes = [IsFinanceOrSuperAdmin]

    def get(self, request):
        rows = ExpenseRecord.objects.all().order_by('-incurred_on', '-created_at')[:150]
        return Response({
            'success': True,
            'count': len(rows),
            'results': [
                {
                    'id': str(r.id),
                    'title': r.title,
                    'category': r.category,
                    'amount': float(r.amount or 0),
                    'description': r.description,
                    'incurred_on': r.incurred_on.isoformat() if r.incurred_on else None,
                    'created_at': r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ],
        })

    def post(self, request):
        data = request.data or {}
        title = str(data.get('title') or '').strip()
        if not title:
            return Response({'success': False, 'message': 'Expense title is required.'}, status=status.HTTP_400_BAD_REQUEST)
        cat = str(data.get('category') or ExpenseCategory.OPERATIONAL).strip().upper()
        if cat not in ExpenseCategory.values:
            cat = ExpenseCategory.OTHER
        try:
            amt = Decimal(str(data.get('amount') or '0'))
        except (InvalidOperation, TypeError):
            amt = Decimal('0')
        if amt <= Decimal('0'):
            return Response({'success': False, 'message': 'Amount must be greater than 0.'}, status=status.HTTP_400_BAD_REQUEST)

        incurred = parse_date(str(data.get('incurred_on') or '')) or datetime.now().date()
        rec = ExpenseRecord.objects.create(
            title=title[:180],
            category=cat,
            amount=amt,
            description=str(data.get('description') or '').strip(),
            incurred_on=incurred,
            recorded_by=request.user,
        )
        return Response({
            'success': True,
            'expense': {
                'id': str(rec.id),
                'title': rec.title,
                'category': rec.category,
                'amount': float(rec.amount),
                'incurred_on': rec.incurred_on.isoformat(),
            },
        }, status=status.HTTP_201_CREATED)


class AdminBankReconciliationView(APIView):
    """GET/POST/PATCH /api/v1/admin/accounting/bank-reconciliation/"""
    permission_classes = [IsFinanceOrSuperAdmin]

    def get(self, request):
        entries = BankReconciliationEntry.objects.all().order_by('-statement_date', '-created_at')[:150]
        return Response({
            'success': True,
            'results': [
                {
                    'id': str(e.id),
                    'statement_date': e.statement_date.isoformat() if e.statement_date else None,
                    'bank_name': e.bank_name,
                    'reference': e.reference,
                    'amount': float(e.amount or 0),
                    'status': e.status,
                    'notes': e.notes,
                }
                for e in entries
            ],
        })

    def post(self, request):
        data = request.data or {}
        bank = str(data.get('bank_name') or '').strip()
        ref = str(data.get('reference') or '').strip()
        if not bank or not ref:
            return Response({'success': False, 'message': 'bank_name and reference are required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            amt = Decimal(str(data.get('amount') or '0'))
        except (InvalidOperation, TypeError):
            return Response({'success': False, 'message': 'Invalid amount.'}, status=status.HTTP_400_BAD_REQUEST)
        st_date = parse_date(str(data.get('statement_date') or '')) or datetime.now().date()
        st_val = str(data.get('status') or ReconciliationStatus.PENDING).strip().upper()
        if st_val not in ReconciliationStatus.values:
            st_val = ReconciliationStatus.PENDING

        entry = BankReconciliationEntry.objects.create(
            statement_date=st_date,
            bank_name=bank[:120],
            reference=ref[:150],
            amount=amt,
            status=st_val,
            notes=str(data.get('notes') or '')[:255],
        )
        return Response({
            'success': True,
            'entry': {
                'id': str(entry.id),
                'statement_date': entry.statement_date.isoformat(),
                'bank_name': entry.bank_name,
                'reference': entry.reference,
                'amount': float(entry.amount),
                'status': entry.status,
                'notes': entry.notes,
            },
        }, status=status.HTTP_201_CREATED)

    def patch(self, request):
        data = request.data or {}
        pk = str(data.get('id') or '').strip()
        if not is_valid_uuid(pk):
            return Response({'success': False, 'message': 'Valid reconciliation id required.'}, status=status.HTTP_400_BAD_REQUEST)
        entry = BankReconciliationEntry.objects.filter(id=pk).first()
        if not entry:
            return Response({'success': False, 'message': 'Entry not found.'}, status=status.HTTP_404_NOT_FOUND)
        new_st = str(data.get('status') or '').strip().upper()
        if new_st in ReconciliationStatus.values:
            entry.status = new_st
        if 'notes' in data:
            entry.notes = str(data.get('notes') or '')[:255]
        entry.save()
        return Response({'success': True, 'id': str(entry.id), 'status': entry.status})


class AdminAccountingExportView(APIView):
    """GET /api/v1/admin/accounting/exports/?report_type=pnl|balance_sheet|cash_flow|tax_vat|audit&file_format=csv|xlsx|pdf"""
    permission_classes = [IsFinanceOrSuperAdmin]

    def perform_content_negotiation(self, request, force=False):
        renderer = self.get_renderers()[0]
        return (renderer, renderer.media_type)

    def get(self, request):
        report_type = request.query_params.get('report_type') or request.query_params.get('type') or 'pnl'
        file_format = request.query_params.get('file_format') or request.query_params.get('format') or 'csv'
        date_from = parse_date((request.query_params.get('from') or '').strip()) or None
        date_to = parse_date((request.query_params.get('to') or '').strip()) or None

        payload, ctype, fname = FinancialAccountingService.export_report_bytes(
            report_type=report_type,
            file_format=file_format,
            date_from=date_from,
            date_to=date_to,
        )
        resp = HttpResponse(payload, content_type=ctype)
        resp['Content-Disposition'] = f'attachment; filename="{fname}"'
        return resp
