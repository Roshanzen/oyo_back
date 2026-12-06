from django.contrib import admin
from apps.delivery.models import (
    DeliveryZone,
    DeliverySettings,
    RiderApplication,
    RiderInvitation,
    DeliveryAgent,
    RiderDocument,
    DeliveryAssignment,
    RiderLocation,
    DeliveryStatusHistory,
    DeliveryOTP,
    DeliveryProof,
    DeliveryAttempt,
    RiderEarning,
    CODSettlement,
    CODSettlementItem,
)


@admin.register(DeliveryZone)
class DeliveryZoneAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'province', 'base_shipping_charge', 'estimated_delivery_days_min', 'estimated_delivery_days_max', 'is_active')
    list_filter = ('province', 'is_active')
    search_fields = ('name', 'code')


@admin.register(DeliverySettings)
class DeliverySettingsAdmin(admin.ModelAdmin):
    list_display = ('singleton_key', 'default_rider_base_fee', 'rider_commission_percentage', 'require_otp_for_delivery', 'max_active_assignments_per_rider')


@admin.register(RiderApplication)
class RiderApplicationAdmin(admin.ModelAdmin):
    list_display = ('application_number', 'full_name', 'email', 'phone', 'vehicle_type', 'status', 'created_at')
    list_filter = ('status', 'vehicle_type')
    search_fields = ('application_number', 'full_name', 'email', 'phone')


@admin.register(DeliveryAgent)
class DeliveryAgentAdmin(admin.ModelAdmin):
    list_display = ('rider_code', 'full_name', 'phone', 'vehicle_type', 'vehicle_number', 'verification_status', 'account_status', 'availability_status', 'is_online', 'total_deliveries')
    list_filter = ('verification_status', 'account_status', 'availability_status', 'is_online')
    search_fields = ('rider_code', 'full_name', 'phone', 'email', 'vehicle_number')


@admin.register(DeliveryAssignment)
class DeliveryAssignmentAdmin(admin.ModelAdmin):
    list_display = ('assignment_number', 'parent_order', 'sub_order', 'agent', 'status', 'cod_amount', 'cod_collected', 'created_at')
    list_filter = ('status', 'cod_collected', 'payment_method')
    search_fields = ('assignment_number', 'parent_order__order_number', 'sub_order__sub_order_number')


admin.site.register(RiderInvitation)
admin.site.register(RiderDocument)
admin.site.register(RiderLocation)
admin.site.register(DeliveryStatusHistory)
admin.site.register(DeliveryOTP)
admin.site.register(DeliveryProof)
admin.site.register(DeliveryAttempt)
admin.site.register(RiderEarning)
admin.site.register(CODSettlement)
admin.site.register(CODSettlementItem)
