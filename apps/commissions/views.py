from decimal import Decimal, InvalidOperation
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditAction
from apps.audit.services import AuditService
from apps.catalogue.models import Category
from apps.commissions.models import CommissionRule, CommissionRuleType
from apps.common.permissions import IsFinanceOrSuperAdmin
from apps.common.utils import is_valid_uuid
from apps.vendors.models import VendorProfile


def _serialize_commission_rule(rule: CommissionRule) -> dict:
    return {
        'id': str(rule.id),
        'name': rule.name,
        'rule_type': rule.rule_type,
        'category_id': str(rule.category_id) if rule.category_id else None,
        'category_name': rule.category.name if rule.category else None,
        'vendor_id': str(rule.vendor_id) if rule.vendor_id else None,
        'vendor_name': rule.vendor.business_name if rule.vendor else None,
        'percentage': float(rule.percentage),
        'fixed_fee': float(rule.fixed_fee),
        'is_active': bool(rule.is_active),
        'effective_from': rule.effective_from.isoformat() if rule.effective_from else None,
        'created_at': rule.created_at.isoformat() if rule.created_at else None,
    }


class AdminCommissionRuleListCreateView(APIView):
    """
    GET/POST /api/v1/admin/commissions/
    Manage Global, Category-wise, and Store/Vendor-wise commission rules.
    """
    permission_classes = [IsFinanceOrSuperAdmin]

    def get(self, request):
        rules = (
            CommissionRule.objects.filter(is_deleted=False)
            .select_related('category', 'vendor')
            .order_by('rule_type', '-created_at')
        )
        categories = [
            {'id': str(c.id), 'name': c.name, 'slug': c.slug}
            for c in Category.objects.all().order_by('name')[:150]
        ]
        vendors = [
            {
                'id': str(v.id),
                'business_name': v.business_name,
                'commission_rate_override': float(v.commission_rate_override)
                if v.commission_rate_override is not None
                else None,
            }
            for v in VendorProfile.objects.all().order_by('business_name')[:200]
        ]
        return Response({
            'success': True,
            'count': rules.count(),
            'results': [_serialize_commission_rule(r) for r in rules],
            'categories': categories,
            'vendors': vendors,
        })

    def post(self, request):
        data = request.data or {}
        rule_type = str(data.get('rule_type') or CommissionRuleType.GLOBAL).strip().upper()
        if rule_type not in CommissionRuleType.values:
            return Response(
                {'success': False, 'message': f"Invalid rule_type. Allowed: {', '.join(CommissionRuleType.values)}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            pct = Decimal(str(data.get('percentage') or '0'))
        except (InvalidOperation, TypeError):
            return Response({'success': False, 'message': 'Invalid percentage value.'}, status=status.HTTP_400_BAD_REQUEST)
        if pct < Decimal('0') or pct > Decimal('100'):
            return Response({'success': False, 'message': 'Percentage must be between 0 and 100.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            fixed_fee = Decimal(str(data.get('fixed_fee') or '0'))
        except (InvalidOperation, TypeError):
            fixed_fee = Decimal('0.00')

        category = None
        vendor = None
        if rule_type == CommissionRuleType.CATEGORY:
            cat_id = str(data.get('category_id') or '').strip()
            if not cat_id:
                return Response({'success': False, 'message': 'category_id is required for CATEGORY rule.'}, status=status.HTTP_400_BAD_REQUEST)
            category = Category.objects.filter(id=cat_id).first() if is_valid_uuid(cat_id) else Category.objects.filter(slug=cat_id).first()
            if not category:
                return Response({'success': False, 'message': 'Category not found.'}, status=status.HTTP_404_NOT_FOUND)
        elif rule_type == CommissionRuleType.VENDOR:
            vend_id = str(data.get('vendor_id') or '').strip()
            if not vend_id or not is_valid_uuid(vend_id):
                return Response({'success': False, 'message': 'Valid vendor_id is required for VENDOR rule.'}, status=status.HTTP_400_BAD_REQUEST)
            vendor = VendorProfile.objects.filter(id=vend_id).first()
            if not vendor:
                return Response({'success': False, 'message': 'Vendor not found.'}, status=status.HTTP_404_NOT_FOUND)
            # Also sync explicit VendorProfile override if requested
            if data.get('sync_vendor_override', True):
                vendor.commission_rate_override = pct
                vendor.save(update_fields=['commission_rate_override', 'updated_at'])

        name = str(data.get('name') or '').strip()
        if not name:
            target = vendor.business_name if vendor else (category.name if category else 'Global Platform')
            name = f"{target} Commission ({pct}%)"

        rule = CommissionRule.objects.create(
            name=name,
            rule_type=rule_type,
            category=category,
            vendor=vendor,
            percentage=pct,
            fixed_fee=fixed_fee,
            is_active=bool(data.get('is_active', True)),
            effective_from=timezone.now(),
        )

        AuditService.log(
            action=AuditAction.SYSTEM_CONFIG,
            target_model='CommissionRule',
            user=request.user,
            target_id=str(rule.id),
            description=f"Created {rule_type} commission rule '{rule.name}' at {pct}%",
            request=request,
        )
        return Response({'success': True, 'rule': _serialize_commission_rule(rule)}, status=status.HTTP_201_CREATED)


class AdminCommissionRuleDetailView(APIView):
    """PATCH/DELETE /api/v1/admin/commissions/<uuid:pk>/"""
    permission_classes = [IsFinanceOrSuperAdmin]

    def patch(self, request, pk):
        if not is_valid_uuid(pk):
            return Response({'success': False, 'message': 'Invalid rule id.'}, status=status.HTTP_404_NOT_FOUND)
        rule = CommissionRule.objects.filter(id=pk, is_deleted=False).first()
        if not rule:
            return Response({'success': False, 'message': 'Commission rule not found.'}, status=status.HTTP_404_NOT_FOUND)

        data = request.data or {}
        if 'name' in data and str(data['name']).strip():
            rule.name = str(data['name']).strip()
        if 'percentage' in data:
            try:
                pct = Decimal(str(data['percentage']))
                if Decimal('0') <= pct <= Decimal('100'):
                    rule.percentage = pct
                    if rule.rule_type == CommissionRuleType.VENDOR and rule.vendor:
                        rule.vendor.commission_rate_override = pct
                        rule.vendor.save(update_fields=['commission_rate_override', 'updated_at'])
            except (InvalidOperation, TypeError):
                return Response({'success': False, 'message': 'Invalid percentage.'}, status=status.HTTP_400_BAD_REQUEST)
        if 'fixed_fee' in data:
            try:
                rule.fixed_fee = Decimal(str(data['fixed_fee']))
            except (InvalidOperation, TypeError):
                pass
        if 'is_active' in data:
            rule.is_active = bool(data['is_active'])

        rule.save()
        return Response({'success': True, 'rule': _serialize_commission_rule(rule)})

    def delete(self, request, pk):
        if not is_valid_uuid(pk):
            return Response({'success': False, 'message': 'Invalid rule id.'}, status=status.HTTP_404_NOT_FOUND)
        rule = CommissionRule.objects.filter(id=pk, is_deleted=False).first()
        if not rule:
            return Response({'success': False, 'message': 'Commission rule not found.'}, status=status.HTTP_404_NOT_FOUND)
        rule.is_deleted = True
        rule.is_active = False
        rule.save(update_fields=['is_deleted', 'is_active', 'updated_at'])
        return Response({'success': True, 'message': 'Commission rule archived.'})
