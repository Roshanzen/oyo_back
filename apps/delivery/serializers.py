from rest_framework import serializers
from django.utils import timezone
from apps.delivery.models import (
    CODSettlement,
    CODSettlementItem,
    DeliveryAgent,
    DeliveryAssignment,
    DeliveryAttempt,
    DeliveryProof,
    DeliverySettings,
    DeliveryStatusHistory,
    DeliveryZone,
    RIDER_ACTIVE_WORKLOAD_STATUSES,
    RiderApplication,
    RiderDocument,
    RiderEarning,
    RiderLocation,
)


class DeliveryZoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliveryZone
        fields = [
            'id', 'name', 'code', 'province', 'districts',
            'base_shipping_charge', 'per_kg_charge',
            'estimated_delivery_days_min', 'estimated_delivery_days_max',
            'is_active',
        ]
        read_only_fields = ['id']


class DeliverySettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliverySettings
        fields = [
            'id', 'default_rider_base_fee', 'rider_commission_percentage',
            'per_km_bonus', 'max_active_assignments_per_rider',
            'require_otp_for_delivery', 'require_photo_proof',
            'otp_expiry_minutes', 'gps_update_interval_seconds',
            'gps_stale_threshold_seconds', 'delivery_delay_threshold_minutes',
            'cod_settlement_limit', 'auto_assign_enabled', 'updated_at',
        ]
        read_only_fields = ['id', 'updated_at']


class RiderDocumentSerializer(serializers.ModelSerializer):
    protected_url = serializers.SerializerMethodField()

    class Meta:
        model = RiderDocument
        fields = [
            'id', 'document_type', 'document_number', 'original_filename',
            'mime_type', 'verification_status', 'rejection_note',
            'verified_at', 'created_at', 'protected_url',
        ]

    def get_protected_url(self, obj):
        return f"/api/v1/delivery/documents/{obj.id}/download/"


class RiderApplicationListSerializer(serializers.ModelSerializer):
    documents_count = serializers.SerializerMethodField()

    class Meta:
        model = RiderApplication
        fields = [
            'id', 'application_number', 'full_name', 'email', 'phone',
            'address', 'district', 'vehicle_type', 'vehicle_number',
            'license_number', 'status', 'documents_count',
            'created_at', 'reviewed_at',
        ]

    def get_documents_count(self, obj):
        return obj.documents.count()


class RiderApplicationDetailSerializer(serializers.ModelSerializer):
    documents = RiderDocumentSerializer(many=True, read_only=True)
    reviewed_by_email = serializers.CharField(source='reviewed_by.email', read_only=True, default='')

    class Meta:
        model = RiderApplication
        fields = [
            'id', 'application_number', 'full_name', 'email', 'phone',
            'address', 'district', 'vehicle_type', 'vehicle_number',
            'license_number', 'national_id_number', 'status',
            'rejection_reason', 'admin_notes', 'reviewed_by_email',
            'reviewed_at', 'created_at', 'documents',
        ]


class DeliveryAgentListSerializer(serializers.ModelSerializer):
    active_assignments_count = serializers.SerializerMethodField()
    is_gps_stale = serializers.SerializerMethodField()
    service_zone_names = serializers.SerializerMethodField()

    class Meta:
        model = DeliveryAgent
        fields = [
            'id', 'rider_code', 'full_name', 'phone', 'email',
            'address', 'district', 'vehicle_type', 'vehicle_number',
            'license_number', 'verification_status', 'account_status',
            'availability_status', 'is_online', 'location_sharing_enabled',
            'current_lat', 'current_lng', 'last_location_at', 'is_gps_stale',
            'max_active_assignments', 'active_assignments_count',
            'total_deliveries', 'failed_deliveries', 'rating',
            'service_zone_names', 'created_at', 'approved_at',
        ]

    def get_active_assignments_count(self, obj):
        if hasattr(obj, 'active_count'):
            return obj.active_count
        return obj.assignments.filter(status__in=RIDER_ACTIVE_WORKLOAD_STATUSES).count()

    def get_is_gps_stale(self, obj):
        if not obj.last_location_at:
            return True
        cfg = DeliverySettings.get_active()
        return (timezone.now() - obj.last_location_at).total_seconds() > cfg.gps_stale_threshold_seconds

    def get_service_zone_names(self, obj):
        return [z.name for z in obj.service_zones.all()]


