from decimal import Decimal
from django.db.models import Q
from django.utils import timezone
from apps.commissions.models import CommissionRule, CommissionRuleType


class CommissionService:
    """
    Resolves platform commission rates with deterministic precedence:
    1. Explicit VendorProfile.commission_rate_override (preserves existing overrides)
    2. Active VENDOR CommissionRule
    3. Active CATEGORY CommissionRule (matches item category or its parent category)
    4. Active GLOBAL CommissionRule
    5. PlatformSetting commission_policy.defaultCommissionRate or 10.00%
    """

    @staticmethod
    def _active_rules_qs():
        now = timezone.now()
        return CommissionRule.objects.filter(is_active=True, is_deleted=False).filter(
            Q(effective_from__isnull=True) | Q(effective_from__lte=now)
        ).filter(
            Q(effective_to__isnull=True) | Q(effective_to__gte=now)
        )

    @classmethod
    def resolve_rate(cls, vendor=None, category=None) -> Decimal:
        if vendor is not None:
            override = getattr(vendor, 'commission_rate_override', None)
            if override is not None:
                return Decimal(str(override))

            vendor_rule = (
                cls._active_rules_qs()
                .filter(rule_type=CommissionRuleType.VENDOR, vendor=vendor)
                .order_by('-effective_from', '-created_at')
                .first()
            )
            if vendor_rule is not None:
                return Decimal(str(vendor_rule.percentage))

        if category is not None:
            cat_ids = [category.id]
            if getattr(category, 'parent_id', None):
                cat_ids.append(category.parent_id)
            cat_rule = (
                cls._active_rules_qs()
                .filter(rule_type=CommissionRuleType.CATEGORY, category_id__in=cat_ids)
                .order_by('-effective_from', '-created_at')
                .first()
            )
            if cat_rule is not None:
                return Decimal(str(cat_rule.percentage))

        global_rule = (
            cls._active_rules_qs()
            .filter(rule_type=CommissionRuleType.GLOBAL)
            .order_by('-effective_from', '-created_at')
            .first()
        )
        if global_rule is not None:
            return Decimal(str(global_rule.percentage))

        try:
            from apps.common.models import PlatformSetting
            policy = PlatformSetting.objects.filter(key='commission_policy').first()
            if policy and isinstance(policy.value, dict) and policy.value.get('defaultCommissionRate') is not None:
                return Decimal(str(policy.value['defaultCommissionRate']))
        except Exception:
            pass

        return Decimal('10.00')

    @classmethod
    def compute_suborder_commission(cls, vendor, sub_items) -> tuple[Decimal, Decimal]:
        """
        Compute (effective_rate, total_commission_amount) across items in a sub-order.
        """
        sub_subtotal = sum(Decimal(str(i.quantity)) * Decimal(str(i.variant.selling_price)) for i in sub_items)
        if sub_subtotal <= Decimal('0.00'):
            rate = cls.resolve_rate(vendor=vendor)
            return rate, Decimal('0.00')

        if vendor is not None and getattr(vendor, 'commission_rate_override', None) is not None:
            rate = Decimal(str(vendor.commission_rate_override))
            return rate, round(sub_subtotal * (rate / Decimal('100.00')), 2)

        total_comm = Decimal('0.00')
        for item in sub_items:
            line_total = Decimal(str(item.quantity)) * Decimal(str(item.variant.selling_price))
            cat = getattr(getattr(item.variant, 'product', None), 'category', None)
            item_rate = cls.resolve_rate(vendor=vendor, category=cat)
            total_comm += line_total * (item_rate / Decimal('100.00'))

        total_comm = round(total_comm, 2)
        eff_rate = round((total_comm / sub_subtotal) * Decimal('100.00'), 2)
        return eff_rate, total_comm
