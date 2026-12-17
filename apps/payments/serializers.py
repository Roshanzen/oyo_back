from rest_framework import serializers
from apps.payments.models import (
    Payment,
    FinancialLedgerEntry,
    PaymentProvider,
    PaymentStatus
)

class PaymentSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source='order.order_number', read_only=True)

    class Meta:
        model = Payment
        fields = [
            'id', 'order', 'order_number', 'provider', 'status',
            'amount', 'currency', 'transaction_reference',
            'gateway_reference', 'verified_at', 'created_at'
        ]
        read_only_fields = ['id', 'status', 'verified_at', 'created_at']


class InitiatePaymentSerializer(serializers.Serializer):
    order_id = serializers.UUIDField(required=True)
    provider = serializers.ChoiceField(choices=PaymentProvider.choices, required=False)
    method = serializers.CharField(required=False)
    return_url = serializers.URLField(required=False, default='http://localhost:3000/payment/callback')

    def validate(self, attrs):
        raw_prov = (attrs.get('provider') or attrs.get('method') or 'COD').strip().upper()
        if raw_prov in ('CASH_ON_DELIVERY', 'CASH'):
            raw_prov = PaymentProvider.COD
        elif raw_prov == 'CARD':
            raw_prov = PaymentProvider.BANK_TRANSFER
        if raw_prov not in PaymentProvider.values:
            raise serializers.ValidationError({'provider': f"Unsupported payment provider '{raw_prov}'."})
        attrs['provider'] = raw_prov
        return attrs


class VerifyPaymentSerializer(serializers.Serializer):
    transaction_reference = serializers.CharField(required=False, allow_blank=True)
    transaction_uuid = serializers.CharField(required=False, allow_blank=True)
    callback_data = serializers.DictField(required=False, default=dict)
    data = serializers.CharField(required=False, allow_blank=True)
    pidx = serializers.CharField(required=False, allow_blank=True)
    status = serializers.CharField(required=False, allow_blank=True)
    signature = serializers.CharField(required=False, allow_blank=True)
    total_amount = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        cb = dict(attrs.get('callback_data') or {})
        for k in ('data', 'pidx', 'status', 'signature', 'total_amount', 'transaction_uuid'):
            if attrs.get(k) and k not in cb:
                cb[k] = attrs[k]
        ref = (attrs.get('transaction_reference') or attrs.get('transaction_uuid') or '').strip()
        if not ref and cb.get('data'):
            import base64, json
            try:
                decoded = json.loads(base64.b64decode(cb['data']).decode('utf-8'))
                if isinstance(decoded, dict):
                    ref = str(decoded.get('transaction_uuid') or '').strip()
                    cb.update(decoded)
            except Exception:
                pass
        if not ref and cb.get('pidx'):
            matched_ref = (
                Payment.objects.filter(gateway_reference=str(cb['pidx']).strip())
                .values_list('transaction_reference', flat=True)
                .first()
            )
            if matched_ref:
                ref = matched_ref
        if not ref:
            raise serializers.ValidationError({'transaction_reference': 'transaction_reference or transaction_uuid is required.'})
        attrs['transaction_reference'] = ref
        attrs['callback_data'] = cb
        return attrs


class FinancialLedgerEntrySerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.business_name', read_only=True, default=None)
    order_number = serializers.CharField(source='order.order_number', read_only=True, default=None)

    class Meta:
        model = FinancialLedgerEntry
        fields = [
            'id', 'entry_type', 'direction', 'amount',
            'vendor_name', 'order_number', 'reference_id',
            'description', 'created_at'
        ]
        read_only_fields = ['id', 'created_at']