class DeliveryAgentDetailSerializer(DeliveryAgentListSerializer):
    documents = RiderDocumentSerializer(many=True, read_only=True)
    total_earnings = serializers.SerializerMethodField()
    paid_earnings = serializers.SerializerMethodField()
    pending_cod_amount = serializers.SerializerMethodField()
    profile_photo_url = serializers.SerializerMethodField()

    class Meta(DeliveryAgentListSerializer.Meta):
        fields = DeliveryAgentListSerializer.Meta.fields + [
            'national_id_number', 'suspended_reason', 'documents',
            'total_earnings', 'paid_earnings', 'pending_cod_amount',
            'profile_photo_url',
        ]

    def get_total_earnings(self, obj):
        from django.db.models import Sum
        val = obj.earnings.aggregate(s=Sum('net_earning'))['s'] or 0
        return float(val)

    def get_paid_earnings(self, obj):
        from django.db.models import Sum
        val = obj.earnings.filter(status='PAID').aggregate(s=Sum('net_earning'))['s'] or 0
        return float(val)

    def get_pending_cod_amount(self, obj):
        from django.db.models import Sum
        val = obj.assignments.filter(
            payment_method='COD',
            status='DELIVERED',
            cod_collected=True,
            cod_settlement_item__isnull=True,
        ).aggregate(s=Sum('cod_amount'))['s'] or 0
        return float(val)

    def get_profile_photo_url(self, obj):
        doc = obj.documents.filter(document_type='PROFILE_PHOTO').first()
        if doc:
            return f"/api/v1/delivery/documents/{doc.id}/download/"
        return ''


class DeliveryStatusHistorySerializer(serializers.ModelSerializer):
    actor_email = serializers.CharField(source='actor.email', read_only=True, default='')

    class Meta:
        model = DeliveryStatusHistory
        fields = [
            'id', 'previous_status', 'new_status', 'actor_email',
            'remarks', 'latitude', 'longitude', 'created_at',
        ]


class DeliveryAttemptSerializer(serializers.ModelSerializer):
    agent_name = serializers.CharField(source='agent.full_name', read_only=True, default='')

    class Meta:
        model = DeliveryAttempt
        fields = [
            'id', 'attempt_number', 'agent_name', 'failure_reason',
            'explanation', 'return_to_vendor', 'latitude', 'longitude', 'attempted_at',
        ]


class DeliveryProofSerializer(serializers.ModelSerializer):
    photo_url = serializers.SerializerMethodField()

    class Meta:
        model = DeliveryProof
        fields = [
            'id', 'verified_by_otp', 'recipient_name', 'notes',
            'latitude', 'longitude', 'created_at', 'photo_url',
        ]

    def get_photo_url(self, obj):
        if obj.photo:
            return f"/api/v1/delivery/proofs/{obj.id}/download/"
        return ''


class DeliveryAssignmentListSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source='parent_order.order_number', read_only=True)
    sub_order_number = serializers.CharField(source='sub_order.sub_order_number', read_only=True)
    sub_order_status = serializers.CharField(source='sub_order.status', read_only=True)
    order_value = serializers.DecimalField(source='sub_order.subtotal', max_digits=12, decimal_places=2, read_only=True)
    rider_name = serializers.CharField(source='agent.full_name', read_only=True, default='')
    rider_code = serializers.CharField(source='agent.rider_code', read_only=True, default='')
    rider_phone = serializers.CharField(source='agent.phone', read_only=True, default='')
    rider_vehicle = serializers.CharField(source='agent.vehicle_number', read_only=True, default='')
    is_cod_settled = serializers.SerializerMethodField()

    class Meta:
        model = DeliveryAssignment
        fields = [
            'id', 'assignment_number', 'parent_order_id', 'sub_order_id',
            'order_number', 'sub_order_number', 'sub_order_status', 'order_value',
            'status', 'agent_id', 'rider_name', 'rider_code', 'rider_phone', 'rider_vehicle',
            'pickup_store_name', 'pickup_address', 'pickup_lat', 'pickup_lng',
            'recipient_name', 'recipient_phone', 'dropoff_address', 'dropoff_lat', 'dropoff_lng',
            'delivery_instructions', 'payment_method', 'cod_amount', 'cod_collected',
            'is_cod_settled', 'delivery_fee', 'rider_earning_amount', 'otp_required',
            'current_lat', 'current_lng', 'current_speed_kmh', 'eta_minutes',
            'assigned_at', 'accepted_at', 'arrived_pickup_at', 'picked_up_at',
            'out_for_delivery_at', 'arrived_customer_at', 'completed_at', 'failed_at',
            'cancelled_at', 'cancellation_reason', 'rejection_reason', 'failure_reason',
            'retry_count', 'created_at', 'updated_at',
        ]

    def get_is_cod_settled(self, obj):
        return hasattr(obj, 'cod_settlement_item')


class DeliveryAssignmentDetailSerializer(DeliveryAssignmentListSerializer):
    status_history = DeliveryStatusHistorySerializer(many=True, read_only=True)
    attempts = DeliveryAttemptSerializer(many=True, read_only=True)
    proof = DeliveryProofSerializer(read_only=True)
    items = serializers.SerializerMethodField()

    class Meta(DeliveryAssignmentListSerializer.Meta):
        fields = DeliveryAssignmentListSerializer.Meta.fields + ['status_history', 'attempts', 'proof', 'items']

    def get_items(self, obj):
        return [
            {
                'id': str(it.id),
                'product_name': it.product_name,
                'variant_sku': it.variant_sku,
                'quantity': it.quantity,
                'unit_price': float(it.unit_price),
                'total_price': float(it.total_price),
            }
            for it in obj.sub_order.items.all()
        ]


class RiderLocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = RiderLocation
        fields = [
            'id', 'agent_id', 'assignment_id', 'latitude', 'longitude',
            'speed_kmh', 'heading', 'accuracy_meters', 'recorded_at',
        ]


class RiderEarningSerializer(serializers.ModelSerializer):
    assignment_number = serializers.CharField(source='assignment.assignment_number', read_only=True)
    order_number = serializers.CharField(source='assignment.parent_order.order_number', read_only=True)
    rider_code = serializers.CharField(source='agent.rider_code', read_only=True)
    rider_name = serializers.CharField(source='agent.full_name', read_only=True)

    class Meta:
        model = RiderEarning
        fields = [
            'id', 'assignment_id', 'assignment_number', 'order_number',
            'agent_id', 'rider_code', 'rider_name',
            'gross_delivery_fee', 'base_payout', 'commission_rate_applied',
            'commission_amount', 'net_earning', 'status', 'payout_reference',
            'paid_at', 'remarks', 'created_at',
        ]


class CODSettlementItemSerializer(serializers.ModelSerializer):
    assignment_number = serializers.CharField(source='assignment.assignment_number', read_only=True)
    order_number = serializers.CharField(source='assignment.parent_order.order_number', read_only=True)

    class Meta:
        model = CODSettlementItem
        fields = ['id', 'assignment_id', 'assignment_number', 'order_number', 'amount']


class CODSettlementSerializer(serializers.ModelSerializer):
    rider_code = serializers.CharField(source='agent.rider_code', read_only=True)
    rider_name = serializers.CharField(source='agent.full_name', read_only=True)
    verified_by_email = serializers.CharField(source='verified_by.email', read_only=True, default='')
    items = CODSettlementItemSerializer(many=True, read_only=True)

    class Meta:
        model = CODSettlement
        fields = [
            'id', 'settlement_reference', 'agent_id', 'rider_code', 'rider_name',
            'status', 'total_cod_amount', 'submitted_at', 'verified_at',
            'verified_by_email', 'remarks', 'items',
        ]
